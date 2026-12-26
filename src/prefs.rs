// Preferences are local; credentials are encrypted using Windows DPAPI.
// The personal test build optionally includes a bootstrap credential, never
// in source or the public project. A changed/deleted saved key overrides it.
use crate::engine::{Provider, Settings};
use crate::runtime;
use freefall_client_core::{owner, protocol::Mode};
use serde::{Deserialize, Serialize};
use std::fmt;
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum SavedMode {
    Guide,
    Drive,
    Background,
}

impl SavedMode {
    fn from_mode(mode: Mode) -> Self {
        match mode {
            Mode::Guide => Self::Guide,
            Mode::Background => Self::Background,
            _ => Self::Drive,
        }
    }

    fn into_mode(self) -> Mode {
        match self {
            Self::Guide => Mode::Guide,
            Self::Background => Mode::Background,
            Self::Drive => Mode::Drive,
        }
    }
}

impl Default for SavedMode {
    fn default() -> Self {
        Self::from_mode(Settings::default().mode)
    }
}

fn default_target() -> String {
    Settings::default().target
}

#[derive(Serialize, Deserialize)]
struct Preferences {
    provider: Provider,
    model: String,
    fast_model: String,
    base_url: String,
    top: bool,
    #[serde(default)]
    mode: SavedMode,
    #[serde(default = "default_target")]
    target: String,
}

pub struct LoadOutcome {
    pub settings: Settings,
    pub top: bool,
    pub warning: Option<String>,
    #[cfg_attr(not(test), allow(dead_code))]
    pub backup_path: Option<PathBuf>,
}

/// In-session draft values per provider so switching providers in Settings
/// never wipes an unsaved model ID, fast model, endpoint, or API key.
#[derive(Clone)]
struct ProviderDraft {
    model: String,
    fast_model: String,
    base_url: String,
    key: String,
    key_loaded: bool,
}

impl fmt::Debug for ProviderDraft {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ProviderDraft")
            .field("model", &self.model)
            .field("fast_model", &self.fast_model)
            .field("base_url", &self.base_url)
            .field("key", &"[redacted]")
            .field("key_loaded", &self.key_loaded)
            .finish()
    }
}

#[derive(Clone, Debug, Default)]
pub struct ProviderDrafts {
    entries: Vec<(Provider, ProviderDraft)>,
}

impl ProviderDrafts {
    pub fn from_settings(settings: &Settings) -> Self {
        let mut drafts = Self::default();
        drafts.record(settings);
        drafts
    }

    pub fn record(&mut self, settings: &Settings) {
        self.record_for(settings.provider, settings);
    }

    fn record_for(&mut self, provider: Provider, settings: &Settings) {
        let draft = ProviderDraft {
            model: settings.model.clone(),
            fast_model: settings.fast_model.clone(),
            base_url: settings.base_url.clone(),
            key: settings.key.clone(),
            key_loaded: true,
        };
        if let Some((_, existing)) = self.entries.iter_mut().find(|(p, _)| *p == provider) {
            *existing = draft;
        } else {
            self.entries.push((provider, draft));
        }
    }

    pub fn switch_provider(
        &mut self,
        settings: &mut Settings,
        previous: Provider,
        next: Provider,
        load_key: impl FnOnce(Provider) -> String,
    ) {
        if previous == next {
            return;
        }
        self.record_for(previous, settings);
        settings.provider = next;
        if let Some((_, draft)) = self.entries.iter().find(|(p, _)| *p == next) {
            settings.model = draft.model.clone();
            settings.fast_model = draft.fast_model.clone();
            settings.base_url = draft.base_url.clone();
            settings.key = if draft.key_loaded {
                draft.key.clone()
            } else {
                load_key(next)
            };
        } else {
            settings.model = if next == Provider::Gemini {
                "gemini-3.5-flash-lite".into()
            } else {
                String::new()
            };
            settings.fast_model.clear();
            settings.base_url = next.default_url().into();
            settings.key = load_key(next);
        }
        self.record_for(next, settings);
    }
}

fn dir() -> Result<PathBuf, String> {
    let d = runtime::app_dir()?.join("settings");
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d)
}

fn keyfile_in(dir: &Path, p: Provider) -> PathBuf {
    dir.join(format!("{}.dpapi", p.vendor()))
}

fn marker_in(dir: &Path, p: Provider) -> PathBuf {
    dir.join(format!("{}.configured", p.vendor()))
}

/// Writes `bytes` to a unique sibling temporary file, flushes and fsyncs it,
/// then atomically renames it over `path`. Removes the temporary file on error.
pub(crate) fn atomic_write(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    let name = path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("settings");
    let tmp = parent.join(format!(".{name}.tmp-{}", owner::random_hex()?));
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&tmp)
        .map_err(|e| e.to_string())?;
    let write_res = (|| -> std::io::Result<()> {
        file.write_all(bytes)?;
        file.flush()?;
        file.sync_all()?;
        Ok(())
    })();
    drop(file);
    if let Err(e) = write_res {
        let _ = std::fs::remove_file(&tmp);
        return Err(e.to_string());
    }
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(e.to_string());
    }
    Ok(())
}

fn is_regular_non_symlink(meta: &std::fs::Metadata) -> bool {
    if !meta.file_type().is_file() || meta.file_type().is_symlink() {
        return false;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    true
}

const MAX_PREFS_BYTES: u64 = 256 * 1024;
const MAX_DPAPI_BYTES: u64 = 64 * 1024;
const MAX_MARKER_BYTES: u64 = 256;

/// Reads a regular, non-symlink/non-reparse file with a strict byte cap.
/// Returns `Ok(None)` if missing, and clean generic errors without raw contents.
fn read_regular_bounded(
    path: &Path,
    max_bytes: u64,
    label: &str,
) -> Result<Option<Vec<u8>>, String> {
    use std::io::Read;
    let meta = match std::fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(format!("Không đọc được {label}.")),
    };
    if !is_regular_non_symlink(&meta) {
        return Err(format!("{label} không hợp lệ (không phải tệp thường)."));
    }
    if meta.len() > max_bytes {
        return Err(format!("{label} vượt quá giới hạn kích thước an toàn."));
    }
    let file = std::fs::File::open(path).map_err(|_| format!("Không đọc được {label}."))?;
    let opened = file
        .metadata()
        .map_err(|_| format!("Không đọc được {label}."))?;
    if !is_regular_non_symlink(&opened) || opened.len() > max_bytes {
        return Err(format!("{label} thay đổi bất thường khi đọc."));
    }
    let mut buf = Vec::new();
    file.take(max_bytes + 1)
        .read_to_end(&mut buf)
        .map_err(|_| format!("Không đọc được {label}."))?;
    if buf.len() as u64 > max_bytes {
        return Err(format!("{label} vượt quá giới hạn kích thước an toàn."));
    }
    Ok(Some(buf))
}

fn backup_corrupt_file(path: &Path, raw: &[u8]) -> Option<PathBuf> {
    let parent = path.parent()?;
    let suffix = owner::random_hex()
        .map(|h| h[..8].to_string())
        .unwrap_or_else(|_| "backup".into());
    let backup = parent.join(format!("preferences.corrupt-{suffix}.json"));
    if std::fs::rename(path, &backup).is_ok() {
        return Some(backup);
    }
    let mut copy = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&backup)
        .ok()?;
    if copy.write_all(raw).is_ok() && copy.flush().is_ok() {
        Some(backup)
    } else {
        let _ = std::fs::remove_file(&backup);
        None
    }
}

pub fn load() -> LoadOutcome {
    match dir() {
        Ok(d) => load_in(&d, load_key),
        Err(_) => LoadOutcome {
            settings: Settings::default(),
            top: true,
            warning: Some(
                "Không mở được thư mục cài đặt; JayFlow tạm dùng cài đặt mặc định.".into(),
            ),
            backup_path: None,
        },
    }
}

fn load_in(
    dir: &Path,
    load_key_fn: impl FnOnce(Provider) -> Result<String, String>,
) -> LoadOutcome {
    let mut s = Settings::default();
    let mut top = true;
    let mut warning = None;
    let mut backup_path = None;
    let path = dir.join("preferences.json");

    match read_regular_bounded(&path, MAX_PREFS_BYTES, "preferences.json") {
        Ok(None) => {}
        Err(msg) => {
            warning = Some(format!("{msg} Đã dùng mặc định."));
        }
        Ok(Some(raw)) => match serde_json::from_slice::<Preferences>(&raw) {
            Ok(p) => {
                s.provider = p.provider;
                s.model = p.model;
                s.fast_model = p.fast_model;
                s.base_url = p.base_url;
                s.mode = p.mode.into_mode();
                s.target = p.target;
                top = p.top;
            }
            Err(_) => {
                if let Some(backup) = backup_corrupt_file(&path, &raw) {
                    let name = backup
                        .file_name()
                        .and_then(|n| n.to_str())
                        .unwrap_or("preferences.corrupt.json");
                    warning = Some(format!(
                        "Cài đặt cũ bị hỏng nên đã sao lưu sang {name} và khôi phục mặc định."
                    ));
                    backup_path = Some(backup);
                } else {
                    warning = Some(
                        "Cài đặt cũ bị hỏng và không sao lưu được; đã khôi phục mặc định.".into(),
                    );
                }
            }
        },
    }

    // Drive approval is never persisted across launches.
    s.drive_approved = false;
    s.key = load_key_fn(s.provider).unwrap_or_default();
    LoadOutcome {
        settings: s,
        top,
        warning,
        backup_path,
    }
}

pub fn save(s: &Settings, top: bool) -> Result<(), String> {
    let d = dir()?;
    save_in(&d, s, top, |provider, key| {
        save_key_with(&d, provider, key, encrypt)
    })
}

/// Saves API key/marker and `preferences.json` using atomic single-file writes.
/// These are two separate files (not a cross-file transaction): the key/marker
/// is updated first so a credential write/clear failure leaves `preferences.json`
/// unchanged, and a subsequent `preferences.json` failure reports the partial
/// update explicitly instead of pretending everything rolled back.
fn save_in(
    dir: &Path,
    s: &Settings,
    top: bool,
    save_key_fn: impl FnOnce(Provider, &str) -> Result<(), String>,
) -> Result<(), String> {
    let p = Preferences {
        provider: s.provider,
        model: s.model.clone(),
        fast_model: s.fast_model.clone(),
        base_url: s.base_url.clone(),
        top,
        mode: SavedMode::from_mode(s.mode),
        target: s.target.clone(),
    };
    let raw = serde_json::to_vec_pretty(&p).map_err(|e| e.to_string())?;
    save_key_fn(s.provider, &s.key)
        .map_err(|e| format!("Không thể lưu API key (cài đặt khác chưa thay đổi): {e}"))?;
    atomic_write(&dir.join("preferences.json"), &raw).map_err(|e| {
        format!(
            "Đã cập nhật API key nhưng không thể lưu preferences.json (cài đặt khác giữ bản cũ): {e}"
        )
    })
}

pub fn load_key(provider: Provider) -> Result<String, String> {
    let d = dir()?;
    let bootstrap = if provider == Provider::Gemini {
        #[cfg(windows)]
        {
            option_env!("JAYFLOW_PERSONAL_GEMINI_KEY").filter(|s| !s.is_empty())
        }
        #[cfg(not(windows))]
        {
            None
        }
    } else {
        None
    };
    load_key_with_bootstrap(&d, provider, bootstrap, decrypt, encrypt)
}

fn load_key_with_bootstrap(
    dir: &Path,
    provider: Provider,
    bootstrap: Option<&str>,
    decrypt_fn: impl FnOnce(&[u8]) -> Result<String, String>,
    encrypt_fn: impl FnOnce(&str) -> Result<Vec<u8>, String>,
) -> Result<String, String> {
    // Propagate credential/marker read errors fail closed: never fall back to bootstrap.
    if let Some(key) = load_key_in(dir, provider, decrypt_fn)? {
        return Ok(key);
    }
    if let Some(seed) = bootstrap {
        if !seed.is_empty() {
            let _ = save_key_with(dir, provider, seed, encrypt_fn);
            return Ok(seed.into());
        }
    }
    Ok(String::new())
}

fn load_key_in(
    dir: &Path,
    provider: Provider,
    decrypt_fn: impl FnOnce(&[u8]) -> Result<String, String>,
) -> Result<Option<String>, String> {
    let key_path = keyfile_in(dir, provider);
    if let Some(ciphertext) = read_regular_bounded(&key_path, MAX_DPAPI_BYTES, "tệp khóa API")? {
        return decrypt_fn(&ciphertext).map(Some);
    }
    // A deliberately cleared key must not come back from any bootstrap seed.
    let marker_path = marker_in(dir, provider);
    if read_regular_bounded(&marker_path, MAX_MARKER_BYTES, "tệp trạng thái khóa API")?.is_some()
    {
        return Ok(Some(String::new()));
    }
    Ok(None)
}

fn save_key_with(
    dir: &Path,
    provider: Provider,
    key: &str,
    encrypt_fn: impl FnOnce(&str) -> Result<Vec<u8>, String>,
) -> Result<(), String> {
    let path = keyfile_in(dir, provider);
    let marker = marker_in(dir, provider);
    if key.is_empty() {
        // Write marker first so an abrupt exit cannot re-enable any bootstrap key.
        atomic_write(&marker, b"configured")?;
        match std::fs::symlink_metadata(&path) {
            Err(e) if e.kind() == ErrorKind::NotFound => Ok(()),
            Ok(meta) if !is_regular_non_symlink(&meta) => Err(
                "Đã ghi trạng thái xoá key nhưng từ chối xoá tệp khóa cũ (không phải tệp thường)."
                    .into(),
            ),
            Ok(_) => std::fs::remove_file(&path)
                .map_err(|_| "Đã ghi trạng thái xoá key nhưng không thể xoá tệp khóa cũ.".into()),
            Err(_) => Err("Đã ghi trạng thái xoá key nhưng không thể xoá tệp khóa cũ.".into()),
        }
    } else {
        let ciphertext = encrypt_fn(key)?;
        atomic_write(&path, &ciphertext)?;
        atomic_write(&marker, b"configured")
    }
}

#[cfg(not(windows))]
fn encrypt(_: &str) -> Result<Vec<u8>, String> {
    Err("Credential storage is Windows only".into())
}

#[cfg(not(windows))]
fn decrypt(_: &[u8]) -> Result<String, String> {
    Err("Credential storage is Windows only".into())
}

#[cfg(windows)]
fn encrypt(key: &str) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::Cryptography::{CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData},
    };
    let input = CRYPT_INTEGER_BLOB {
        cbData: key.len() as u32,
        pbData: key.as_ptr() as *mut u8,
    };
    let mut out = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    unsafe {
        if CryptProtectData(
            &input,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out,
        ) == 0
        {
            return Err("Windows could not encrypt API key".into());
        }
        let result = std::slice::from_raw_parts(out.pbData, out.cbData as usize).to_vec();
        LocalFree(out.pbData.cast());
        Ok(result)
    }
}

#[cfg(windows)]
fn decrypt(bytes: &[u8]) -> Result<String, String> {
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::Cryptography::{
            CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptUnprotectData,
        },
    };
    let input = CRYPT_INTEGER_BLOB {
        cbData: bytes.len() as u32,
        pbData: bytes.as_ptr() as *mut u8,
    };
    let mut out = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    unsafe {
        if CryptUnprotectData(
            &input,
            std::ptr::null_mut(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out,
        ) == 0
        {
            return Err("Windows could not decrypt API key".into());
        }
        let result =
            String::from_utf8(std::slice::from_raw_parts(out.pbData, out.cbData as usize).to_vec())
                .map_err(|_| "Invalid credential".into());
        std::ptr::write_bytes(out.pbData, 0, out.cbData as usize);
        LocalFree(out.pbData.cast());
        result
    }
}

/// Permission files are scoped to model, decision model, endpoint and session
/// mode. Actual recipients are still verified by Freefall's consent gate.
fn permission_fingerprint(settings: &Settings) -> String {
    let scope = if settings.mode == Mode::Background {
        settings.target.as_str()
    } else {
        "primary-desktop"
    };
    let key = if settings.key.is_empty() {
        settings
            .provider
            .key_env()
            .and_then(|k| std::env::var(k).ok())
            .unwrap_or_default()
    } else {
        settings.key.clone()
    };
    let signature = format!(
        "{}\0{}\0{}\0{}\0{}\0{}\0{}",
        settings.provider.vendor(),
        settings.model,
        settings.fast_model,
        settings.base_url,
        settings.mode.as_str(),
        scope,
        key
    );
    owner::sha256_hex(signature.as_bytes())
}

pub fn permission_path(settings: &Settings) -> Result<PathBuf, String> {
    let d = runtime::app_dir()?.join("permissions");
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d.join(format!(
        "permission-{}.json",
        permission_fingerprint(settings)
    )))
}

pub fn clear_permissions() -> Result<usize, String> {
    let d = runtime::app_dir()?.join("permissions");
    if !d.is_dir() {
        return Ok(0);
    }
    let mut removed = 0;
    for entry in std::fs::read_dir(d).map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.starts_with("permission-")
            && name.ends_with(".json")
            && entry.file_type().map_err(|e| e.to_string())?.is_file()
        {
            std::fs::remove_file(entry.path()).map_err(|e| e.to_string())?;
            removed += 1;
        }
    }
    Ok(removed)
}

#[cfg(test)]
mod permissions_tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!(
            "jayflow-prefs-{name}-{}",
            owner::random_hex().unwrap()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn model_scope_or_key_changes_require_new_permission() {
        let mut a = Settings::default();
        a.key = "fixture-secret".into();
        let id = permission_fingerprint(&a);
        assert!(!id.contains("fixture-secret"));
        let mut b = a.clone();
        b.model = "other-model".into();
        assert_ne!(id, permission_fingerprint(&b));
        b = a.clone();
        b.mode = Mode::Guide;
        assert_ne!(id, permission_fingerprint(&b));
        b = a.clone();
        b.key = "different".into();
        assert_ne!(id, permission_fingerprint(&b));
        b = a.clone();
        b.mode = Mode::Background;
        b.target = "notepad".into();
        let bound = permission_fingerprint(&b);
        b.target = "calculator".into();
        assert_ne!(bound, permission_fingerprint(&b));
    }

    #[test]
    fn atomic_write_replaces_existing_file_without_leaving_temp_files() {
        let d = temp_dir("atomic");
        let path = d.join("preferences.json");
        atomic_write(&path, br#"{"v":1}"#).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), br#"{"v":1}"#);
        atomic_write(&path, br#"{"v":2}"#).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), br#"{"v":2}"#);
        let names: Vec<_> = std::fs::read_dir(&d)
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(names, vec!["preferences.json"]);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn preferences_persist_mode_and_target_without_drive_approval() {
        let d = temp_dir("mode-target");
        for (mode, target) in [
            (Mode::Background, "calc"),
            (Mode::Guide, "notepad"),
            (Mode::Drive, "mspaint"),
        ] {
            let mut s = Settings::default();
            s.provider = Provider::OpenAi;
            s.model = "gpt-test".into();
            s.fast_model = "gpt-fast".into();
            s.base_url = "".into();
            s.mode = mode;
            s.target = target.into();
            s.drive_approved = true;
            s.key = "synthetic-secret-never-in-json".into();
            save_in(&d, &s, false, |_, _| Ok(())).unwrap();
            let raw = std::fs::read_to_string(d.join("preferences.json")).unwrap();
            assert!(!raw.contains("synthetic-secret-never-in-json"));
            assert!(!raw.contains("drive_approved"));
            let loaded = load_in(&d, |_| Ok(String::new()));
            assert!(loaded.warning.is_none());
            assert!(loaded.backup_path.is_none());
            assert_eq!(loaded.settings.provider, Provider::OpenAi);
            assert_eq!(loaded.settings.model, "gpt-test");
            assert_eq!(loaded.settings.fast_model, "gpt-fast");
            assert_eq!(loaded.settings.mode, mode);
            assert_eq!(loaded.settings.target, target);
            assert!(!loaded.top);
            assert!(!loaded.settings.drive_approved);
        }
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn legacy_v023_preferences_without_mode_or_target_load_cleanly() {
        let d = temp_dir("legacy");
        let legacy = br#"{
  "provider": "Gemini",
  "model": "gemini-3.5-flash-lite",
  "fast_model": "",
  "base_url": "",
  "top": true
}"#;
        std::fs::write(d.join("preferences.json"), legacy).unwrap();
        let loaded = load_in(&d, |_| Ok("fixture-key".into()));
        assert!(loaded.warning.is_none());
        assert_eq!(loaded.settings.provider, Provider::Gemini);
        assert_eq!(loaded.settings.model, "gemini-3.5-flash-lite");
        assert_eq!(loaded.settings.mode, Settings::default().mode);
        assert_eq!(loaded.settings.target, Settings::default().target);
        assert_eq!(loaded.settings.key, "fixture-key");
        assert!(loaded.top);
        assert!(!loaded.settings.drive_approved);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn corrupt_preferences_are_backed_up_reported_and_reset_to_defaults() {
        let d = temp_dir("corrupt");
        let corrupt = b"{not-json synthetic-corrupt-payload";
        std::fs::write(d.join("preferences.json"), corrupt).unwrap();

        let loaded = load_in(&d, |_| Ok(String::new()));
        let warning = loaded.warning.expect("corrupt file must report warning");
        let backup = loaded.backup_path.expect("corrupt file must be backed up");
        assert!(backup.is_file());
        assert_eq!(std::fs::read(&backup).unwrap(), corrupt);
        assert!(
            !warning.contains("synthetic-corrupt-payload"),
            "warning must not leak raw file contents: {warning}"
        );
        assert!(warning.contains(backup.file_name().unwrap().to_str().unwrap()));
        assert_eq!(loaded.settings.provider, Settings::default().provider);
        assert!(!loaded.settings.drive_approved);
        assert!(!d.join("preferences.json").exists());

        // Subsequent launch does not create duplicate backups.
        let second = load_in(&d, |_| Ok(String::new()));
        assert!(second.warning.is_none());
        assert!(second.backup_path.is_none());
        let backups = std::fs::read_dir(&d)
            .unwrap()
            .filter(|e| {
                e.as_ref()
                    .unwrap()
                    .file_name()
                    .to_string_lossy()
                    .starts_with("preferences.corrupt-")
            })
            .count();
        assert_eq!(backups, 1);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn provider_drafts_preserve_model_fast_model_base_url_and_unsaved_key_across_switches() {
        let mut s = Settings::default();
        s.provider = Provider::OpenAi;
        s.model = "gpt-custom".into();
        s.fast_model = "gpt-fast-custom".into();
        s.key = "synthetic-openai-key".into();
        let mut drafts = ProviderDrafts::from_settings(&s);

        drafts.switch_provider(&mut s, Provider::OpenAi, Provider::Ollama, |_| {
            String::new()
        });
        assert_eq!(s.provider, Provider::Ollama);
        assert_eq!(s.base_url, Provider::Ollama.default_url());
        s.model = "qwen2.5-vl".into();
        s.base_url = "http://127.0.0.1:11435/v1".into();

        drafts.switch_provider(&mut s, Provider::Ollama, Provider::Gemini, |_| {
            "loaded-gemini-key".into()
        });
        assert_eq!(s.provider, Provider::Gemini);
        assert_eq!(s.model, "gemini-3.5-flash-lite");
        assert_eq!(s.key, "loaded-gemini-key");

        drafts.switch_provider(&mut s, Provider::Gemini, Provider::OpenAi, |_| {
            panic!("should reuse recorded draft without reloading")
        });
        assert_eq!(s.model, "gpt-custom");
        assert_eq!(s.fast_model, "gpt-fast-custom");
        assert_eq!(s.key, "synthetic-openai-key");

        drafts.switch_provider(&mut s, Provider::OpenAi, Provider::Ollama, |_| {
            panic!("should reuse recorded draft without reloading")
        });
        assert_eq!(s.model, "qwen2.5-vl");
        assert_eq!(s.base_url, "http://127.0.0.1:11435/v1");

        let debug = format!("{drafts:?}");
        assert!(debug.contains("[redacted]"));
        assert!(!debug.contains("synthetic-openai-key"));
        assert!(!debug.contains("loaded-gemini-key"));
    }

    #[test]
    fn save_key_with_uses_atomic_writes_and_writes_marker_before_removing_key() {
        let d = temp_dir("save-key");
        save_key_with(&d, Provider::Gemini, "fixture-secret", |k| {
            Ok(format!("enc:{k}").into_bytes())
        })
        .unwrap();
        assert!(keyfile_in(&d, Provider::Gemini).is_file());
        assert!(marker_in(&d, Provider::Gemini).is_file());
        let loaded = load_key_in(&d, Provider::Gemini, |b| {
            Ok(String::from_utf8(b.to_vec())
                .unwrap()
                .strip_prefix("enc:")
                .unwrap()
                .into())
        })
        .unwrap();
        assert_eq!(loaded.as_deref(), Some("fixture-secret"));

        save_key_with(&d, Provider::Gemini, "", |_| panic!("must not encrypt")).unwrap();
        assert!(!keyfile_in(&d, Provider::Gemini).exists());
        assert!(marker_in(&d, Provider::Gemini).is_file());
        let cleared = load_key_in(&d, Provider::Gemini, |_| panic!("must not decrypt")).unwrap();
        assert_eq!(cleared.as_deref(), Some(""));
        let leftover_tmp = std::fs::read_dir(&d)
            .unwrap()
            .filter(|e| {
                e.as_ref()
                    .unwrap()
                    .file_name()
                    .to_string_lossy()
                    .contains(".tmp-")
            })
            .count();
        assert_eq!(leftover_tmp, 0);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn windows_dpapi_key_roundtrip_and_clear_is_atomic() {
        let d = temp_dir("win-dpapi");
        let secret = "synthetic-dpapi-fixture-key";
        save_key_with(&d, Provider::OpenAi, secret, encrypt).unwrap();
        let raw = std::fs::read(keyfile_in(&d, Provider::OpenAi)).unwrap();
        assert!(!raw.windows(secret.len()).any(|w| w == secret.as_bytes()));
        let loaded = load_key_in(&d, Provider::OpenAi, decrypt).unwrap();
        assert_eq!(loaded.as_deref(), Some(secret));
        save_key_with(&d, Provider::OpenAi, "", encrypt).unwrap();
        assert!(!keyfile_in(&d, Provider::OpenAi).exists());
        assert!(marker_in(&d, Provider::OpenAi).is_file());
        assert_eq!(
            load_key_in(&d, Provider::OpenAi, decrypt)
                .unwrap()
                .as_deref(),
            Some("")
        );
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn save_in_key_write_failure_leaves_preferences_unchanged_on_reopen() {
        let d = temp_dir("key-write-fail");
        let mut initial = Settings::default();
        initial.provider = Provider::Gemini;
        initial.model = "gemini-initial".into();
        initial.mode = Mode::Guide;
        initial.target = "notepad".into();
        save_in(&d, &initial, true, |_, _| Ok(())).unwrap();

        let mut updated = initial.clone();
        updated.provider = Provider::OpenAi;
        updated.model = "gpt-new".into();
        updated.mode = Mode::Background;
        updated.target = "calc".into();
        updated.key = "synthetic-new-key".into();
        let err = save_in(&d, &updated, false, |_, _| Err("mock dpapi error".into()))
            .err()
            .expect("key write failure must fail save");
        assert!(err.contains("cài đặt khác chưa thay đổi"), "{err}");
        assert!(!err.contains("synthetic-new-key"));

        let reopened = load_in(&d, |_| Ok(String::new()));
        assert_eq!(reopened.settings.provider, Provider::Gemini);
        assert_eq!(reopened.settings.model, "gemini-initial");
        assert_eq!(reopened.settings.mode, Mode::Guide);
        assert_eq!(reopened.settings.target, "notepad");
        assert!(reopened.top);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn save_in_key_clear_failure_preserves_preferences_and_key_on_reopen() {
        let d = temp_dir("key-clear-fail");
        let mut initial = Settings::default();
        initial.provider = Provider::Gemini;
        initial.model = "gemini-initial".into();
        initial.key = "old-secret".into();
        save_in(&d, &initial, true, |p, k| {
            save_key_with(&d, p, k, |s| Ok(format!("enc:{s}").into_bytes()))
        })
        .unwrap();

        let mut updated = initial.clone();
        updated.model = "gemini-changed".into();
        updated.key.clear();
        let err = save_in(&d, &updated, false, |_, _| Err("cannot clear key".into()))
            .err()
            .expect("clear failure must fail save");
        assert!(err.contains("cài đặt khác chưa thay đổi"), "{err}");

        let reopened = load_in(&d, |p| {
            Ok(load_key_in(&d, p, |b| {
                Ok(String::from_utf8(b.to_vec())
                    .unwrap()
                    .strip_prefix("enc:")
                    .unwrap()
                    .into())
            })?
            .unwrap_or_default())
        });
        assert_eq!(reopened.settings.model, "gemini-initial");
        assert_eq!(reopened.settings.key, "old-secret");
        assert!(reopened.top);
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn save_in_prefs_write_failure_after_key_save_reports_partial_save_honestly() {
        let d = temp_dir("prefs-write-fail");
        let mut initial = Settings::default();
        initial.provider = Provider::Gemini;
        initial.model = "gemini-initial".into();
        save_in(&d, &initial, true, |_, _| Ok(())).unwrap();

        // Replace preferences.json with a directory so atomic rename fails after key save.
        std::fs::remove_file(d.join("preferences.json")).unwrap();
        std::fs::create_dir(d.join("preferences.json")).unwrap();

        let mut updated = initial.clone();
        updated.model = "gemini-new".into();
        updated.key = "synthetic-saved-key".into();
        let err = save_in(&d, &updated, false, |p, k| {
            save_key_with(&d, p, k, |s| Ok(format!("enc:{s}").into_bytes()))
        })
        .err()
        .expect("prefs write failure must fail save");
        assert!(
            err.contains("Đã cập nhật API key nhưng không thể lưu preferences.json"),
            "{err}"
        );
        assert!(keyfile_in(&d, Provider::Gemini).is_file());
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn cleared_key_reopen_never_resurrects_bootstrap_seed() {
        let d = temp_dir("no-resurrection");
        let seed = "synthetic-bootstrap-seed";
        save_key_with(&d, Provider::Gemini, "", |_| panic!("must not encrypt")).unwrap();
        let loaded = load_key_with_bootstrap(
            &d,
            Provider::Gemini,
            Some(seed),
            |_| panic!("must not decrypt"),
            |_| panic!("must not re-encrypt seed"),
        )
        .unwrap();
        assert_eq!(loaded, "");

        // Non-regular/corrupt marker must fail closed and must not resurrect bootstrap seed.
        let d2 = temp_dir("marker-fail-closed");
        std::fs::create_dir(marker_in(&d2, Provider::Gemini)).unwrap();
        let err = load_key_with_bootstrap(
            &d2,
            Provider::Gemini,
            Some(seed),
            |_| panic!("must not decrypt"),
            |_| panic!("must not write seed"),
        )
        .err()
        .expect("directory marker must fail closed");
        assert!(!err.contains(seed));
        std::fs::remove_dir_all(&d).unwrap();
        std::fs::remove_dir_all(&d2).unwrap();
    }

    #[test]
    fn load_key_in_rejects_oversized_and_nonregular_credential_and_marker_files() {
        let d = temp_dir("cred-hardening");
        // Oversized ciphertext must fail closed without calling decrypt.
        std::fs::write(
            keyfile_in(&d, Provider::OpenAi),
            vec![b'A'; MAX_DPAPI_BYTES as usize + 1],
        )
        .unwrap();
        let err = load_key_in(&d, Provider::OpenAi, |_| {
            panic!("decrypt must not run on oversized ciphertext")
        })
        .err()
        .expect("oversized keyfile must fail");
        assert!(err.contains("kích thước"), "{err}");
        assert!(!err.contains("AAAA"));
        std::fs::remove_file(keyfile_in(&d, Provider::OpenAi)).unwrap();

        // Directory masquerading as keyfile or marker must fail closed.
        std::fs::create_dir(keyfile_in(&d, Provider::OpenAi)).unwrap();
        assert!(load_key_in(&d, Provider::OpenAi, |_| Ok("bad".into())).is_err());
        assert!(
            save_key_with(&d, Provider::OpenAi, "", |_| panic!("must not encrypt")).is_err(),
            "clear must refuse to delete a non-regular keyfile"
        );
        std::fs::remove_dir(keyfile_in(&d, Provider::OpenAi)).unwrap();

        let _ = std::fs::remove_file(marker_in(&d, Provider::OpenAi));
        std::fs::create_dir(marker_in(&d, Provider::OpenAi)).unwrap();
        assert!(load_key_in(&d, Provider::OpenAi, |_| Ok("bad".into())).is_err());
        std::fs::remove_dir(marker_in(&d, Provider::OpenAi)).unwrap();

        #[cfg(unix)]
        {
            use std::os::unix::fs::symlink;
            let secret_target = d.join("outside.secret");
            std::fs::write(&secret_target, b"raw-outside-secret").unwrap();
            symlink(&secret_target, keyfile_in(&d, Provider::OpenAi)).unwrap();
            let err = load_key_in(&d, Provider::OpenAi, |_| {
                panic!("decrypt must not follow symlink")
            })
            .err()
            .expect("symlink keyfile must fail");
            assert!(!err.contains("raw-outside-secret"));
            assert!(
                save_key_with(&d, Provider::OpenAi, "", |_| panic!("must not encrypt")).is_err()
            );
            std::fs::remove_file(keyfile_in(&d, Provider::OpenAi)).unwrap();

            let _ = std::fs::remove_file(marker_in(&d, Provider::OpenAi));
            symlink(&secret_target, marker_in(&d, Provider::OpenAi)).unwrap();
            let err = load_key_in(&d, Provider::OpenAi, |_| Ok("bad".into()))
                .err()
                .expect("symlink marker must fail");
            assert!(!err.contains("raw-outside-secret"));
            std::fs::remove_file(marker_in(&d, Provider::OpenAi)).unwrap();
        }
        std::fs::remove_dir_all(&d).unwrap();
    }
}
