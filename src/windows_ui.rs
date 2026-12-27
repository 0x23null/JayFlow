// A single global hotkey for the compact assistant; no input is swallowed.
// Screen capture exclusion only for this process's own top-level window.
pub const TITLE: &str = "JayFlow AIO";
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
#[cfg(windows)]
pub fn set_capture_protection(enabled: bool) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GetWindowThreadProcessId, SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
        WDA_NONE,
    };
    let name: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
    unsafe {
        let w = FindWindowW(std::ptr::null(), name.as_ptr());
        if w.is_null() {
            return false;
        }
        let mut pid = 0;
        GetWindowThreadProcessId(w, &mut pid);
        pid == std::process::id()
            && SetWindowDisplayAffinity(
                w,
                if enabled {
                    WDA_EXCLUDEFROMCAPTURE
                } else {
                    WDA_NONE
                },
            ) != 0
    }
}
#[cfg(not(windows))]
pub fn set_capture_protection(_enabled: bool) -> bool {
    true
}

/// While a task runs, the pill is excluded from capture, so the model cannot
/// see it — but it still physically occludes the top-center of the screen.
/// A click or stroke aimed under it hit JayFlow itself and the input guard
/// refused the command, killing the task (maintainer Paint run, 28 Dec 2026:
/// 10 commands ok, the 11th refused off_target_window). Make the overlay
/// click-through while it is only reporting status; Stop stays reachable via
/// Esc twice and the global hotkey, which expands the window and turns this
/// off. Consent/settings are never click-through.
#[cfg(windows)]
pub fn set_click_through(enabled: bool) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GWL_EXSTYLE, GetWindowLongPtrW, GetWindowThreadProcessId, SetWindowLongPtrW,
        WS_EX_LAYERED, WS_EX_TRANSPARENT,
    };
    let name: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
    unsafe {
        let w = FindWindowW(std::ptr::null(), name.as_ptr());
        if w.is_null() {
            return false;
        }
        let mut pid = 0;
        GetWindowThreadProcessId(w, &mut pid);
        if pid != std::process::id() {
            return false;
        }
        let style = GetWindowLongPtrW(w, GWL_EXSTYLE);
        let bits = (WS_EX_LAYERED | WS_EX_TRANSPARENT) as isize;
        let next = if enabled { style | bits } else { style & !bits };
        if next == style {
            return true;
        }
        SetWindowLongPtrW(w, GWL_EXSTYLE, next) != 0 || GetWindowLongPtrW(w, GWL_EXSTYLE) == next
    }
}
#[cfg(not(windows))]
pub fn set_click_through(_enabled: bool) -> bool {
    true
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
    hwnd: isize,
    pid: u32,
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

/// Deterministic app reuse: guidance alone did not stop the model launching
/// a second Paint when one was already open (maintainer runs, 28 Dec 2026).
/// Find a visible top-level window owned by one of `exe_names`, restore it
/// if minimized, and bring it to the foreground before the brain starts.
#[cfg(windows)]
pub fn focus_existing_app(exe_names: &[&str]) -> bool {
    use windows_sys::Win32::{
        Foundation::{CloseHandle, HWND, LPARAM},
        System::Threading::{
            OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
        },
        UI::WindowsAndMessaging::{
            EnumWindows, GetWindowThreadProcessId, IsIconic, IsWindowVisible, SW_RESTORE,
            SetForegroundWindow, ShowWindow,
        },
    };
    struct Search<'a> {
        names: &'a [&'a str],
        found: HWND,
    }
    unsafe extern "system" fn visit(w: HWND, param: LPARAM) -> i32 {
        let search = unsafe { &mut *(param as *mut Search) };
        unsafe {
            if IsWindowVisible(w) == 0 {
                return 1;
            }
            let mut pid = 0;
            if GetWindowThreadProcessId(w, &mut pid) == 0 || pid == std::process::id() {
                return 1;
            }
            let proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if proc.is_null() {
                return 1;
            }
            let mut buf = [0u16; 512];
            let mut len = buf.len() as u32;
            let ok = QueryFullProcessImageNameW(proc, 0, buf.as_mut_ptr(), &mut len) != 0;
            CloseHandle(proc);
            if !ok {
                return 1;
            }
            let path = String::from_utf16_lossy(&buf[..len as usize]);
            let base = path.rsplit('\\').next().unwrap_or("");
            if search.names.iter().any(|n| base.eq_ignore_ascii_case(n)) {
                search.found = w;
                return 0;
            }
            1
        }
    }
    let mut search = Search {
        names: exe_names,
        found: std::ptr::null_mut(),
    };
    unsafe {
        EnumWindows(Some(visit), &mut search as *mut Search as LPARAM);
        if search.found.is_null() {
            return false;
        }
        if IsIconic(search.found) != 0 {
            ShowWindow(search.found, SW_RESTORE);
        }
        SetForegroundWindow(search.found) != 0
    }
}
#[cfg(not(windows))]
pub fn focus_existing_app(_exe_names: &[&str]) -> bool {
    false
}

/// Single-instance guard (maintainer evidence 28 Dec 2026: two JayFlow
/// windows open at once, second run died with `agent_acting`). A named
/// mutex is held for the process lifetime; the OS releases it on exit or
/// crash, so there is no stale lock to recover. A second launch focuses
/// the existing pill and exits instead of opening another window.
#[cfg(windows)]
pub fn claim_single_instance() -> bool {
    use windows_sys::Win32::{
        Foundation::{ERROR_ALREADY_EXISTS, GetLastError},
        System::Threading::CreateMutexW,
        UI::WindowsAndMessaging::{FindWindowW, SW_RESTORE, SetForegroundWindow, ShowWindow},
    };
    let name: Vec<u16> = "Local\\JayFlowSingleInstance"
        .encode_utf16()
        .chain([0])
        .collect();
    unsafe {
        let mutex = CreateMutexW(std::ptr::null(), 0, name.as_ptr());
        if mutex.is_null() {
            return true; // fail open: never block the only instance on error
        }
        if GetLastError() == ERROR_ALREADY_EXISTS {
            let title: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
            let w = FindWindowW(std::ptr::null(), title.as_ptr());
            if !w.is_null() {
                ShowWindow(w, SW_RESTORE);
                SetForegroundWindow(w);
            }
            return false;
        }
        // Leak the handle on purpose: it must live as long as the process.
        true
    }
}
#[cfg(not(windows))]
pub fn claim_single_instance() -> bool {
    true
}
