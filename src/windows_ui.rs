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
