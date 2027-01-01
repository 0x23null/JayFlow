// All-in-one build: the verified official runtime is embedded as a ZIP.
// No administrator rights, installer, network download or arbitrary archive paths.
#[cfg(feature = "aio")]
use freefall_client_core::owner;
use std::path::{Path, PathBuf};

#[cfg(any(feature = "aio", test))]
use std::time::{Duration, SystemTime};

#[cfg(any(feature = "aio", test))]
const STALE_RUNTIME_AGE: Duration = Duration::from_secs(10 * 60);
#[cfg(any(feature = "aio", test))]
const MAX_BACKUP_RUNTIMES: usize = 1;

#[cfg(feature = "aio")]
static ARCHIVE: &[u8] = include_bytes!(env!("JAYFLOW_RUNTIME_ZIP"));
#[cfg(feature = "aio")]
const DIGEST: &str = env!("JAYFLOW_RUNTIME_SHA256");
#[cfg(any(feature = "aio", test))]
const fn validate_digest(digest: &str) -> Result<(), &'static str> {
    let bytes = digest.as_bytes();
    if bytes.len() != 64 {
        return Err("JAYFLOW_RUNTIME_SHA256 must be 64 lowercase hex digits");
    }
    let mut i = 0;
    while i < bytes.len() {
        if !matches!(bytes[i], b'0'..=b'9' | b'a'..=b'f') {
            return Err("JAYFLOW_RUNTIME_SHA256 must be lowercase hex");
        }
        i += 1;
    }
    Ok(())
}
#[cfg(feature = "aio")]
const _: () = {
    if validate_digest(DIGEST).is_err() {
        panic!("JAYFLOW_RUNTIME_SHA256 must be 64 lowercase hex digits");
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
    ensure_until(|| false)
}

pub fn ensure_until(cancelled: impl Fn() -> bool) -> Result<PathBuf, String> {
    use std::sync::TryLockError;
    static LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let _guard = loop {
        if cancelled() {
            return Err("Stopped by you.".into());
        }
        match LOCK.try_lock() {
            Ok(guard) => break guard,
            Err(TryLockError::Poisoned(_)) => return Err("Runtime lock unavailable".into()),
            Err(TryLockError::WouldBlock) => {
                std::thread::sleep(std::time::Duration::from_millis(25))
            }
        }
    };
    #[cfg(feature = "aio")]
    {
        let root = app_dir()?;
        let selected = match detected_in(&root) {
            Some(p) => p,
            None => install(&root, &cancelled)?,
        };
        prune_stale_runtimes_at(
            &root,
            DIGEST,
            active_runtime_dir(&selected),
            SystemTime::now(),
            STALE_RUNTIME_AGE,
        );
        return Ok(selected);
    }
    #[cfg(not(feature = "aio"))]
    {
        if let Some(p) = detected() {
            return Ok(p);
        }
        Err(
            "Runtime missing. Use the all-in-one EXE or keep the brain folder beside the app."
                .into(),
        )
    }
}
#[cfg(any(feature = "aio", test))]
fn is_non_reparse_dir(path: &Path) -> bool {
    let Ok(metadata) = std::fs::symlink_metadata(path) else {
        return false;
    };
    if !metadata.file_type().is_dir() || metadata.file_type().is_symlink() {
        return false;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if metadata.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    true
}
#[cfg(any(feature = "aio", test))]
fn is_hex_suffix(name: &str, prefix: &str, min_len: usize, max_len: usize) -> bool {
    name.strip_prefix(prefix).is_some_and(|suffix| {
        (min_len..=max_len).contains(&suffix.len()) && suffix.bytes().all(|b| b.is_ascii_hexdigit())
    })
}
#[cfg(any(feature = "aio", test))]
fn read_verified_digest(path: &Path) -> Option<String> {
    use std::io::Read;
    let metadata = std::fs::symlink_metadata(path).ok()?;
    if !metadata.file_type().is_file() || metadata.file_type().is_symlink() {
        return None;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if metadata.file_attributes() & 0x400 != 0 {
            return None;
        }
    }
    if metadata.len() > 128 {
        return None;
    }
    let mut bytes = Vec::with_capacity(metadata.len() as usize);
    std::fs::File::open(path)
        .ok()?
        .take(129)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() > 128 {
        return None;
    }
    String::from_utf8(bytes).ok()
}
#[cfg(any(feature = "aio", test))]
fn active_runtime_dir(python_path: &Path) -> Option<&Path> {
    // <runtime_dir>/brain/python/python.exe
    python_path.parent()?.parent()?.parent()
}
#[cfg(any(feature = "aio", test))]
fn verified_runtime_for(dir: &Path, digest: &str) -> Option<PathBuf> {
    if !is_non_reparse_dir(dir) {
        return None;
    }
    if read_verified_digest(&dir.join(".verified")).as_deref() != Some(digest) {
        return None;
    }
    python(dir)
}
#[cfg(feature = "aio")]
fn verified_runtime(dir: &Path) -> Option<PathBuf> {
    verified_runtime_for(dir, DIGEST)
}
#[cfg(any(feature = "aio", test))]
fn detected_in_for(root: &Path, digest: &str) -> Option<PathBuf> {
    if validate_digest(digest).is_err() {
        return None;
    }
    let main = root.join(format!("runtime-{}", &digest[..16]));
    if let Some(p) = verified_runtime_for(&main, digest) {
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
                .is_some_and(|name| is_hex_suffix(name, "runtime-repair-", 16, 16))
        })
        .map(|e| e.path())
        .collect();
    repairs.sort();
    repairs
        .iter()
        .find_map(|dir| verified_runtime_for(dir, digest))
}
#[cfg(feature = "aio")]
fn detected_in(root: &Path) -> Option<PathBuf> {
    detected_in_for(root, DIGEST)
}
#[cfg(any(feature = "aio", test))]
fn newest_modified(dir: &Path) -> Option<SystemTime> {
    let mut newest = std::fs::symlink_metadata(dir).ok()?.modified().ok()?;
    if let Ok(staging) = std::fs::symlink_metadata(dir.join(".staging")) {
        if let Ok(staging_time) = staging.modified() {
            if staging_time > newest {
                newest = staging_time;
            }
        }
    }
    Some(newest)
}
#[cfg(any(feature = "aio", test))]
fn dir_is_older_than(dir: &Path, now: SystemTime, min_age: Duration) -> bool {
    newest_modified(dir)
        .and_then(|modified| now.duration_since(modified).ok())
        .is_some_and(|age| age >= min_age)
}
/// Best-effort cleanup of stale JayFlow-owned staging, damaged, and excess
/// backup runtime directories. Never follows symlinks/reparse points, never
/// deletes the active runtime, and never fails startup if deletion is denied.
#[cfg(any(feature = "aio", test))]
fn prune_stale_runtimes_at(
    root: &Path,
    _digest: &str,
    active_dir: Option<&Path>,
    now: SystemTime,
    stale_after: Duration,
) -> usize {
    let Ok(entries) = std::fs::read_dir(root) else {
        return 0;
    };
    let mut pruned = 0usize;
    let mut backups: Vec<(Option<SystemTime>, String, PathBuf)> = Vec::new();
    for entry in entries.filter_map(Result::ok) {
        let path = entry.path();
        if !is_non_reparse_dir(&path) {
            continue;
        }
        if active_dir.is_some_and(|active| {
            active == path.as_path()
                || (active.parent() == path.parent() && active.file_name() == path.file_name())
        }) {
            continue;
        }
        let Some(name) = entry.file_name().to_str().map(str::to_owned) else {
            continue;
        };
        if is_hex_suffix(&name, "runtime-stage-", 16, 64) {
            if std::fs::symlink_metadata(path.join(".verified")).is_err()
                && dir_is_older_than(&path, now, stale_after)
                && std::fs::remove_dir_all(&path).is_ok()
            {
                pruned += 1;
            }
            continue;
        }
        if is_hex_suffix(&name, "runtime-", 16, 16)
            || is_hex_suffix(&name, "runtime-repair-", 16, 16)
        {
            let healthy = read_verified_digest(&path.join(".verified"))
                .is_some_and(|d| validate_digest(&d).is_ok())
                && python(&path).is_some();
            if !healthy {
                if dir_is_older_than(&path, now, stale_after)
                    && std::fs::remove_dir_all(&path).is_ok()
                {
                    pruned += 1;
                }
            } else {
                backups.push((newest_modified(&path), name, path));
            }
        }
    }
    backups.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
    for (_, _, path) in backups.into_iter().skip(MAX_BACKUP_RUNTIMES) {
        if dir_is_older_than(&path, now, stale_after) && std::fs::remove_dir_all(&path).is_ok() {
            pruned += 1;
        }
    }
    pruned
}
#[cfg(feature = "aio")]
fn install(root: &Path, cancelled: &dyn Fn() -> bool) -> Result<PathBuf, String> {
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
    std::fs::write(stage.join(".staging"), b"").map_err(|e| e.to_string())?;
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
        if cancelled() {
            return Err("Stopped by you.".into());
        }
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
    let _ = std::fs::remove_file(stage.join(".staging"));
    std::fs::write(stage.join(".verified"), DIGEST).map_err(|e| e.to_string())?;
    if final_dir.exists() {
        // Never delete an existing installation during install; stale copies
        // are pruned safely only after a verified runtime is selected.
        if let Some(p) = verified_runtime(&final_dir) {
            return Ok(p);
        }
        let repair = root.join(format!("runtime-repair-{}", &owner::random_hex()?[..16]));
        std::fs::rename(&stage, &repair).map_err(|e| e.to_string())?;
        return python(&repair).ok_or("Runtime repair incomplete".into());
    }
    match std::fs::rename(&stage, &final_dir) {
        Ok(()) => python(&final_dir).ok_or("Runtime installation incomplete".into()),
        Err(e) => {
            if let Some(p) = verified_runtime(&final_dir) {
                Ok(p)
            } else {
                Err(e.to_string())
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    const DIGEST_A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const DIGEST_B: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const DIGEST_C: &str = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc";

    fn temp_root(label: &str) -> PathBuf {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        let dir = std::env::temp_dir().join(format!(
            "jayflow-runtime-test-{}-{}-{}",
            label,
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_runtime(dir: &Path, digest: Option<&str>) -> PathBuf {
        let py_dir = dir.join("brain/python");
        let pkg = py_dir.join("Lib/site-packages/freefall");
        std::fs::create_dir_all(&pkg).unwrap();
        let exe = py_dir.join("python.exe");
        std::fs::write(&exe, b"exe").unwrap();
        std::fs::write(py_dir.join("python313.dll"), b"dll").unwrap();
        std::fs::write(py_dir.join("python313.zip"), b"zip").unwrap();
        std::fs::write(py_dir.join("python313._pth"), b"pth").unwrap();
        std::fs::write(pkg.join("cli.py"), b"cli").unwrap();
        if let Some(d) = digest {
            std::fs::write(dir.join(".verified"), d).unwrap();
        }
        exe
    }

    #[test]
    fn validate_digest_accepts_64_lowercase_hex_and_rejects_malformed() {
        assert!(validate_digest(DIGEST_A).is_ok());
        assert!(validate_digest("0123456789abcdef".repeat(4).as_str()).is_ok());
        assert!(validate_digest("").is_err());
        assert!(validate_digest(&DIGEST_A[..63]).is_err());
        assert!(validate_digest(&format!("{DIGEST_A}a")).is_err());
        assert!(validate_digest(&DIGEST_A.to_ascii_uppercase()).is_err());
        assert!(validate_digest(&format!("{}g", &DIGEST_A[..63])).is_err());
    }

    #[test]
    fn detected_in_for_selects_main_then_verified_repair_and_ignores_damaged_or_symlinks() {
        let root = temp_root("select");
        let main = root.join(format!("runtime-{}", &DIGEST_A[..16]));
        let repair_bad = root.join("runtime-repair-0000000000000001");
        let repair_good = root.join("runtime-repair-0123456789abcdef");

        assert!(detected_in_for(&root, DIGEST_A).is_none());

        let main_exe = write_runtime(&main, Some(DIGEST_A));
        let repair_exe = write_runtime(&repair_good, Some(DIGEST_A));
        write_runtime(&repair_bad, Some(DIGEST_B));
        assert_eq!(detected_in_for(&root, DIGEST_A), Some(main_exe.clone()));
        assert_eq!(active_runtime_dir(&main_exe), Some(main.as_path()));

        // Damage main by removing .verified; selection must fall back to healthy repair.
        std::fs::remove_file(main.join(".verified")).unwrap();
        assert_eq!(detected_in_for(&root, DIGEST_A), Some(repair_exe.clone()));

        // Damage healthy repair by removing a required Python file; nothing matches.
        std::fs::remove_file(repair_good.join("brain/python/python313.dll")).unwrap();
        assert!(detected_in_for(&root, DIGEST_A).is_none());

        // Reject oversized .verified marker.
        write_runtime(&main, Some(&"a".repeat(200)));
        assert!(detected_in_for(&root, DIGEST_A).is_none());

        #[cfg(unix)]
        {
            let target = root.join("symlink-target");
            write_runtime(&target, Some(DIGEST_A));
            let linked = root.join("runtime-repair-fedcba9876543210");
            std::os::unix::fs::symlink(&target, &linked).unwrap();
            assert!(detected_in_for(&root, DIGEST_A).is_none());
            std::fs::remove_file(&linked).unwrap();
            let linked_main = root.join(format!("runtime-{}", &DIGEST_C[..16]));
            std::os::unix::fs::symlink(&target, &linked_main).unwrap();
            assert!(detected_in_for(&root, DIGEST_C).is_none());
        }

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn prune_removes_stale_stage_and_damaged_keeping_fresh_active_and_unrelated() {
        let root = temp_root("prune-stage");
        let active = root.join(format!("runtime-{}", &DIGEST_A[..16]));
        let stage = root.join("runtime-stage-0123456789abcdef0123456789abcdef");
        let stage_verified = root.join("runtime-stage-fedcba9876543210fedcba9876543210");
        let damaged = root.join("runtime-repair-1111111111111111");
        let unrelated = root.join("my-custom-notes");
        let file_entry = root.join("preferences.json");

        write_runtime(&active, Some(DIGEST_A));
        std::fs::create_dir_all(&stage).unwrap();
        std::fs::write(stage.join(".staging"), b"").unwrap();
        std::fs::create_dir_all(&stage_verified).unwrap();
        std::fs::write(stage_verified.join(".verified"), DIGEST_A).unwrap();
        write_runtime(&damaged, None);
        std::fs::create_dir_all(&unrelated).unwrap();
        std::fs::write(&file_entry, b"{}").unwrap();

        #[cfg(unix)]
        let linked = {
            let link_target = root.join("outside-target");
            std::fs::create_dir_all(&link_target).unwrap();
            let link = root.join("runtime-stage-aaaaaaaaaaaaaaaa");
            std::os::unix::fs::symlink(&link_target, &link).unwrap();
            link
        };

        // Fresh directories (now == creation time) must NOT be pruned.
        let now = SystemTime::now();
        assert_eq!(
            prune_stale_runtimes_at(&root, DIGEST_A, Some(&active), now, STALE_RUNTIME_AGE),
            0
        );
        assert!(stage.exists());
        assert!(damaged.exists());

        // Advance clock past STALE_RUNTIME_AGE: stale stage and damaged dirs are pruned;
        // active, verified stage, unrelated folder, file, and symlink survive.
        let later = now + STALE_RUNTIME_AGE + Duration::from_secs(60);
        assert_eq!(
            prune_stale_runtimes_at(&root, DIGEST_A, Some(&active), later, STALE_RUNTIME_AGE),
            2
        );
        assert!(!stage.exists());
        assert!(!damaged.exists());
        assert!(active.exists());
        assert!(stage_verified.exists());
        assert!(unrelated.exists());
        assert!(file_entry.exists());
        #[cfg(unix)]
        assert!(linked.symlink_metadata().is_ok());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn prune_keeps_at_most_one_verified_backup_and_never_deletes_active() {
        let root = temp_root("prune-backups");
        let active = root.join(format!("runtime-{}", &DIGEST_A[..16]));
        let backup1 = root.join(format!("runtime-{}", &DIGEST_B[..16]));
        let backup2 = root.join(format!("runtime-{}", &DIGEST_C[..16]));
        let dup_repair = root.join("runtime-repair-2222222222222222");

        write_runtime(&active, Some(DIGEST_A));
        write_runtime(&backup1, Some(DIGEST_B));
        write_runtime(&backup2, Some(DIGEST_C));
        write_runtime(&dup_repair, Some(DIGEST_A));

        let later = SystemTime::now() + STALE_RUNTIME_AGE + Duration::from_secs(60);
        let pruned =
            prune_stale_runtimes_at(&root, DIGEST_A, Some(&active), later, STALE_RUNTIME_AGE);
        assert_eq!(pruned, 2);
        assert!(active.exists());
        let remaining_backups = [&backup1, &backup2, &dup_repair]
            .iter()
            .filter(|p| p.exists())
            .count();
        assert_eq!(remaining_backups, MAX_BACKUP_RUNTIMES);

        // Second pass is a no-op and total directory count stays bounded.
        assert_eq!(
            prune_stale_runtimes_at(&root, DIGEST_A, Some(&active), later, STALE_RUNTIME_AGE),
            0
        );
        assert_eq!(std::fs::read_dir(&root).unwrap().count(), 2);

        let _ = std::fs::remove_dir_all(&root);
    }

    #[cfg(feature = "aio")]
    #[test]
    fn full_embedded_runtime_installs_and_reuses() {
        let tmp =
            std::env::temp_dir().join(format!("jayflow-aio-test-{}", owner::random_hex().unwrap()));
        let visits = std::cell::Cell::new(0);
        let aborted = install(&tmp, &|| {
            visits.set(visits.get() + 1);
            visits.get() > 4
        });
        assert_eq!(aborted.unwrap_err(), "Stopped by you.");
        assert_eq!(std::fs::read_dir(&tmp).unwrap().count(), 0);
        let first = install(&tmp, &|| false).unwrap();
        assert!(first.is_file());
        assert_eq!(first, install(&tmp, &|| false).unwrap());
        // Simulate an existing damaged main and one healthy repair copy.
        let main = tmp.join(format!("runtime-{}", &DIGEST[..16]));
        let repair = tmp.join("runtime-repair-0123456789abcdef");
        std::fs::rename(&main, &repair).unwrap();
        std::fs::create_dir(&main).unwrap();
        let repaired = detected_in(&tmp).unwrap();
        assert!(repaired.starts_with(&repair));
        assert_eq!(repaired, install(&tmp, &|| false).unwrap());
        assert_eq!(std::fs::read_dir(&tmp).unwrap().count(), 2);
        std::fs::remove_dir_all(tmp).unwrap();
    }
}
