// All-in-one build: the verified official runtime is embedded as a ZIP.
// No administrator rights, installer, network download or arbitrary archive paths.
#[cfg(feature = "aio")]
use freefall_client_core::owner;
use std::path::{Path, PathBuf};

#[cfg(feature = "aio")]
static ARCHIVE: &[u8] = include_bytes!(env!("JAYFLOW_RUNTIME_ZIP"));
#[cfg(feature = "aio")]
const DIGEST: &str = env!("JAYFLOW_RUNTIME_SHA256");
#[cfg(feature = "aio")]
const _: () = {
    let bytes = DIGEST.as_bytes();
    assert!(
        bytes.len() == 64,
        "JAYFLOW_RUNTIME_SHA256 must be 64 lowercase hex digits"
    );
    let mut i = 0;
    while i < bytes.len() {
        assert!(
            matches!(bytes[i], b'0'..=b'9' | b'a'..=b'f'),
            "JAYFLOW_RUNTIME_SHA256 must be lowercase hex"
        );
        i += 1;
    }
};

pub fn app_dir() -> Result<PathBuf, String> {
    #[cfg(windows)]
    let base = std::env::var_os("LOCALAPPDATA");
    #[cfg(not(windows))]
    let base = std::env::var_os("XDG_DATA_HOME").or_else(|| {
        std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share").into_os_string())
    });
    base.map(PathBuf::from)
        .map(|p| p.join("JayFlow"))
        .ok_or("User data directory unavailable".into())
}
fn python(path: &Path) -> Option<PathBuf> {
    let p = path.join("brain/python/python.exe");
    let root = p.parent()?;
    (p.is_file()
        && root.join("python313.dll").is_file()
        && root.join("python313.zip").is_file()
        && root.join("python313._pth").is_file()
        && root.join("Lib/site-packages/freefall/cli.py").is_file())
    .then_some(p)
}
pub fn embedded() -> bool {
    cfg!(feature = "aio")
}
pub fn detected() -> Option<PathBuf> {
    #[cfg(feature = "aio")]
    {
        app_dir().ok().and_then(|root| detected_in(&root))
    }
    #[cfg(not(feature = "aio"))]
    {
        std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().and_then(python))
    }
}
pub fn ensure() -> Result<PathBuf, String> {
    static LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let _guard = LOCK.lock().map_err(|_| "Runtime lock unavailable")?;
    if let Some(p) = detected() {
        return Ok(p);
    }
    #[cfg(feature = "aio")]
    {
        return install(&app_dir()?);
    }
    #[cfg(not(feature = "aio"))]
    {
        Err(
            "Runtime missing. Use the all-in-one EXE or keep the brain folder beside the app."
                .into(),
        )
    }
}
#[cfg(feature = "aio")]
fn verified_runtime(dir: &Path) -> Option<PathBuf> {
    let metadata = std::fs::symlink_metadata(dir).ok()?;
    if !metadata.file_type().is_dir() || metadata.file_type().is_symlink() {
        return None;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if metadata.file_attributes() & 0x400 != 0 {
            return None;
        } // reparse point
    }
    if std::fs::read_to_string(dir.join(".verified"))
        .ok()
        .as_deref()
        != Some(DIGEST)
    {
        return None;
    }
    python(dir)
}
#[cfg(feature = "aio")]
fn detected_in(root: &Path) -> Option<PathBuf> {
    let main = root.join(format!("runtime-{}", &DIGEST[..16]));
    if let Some(p) = verified_runtime(&main) {
        return Some(p);
    }
    // Recover already-extracted copies, including repairs produced by 0.2.2.
    // Never delete a possibly active runtime or unrelated user content.
    let mut repairs: Vec<_> = std::fs::read_dir(root)
        .ok()?
        .filter_map(Result::ok)
        .filter(|e| {
            e.file_name()
                .to_str()
                .and_then(|s| s.strip_prefix("runtime-repair-"))
                .is_some_and(|suffix| {
                    suffix.len() == 16 && suffix.bytes().all(|b| b.is_ascii_hexdigit())
                })
        })
        .map(|e| e.path())
        .collect();
    repairs.sort();
    repairs.iter().find_map(|dir| verified_runtime(dir))
}
#[cfg(feature = "aio")]
fn install(root: &Path) -> Result<PathBuf, String> {
    use std::io::{Cursor, Read, Write};
    if owner::sha256_hex(ARCHIVE) != DIGEST {
        return Err("Embedded runtime checksum mismatch".into());
    }
    std::fs::create_dir_all(root).map_err(|e| e.to_string())?;
    let final_dir = root.join(format!("runtime-{}", &DIGEST[..16]));
    if let Some(p) = detected_in(root) {
        return Ok(p);
    }
    let stage = root.join(format!("runtime-stage-{}", owner::random_hex()?));
    std::fs::create_dir(&stage).map_err(|e| e.to_string())?;
    struct Cleanup(PathBuf);
    impl Drop for Cleanup {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }
    let _cleanup = Cleanup(stage.clone());
    let mut archive = zip::ZipArchive::new(Cursor::new(ARCHIVE)).map_err(|e| e.to_string())?;
    if archive.len() > 10000 {
        return Err("Runtime contains too many files".into());
    }
    let mut total = 0u64;
    for i in 0..archive.len() {
        let mut file = archive.by_index(i).map_err(|e| e.to_string())?;
        let relative = file.enclosed_name().ok_or("Unsafe runtime archive path")?;
        if !relative.starts_with("brain")
            || file.unix_mode().is_some_and(|m| m & 0o170000 == 0o120000)
        {
            return Err("Unexpected runtime entry".into());
        }
        total = total
            .checked_add(file.size())
            .ok_or("Runtime size invalid")?;
        if total > 350 * 1024 * 1024 {
            return Err("Runtime size limit exceeded".into());
        }
        let dest = stage.join(relative);
        if file.is_dir() {
            std::fs::create_dir_all(&dest).map_err(|e| e.to_string())?;
            continue;
        }
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?
        }
        let mut out = std::fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&dest)
            .map_err(|e| e.to_string())?;
        let declared = file.size();
        let n = std::io::copy(&mut file.by_ref().take(declared + 1), &mut out)
            .map_err(|e| e.to_string())?;
        if n != declared {
            return Err("Runtime entry size mismatch".into());
        }
        out.flush().map_err(|e| e.to_string())?;
    }
    python(&stage).ok_or("Runtime archive incomplete")?;
    std::fs::write(stage.join(".verified"), DIGEST).map_err(|e| e.to_string())?;
    if final_dir.exists() {
        // Never delete an existing installation. Use another versioned directory
        // if this one is damaged; the process always launches the verified copy.
        if std::fs::read_to_string(final_dir.join(".verified"))
            .ok()
            .as_deref()
            == Some(DIGEST)
        {
            if let Some(p) = python(&final_dir) {
                return Ok(p);
            }
        }
        let repair = root.join(format!("runtime-repair-{}", &owner::random_hex()?[..16]));
        std::fs::rename(&stage, &repair).map_err(|e| e.to_string())?;
        return python(&repair).ok_or("Runtime repair incomplete".into());
    }
    match std::fs::rename(&stage, &final_dir) {
        Ok(()) => python(&final_dir).ok_or("Runtime installation incomplete".into()),
        Err(e) => {
            if std::fs::read_to_string(final_dir.join(".verified"))
                .ok()
                .as_deref()
                == Some(DIGEST)
            {
                python(&final_dir).ok_or("Another installation incomplete".into())
            } else {
                Err(e.to_string())
            }
        }
    }
}
#[cfg(all(test, feature = "aio"))]
mod tests {
    use super::*;
    #[test]
    fn full_embedded_runtime_installs_and_reuses() {
        let tmp =
            std::env::temp_dir().join(format!("jayflow-aio-test-{}", owner::random_hex().unwrap()));
        let first = install(&tmp).unwrap();
        assert!(first.is_file());
        assert_eq!(first, install(&tmp).unwrap());
        // Simulate an existing damaged main and one healthy repair copy.
        let main = tmp.join(format!("runtime-{}", &DIGEST[..16]));
        let repair = tmp.join("runtime-repair-0123456789abcdef");
        std::fs::rename(&main, &repair).unwrap();
        std::fs::create_dir(&main).unwrap();
        let repaired = detected_in(&tmp).unwrap();
        assert!(repaired.starts_with(&repair));
        assert_eq!(repaired, install(&tmp).unwrap());
        assert_eq!(std::fs::read_dir(&tmp).unwrap().count(), 2);
        std::fs::remove_dir_all(tmp).unwrap();
    }
}
