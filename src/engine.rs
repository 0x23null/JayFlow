// JayFlow uses Freefall's original scope checks, consent, input arbiter and owner proof.
use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
    mpsc::{self, Receiver, Sender},
};
use std::thread;
use std::time::Duration;
#[cfg(windows)]
use std::time::Instant;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum Provider {
    OpenAi,
    Anthropic,
    Gemini,
    OpenRouter,
    DeepSeek,
    MeoAi,
    Ollama,
    LmStudio,
    Compatible,
}
impl Provider {
    pub const ALL: [Self; 9] = [
        Self::MeoAi,
        Self::OpenAi,
        Self::Anthropic,
        Self::Gemini,
        Self::OpenRouter,
        Self::DeepSeek,
        Self::Ollama,
        Self::LmStudio,
        Self::Compatible,
    ];
    pub fn name(self) -> &'static str {
        match self {
            Self::MeoAi => "MeoAI · DeepSeek Flash",
            Self::OpenAi => "OpenAI",
            Self::Anthropic => "Anthropic",
            Self::Gemini => "Google Gemini",
            Self::OpenRouter => "OpenRouter",
            // The brain's deepseek vendor disables thinking and points on the
            // 0-1000 grid; the endpoint is editable so a DeepSeek reseller
            // (the preset below) works with the same route as the official API.
            Self::DeepSeek => "DeepSeek (custom endpoint)",
            Self::Ollama => "Ollama (local)",
            Self::LmStudio => "LM Studio (local)",
            Self::Compatible => "OpenAI-compatible (custom endpoint)",
        }
    }
    pub fn vendor(self) -> &'static str {
        match self {
            Self::MeoAi => "meoai",
            Self::OpenAi => "openai",
            Self::Anthropic => "anthropic",
            Self::Gemini => "gemini",
            Self::OpenRouter => "openrouter",
            Self::DeepSeek => "deepseek",
            Self::Ollama => "ollama",
            Self::LmStudio => "lmstudio",
            Self::Compatible => "openai-compatible",
        }
    }
    pub fn key_env(self) -> Option<&'static str> {
        match self {
            Self::MeoAi => Some("MEOAI_API_KEY"),
            Self::OpenAi => Some("OPENAI_API_KEY"),
            Self::Anthropic => Some("ANTHROPIC_API_KEY"),
            Self::Gemini => Some("GEMINI_API_KEY"),
            Self::OpenRouter => Some("OPENROUTER_API_KEY"),
            Self::DeepSeek => Some("DEEPSEEK_API_KEY"),
            Self::Compatible => Some("OPENAI_COMPATIBLE_API_KEY"),
            _ => None,
        }
    }
    /// Providers that must stay on this computer.
    pub fn local(self) -> bool {
        matches!(self, Self::Ollama | Self::LmStudio)
    }
    /// Providers whose endpoint the user sets. DeepSeek and generic
    /// OpenAI-compatible endpoints may be remote (https only); Ollama and
    /// LM Studio stay loopback-only.
    pub fn uses_base_url(self) -> bool {
        matches!(
            self,
            Self::DeepSeek | Self::Ollama | Self::LmStudio | Self::Compatible
        )
    }
    pub fn default_model(self) -> &'static str {
        match self {
            Self::MeoAi => "deepseek/deepseek-v4.1-flash-1214",
            Self::Gemini => "gemini-3.5-flash-lite",
            Self::DeepSeek => "deepseek-v4.1-flash-1214",
            _ => "",
        }
    }
    pub fn default_url(self) -> &'static str {
        match self {
            Self::MeoAi => "https://meoai.top/v1",
            Self::DeepSeek => "https://xai247.xyz/v1",
            Self::Ollama => "http://127.0.0.1:11434/v1",
            Self::LmStudio => "http://127.0.0.1:1234/v1",
            Self::Compatible => "http://127.0.0.1:8000/v1",
            _ => "",
        }
    }
    /// Validate and normalize a user-entered endpoint for this provider.
    /// The brain appends `/chat/completions`, so a pasted full request URL
    /// has that suffix stripped instead of doubling it.
    pub fn normalized_base_url(self, raw: &str) -> Result<String, String> {
        let mut url = raw.trim().trim_end_matches('/').to_string();
        if let Some(stripped) = url.strip_suffix("/chat/completions") {
            url = stripped.trim_end_matches('/').to_string();
        }
        if self.local() {
            return loopback_url(&url).then_some(url).ok_or_else(|| {
                "Local provider URL must be an explicit loopback HTTP(S) address with a port."
                    .into()
            });
        }
        let err = || {
            "Provider base URL must be an https:// address (http:// only for loopback), \
             without credentials, query or fragment. Example: https://xai247.xyz/v1"
                .to_string()
        };
        let (scheme, rest) = url.split_once("://").ok_or_else(err)?;
        if !matches!(scheme, "http" | "https")
            || rest.is_empty()
            || rest.contains(['@', '#', '?', '\\', '\n', '\r', ' ', '\t'])
        {
            return Err(err());
        }
        let (authority, path) = match rest.split_once('/') {
            Some((a, p)) => (a, format!("/{p}")),
            None => (rest, String::new()),
        };
        let (host, port) = if let Some(v6) = authority.strip_prefix('[') {
            let (host, tail) = v6.split_once(']').ok_or_else(err)?;
            let port = match tail.strip_prefix(':') {
                Some(p) => Some(p),
                None if tail.is_empty() => None,
                None => return Err(err()),
            };
            (host, port)
        } else {
            match authority.rsplit_once(':') {
                Some((h, p)) => (h, Some(p)),
                None => (authority, None),
            }
        };
        if host.is_empty()
            || !host
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b".-_:".contains(&b))
            || port.is_some_and(|p| p.parse::<u16>().map_or(true, |n| n == 0))
        {
            return Err(err());
        }
        let loopback = matches!(host, "127.0.0.1" | "localhost" | "::1");
        if scheme == "http" && !loopback {
            return Err(err());
        }
        // The XAI247 preset needs the /v1 prefix; a bare host would post to
        // /chat/completions and 404. The official DeepSeek host is the
        // opposite (no /v1), so only this known reseller is completed.
        let path = if host == "xai247.xyz" && path.is_empty() {
            "/v1".to_string()
        } else {
            path
        };
        Ok(format!("{scheme}://{authority}{path}"))
    }
    // The credential namespace stays separate from custom DeepSeek accounts.
    fn adapter(self) -> Self {
        if self == Self::MeoAi {
            Self::DeepSeek
        } else {
            self
        }
    }
    pub fn spec(self, model: &str) -> Result<String, String> {
        let m = model.trim();
        if m.is_empty()
            || m.len() > 160
            || !m
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"./_:-".contains(&b))
        {
            return Err("Enter a model ID from your provider's catalog.".into());
        }
        Ok(format!("{}:{m}", self.adapter().vendor()))
    }
}
pub fn loopback_url(s: &str) -> bool {
    let Some((scheme, rest)) = s.split_once("://") else {
        return false;
    };
    if !matches!(scheme, "http" | "https") || rest.contains(['@', '#', '?', '\\', '\n', '\r', ' '])
    {
        return false;
    }
    let host = rest.split('/').next().unwrap_or("");
    let Some((host, port)) = host.rsplit_once(':') else {
        return false;
    };
    matches!(host, "127.0.0.1" | "localhost" | "[::1]") && port.parse::<u16>().is_ok_and(|p| p > 0)
}
#[derive(Clone)]
pub struct Settings {
    pub provider: Provider,
    pub model: String,
    pub fast_model: String,
    pub key: String,
    pub base_url: String,
    pub python: String,
    pub target: String,
    pub demo: bool,
    pub mode: Mode,
    pub drive_approved: bool,
    /// Action speed dial: 0 deliberate, 1 balanced, 2 fast (frame/token budget).
    pub speed: u8,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            provider: Provider::MeoAi,
            model: Provider::MeoAi.default_model().into(),
            fast_model: "".into(),
            key: "".into(),
            base_url: "".into(),
            python: crate::runtime::detected()
                .or_else(|| detect_python().map(PathBuf::from))
                .map(|p| p.to_string_lossy().into())
                .unwrap_or_default(),
            target: "notepad".into(),
            demo: !cfg!(windows),
            mode: Mode::Drive,
            drive_approved: false,
            speed: 1,
        }
    }
}
fn portable_python(executable: &Path) -> Option<PathBuf> {
    let path = executable
        .parent()?
        .join("brain")
        .join("python")
        .join("python.exe");
    path.is_file().then_some(path)
}
fn detect_python() -> Option<String> {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(p) = portable_python(&exe) {
            return Some(p.to_string_lossy().into());
        }
    }
    // Fallback for developers who already have a Freefall installation.
    for var in ["ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"] {
        if let Some(base) = std::env::var_os(var) {
            let p = PathBuf::from(base)
                .join("Freefall")
                .join("brain")
                .join("python")
                .join("python.exe");
            if p.is_file() {
                return Some(p.to_string_lossy().into());
            }
        }
    }
    None
}
impl Settings {
    /// The endpoint handed to the brain, normalized; empty for providers
    /// with a fixed official endpoint.
    pub fn normalized_base_url(&self) -> Result<String, String> {
        if self.provider == Provider::MeoAi {
            Ok(self.provider.default_url().into())
        } else if self.provider.uses_base_url() {
            self.provider.normalized_base_url(&self.base_url)
        } else {
            Ok(String::new())
        }
    }
    pub fn validate(&self, prompt: &str) -> Result<(), String> {
        if prompt.trim().is_empty() || prompt.len() > 8192 {
            return Err("Enter a request (max 8 KB).".into());
        }
        if self.demo {
            return Ok(());
        }
        if !cfg!(windows) {
            return Err(
                "Real desktop control is Windows-only. Switch to Offline demo on this computer."
                    .into(),
            );
        }
        if self.mode == Mode::Drive && quick_action(prompt).is_some() {
            return Ok(());
        }
        if self.mode == Mode::Drive && !self.drive_approved {
            return Err("Desktop control requires your explicit approval.".into());
        }
        if self.provider == Provider::MeoAi && self.key.trim().is_empty() {
            return Err("Nhập API key MeoAI trong Cài đặt.".into());
        }
        self.provider.spec(&self.model)?;
        if !self.fast_model.trim().is_empty() {
            self.provider.spec(&self.fast_model)?;
        }
        self.normalized_base_url()?;
        if self.mode == Mode::Background {
            let target = self.target.trim();
            if target.is_empty()
                || target.len() > 100
                || !target
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b" ._-".contains(&b))
            {
                return Err(
                    "Choose a running app executable name for the private app mode.".into(),
                );
            }
        }
        if !crate::runtime::embedded()
            && !Path::new(&self.python).is_file()
            && crate::runtime::detected().is_none()
        {
            return Err("Runtime unavailable. Use the AIO executable.".into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum QuickAction {
    Notepad,
    Calculator,
    Paint,
    Explorer,
    Settings,
    YouTube,
}
fn launch_request(prompt: &str) -> String {
    let request = prompt
        .trim()
        .trim_end_matches(['.', '!', '?'])
        .to_lowercase();
    for prefix in ["hãy ", "please "] {
        if let Some(rest) = request.strip_prefix(prefix) {
            return rest.to_string();
        }
    }
    request
}
pub fn quick_action(prompt: &str) -> Option<QuickAction> {
    match launch_request(prompt).as_str() {
        "mở youtube" | "open youtube" => Some(QuickAction::YouTube),
        "open notepad" | "mở notepad" | "mở sổ tay" => Some(QuickAction::Notepad),
        "open calculator" | "mở calculator" | "mở máy tính" => Some(QuickAction::Calculator),
        "open paint" | "mở paint" => Some(QuickAction::Paint),
        "open file explorer" | "open explorer" | "mở file explorer" | "mở explorer" => {
            Some(QuickAction::Explorer)
        }
        "open settings" | "mở settings" | "mở cài đặt" => Some(QuickAction::Settings),
        _ => None,
    }
}
/// Apps JayFlow can reuse deterministically: if the request names one and a
/// window of it is already open, focus that window before the brain starts
/// instead of trusting guidance to stop a second launch.
fn known_app(prompt: &str) -> Option<(&'static str, &'static [&'static str])> {
    let request = prompt.to_lowercase();
    let mut matches = [
        ("Paint", &["mspaint.exe"][..], &["paint"][..]),
        ("Notepad", &["notepad.exe"][..], &["notepad", "sổ tay"][..]),
        (
            "Calculator",
            &["calculatorapp.exe", "calculator.exe", "calc.exe"][..],
            &["calculator", "máy tính"][..],
        ),
        (
            "File Explorer",
            &["explorer.exe"][..],
            &["file explorer", "explorer"][..],
        ),
        ("Chrome", &["chrome.exe"][..], &["chrome"][..]),
        ("Edge", &["msedge.exe"][..], &["edge", "trình duyệt"][..]),
    ]
    .into_iter()
    .filter(|(_, _, words)| {
        words.iter().any(|w| {
            request.match_indices(w).any(|(i, _)| {
                !request[..i].ends_with(char::is_alphanumeric)
                    && !request[i + w.len()..].starts_with(char::is_alphanumeric)
            })
        })
    });
    let (label, exes, _) = matches.next()?;
    matches.next().is_none().then_some((label, exes))
}
/// Background lane default (cursor isolation): posted input to the target
/// window, user pointer parked. Coverage: Notepad, Calculator, Explorer,
/// Chrome, Edge, Paint for non-drawing work (save/open). Drawing/drag/
/// canvas stays Drive — posted input cannot draw reliably there.
pub fn background_lane(prompt: &str) -> Option<&'static str> {
    let r = prompt.trim().to_lowercase();
    // A launch may target an app which is not running yet. Keep exact local
    // launches and compound Drive requests ahead of automatic private mode.
    if quick_action(prompt).is_some()
        || notepad_compound(prompt)
        || ["mở ", "open ", "launch ", "start ", "khởi động "]
            .iter()
            .any(|v| r.starts_with(v))
        || crate::guidance::drawing(&r)
        || r.contains("chơi cờ")
        || r.contains("game")
    {
        return None;
    }
    match known_app(prompt)?.0 {
        "Notepad" => Some("notepad"),
        "Calculator" => Some("calculator"),
        "File Explorer" => Some("explorer"),
        "Chrome" => Some("chrome"),
        "Edge" => Some("msedge"),
        "Paint" => Some("mspaint"),
        _ => None,
    }
}
/// Recognize only the safe common "open Notepad and type text" prefix;
/// the model still plans and performs the remaining screen interactions.
fn notepad_compound(prompt: &str) -> bool {
    let request = launch_request(prompt);
    [
        "mở notepad và nhập ",
        "mở notepad và gõ ",
        "open notepad and type ",
    ]
    .iter()
    .any(|p| request.starts_with(p) && request.len() > p.len())
}
#[cfg(any(windows, test))]
fn paint_drawing(prompt: &str) -> bool {
    let request = launch_request(prompt);
    [
        "mở paint và vẽ",
        "open paint and draw",
        "open paint and sketch",
    ]
    .iter()
    .any(|prefix| {
        request
            .strip_prefix(prefix)
            .is_some_and(|tail| tail.is_empty() || tail.starts_with(' '))
    })
}
#[cfg(windows)]
fn run_quick(action: QuickAction, tx: &Sender<Event>) -> Result<(), String> {
    let root = std::env::var_os("SystemRoot")
        .map(PathBuf::from)
        .ok_or("SystemRoot unavailable")?;
    let (exe, args, label) = match action {
        QuickAction::Notepad => (root.join("System32/notepad.exe"), vec![], "Notepad"),
        QuickAction::Calculator => (root.join("System32/calc.exe"), vec![], "Calculator"),
        QuickAction::Paint => (root.join("System32/mspaint.exe"), vec![], "Paint"),
        QuickAction::Explorer => (root.join("explorer.exe"), vec![], "File Explorer"),
        QuickAction::YouTube => {
            use windows_sys::{
                Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL},
                core::w,
            };
            let _ = tx.send(Event::Status("Đang mở YouTube…".into()));
            // Only this literal destination reaches the registered HTTPS handler.
            let result = unsafe {
                ShellExecuteW(
                    std::ptr::null_mut(),
                    w!("open"),
                    w!("https://www.youtube.com/"),
                    std::ptr::null(),
                    std::ptr::null(),
                    SW_SHOWNORMAL,
                )
            };
            return if result as isize > 32 {
                Ok(())
            } else {
                Err("Không mở được YouTube. Kiểm tra trình duyệt mặc định cho HTTPS.".into())
            };
        }
        QuickAction::Settings => (root.join("explorer.exe"), vec!["ms-settings:"], "Settings"),
    };
    let _ = tx.send(Event::Status(format!("Mở {label}")));
    std::process::Command::new(exe)
        .args(args)
        .spawn()
        .map_err(|e| format!("Không mở được {label}: {e}"))?;
    let _ = tx.send(Event::Log(format!(
        "Đã yêu cầu Windows mở {label} (không gọi AI)."
    )));
    Ok(())
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConsentChoice {
    Deny,
    Once,
    Remember,
}
#[derive(Debug)]
pub enum Event {
    Status(String),
    Log(String),
    #[cfg_attr(not(windows), allow(dead_code))]
    Consent {
        question: String,
        mode: Mode,
        answer: Sender<ConsentChoice>,
    },
    /// Timed review pause before a risky action (AYDesign/Skydive spec):
    /// user approves/denies in the bubble; timeout or Stop denies.
    Confirm {
        summary: String,
        deadline: std::time::Instant,
        answer: Sender<bool>,
    },
    Finished(Result<(), String>),
}
pub struct Job {
    pub rx: Receiver<Event>,
    pub cancel: Arc<AtomicBool>,
}
impl Job {
    pub fn stop(&self) {
        self.cancel.store(true, Ordering::SeqCst)
    }
}
impl Drop for Job {
    fn drop(&mut self) {
        self.stop();
    }
}
pub fn launch(settings: Settings, prompt: String) -> Result<Job, String> {
    settings.validate(&prompt)?;
    let (tx, rx) = mpsc::channel();
    let cancel = Arc::new(AtomicBool::new(false));
    let c = cancel.clone();
    thread::Builder::new()
        .name("jayflow-session".into())
        .spawn(move || {
            let result = if settings.demo {
                demo(&tx, &c)
            } else {
                real(settings, &prompt, &tx, &c)
            };
            let result = if c.load(Ordering::SeqCst) {
                Err("Stopped by you.".into())
            } else {
                result
            };
            let _ = tx.send(Event::Finished(result));
        })
        .map_err(|e| e.to_string())?;
    Ok(Job { rx, cancel })
}
fn demo(tx: &Sender<Event>, cancel: &AtomicBool) -> Result<(), String> {
    let steps = [
        (
            "Offline fixture",
            "No microphone, network, screen capture or system input.",
        ),
        (
            "Reading the simulated app",
            "Fixture: Notepad-like text field and Save button.",
        ),
        (
            "Planning",
            "Scripted demonstration: focus text field, type into fixture, verify.",
        ),
        ("Safety check", "Dry-run: no real input will be posted."),
        (
            "Verification",
            "Fixture workflow complete; this is not a real AI response.",
        ),
    ];
    for (label, line) in steps {
        if cancel.load(Ordering::SeqCst) {
            return Err("Stopped by you.".into());
        }
        let _ = tx.send(Event::Status(label.into()));
        let _ = tx.send(Event::Log(line.into()));
        for _ in 0..12 {
            if cancel.load(Ordering::SeqCst) {
                return Err("Stopped by you.".into());
            }
            thread::sleep(Duration::from_millis(30))
        }
    }
    Ok(())
}
#[cfg(not(windows))]
fn real(_: Settings, _: &str, _: &Sender<Event>, _: &AtomicBool) -> Result<(), String> {
    Err("Windows desktop backend is unavailable on this OS.".into())
}

#[cfg(any(windows, test))]
fn profile(speed: u8) -> (u32, u32, u8) {
    match speed {
        0 => (900, 1440, 80),
        2 => (550, 1024, 66),
        _ => (700, 1280, 74),
    }
}

#[cfg(any(windows, test))]
fn brain_id(s: &Settings, base_url: &str, python: &Path) -> String {
    use freefall_client_core::owner;
    owner::sha256_hex(
        format!(
            "{}\0{:?}\0{}\0{}\0{}\0{}\0{}",
            s.speed,
            s.provider,
            s.model,
            s.fast_model,
            base_url,
            python.display(),
            s.key
        )
        .as_bytes(),
    )
}

#[cfg(windows)]
struct WarmBrain {
    process: freefall_windows::brain::StartedBrain,
    addr: std::net::SocketAddr,
    token: String,
    fingerprint: String,
}
#[cfg(windows)]
static WARM_BRAIN: std::sync::Mutex<Option<WarmBrain>> = std::sync::Mutex::new(None);
pub fn shutdown_warm() {
    #[cfg(windows)]
    if let Ok(mut pool) = WARM_BRAIN.try_lock() {
        drop(pool.take());
    }
}

#[cfg(windows)]
fn real(
    mut s: Settings,
    prompt: &str,
    tx: &Sender<Event>,
    cancel: &Arc<AtomicBool>,
) -> Result<(), String> {
    use freefall_client_core::{
        consent::Gate,
        owner,
        runner::{self, Args, RunHooks},
        safety::{UserEvent, UserEventKind},
    };
    use freefall_windows::{brain, win};
    use std::{net::TcpListener, sync::mpsc::RecvTimeoutError};
    let started = Instant::now();
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped by you.".into());
    }
    if s.mode == Mode::Drive {
        if let Some(action) = quick_action(prompt) {
            return run_quick(action, tx);
        }
    }
    // Keep global double-Esc active during extraction, startup and consent,
    // before the runner can poll for input.
    let monitor = win::monitor::Monitor::start_with_cancel(Some(cancel.clone()))?;
    // Bind the requested process before paying for extraction or brain
    // startup. Never fall back to Drive or expose the list of window titles.
    win::init()?;
    let target = if s.mode == Mode::Background {
        let _ = tx.send(Event::Status("Đang tìm cửa sổ ứng dụng…".into()));
        Some(win::find_target(s.target.trim()).map_err(|_| {
            "Không thể xác minh cửa sổ ứng dụng riêng. Mở ứng dụng, kiểm tra tên trong Cài đặt rồi thử lại. JayFlow chưa chia sẻ màn hình."
        })?)
    } else {
        None
    };
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped by you.".into());
    }
    let enhanced;
    let prompt = if s.mode == Mode::Drive {
        // Preserve canvas detail and room for a complete stroke sequence, even on Fast.
        if crate::guidance::drawing(&prompt.to_lowercase()) {
            s.speed = 0;
        }
        let prefix = if paint_drawing(prompt) {
            if !crate::windows_ui::focus_existing_app(&["mspaint.exe"]) {
                run_quick(QuickAction::Paint, tx)?;
            }
            let _ = tx.send(Event::Status("Đang chuẩn bị nét vẽ trong Paint…".into()));
            "Paint was requested locally. Inspect the canvas first. Do not use Start or Search. Preserve existing work. If no subject is specified, choose a simple recognizable sketch and draw it with real strokes. ".to_string()
        } else if notepad_compound(prompt) {
            run_quick(QuickAction::Notepad, tx)?;
            "Notepad has already been launched locally. Inspect the actual screen and use a blank editor; do not overwrite existing text. ".to_string()
        } else if let Some((label, _exes)) =
            known_app(prompt).filter(|(_, exes)| crate::windows_ui::focus_existing_app(exes))
        {
            format!(
                "{label} is already open and has been brought to the front for you. Use this existing {label} window; do not launch another instance of it. "
            )
        } else {
            String::new()
        };
        let prefix = prefix.as_str();
        // Focus changes invalidate the brain's previous state until a fresh
        // report arrives. Do not combine a focus-changing action with typing.
        enhanced = crate::guidance::task(prefix, prompt, false);
        enhanced.as_str()
    } else if s.mode == Mode::Background {
        enhanced = crate::guidance::task("", prompt, true);
        enhanced.as_str()
    } else {
        prompt
    };
    let base_url = s.normalized_base_url()?;
    let _ = tx.send(Event::Status("Chuẩn bị runtime AI…".into()));
    let python = if crate::runtime::embedded() {
        crate::runtime::ensure_until(|| cancel.load(Ordering::SeqCst))?
    } else if Path::new(&s.python).is_file() {
        PathBuf::from(&s.python)
    } else {
        crate::runtime::ensure_until(|| cancel.load(Ordering::SeqCst))?
    };
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped before capture.".into());
    }
    let mut pool = WARM_BRAIN
        .lock()
        .map_err(|_| "AI runtime lock unavailable")?;
    // Reuse only our own authenticated child and only for identical model
    // configuration. The signature contains a hash, never a raw API key.
    let fingerprint = brain_id(&s, &base_url, &python);
    let reuse = pool
        .as_mut()
        .is_some_and(|p| p.fingerprint == fingerprint && p.process.exited().is_none());
    if !reuse {
        drop(pool.take());
        // Start our own loopback brain instead of trusting the existing port/process.
        // No API credentials are written to disk or passed as CLI arguments.
        let _ = tx.send(Event::Status("Starting local brain".into()));
        let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
        let addr = listener.local_addr().map_err(|e| e.to_string())?;
        drop(listener);
        let token = owner::random_hex()?;
        let data = std::env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .ok_or("LOCALAPPDATA unavailable")?
            .join("JayFlow");
        std::fs::create_dir_all(&data).map_err(|e| e.to_string())?;
        // Strict, per-run config. Ignore pre-existing Freefall env overrides; do
        // not disable the upstream safety gate or allow the drive mode.
        let config = data.join(format!("session-{}.toml", owner::random_hex()?));
        struct Clean(PathBuf);
        impl Drop for Clean {
            fn drop(&mut self) {
                let _ = std::fs::remove_file(&self.0);
            }
        }
        let _clean = Clean(config.clone());
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&config)
            .map_err(|e| e.to_string())?;
        // Computer-use budget: the brain defaults (10 Drive turns, 120 s,
        // 600 output tokens, 1280px JPEG-70 frames) starve multi-step tasks
        // such as drawing in Paint — open, pick tool/color, several strokes,
        // look, fix. Give the loop room to finish and frames the model can
        // actually read small toolbars from; Stop/takeover still end a run
        // immediately.
        let (max_tokens, max_edge, jpeg_quality) = profile(s.speed);
        f.write_all(format!("confirmations = true\nrisk_check = \"mutating\"\ndrive_allowed = false\npointer = \"\"\ngrounder = \"\"\nmax_turns = 40\nmax_seconds = 300.0\nmax_tokens = {max_tokens}\nmax_edge = {max_edge}\njpeg_quality = {jpeg_quality}\n").as_bytes()).map_err(|e|e.to_string())?;
        drop(f);
        let mut cmd = brain::command(&python, addr, &token);
        for (k, _) in std::env::vars_os() {
            if k.to_string_lossy()
                .to_ascii_uppercase()
                .starts_with("FREEFALL_")
            {
                cmd.env_remove(k);
            }
        }
        cmd.env("FREEFALL_OWNER_TOKEN", &token)
            .env("FREEFALL_EXIT_WITH_APP", "1")
            .env("FREEFALL_DATA_DIR", &data)
            .arg("--config")
            .arg(&config)
            .arg("--provider")
            .arg(s.provider.spec(&s.model)?)
            .arg("--decider")
            .arg(if s.fast_model.trim().is_empty() {
                "local".into()
            } else {
                format!("structured:{}", s.provider.spec(&s.fast_model)?)
            });
        if let Some(k) = s.provider.adapter().key_env() {
            if !s.key.is_empty() {
                cmd.env(k, &s.key);
            }
        }
        if !base_url.is_empty() {
            cmd.env(
                format!(
                    "FREEFALL_{}_BASE_URL",
                    s.provider
                        .adapter()
                        .vendor()
                        .to_ascii_uppercase()
                        .replace('-', "_")
                ),
                &base_url,
            );
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let brain = brain::StartedBrain::start_until(cmd, addr, Duration::from_secs(30), || {
            cancel.load(Ordering::SeqCst)
        })
        .map_err(|e| redact(&e, &s.key))?;
        for note in brain.notes() {
            let _ = tx.send(Event::Log(redact(&note, &s.key)));
        }

        *pool = Some(WarmBrain {
            process: brain,
            addr,
            token,
            fingerprint,
        });
    } else {
        let _ = tx.send(Event::Status("Đang dùng phiên AI sẵn sàng…".into()));
    }
    let _ = tx.send(Event::Log(format!(
        "timing: brain_ready_ms={} warm={} edge={} jpeg={}",
        started.elapsed().as_millis(),
        reuse,
        profile(s.speed).1,
        profile(s.speed).2
    )));
    let current = pool.as_ref().ok_or("Local brain unavailable")?;
    let addr = current.addr;
    let token = current.token.clone();
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped before capture.".into());
    }
    let (_, edge, quality) = profile(s.speed);
    let backends = win::backends_with_capture(target, s.mode == Mode::Background, edge, quality)?;
    let c = cancel.clone();
    let start = Instant::now();
    let mut stopping = false;
    let hook = Box::new(move || {
        let mut ev = monitor.drain();
        if c.load(Ordering::SeqCst) && !stopping {
            stopping = true;
            let t = start.elapsed().as_secs_f64();
            ev.push(UserEvent {
                kind: UserEventKind::KeyDown { escape: true },
                tag: 0,
                t,
            });
            ev.push(UserEvent {
                kind: UserEventKind::KeyDown { escape: true },
                tag: 0,
                t: t + 0.0001,
            });
        }
        ev
    });
    let ctx = tx.clone();
    let co = cancel.clone();
    // The brain names the vendor company; with a custom endpoint the actual
    // recipient is that host (e.g. a DeepSeek reseller), so name it in the
    // consent question itself. The permission file is already scoped to the
    // endpoint, so a remembered yes never carries to another host.
    let endpoint_note = if !base_url.is_empty() && !s.provider.local() {
        format!("\nEndpoint: {base_url} — screen and text go to this host.")
    } else {
        String::new()
    };
    // A prior explicit "remember" is valid only for this model/scope and
    // the actual recipients verified by the authenticated brain.
    let endpoint_note = if s.mode == Mode::Background {
        format!("Ứng dụng riêng: {}.\n{endpoint_note}", s.target)
    } else {
        endpoint_note
    };
    let consent = Gate::new(
        Some(crate::prefs::permission_path(&s)?),
        false,
        Box::new(move |q, idle| {
            let (answer, reply) = mpsc::channel();
            if ctx
                .send(Event::Consent {
                    question: format!(
                        "{}\n{endpoint_note}",
                        q.split("Press Enter to accept").next().unwrap_or(q).trim()
                    ),
                    mode: s.mode,
                    answer,
                })
                .is_err()
            {
                return None;
            }
            loop {
                if co.load(Ordering::SeqCst) {
                    return Some("n".into());
                }
                match reply.recv_timeout(Duration::from_millis(50)) {
                    Ok(choice) => {
                        if co.load(Ordering::SeqCst) {
                            return Some("n".into());
                        }
                        return Some(
                            match choice {
                                ConsentChoice::Deny => "n",
                                ConsentChoice::Once => "yes-once",
                                ConsentChoice::Remember => "yes",
                            }
                            .into(),
                        );
                    }
                    Err(RecvTimeoutError::Timeout) => idle(),
                    Err(RecvTimeoutError::Disconnected) => return None,
                }
            }
        }),
    )
    .sharing(format!(
        "{}. Stop or Esc twice to end.",
        if s.mode == Mode::Background {
            format!("Private app: {}", s.target)
        } else if s.mode == Mode::Drive {
            "Desktop control: screen + pointer + keyboard".into()
        } else {
            "Guide: screen only; no input".into()
        }
    ));
    let a = Args {
        brain: owner::url(addr),
        text: Some(prompt.to_string()),
        mode: s.mode,
        private: target.map(|_| s.target.trim().into()),
        fake: false,
        seconds: 300,
        yes: false,
        show_password_managers: false,
    };
    let ctx2 = tx.clone();
    let co2 = cancel.clone();
    let confirm_hook: Box<dyn FnMut(&str, f64) -> bool + Send> =
        Box::new(move |summary: &str, countdown_s: f64| {
            let (answer, reply) = mpsc::channel::<bool>();
            let begin = Instant::now();
            let deadline = begin + Duration::from_secs_f64(countdown_s.clamp(0., 30.));
            let before = crate::windows_ui::external_foreground();
            if ctx2
                .send(Event::Confirm {
                    summary: summary.to_string(),
                    deadline,
                    answer,
                })
                .is_err()
            {
                return false;
            }
            let outcome = loop {
                if co2.load(Ordering::SeqCst) {
                    return false;
                }
                let response = reply.recv_timeout(Duration::from_millis(50));
                if Instant::now() >= deadline {
                    break "expired";
                }
                match response {
                    Ok(true)
                        if s.mode == Mode::Drive
                            && (before.is_none()
                                || before != crate::windows_ui::external_foreground()) =>
                    {
                        break "focus_changed";
                    }
                    Ok(true) => break "approved",
                    Ok(false) | Err(RecvTimeoutError::Disconnected) => break "denied",
                    Err(RecvTimeoutError::Timeout) => {}
                }
            };
            let _ = ctx2.send(Event::Log(format!(
                "timing: review_ms={} review={outcome}",
                begin.elapsed().as_millis()
            )));
            outcome == "approved" && !co2.load(Ordering::SeqCst)
        });
    let hooks = RunHooks {
        target: target.unwrap_or(runner::FAKE_TARGET),
        user_events: hook,
        consent: Some(consent),
        confirm: Some(confirm_hook),
        owner_token: Some(token),
    };
    let _ = tx.send(Event::Status("Waiting for capture permission".into()));
    let mut sent = None;
    let mut first_input = false;
    let result = runner::run_with_gui_consent(
        freefall_windows::CLIENT_NAME,
        &a,
        backends,
        hooks,
        s.drive_approved,
        |line| {
            if line == "stage: request sent to AI" {
                let _ = tx.send(Event::Status("Đang chờ AI lên kế hoạch…".into()));
                sent = Some(Instant::now());
                let _ = tx.send(Event::Log(format!(
                    "timing: task_sent_ms={}",
                    started.elapsed().as_millis()
                )));
            } else if line == "action: acknowledged" && !first_input {
                if let Some(t) = sent {
                    first_input = true;
                    let _ = tx.send(Event::Log(format!(
                        "timing: first_input_after_send_ms={}",
                        t.elapsed().as_millis()
                    )));
                }
            }
            let line = redact(&line, &s.key);
            if let Some(label) = line.strip_prefix("progress: ") {
                let _ = tx.send(Event::Status(label.to_string()));
            }
            if line.starts_with("consent: accepted")
                || line.starts_with("Private app:")
                || line.starts_with("Desktop control:")
                || line.starts_with("Guide:")
            {
                let _ = tx.send(Event::Status("Working in selected app".into()));
            }
            if let Some(rest) = line.strip_prefix("ink: ") {
                crate::windows_ui::overlay_ink(rest);
                return;
            }
            if let Some(rest) = line.strip_prefix("cursor: ") {
                let mut it = rest.split_whitespace();
                if let (Some(x), Some(y)) = (
                    it.next().and_then(|v| v.parse::<f64>().ok()),
                    it.next().and_then(|v| v.parse::<f64>().ok()),
                ) {
                    crate::windows_ui::virtual_cursor(x, y);
                }
                return;
            }
            let _ = tx.send(Event::Log(line));
        },
    )
    .map_err(|e| redact(&e, &s.key));
    crate::windows_ui::virtual_cursor_hide();
    drop(pool);
    result
}
/// User-facing rebrand: brain/runner strings name the upstream runtime
/// ("Another Freefall agent is acting…"); the product is JayFlow. Internal
/// protocol/session names stay untouched — this only filters display text.
pub fn rebrand(text: &str) -> String {
    text.replace("Freefall", "JayFlow")
        .replace("freefall", "JayFlow")
}
#[cfg(any(windows, test))]
fn redact(text: &str, key: &str) -> String {
    if key.is_empty() {
        text.into()
    } else {
        text.replace(key, "[redacted]")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn portable_python_detects_sibling_runtime() {
        let path =
            std::env::temp_dir().join(format!("jayflow-portable-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(path.join("brain").join("python")).unwrap();
        let exe = path.join("JayFlow.exe");
        assert!(portable_python(&exe).is_none());
        let runtime = path.join("brain").join("python").join("python.exe");
        std::fs::write(&runtime, b"fixture").unwrap();
        assert_eq!(portable_python(&exe), Some(runtime));
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn explicit_launch_and_multi_app_requests_never_require_an_existing_private_window() {
        for text in [
            "mở Notepad",
            "Mở Calculator!",
            "open paint",
            "mở Notepad và gõ hello",
            "Mở Chrome và tìm",
            "vẽ trong Paint",
            "copy from Chrome to Notepad",
            "knowledge",
            "repaint",
        ] {
            assert_eq!(background_lane(text), None, "{text}");
        }
        assert_eq!(
            background_lane("Tính 2+2 trong Calculator"),
            Some("calculator")
        );
        assert_eq!(background_lane("edit this in Notepad"), Some("notepad"));
    }
    #[test]
    fn compound_notepad_only_optimizes_known_launch_prefix() {
        assert!(notepad_compound("Mở notepad và nhập \"xin chào\""));
        assert!(notepad_compound("Open Notepad and type hello"));
        assert!(!notepad_compound("Open PowerShell and type command"));
        assert!(!notepad_compound("delete Notepad"));
    }
    #[test]
    fn quick_actions_are_exact_not_shell() {
        assert_eq!(quick_action("MỞ NOTEPAD!"), Some(QuickAction::Notepad));
        assert_eq!(quick_action("Hãy mở YouTube!"), Some(QuickAction::YouTube));
        for other in [
            "mở youtube.com.evil",
            "mở youtube và đăng nhập",
            "open youtube & calc",
        ] {
            assert_eq!(quick_action(other), None);
        }
        let paint = "Hãy mở paint và vẽ 1 gì đó";
        assert_eq!(quick_action(paint), None);
        assert!(paint_drawing(paint));
        assert_eq!(background_lane(paint), None);
        assert!(!paint_drawing("đừng mở paint và vẽ"));
        assert!(!paint_drawing("open paint and drawbridge"));
        assert_eq!(quick_action("open notepad && calc"), None);
        assert_eq!(quick_action("open powershell"), None);
    }
    #[test]
    fn provider_model_spec() {
        assert_eq!(
            Provider::OpenRouter.spec("anthropic/claude-haiku").unwrap(),
            "openrouter:anthropic/claude-haiku"
        );
        assert!(Provider::Gemini.spec("a\n--yes").is_err());
        assert!(Provider::Ollama.spec("").is_err());
    }
    #[test]
    fn loopback_only() {
        for url in [
            "http://127.0.0.1:11434/v1",
            "http://localhost:8000/v1",
            "https://[::1]:5555/v1",
        ] {
            assert!(loopback_url(url), "{url}")
        }
        for url in [
            "http://evil.com:80",
            "http://127.0.0.1:80@evil.com",
            "http://localhost:0",
            "http://localhost:80?to=evil",
            "file://localhost:8",
            "http://localhost.evil:12",
        ] {
            assert!(!loopback_url(url), "{url}")
        }
    }
    #[test]
    fn meo_uses_its_own_key_and_pinned_endpoint_with_deepseek_coordinates() {
        let mut s = Settings::default();
        s.base_url = "https://other.invalid".into();
        assert_eq!(s.normalized_base_url().unwrap(), "https://meoai.top/v1");
        assert_eq!(
            s.provider.spec(&s.model).unwrap(),
            "deepseek:deepseek/deepseek-v4.1-flash-1214"
        );
        assert_ne!(s.provider.vendor(), Provider::DeepSeek.vendor());
        assert_eq!(s.provider.adapter().key_env(), Some("DEEPSEEK_API_KEY"));
        let id = |cfg: &Settings| {
            brain_id(
                cfg,
                &cfg.normalized_base_url().unwrap(),
                Path::new("python"),
            )
        };
        let before = id(&s);
        s.speed = 2;
        assert_ne!(before, id(&s));
        assert!(profile(2).1 < profile(1).1 && profile(1).1 < profile(0).1);
    }
    #[test]
    fn deepseek_preset_routes_through_brain_deepseek_vendor() {
        // The brain's deepseek vendor disables thinking and points on the
        // 0-1000 grid; a generic compatible route would do neither.
        assert_eq!(
            Provider::DeepSeek
                .spec(Provider::DeepSeek.default_model())
                .unwrap(),
            "deepseek:deepseek-v4.1-flash-1214"
        );
        assert_eq!(Provider::DeepSeek.key_env(), Some("DEEPSEEK_API_KEY"));
        assert_eq!(
            Provider::DeepSeek
                .normalized_base_url(Provider::DeepSeek.default_url())
                .unwrap(),
            "https://xai247.xyz/v1"
        );
    }
    #[test]
    fn custom_endpoint_normalization() {
        let ds = Provider::DeepSeek;
        // Bare reseller host gains /v1; official host stays bare.
        assert_eq!(
            ds.normalized_base_url("https://xai247.xyz").unwrap(),
            "https://xai247.xyz/v1"
        );
        assert_eq!(
            ds.normalized_base_url("https://api.deepseek.com/").unwrap(),
            "https://api.deepseek.com"
        );
        // A pasted full request URL must not double /chat/completions.
        assert_eq!(
            ds.normalized_base_url("https://xai247.xyz/v1/chat/completions")
                .unwrap(),
            "https://xai247.xyz/v1"
        );
        assert_eq!(
            Provider::Compatible
                .normalized_base_url("https://api.example.com/v1/")
                .unwrap(),
            "https://api.example.com/v1"
        );
        assert_eq!(
            Provider::Compatible
                .normalized_base_url("http://127.0.0.1:8000/v1")
                .unwrap(),
            "http://127.0.0.1:8000/v1"
        );
        for url in [
            "http://xai247.xyz/v1",             // cleartext remote: key + frames leak
            "https://user:pass@xai247.xyz/v1",  // credentials in URL
            "https://xai247.xyz/v1?key=secret", // query
            "https://xai247.xyz/v1#frag",       // fragment
            "xai247.xyz/v1",                    // no scheme
            "https://xai247.xyz:0/v1",          // bad port
            "https://xai247.xyz:99999/v1",      // port out of range
            "",                                 // empty
        ] {
            assert!(ds.normalized_base_url(url).is_err(), "{url}");
            assert!(
                Provider::Compatible.normalized_base_url(url).is_err(),
                "{url}"
            );
        }
        // Local providers stay loopback-only even over https.
        assert!(
            Provider::Ollama
                .normalized_base_url("https://example.com:11434/v1")
                .is_err()
        );
        assert_eq!(
            Provider::Ollama
                .normalized_base_url("http://127.0.0.1:11434/v1")
                .unwrap(),
            "http://127.0.0.1:11434/v1"
        );
    }
    #[test]
    fn prompt_guard() {
        assert!(Settings::default().validate("  ").is_err());
        assert!(
            Settings {
                demo: true,
                ..Settings::default()
            }
            .validate("test")
            .is_ok()
        )
    }
    #[test]
    fn cancel_demo() {
        let j = launch(
            Settings {
                demo: true,
                ..Settings::default()
            },
            "test".into(),
        )
        .unwrap();
        j.stop();
        let mut finished = false;
        while let Ok(e) = j.rx.recv_timeout(Duration::from_secs(2)) {
            if let Event::Finished(r) = e {
                assert!(r.is_err());
                finished = true;
                break;
            }
        }
        assert!(finished)
    }
    #[test]
    fn no_secrets_in_logs() {
        assert_eq!(redact("bad secret", "secret"), "bad [redacted]")
    }
    #[test]
    fn demo_runs_to_end() {
        let j = launch(
            Settings {
                demo: true,
                ..Settings::default()
            },
            "test".into(),
        )
        .unwrap();
        let mut logs = 0;
        loop {
            match j.rx.recv_timeout(Duration::from_secs(4)).unwrap() {
                Event::Log(_) => logs += 1,
                Event::Finished(r) => {
                    assert!(r.is_ok());
                    break;
                }
                Event::Consent { .. } => panic!("offline fixture asked for capture"),
                _ => {}
            }
        }
        assert_eq!(logs, 5)
    }
}
