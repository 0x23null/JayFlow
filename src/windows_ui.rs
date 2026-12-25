// A single global hotkey for the compact assistant; no input is swallowed.
// Per-user single-instance guard prevents duplicate instances from fighting
// over settings, hotkey, warm brain, and capture protection.
// Screen capture exclusion targets this process's own eframe HWND directly
// (no FindWindowW title collision) with bounded retries and visible errors.
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

pub const TITLE: &str = "JayFlow AIO";
pub const MAX_CAPTURE_PROTECTION_ATTEMPTS: u8 = 3;
pub const CAPTURE_PROTECTION_RETRY_INTERVAL: Duration = Duration::from_millis(500);
const INSTANCE_RECORD_FILE: &str = "instance.json";

#[cfg(any(windows, test))]
pub fn single_instance_mutex_name(app_dir: Option<&Path>) -> String {
    let Some(dir) = app_dir else {
        return "Local\\JayFlow-SingleInstance-default".into();
    };
    let normalized = dir
        .to_string_lossy()
        .replace('/', "\\")
        .trim_end_matches('\\')
        .to_lowercase();
    let digest = freefall_client_core::owner::sha256_hex(normalized.as_bytes());
    format!("Local\\JayFlow-SingleInstance-{}", &digest[..16])
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstanceRecord {
    pub pid: u32,
    pub hwnd: isize,
    pub started: u64,
}

#[cfg(any(windows, test))]
fn instance_record_path(app_dir: &Path) -> PathBuf {
    app_dir.join(INSTANCE_RECORD_FILE)
}

#[cfg(any(windows, test))]
pub fn write_instance_record(path: &Path, record: &InstanceRecord) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
    let bytes = serde_json::to_vec(record).map_err(|e| e.to_string())?;
    std::fs::write(&tmp, bytes).map_err(|e| e.to_string())?;
    // Replace existing metadata file cleanly on Windows (rename fails if target exists).
    #[cfg(windows)]
    if path.exists() {
        let _ = std::fs::remove_file(path);
    }
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(e.to_string());
    }
    Ok(())
}

#[cfg(any(windows, test))]
pub fn read_instance_record(path: &Path) -> Option<InstanceRecord> {
    let raw = std::fs::read(path).ok()?;
    serde_json::from_slice(&raw).ok()
}

#[cfg(any(windows, test))]
pub fn remove_instance_record_if_owner(path: &Path, owner_pid: u32) -> bool {
    let Some(record) = read_instance_record(path) else {
        return false;
    };
    if record.pid != owner_pid {
        return false;
    }
    std::fs::remove_file(path).is_ok()
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CaptureProtectionUpdate {
    Unchanged,
    Applied(bool),
    Failed {
        error: String,
        attempt: u8,
        exhausted: bool,
    },
}

/// Bounded retry state machine for `SetWindowDisplayAffinity`.
/// Prevents per-frame Win32 retry spam while keeping failures visible.
#[derive(Clone, Debug)]
pub struct CaptureProtectionState {
    desired: bool,
    applied: bool,
    attempts: u8,
    next_retry_at: Option<Instant>,
    last_error: Option<String>,
}

impl Default for CaptureProtectionState {
    fn default() -> Self {
        Self::new()
    }
}

impl CaptureProtectionState {
    pub fn new() -> Self {
        // New top-level windows default to WDA_NONE on Windows.
        Self {
            desired: false,
            applied: true,
            attempts: 0,
            next_retry_at: None,
            last_error: None,
        }
    }

    pub fn attempts(&self) -> u8 {
        self.attempts
    }

    pub fn warning(&self) -> Option<&str> {
        (!self.applied)
            .then_some(self.last_error.as_deref())
            .flatten()
    }

    pub fn sync(
        &mut self,
        desired: bool,
        now: Instant,
        apply: impl FnOnce(bool) -> Result<(), String>,
    ) -> CaptureProtectionUpdate {
        if self.desired != desired {
            self.desired = desired;
            self.applied = false;
            self.attempts = 0;
            self.next_retry_at = None;
            self.last_error = None;
        }
        if self.applied || self.attempts >= MAX_CAPTURE_PROTECTION_ATTEMPTS {
            return CaptureProtectionUpdate::Unchanged;
        }
        if self.next_retry_at.is_some_and(|at| now < at) {
            return CaptureProtectionUpdate::Unchanged;
        }
        self.attempts += 1;
        match apply(desired) {
            Ok(()) => {
                self.applied = true;
                self.attempts = 0;
                self.next_retry_at = None;
                self.last_error = None;
                CaptureProtectionUpdate::Applied(desired)
            }
            Err(error) => {
                let exhausted = self.attempts >= MAX_CAPTURE_PROTECTION_ATTEMPTS;
                self.last_error = Some(error.clone());
                self.next_retry_at =
                    (!exhausted).then_some(now + CAPTURE_PROTECTION_RETRY_INTERVAL);
                CaptureProtectionUpdate::Failed {
                    error,
                    attempt: self.attempts,
                    exhausted,
                }
            }
        }
    }
}

#[cfg(windows)]
pub struct SingleInstanceGuard {
    handle: isize,
    metadata_path: Option<PathBuf>,
}

#[cfg(not(windows))]
pub struct SingleInstanceGuard;

pub enum InstanceAcquire {
    Primary(SingleInstanceGuard),
    #[cfg_attr(not(windows), allow(dead_code))]
    AlreadyRunning {
        focused: bool,
    },
}

#[cfg(windows)]
impl SingleInstanceGuard {
    pub fn acquire(app_dir: Option<&Path>) -> Result<InstanceAcquire, String> {
        let name = single_instance_mutex_name(app_dir);
        Self::acquire_named(&name, app_dir)
    }

    pub fn acquire_named(name: &str, app_dir: Option<&Path>) -> Result<InstanceAcquire, String> {
        use windows_sys::Win32::{
            Foundation::{CloseHandle, ERROR_ALREADY_EXISTS, GetLastError},
            System::Threading::CreateMutexW,
        };
        let wide: Vec<u16> = name.encode_utf16().chain([0]).collect();
        let handle = unsafe { CreateMutexW(std::ptr::null(), 1, wide.as_ptr()) };
        if handle.is_null() {
            let err = unsafe { GetLastError() };
            return Err(format!("CreateMutexW failed (Win32 error {err})"));
        }
        let last_err = unsafe { GetLastError() };
        if last_err == ERROR_ALREADY_EXISTS {
            unsafe {
                CloseHandle(handle);
            }
            let focused = focus_existing_instance(app_dir);
            return Ok(InstanceAcquire::AlreadyRunning { focused });
        }
        let metadata_path = app_dir.map(instance_record_path);
        Ok(InstanceAcquire::Primary(Self {
            handle: handle as isize,
            metadata_path,
        }))
    }

    pub fn register_window(&self, hwnd: isize) {
        if hwnd == 0 {
            return;
        }
        let Some(path) = &self.metadata_path else {
            return;
        };
        let pid = std::process::id();
        let Some(started) = process_started(pid) else {
            return;
        };
        if let Err(e) = write_instance_record(path, &InstanceRecord { pid, hwnd, started }) {
            eprintln!("jayflow: could not save instance metadata: {e}");
        }
    }
}

#[cfg(windows)]
impl Drop for SingleInstanceGuard {
    fn drop(&mut self) {
        if let Some(path) = &self.metadata_path {
            remove_instance_record_if_owner(path, std::process::id());
        }
        if self.handle != 0 {
            unsafe {
                let h = self.handle as windows_sys::Win32::Foundation::HANDLE;
                windows_sys::Win32::System::Threading::ReleaseMutex(h);
                windows_sys::Win32::Foundation::CloseHandle(h);
            }
        }
    }
}

#[cfg(not(windows))]
impl SingleInstanceGuard {
    pub fn acquire(_app_dir: Option<&Path>) -> Result<InstanceAcquire, String> {
        Ok(InstanceAcquire::Primary(Self))
    }

    pub fn register_window(&self, _hwnd: isize) {}
}

#[cfg(windows)]
fn focus_existing_instance(app_dir: Option<&Path>) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, EnumWindows, GetWindowTextW, GetWindowThreadProcessId, IsIconic,
        IsWindow, IsWindowVisible, SW_RESTORE, SW_SHOW, SetForegroundWindow, ShowWindow,
    };
    let own_pid = std::process::id();
    let deadline = Instant::now() + Duration::from_millis(400);
    if let Some(dir) = app_dir {
        let path = instance_record_path(dir);
        loop {
            if let Some(record) = read_instance_record(&path) {
                let valid = record.pid != own_pid
                    && record.hwnd != 0
                    && process_started(record.pid) == Some(record.started);
                if valid {
                    unsafe {
                        let w = record.hwnd as windows_sys::Win32::Foundation::HWND;
                        let mut pid = 0u32;
                        if IsWindow(w) != 0
                            && GetWindowThreadProcessId(w, &mut pid) != 0
                            && pid == record.pid
                        {
                            let _ = AllowSetForegroundWindow(record.pid);
                            let cmd = if IsIconic(w) != 0 {
                                SW_RESTORE
                            } else {
                                SW_SHOW
                            };
                            ShowWindow(w, cmd);
                            return SetForegroundWindow(w) != 0;
                        }
                    }
                }
            }
            if Instant::now() >= deadline {
                break;
            }
            std::thread::sleep(Duration::from_millis(40));
        }
    }
    // Fallback only if instance metadata is missing: look for a visible
    // window with the exact title belonging to a different process.
    struct Search {
        own_pid: u32,
        found: isize,
        pid: u32,
    }
    unsafe extern "system" fn find_other(
        hwnd: windows_sys::Win32::Foundation::HWND,
        lparam: windows_sys::Win32::Foundation::LPARAM,
    ) -> windows_sys::core::BOOL {
        unsafe {
            let state = &mut *(lparam as *mut Search);
            if IsWindowVisible(hwnd) == 0 {
                return 1;
            }
            let mut pid = 0u32;
            if GetWindowThreadProcessId(hwnd, &mut pid) == 0 || pid == state.own_pid {
                return 1;
            }
            let mut buf = [0u16; 64];
            let n = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
            if n > 0 && String::from_utf16_lossy(&buf[..n as usize]) == TITLE {
                state.found = hwnd as isize;
                state.pid = pid;
                return 0;
            }
            1
        }
    }
    let mut search = Search {
        own_pid,
        found: 0,
        pid: 0,
    };
    unsafe {
        EnumWindows(
            Some(find_other),
            (&mut search as *mut Search) as windows_sys::Win32::Foundation::LPARAM,
        );
        if search.found != 0 {
            let w = search.found as windows_sys::Win32::Foundation::HWND;
            let _ = AllowSetForegroundWindow(search.pid);
            let cmd = if IsIconic(w) != 0 {
                SW_RESTORE
            } else {
                SW_SHOW
            };
            ShowWindow(w, cmd);
            return SetForegroundWindow(w) != 0;
        }
    }
    false
}

#[cfg(windows)]
pub fn window_hwnd<H: raw_window_handle::HasWindowHandle>(source: &H) -> Option<isize> {
    match source.window_handle().ok()?.as_raw() {
        raw_window_handle::RawWindowHandle::Win32(handle) => Some(handle.hwnd.get()),
        _ => None,
    }
}

#[cfg(not(windows))]
pub fn window_hwnd<T>(_: &T) -> Option<isize> {
    None
}

#[cfg(windows)]
pub struct Hotkey {
    id: u32,
    rx: std::sync::mpsc::Receiver<()>,
    worker: Option<std::thread::JoinHandle<()>>,
    pub registered: bool,
}
#[cfg(windows)]
impl Hotkey {
    pub fn new(ctx: eframe::egui::Context) -> Self {
        use windows_sys::Win32::{
            System::Threading::GetCurrentThreadId,
            UI::{
                Input::KeyboardAndMouse::{
                    MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RegisterHotKey, UnregisterHotKey,
                    VK_SPACE,
                },
                WindowsAndMessaging::{GetMessageW, MSG, PM_NOREMOVE, PeekMessageW, WM_HOTKEY},
            },
        };
        let (tx, rx) = std::sync::mpsc::channel();
        let (ready, rr) = std::sync::mpsc::channel();
        let worker = std::thread::spawn(move || unsafe {
            let id = GetCurrentThreadId();
            let mut msg = MSG::default();
            PeekMessageW(&mut msg, std::ptr::null_mut(), 0, 0, PM_NOREMOVE);
            let ok = RegisterHotKey(
                std::ptr::null_mut(),
                71,
                MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
                VK_SPACE as u32,
            ) != 0;
            let _ = ready.send((id, ok));
            if !ok {
                return;
            }
            while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                if msg.message == WM_HOTKEY && msg.wParam == 71 {
                    let _ = tx.send(());
                    ctx.request_repaint();
                }
            }
            UnregisterHotKey(std::ptr::null_mut(), 71);
        });
        let (id, registered) = rr
            .recv_timeout(std::time::Duration::from_millis(500))
            .unwrap_or((0, false));
        Self {
            id,
            rx,
            worker: Some(worker),
            registered,
        }
    }
    pub fn triggered(&self) -> bool {
        self.rx.try_iter().count() > 0
    }
}
#[cfg(windows)]
impl Drop for Hotkey {
    fn drop(&mut self) {
        if self.id != 0 && self.registered {
            unsafe {
                windows_sys::Win32::UI::WindowsAndMessaging::PostThreadMessageW(
                    self.id,
                    windows_sys::Win32::UI::WindowsAndMessaging::WM_QUIT,
                    0,
                    0,
                );
            }
        }
        if self.registered {
            if let Some(worker) = self.worker.take() {
                let _ = worker.join();
            }
        }
    }
}
#[cfg(not(windows))]
pub struct Hotkey {
    pub registered: bool,
}
#[cfg(not(windows))]
impl Hotkey {
    pub fn new(_: eframe::egui::Context) -> Self {
        Self { registered: false }
    }
    pub fn triggered(&self) -> bool {
        false
    }
}

/// Applies capture exclusion directly to this process's own HWND without
/// title-based `FindWindowW` lookups.
#[cfg(windows)]
pub fn set_capture_protection_hwnd(hwnd: Option<isize>, enabled: bool) -> Result<(), String> {
    use windows_sys::Win32::{
        Foundation::GetLastError,
        UI::WindowsAndMessaging::{
            GetWindowThreadProcessId, IsWindow, SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
            WDA_NONE,
        },
    };
    let raw = hwnd
        .filter(|&h| h != 0)
        .ok_or_else(|| "JayFlow window handle unavailable".to_string())?;
    unsafe {
        let w = raw as windows_sys::Win32::Foundation::HWND;
        let mut pid = 0u32;
        if IsWindow(w) == 0
            || GetWindowThreadProcessId(w, &mut pid) == 0
            || pid != std::process::id()
        {
            return Err("JayFlow window handle is not owned by this process".into());
        }
        let affinity = if enabled {
            WDA_EXCLUDEFROMCAPTURE
        } else {
            WDA_NONE
        };
        if SetWindowDisplayAffinity(w, affinity) == 0 {
            let err = GetLastError();
            return Err(format!(
                "SetWindowDisplayAffinity(enabled={enabled}) failed (Win32 error {err})"
            ));
        }
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn set_capture_protection_hwnd(_hwnd: Option<isize>, _enabled: bool) -> Result<(), String> {
    Ok(())
}

#[cfg(windows)]
pub fn initial_position(width: f32) -> eframe::egui::Pos2 {
    use windows_sys::Win32::UI::{
        HiDpi::GetDpiForSystem,
        WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN},
    };
    let dpi = unsafe { GetDpiForSystem() }.max(96) as f32;
    let screen = unsafe { GetSystemMetrics(SM_CXSCREEN) } as f32 * 96. / dpi;
    eframe::egui::pos2(((screen - width) / 2.).max(0.), 12.)
}
#[cfg(not(windows))]
pub fn initial_position(_: f32) -> eframe::egui::Pos2 {
    eframe::egui::pos2(100., 12.)
}

// Only restore the most recently observed external foreground window, never
// choose an arbitrary app or synthesize keys to defeat foreground restrictions.
#[derive(Clone, Copy, Debug)]
pub struct Foreground {
    #[cfg_attr(not(windows), allow(dead_code))]
    hwnd: isize,
    #[cfg_attr(not(windows), allow(dead_code))]
    pid: u32,
    #[cfg_attr(not(windows), allow(dead_code))]
    started: u64,
}
#[cfg(windows)]
fn process_started(pid: u32) -> Option<u64> {
    use windows_sys::Win32::{
        Foundation::{CloseHandle, FILETIME},
        System::Threading::{GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION},
    };
    unsafe {
        let proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if proc.is_null() {
            return None;
        }
        let (mut creation, mut exit, mut kernel, mut user) = (
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
        );
        let ok = GetProcessTimes(proc, &mut creation, &mut exit, &mut kernel, &mut user) != 0;
        CloseHandle(proc);
        ok.then_some(((creation.dwHighDateTime as u64) << 32) | creation.dwLowDateTime as u64)
    }
}
#[cfg(windows)]
pub fn external_foreground() -> Option<Foreground> {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowThreadProcessId,
    };
    unsafe {
        let w = GetForegroundWindow();
        let mut pid = 0;
        if w.is_null() || GetWindowThreadProcessId(w, &mut pid) == 0 || pid == std::process::id() {
            return None;
        }
        Some(Foreground {
            hwnd: w as isize,
            pid,
            started: process_started(pid)?,
        })
    }
}
#[cfg(not(windows))]
pub fn external_foreground() -> Option<Foreground> {
    None
}
#[cfg(windows)]
pub fn restore_foreground(f: Foreground) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowThreadProcessId, IsWindow, IsWindowVisible,
        SetForegroundWindow,
    };
    unsafe {
        let w = f.hwnd as windows_sys::Win32::Foundation::HWND;
        let current = GetForegroundWindow();
        if current == w {
            return true;
        }
        let mut current_pid = 0;
        GetWindowThreadProcessId(current, &mut current_pid);
        // If the user already switched to an external app, do not steal focus.
        if current_pid != std::process::id() {
            return false;
        }
        let mut pid = 0;
        if IsWindow(w) == 0
            || IsWindowVisible(w) == 0
            || GetWindowThreadProcessId(w, &mut pid) == 0
            || pid != f.pid
            || pid == std::process::id()
            || process_started(pid) != Some(f.started)
        {
            return false;
        }
        SetForegroundWindow(w) != 0 && GetForegroundWindow() == w
    }
}
#[cfg(not(windows))]
pub fn restore_foreground(_: Foreground) -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mutex_name_is_per_profile_and_case_insensitive_normalized() {
        let a = single_instance_mutex_name(Some(Path::new("C:\\Users\\Alice\\AppData\\JayFlow")));
        let b = single_instance_mutex_name(Some(Path::new("c:/users/alice/appdata/jayflow\\")));
        let c = single_instance_mutex_name(Some(Path::new("C:\\Users\\Bob\\AppData\\JayFlow")));
        assert!(a.starts_with("Local\\JayFlow-SingleInstance-"));
        assert_eq!(a, b);
        assert_ne!(a, c);
        assert_eq!(
            single_instance_mutex_name(None),
            "Local\\JayFlow-SingleInstance-default"
        );
    }

    #[test]
    fn instance_record_roundtrip_and_safe_cleanup() {
        let dir = std::env::temp_dir().join(format!(
            "jayflow-instance-test-{}",
            freefall_client_core::owner::random_hex().unwrap()
        ));
        let path = instance_record_path(&dir);
        let record = InstanceRecord {
            pid: 12345,
            hwnd: 99,
            started: 777,
        };
        write_instance_record(&path, &record).unwrap();
        assert_eq!(read_instance_record(&path), Some(record));
        assert!(
            !remove_instance_record_if_owner(&path, 54321),
            "must not delete another PID's metadata"
        );
        assert!(path.exists());
        assert!(remove_instance_record_if_owner(&path, 12345));
        assert!(!path.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn capture_protection_bounds_retries_and_reports_error() {
        let mut state = CaptureProtectionState::new();
        let start = Instant::now();
        let mut calls = 0u32;

        // First call at t=0 fails (attempt 1).
        let u1 = state.sync(true, start, |_| {
            calls += 1;
            Err("mock failure".into())
        });
        assert!(matches!(
            u1,
            CaptureProtectionUpdate::Failed {
                attempt: 1,
                exhausted: false,
                ..
            }
        ));
        assert_eq!(state.warning(), Some("mock failure"));

        // Immediate retry inside backoff window must not invoke Win32.
        let u_wait = state.sync(true, start + Duration::from_millis(16), |_| {
            calls += 1;
            Ok(())
        });
        assert_eq!(u_wait, CaptureProtectionUpdate::Unchanged);
        assert_eq!(calls, 1);

        // Attempt 2 at t=500ms fails.
        let u2 = state.sync(true, start + CAPTURE_PROTECTION_RETRY_INTERVAL, |_| {
            calls += 1;
            Err("mock failure 2".into())
        });
        assert!(matches!(
            u2,
            CaptureProtectionUpdate::Failed {
                attempt: 2,
                exhausted: false,
                ..
            }
        ));

        // Attempt 3 at t=1000ms fails and exhausts budget.
        let u3 = state.sync(true, start + CAPTURE_PROTECTION_RETRY_INTERVAL * 2, |_| {
            calls += 1;
            Err("mock failure 3".into())
        });
        assert!(matches!(
            u3,
            CaptureProtectionUpdate::Failed {
                attempt: 3,
                exhausted: true,
                ..
            }
        ));
        assert_eq!(calls, 3);
        assert_eq!(state.warning(), Some("mock failure 3"));

        // Subsequent frames forever must NOT invoke apply again for the same desired state.
        for i in 3..20u32 {
            let u = state.sync(true, start + CAPTURE_PROTECTION_RETRY_INTERVAL * i, |_| {
                calls += 1;
                Ok(())
            });
            assert_eq!(u, CaptureProtectionUpdate::Unchanged);
        }
        assert_eq!(calls, 3);
    }

    #[test]
    fn capture_protection_resets_budget_on_desired_state_change() {
        let mut state = CaptureProtectionState::new();
        let start = Instant::now();
        for i in 0..3u32 {
            let _ = state.sync(true, start + CAPTURE_PROTECTION_RETRY_INTERVAL * i, |_| {
                Err("fail".into())
            });
        }
        assert!(state.warning().is_some());
        let restored = state.sync(false, start + CAPTURE_PROTECTION_RETRY_INTERVAL * 4, |v| {
            assert!(!v);
            Ok(())
        });
        assert_eq!(restored, CaptureProtectionUpdate::Applied(false));
        assert_eq!(state.warning(), None);
        assert_eq!(state.attempts(), 0);
    }

    #[cfg(windows)]
    #[test]
    fn windows_single_instance_mutex_rejects_second_acquire_until_dropped() {
        let name = format!(
            "Local\\JayFlow-Test-{}-{}",
            std::process::id(),
            &freefall_client_core::owner::random_hex().unwrap()[..12]
        );
        let dir = std::env::temp_dir().join(format!(
            "jayflow-mutex-test-{}",
            &freefall_client_core::owner::random_hex().unwrap()[..12]
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let g1 = match SingleInstanceGuard::acquire_named(&name, Some(&dir)).unwrap() {
            InstanceAcquire::Primary(g) => g,
            InstanceAcquire::AlreadyRunning { .. } => panic!("expected primary"),
        };
        assert!(matches!(
            SingleInstanceGuard::acquire_named(&name, Some(&dir)).unwrap(),
            InstanceAcquire::AlreadyRunning { .. }
        ));
        drop(g1);
        let g2 = match SingleInstanceGuard::acquire_named(&name, Some(&dir)).unwrap() {
            InstanceAcquire::Primary(g) => g,
            InstanceAcquire::AlreadyRunning { .. } => panic!("expected primary after drop"),
        };
        drop(g2);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(windows)]
    #[test]
    fn windows_capture_protection_targets_own_hwnd_despite_same_title_decoy() {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            CreateWindowExW, DestroyWindow, GetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
            WDA_NONE, WS_POPUP,
        };
        let class: Vec<u16> = "STATIC".encode_utf16().chain([0]).collect();
        let title: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
        unsafe {
            let decoy = CreateWindowExW(
                0,
                class.as_ptr(),
                title.as_ptr(),
                WS_POPUP,
                0,
                0,
                64,
                64,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null(),
            );
            let target = CreateWindowExW(
                0,
                class.as_ptr(),
                title.as_ptr(),
                WS_POPUP,
                0,
                0,
                64,
                64,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null(),
            );
            assert!(!decoy.is_null() && !target.is_null());
            assert!(set_capture_protection_hwnd(None, true).is_err());
            assert!(set_capture_protection_hwnd(Some(0), true).is_err());
            set_capture_protection_hwnd(Some(target as isize), true)
                .expect("protect target HWND directly");
            let mut target_aff = 0u32;
            let mut decoy_aff = 0u32;
            assert_ne!(GetWindowDisplayAffinity(target, &mut target_aff), 0);
            assert_ne!(GetWindowDisplayAffinity(decoy, &mut decoy_aff), 0);
            assert_eq!(target_aff, WDA_EXCLUDEFROMCAPTURE);
            assert_eq!(decoy_aff, WDA_NONE);
            set_capture_protection_hwnd(Some(target as isize), false)
                .expect("restore target HWND affinity");
            assert_ne!(GetWindowDisplayAffinity(target, &mut target_aff), 0);
            assert_eq!(target_aff, WDA_NONE);
            DestroyWindow(target);
            DestroyWindow(decoy);
        }
    }
}
