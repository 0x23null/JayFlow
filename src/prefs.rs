// Preferences are local; credentials are encrypted using Windows DPAPI.
// The personal test build optionally includes a bootstrap credential, never
// in source or the public project. A changed/deleted saved key overrides it.
use crate::engine::{Provider, Settings};
use crate::runtime;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
#[derive(Serialize, Deserialize)]
struct Preferences {
    provider: Provider,
    model: String,
    fast_model: String,
    base_url: String,
    top: bool,
    #[serde(default)]
    mode: String,
    #[serde(default)]
    target: String,
    #[serde(default = "default_speed")]
    speed: u8,
    #[serde(default = "default_true")]
    auto_confirm_safe: bool,
}
fn default_true() -> bool {
    true
}
fn default_speed() -> u8 {
    1
}
/// Atomic write: tmp file + rename, so a crash mid-save cannot truncate
/// settings (Anti #26 core). Rename replaces on Windows via std.
fn write_atomic(path: &std::path::Path, raw: &[u8]) -> Result<(), String> {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, raw).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())
}
fn dir() -> Result<PathBuf, String> {
    let d = runtime::app_dir()?.join("settings");
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d)
}
fn keyfile(p: Provider) -> Result<PathBuf, String> {
    Ok(dir()?.join(format!("{}.dpapi", p.vendor())))
}
fn marker(p: Provider) -> Result<PathBuf, String> {
    Ok(dir()?.join(format!("{}.configured", p.vendor())))
}

pub fn load() -> (Settings, bool) {
    let mut s = Settings::default();
    let mut top = true;
    if let Ok(d) = dir() {
        let file = d.join("preferences.json");
        if let Ok(raw) = std::fs::read(&file) {
            match serde_json::from_slice::<Preferences>(&raw) {
                Ok(p) => {
                    s.provider = p.provider;
                    s.model = p.model;
                    s.fast_model = p.fast_model;
                    s.base_url = p.base_url;
                    s.target = p.target;
                    s.speed = p.speed.min(2);
                    s.auto_confirm_safe = p.auto_confirm_safe;
                    s.mode = match p.mode.as_str() {
                        "guide" => freefall_client_core::protocol::Mode::Guide,
                        "background" => freefall_client_core::protocol::Mode::Background,
                        _ => freefall_client_core::protocol::Mode::Drive,
                    };
                    top = p.top
                }
                Err(_) => {
                    // Keep the corrupt file for inspection instead of
                    // silently overwriting it on next save.
                    let _ = std::fs::rename(&file, d.join("preferences.corrupt.json"));
                }
            }
        }
    }
    s.key = load_key(s.provider).unwrap_or_default();
    (s, top)
}
pub fn save(s: &Settings, top: bool) -> Result<(), String> {
    let p = Preferences {
        provider: s.provider,
        model: s.model.clone(),
        fast_model: s.fast_model.clone(),
        base_url: s.base_url.clone(),
        top,
        mode: match s.mode {
            freefall_client_core::protocol::Mode::Guide => "guide".into(),
            freefall_client_core::protocol::Mode::Background => "background".into(),
            _ => "drive".into(),
        },
        target: s.target.clone(),
        speed: s.speed,
        auto_confirm_safe: s.auto_confirm_safe,
    };
    let raw = serde_json::to_vec_pretty(&p).map_err(|e| e.to_string())?;
    write_atomic(&dir()?.join("preferences.json"), &raw)?;
    save_key(s.provider, &s.key)
}
pub fn load_key(provider: Provider) -> Result<String, String> {
    let path = keyfile(provider)?;
    if path.is_file() {
        return decrypt(&std::fs::read(path).map_err(|e| e.to_string())?);
    }
    // A deliberately cleared key must not come back from the test bootstrap.
    if marker(provider)?.exists() {
        return Ok(String::new());
    }
    if provider == Provider::Gemini {
        #[cfg(windows)]
        if let Some(seed) = option_env!("JAYFLOW_PERSONAL_GEMINI_KEY") {
            if !seed.is_empty() {
                let _ = save_key(provider, seed);
                return Ok(seed.into());
            }
        }
    }
    Ok(String::new())
}
pub fn save_key(provider: Provider, key: &str) -> Result<(), String> {
    let path = keyfile(provider)?;
    if key.is_empty() {
        if path.exists() {
            std::fs::remove_file(path).map_err(|e| e.to_string())?
        }
    } else {
        let ciphertext = encrypt(key)?;
        std::fs::write(path, ciphertext).map_err(|e| e.to_string())?;
    }
    std::fs::write(marker(provider)?, b"configured").map_err(|e| e.to_string())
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
    let scope = if settings.mode == freefall_client_core::protocol::Mode::Background {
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
    freefall_client_core::owner::sha256_hex(signature.as_bytes())
}
pub fn permission_path(settings: &Settings) -> Result<PathBuf, String> {
    let d = runtime::app_dir()?.join("permissions");
    std::fs::create_dir_all(&d).map_err(|e| e.to_string())?;
    Ok(d.join(format!(
        "permission-{}.json",
        permission_fingerprint(settings)
    )))
}
#[cfg(test)]
mod permissions_tests {
    use super::*;
    use freefall_client_core::protocol::Mode;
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
