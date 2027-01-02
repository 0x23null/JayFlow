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
pub fn set_pill_input(enabled: bool, reviewing: bool) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GWL_EXSTYLE, GetWindowLongPtrW, GetWindowThreadProcessId, SetWindowLongPtrW,
        WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT,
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
        // Clicking a review must not dismiss Search or redirect Return to JayFlow.
        let next = if reviewing {
            next | WS_EX_NOACTIVATE as isize
        } else {
            next & !(WS_EX_NOACTIVATE as isize)
        };
        if next == style {
            return true;
        }
        SetWindowLongPtrW(w, GWL_EXSTYLE, next) != 0 || GetWindowLongPtrW(w, GWL_EXSTYLE) == next
    }
}
#[cfg(not(windows))]
pub fn set_pill_input(_enabled: bool, _reviewing: bool) -> bool {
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
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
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

/// Synthetic agent cursor: a separate full-screen click-through,
/// capture-excluded overlay window animating a black arrow to each
/// dispatched action's coordinates, so the user sees where the agent acts
/// while their own white cursor stays free (Skydive/OpenSkydive pattern).
/// Display only; never takes focus or input.
#[cfg(windows)]
mod cursor_overlay {
    use std::sync::{Mutex, OnceLock, mpsc};
    pub enum Msg {
        To(f64, f64),
        Hide,
        Ink(String),
    }
    pub fn sender() -> &'static mpsc::Sender<Msg> {
        static TX: OnceLock<mpsc::Sender<Msg>> = OnceLock::new();
        TX.get_or_init(|| {
            let (tx, rx) = mpsc::channel::<Msg>();
            std::thread::spawn(move || run(rx));
            tx
        })
    }
    static POS: Mutex<(f64, f64, bool)> = Mutex::new((0.0, 0.0, false));
    /// Overlay ink (MiniSkydive verbs): (text, expiry). Capture-excluded.
    static INK: Mutex<Option<(String, std::time::Instant)>> = Mutex::new(None);
    fn run(rx: mpsc::Receiver<Msg>) {
        use windows_sys::Win32::{
            Foundation::{HWND, LPARAM, LRESULT, WPARAM},
            Graphics::Gdi::{
                BeginPaint, CreatePen, CreateSolidBrush, DeleteObject, Ellipse, EndPaint, FillRect,
                GetStockObject, InvalidateRect, NULL_BRUSH, PAINTSTRUCT, Polygon, SelectObject,
            },
            UI::WindowsAndMessaging::{
                CreateWindowExW, DefWindowProcW, DispatchMessageW, GetSystemMetrics, MSG,
                RegisterClassW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
                SM_YVIRTUALSCREEN, SW_HIDE, SW_SHOWNOACTIVATE, SetLayeredWindowAttributes,
                SetWindowDisplayAffinity, ShowWindow, TranslateMessage, WDA_EXCLUDEFROMCAPTURE,
                WM_PAINT, WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
                WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
            },
        };
        unsafe extern "system" fn proc(w: HWND, m: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
            unsafe {
                if m == WM_PAINT {
                    let mut ps = PAINTSTRUCT::default();
                    let dc = BeginPaint(w, &mut ps);
                    let key = CreateSolidBrush(0x00FF00FF);
                    FillRect(dc, &ps.rcPaint, key);
                    DeleteObject(key as _);
                    let (x, y, visible) = *POS.lock().unwrap();
                    if visible {
                        let (ox, oy) = (
                            GetSystemMetrics(SM_XVIRTUALSCREEN) as f64,
                            GetSystemMetrics(SM_YVIRTUALSCREEN) as f64,
                        );
                        let (cx, cy) = ((x - ox) as i32, (y - oy) as i32);
                        let pts = [
                            windows_sys::Win32::Foundation::POINT { x: cx, y: cy },
                            windows_sys::Win32::Foundation::POINT { x: cx, y: cy + 22 },
                            windows_sys::Win32::Foundation::POINT {
                                x: cx + 6,
                                y: cy + 16,
                            },
                            windows_sys::Win32::Foundation::POINT {
                                x: cx + 10,
                                y: cy + 26,
                            },
                            windows_sys::Win32::Foundation::POINT {
                                x: cx + 14,
                                y: cy + 24,
                            },
                            windows_sys::Win32::Foundation::POINT {
                                x: cx + 10,
                                y: cy + 15,
                            },
                            windows_sys::Win32::Foundation::POINT {
                                x: cx + 17,
                                y: cy + 15,
                            },
                        ];
                        // Target annotation ring (MiniSkydive ink-overlay
                        // idea): circle where the agent is about to act.
                        let ring_pen = CreatePen(0, 2, 0x00C6E473);
                        let old_rp = SelectObject(dc, ring_pen as _);
                        let old_rb = SelectObject(dc, GetStockObject(NULL_BRUSH) as _);
                        Ellipse(dc, cx - 14, cy - 14, cx + 14, cy + 14);
                        SelectObject(dc, old_rp);
                        SelectObject(dc, old_rb);
                        DeleteObject(ring_pen as _);
                        let brush = CreateSolidBrush(0x00000000);
                        let pen = CreatePen(0, 2, 0x00FFFFFF);
                        let old_b = SelectObject(dc, brush as _);
                        let old_p = SelectObject(dc, pen as _);
                        Polygon(dc, pts.as_ptr(), pts.len() as i32);
                        SelectObject(dc, old_b);
                        SelectObject(dc, old_p);
                        DeleteObject(brush as _);
                        DeleteObject(pen as _);
                    }
                    // AI badge (MiniSkydive cursor): indigo label by arrow.
                    if visible {
                        let (ox, oy) = (
                            GetSystemMetrics(SM_XVIRTUALSCREEN) as f64,
                            GetSystemMetrics(SM_YVIRTUALSCREEN) as f64,
                        );
                        let (cx, cy) = ((x - ox) as i32, (y - oy) as i32);
                        let label: Vec<u16> = "AI".encode_utf16().chain([0]).collect();
                        windows_sys::Win32::Graphics::Gdi::SetBkMode(dc, 1);
                        windows_sys::Win32::Graphics::Gdi::SetTextColor(dc, 0x00F88C81);
                        windows_sys::Win32::Graphics::Gdi::TextOutW(
                            dc,
                            cx + 18,
                            cy + 14,
                            label.as_ptr(),
                            2,
                        );
                    }
                    if let Some((text, expiry)) = INK.lock().unwrap().as_ref() {
                        if *expiry > std::time::Instant::now() {
                            let wide: Vec<u16> = text.encode_utf16().chain([0]).collect();
                            windows_sys::Win32::Graphics::Gdi::SetBkMode(dc, 1);
                            windows_sys::Win32::Graphics::Gdi::SetTextColor(dc, 0x0099D334);
                            windows_sys::Win32::Graphics::Gdi::TextOutW(
                                dc,
                                40,
                                40,
                                wide.as_ptr(),
                                (wide.len() - 1) as i32,
                            );
                        }
                    }
                    EndPaint(w, &ps);
                    return 0;
                }
                DefWindowProcW(w, m, wp, lp)
            }
        }
        unsafe {
            let class: Vec<u16> = "JayFlowCursorOverlay".encode_utf16().chain([0]).collect();
            let wc = WNDCLASSW {
                lpfnWndProc: Some(proc),
                lpszClassName: class.as_ptr(),
                ..Default::default()
            };
            RegisterClassW(&wc);
            let w = CreateWindowExW(
                WS_EX_LAYERED
                    | WS_EX_TRANSPARENT
                    | WS_EX_TOPMOST
                    | WS_EX_NOACTIVATE
                    | WS_EX_TOOLWINDOW,
                class.as_ptr(),
                std::ptr::null(),
                WS_POPUP,
                GetSystemMetrics(SM_XVIRTUALSCREEN),
                GetSystemMetrics(SM_YVIRTUALSCREEN),
                GetSystemMetrics(SM_CXVIRTUALSCREEN),
                GetSystemMetrics(SM_CYVIRTUALSCREEN),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null(),
            );
            if w.is_null() {
                return;
            }
            SetLayeredWindowAttributes(w, 0x00FF00FF, 255, 1); // LWA_COLORKEY
            SetWindowDisplayAffinity(w, WDA_EXCLUDEFROMCAPTURE);
            let mut target: Option<(f64, f64)> = None;
            let mut last = std::time::Instant::now();
            loop {
                while let Ok(msg) = rx.try_recv() {
                    match msg {
                        Msg::To(x, y) => {
                            target = Some((x, y));
                            last = std::time::Instant::now();
                            let mut p = POS.lock().unwrap();
                            if !p.2 {
                                *p = (x, y, true);
                            }
                            ShowWindow(w, SW_SHOWNOACTIVATE);
                        }
                        Msg::Ink(text) => {
                            *INK.lock().unwrap() = Some((
                                text,
                                std::time::Instant::now() + std::time::Duration::from_secs(8),
                            ));
                            ShowWindow(w, SW_SHOWNOACTIVATE);
                            InvalidateRect(w, std::ptr::null(), 0);
                        }
                        Msg::Hide => {
                            target = None;
                            POS.lock().unwrap().2 = false;
                            ShowWindow(w, SW_HIDE);
                        }
                    }
                }
                if let Some((tx, ty)) = target {
                    // Invalidate only the old+new cursor rects: full-screen
                    // invalidation every 16ms flickered/glitched over the
                    // target app (maintainer report, 28 Dec 2026).
                    let (ox, oy) = (
                        GetSystemMetrics(SM_XVIRTUALSCREEN) as f64,
                        GetSystemMetrics(SM_YVIRTUALSCREEN) as f64,
                    );
                    let mut p = POS.lock().unwrap();
                    let (px, py) = (p.0, p.1);
                    p.0 += (tx - p.0) * 0.45;
                    p.1 += (ty - p.1) * 0.45;
                    if (tx - p.0).abs() < 1.0 && (ty - p.1).abs() < 1.0 {
                        p.0 = tx;
                        p.1 = ty;
                    }
                    let (nx, ny) = (p.0, p.1);
                    drop(p);
                    for (cx, cy) in [(px, py), (nx, ny)] {
                        let rect = windows_sys::Win32::Foundation::RECT {
                            left: (cx - ox) as i32 - 18,
                            top: (cy - oy) as i32 - 18,
                            right: (cx - ox) as i32 + 30,
                            bottom: (cy - oy) as i32 + 38,
                        };
                        InvalidateRect(w, &rect, 0);
                    }
                    if last.elapsed() > std::time::Duration::from_millis(3200) {
                        target = None;
                        POS.lock().unwrap().2 = false;
                        ShowWindow(w, SW_HIDE);
                    }
                }
                let mut msg = MSG::default();
                while windows_sys::Win32::UI::WindowsAndMessaging::PeekMessageW(
                    &mut msg,
                    std::ptr::null_mut(),
                    0,
                    0,
                    1,
                ) != 0
                {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
                std::thread::sleep(std::time::Duration::from_millis(16));
            }
        }
    }
}
#[cfg(windows)]
pub fn virtual_cursor(x: f64, y: f64) {
    let _ = cursor_overlay::sender().send(cursor_overlay::Msg::To(x, y));
}
#[cfg(not(windows))]
pub fn virtual_cursor(_x: f64, _y: f64) {}
#[cfg(windows)]
pub fn virtual_cursor_hide() {
    let _ = cursor_overlay::sender().send(cursor_overlay::Msg::Hide);
}
#[cfg(not(windows))]
pub fn virtual_cursor_hide() {}
#[cfg(windows)]
pub fn overlay_ink(text: &str) {
    let _ = cursor_overlay::sender().send(cursor_overlay::Msg::Ink(text.to_string()));
}
#[cfg(not(windows))]
pub fn overlay_ink(_text: &str) {}

/// Minimal tray icon: show/hide pill, settings, quit. Jay's stack and
/// Skydive both keep a taskbar/menu-bar presence; shortcut-only leaves no
/// discoverable way back when the pill is hidden behind other windows.
/// Native Shell_NotifyIconW on its own thread; commands reach the egui app
/// through a channel polled each frame.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum TrayCmd {
    Toggle,
    Settings,
    Quit,
}
#[cfg(windows)]
mod tray {
    use super::TrayCmd;
    use std::sync::{OnceLock, mpsc};
    pub fn start() -> &'static std::sync::Mutex<mpsc::Receiver<TrayCmd>> {
        static RX: OnceLock<std::sync::Mutex<mpsc::Receiver<TrayCmd>>> = OnceLock::new();
        RX.get_or_init(|| {
            let (tx, rx) = mpsc::channel();
            std::thread::spawn(move || run(tx));
            std::sync::Mutex::new(rx)
        })
    }
    fn run(tx: mpsc::Sender<TrayCmd>) {
        use windows_sys::Win32::{
            Foundation::{HWND, LPARAM, LRESULT, WPARAM},
            UI::{
                Shell::{
                    NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
                    Shell_NotifyIconW,
                },
                WindowsAndMessaging::{
                    AppendMenuW, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyMenu,
                    DispatchMessageW, GetCursorPos, GetMessageW, IDI_APPLICATION, LoadIconW,
                    MF_STRING, MSG, RegisterClassW, TPM_RETURNCMD, TrackPopupMenu,
                    TranslateMessage, WM_APP, WM_LBUTTONUP, WM_RBUTTONUP, WNDCLASSW,
                },
            },
        };
        const TRAY_MSG: u32 = WM_APP + 71;
        static TX: OnceLock<mpsc::Sender<TrayCmd>> = OnceLock::new();
        let _ = TX.set(tx);
        unsafe extern "system" fn proc(w: HWND, m: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
            unsafe {
                if m == WM_APP + 71 {
                    let send = |c: TrayCmd| {
                        if let Some(tx) = TX.get() {
                            let _ = tx.send(c);
                        }
                    };
                    match lp as u32 {
                        WM_LBUTTONUP => send(TrayCmd::Toggle),
                        WM_RBUTTONUP => {
                            let menu = CreatePopupMenu();
                            let items: [(usize, &str); 3] =
                                [(1, "Hiện / ẩn JayFlow"), (2, "Cài đặt"), (3, "Thoát")];
                            for (id, label) in items {
                                let text: Vec<u16> = label.encode_utf16().chain([0]).collect();
                                AppendMenuW(menu, MF_STRING, id, text.as_ptr());
                            }
                            let mut pt = windows_sys::Win32::Foundation::POINT::default();
                            GetCursorPos(&mut pt);
                            let cmd = TrackPopupMenu(
                                menu,
                                TPM_RETURNCMD,
                                pt.x,
                                pt.y,
                                0,
                                w,
                                std::ptr::null(),
                            );
                            DestroyMenu(menu);
                            match cmd {
                                1 => send(TrayCmd::Toggle),
                                2 => send(TrayCmd::Settings),
                                3 => send(TrayCmd::Quit),
                                _ => {}
                            }
                        }
                        _ => {}
                    }
                    return 0;
                }
                DefWindowProcW(w, m, wp, lp)
            }
        }
        unsafe {
            let class: Vec<u16> = "JayFlowTray".encode_utf16().chain([0]).collect();
            let wc = WNDCLASSW {
                lpfnWndProc: Some(proc),
                lpszClassName: class.as_ptr(),
                ..Default::default()
            };
            RegisterClassW(&wc);
            let w = CreateWindowExW(
                0,
                class.as_ptr(),
                std::ptr::null(),
                0,
                0,
                0,
                0,
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null(),
            );
            if w.is_null() {
                return;
            }
            let mut data = NOTIFYICONDATAW {
                cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
                hWnd: w,
                uID: 71,
                uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
                uCallbackMessage: TRAY_MSG,
                hIcon: LoadIconW(std::ptr::null_mut(), IDI_APPLICATION),
                ..Default::default()
            };
            for (i, c) in "JayFlow".encode_utf16().enumerate() {
                data.szTip[i] = c;
            }
            Shell_NotifyIconW(NIM_ADD, &data);
            let mut msg = MSG::default();
            while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            Shell_NotifyIconW(NIM_DELETE, &data);
        }
    }
}
#[cfg(windows)]
pub fn tray_poll() -> Option<TrayCmd> {
    tray::start().lock().ok()?.try_recv().ok()
}
#[cfg(not(windows))]
pub fn tray_poll() -> Option<TrayCmd> {
    None
}

/// True when the physical cursor is over JayFlow's own window. The busy
/// pill is click-through so agent clicks land on the target app, but that
/// also made its own Stop/expand controls unclickable (maintainer run,
/// 28 Dec 2026). Hover-aware toggling: click-through only while the user's
/// cursor is elsewhere; over the pill, the pill is interactive again.
#[cfg(windows)]
pub fn cursor_over_own_window() -> bool {
    use windows_sys::Win32::{
        Foundation::{POINT, RECT},
        UI::WindowsAndMessaging::{
            FindWindowW, GetCursorPos, GetWindowRect, GetWindowThreadProcessId,
        },
    };
    let name: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
    unsafe {
        let w = FindWindowW(std::ptr::null(), name.as_ptr());
        if w.is_null() {
            return false;
        }
        let mut pid = 0;
        if GetWindowThreadProcessId(w, &mut pid) == 0 || pid != std::process::id() {
            return false;
        }
        let (mut pt, mut rect) = (POINT::default(), RECT::default());
        GetCursorPos(&mut pt) != 0
            && GetWindowRect(w, &mut rect) != 0
            && pt.x >= rect.left
            && pt.x < rect.right
            && pt.y >= rect.top
            && pt.y < rect.bottom
    }
}
#[cfg(not(windows))]
pub fn cursor_over_own_window() -> bool {
    false
}
