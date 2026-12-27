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
    Ollama,
    LmStudio,
    Compatible,
}
impl Provider {
    pub const ALL: [Self; 8] = [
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
            Self::Gemini => "gemini-3.5-flash-lite",
            Self::DeepSeek => "deepseek-v4.1-flash-1214",
            _ => "",
        }
    }
    pub fn default_url(self) -> &'static str {
        match self {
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
        Ok(format!("{}:{m}", self.vendor()))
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
    /// Auto-enter safe press return/space (default on).
    pub auto_confirm_safe: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            provider: Provider::Gemini,
            model: "gemini-3.5-flash-lite".into(),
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
            auto_confirm_safe: true,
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
        if self.provider.uses_base_url() {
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
}
pub fn quick_action(prompt: &str) -> Option<QuickAction> {
    let request = prompt
        .trim()
        .trim_end_matches(['.', '!', '?'])
        .to_lowercase();
    match request.as_str() {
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
/// The brain invalidates its focus report after **every** typing command
/// and non-modifier key as well as clicks. Ask the planner for a new turn
/// before Return/Space, not an optimistic next line in the same batch.
/// The brain's original risk checks and native guards stay unchanged.
#[cfg(any(windows, test))]
fn drive_interaction_prompt(prefix: &str, original: &str) -> String {
    interaction_prompt(prefix, original, false)
}
/// Mode-aware guidance. Background previously got none (#28 gap). Includes
/// Jay-stack lessons: targeted edit (#55), receipt-vs-completion (#44),
/// save-dialog discipline (maintainer Paint save beep, WrongProcess focus).
#[cfg(any(windows, test))]
fn interaction_prompt(prefix: &str, original: &str, background: bool) -> String {
    let lane = if background {
        "You are in the background lane: input is posted to the target app window and the user's own mouse and keyboard stay free. Do not try to move the system pointer or steal foreground focus; if an action needs the real pointer (canvas drawing, drag, games), say so instead of forcing it. "
    } else {
        ""
    };
    format!(
        "{prefix}{lane}Windows interaction guidance: if the app the request needs is already open (visible window or taskbar icon), switch to that existing window; never launch a second instance of it. Hybrid chunking (MiniSkydive evidence: closed loop beats blind chains): chunk ONLY deterministic sequences whose outcome does not depend on the screen (click known field, type, wait); for uncertain GUI steps do ONE action then look at the fresh screenshot. Never chain blind clicks through menus/dialogs you have not seen yet. Start-menu search flow: press win, wait 800, type the app name, wait 800, then press return (auto-enter may approve it); if typing is refused off_target_window, click the Start search box explicitly to focus it before typing again, never type blind. Never press return or space when the focused element is unknown: click the visible button/control explicitly instead, so no safety confirmation is triggered. Drawing state machine (mandatory, track checklist in every turn): PARTS=[stem,leaf-left,leaf-right,petal-top,petal-upper-left,petal-upper-right,petal-lower-left,petal-lower-right,center]; mark each part DONE only when ink visible; next action = first not-DONE part; toolbar click allowed only to change tool/color for that part, then immediately drag on canvas. Decompose the figure into named parts first (flower = stem, leaves, 5 petals around a center circle); pick ONE color and ONE tool, click the palette/toolbar at most twice per part, never sweep the color row; draw each part with a DIFFERENT drag or shape (COORDINATE SPACE: shape/drag/click coordinates are SCREENSHOT FRAME PIXELS, never 0-1000 normalized. On a 1920x1080 screenshot the center is 960,540 — 500 is NOT the center, it is left of center. Worked flower example for 1920x1080 (scale proportionally to the actual screenshot size you see): stem note shape line 960 860 960 600; leaf-left note stroke 960 760 860 700 960 680; petal-top note shape ellipse 900 360 1020 500; petal-upper-left note shape ellipse 800 420 920 540; petal-upper-right note shape ellipse 1000 420 1120 540; center note shape ellipse 920 500 1000 580. Before the first shape, select a THICK dark brush/pencil size once so ink is clearly visible; if ink is invisible in the fresh screenshot, fix brush thickness/color once instead of repeating the shape. CLIENT SHAPE VERBS (use these, never click shape tools): emit note shape ellipse X1 Y1 X2 Y2 for each petal/center (bounding box, varied coords around center), note shape line X1 Y1 X2 Y2 for stem, note stroke X1 Y1 X2 Y2 X3 Y3 for leaves/freehand; one shape verb per part, then verify ink in fresh screenshot before next part; NEVER click toolbar/palette between parts); after each part, look at the fresh screenshot and verify ink is visible before continuing; if ink is not visible, check tool/color once, do not repeat the identical drag; finish as soon as all named parts are recognizable. Never repeat the same drag coordinates twice. Editing: preserve unrelated content, verify the exact selection before typing, never select all unless the user asked for full replacement. Save flow is deterministic, follow exactly: 1) click inside the app window first so it has foreground focus; 2) press ctrl+s; 3) end turn, wait fresh screenshot of the save dialog; 4) click the filename field explicitly; 5) type only the filename; 6) click the Save button explicitly (never blind Enter); 7) verify dialog closed and the window title shows the filename, then finish immediately. Never repeat a completed save: if the title already shows the requested filename, the goal is done, stop. Completion detection: after any action, check whether the goal state is already visible; if yes finish instead of acting again. If focus reports WrongProcess repeatedly, click the target app window/title bar to refocus before any typing; never type while focus is WrongProcess. If the same action/dialog repeats 3 times without state change, stop repeating: replan from the fresh screenshot with a different control or approach. Reflector gate before finishing (strict, no rubber-stamp): state task_completed=true only if the requested change is VISIBLY present in the latest screenshot; if you have not seen it happen, task_completed=false and continue or say plainly what is unverified. An acknowledged action is only a receipt, not proof. Overlay ink verbs ellipse CX CY RX RY, label X Y text, caption text, clear draw capture-excluded annotations (zero clicks, auto-expire); absent ink in screenshots is never a reason to retry. If your actions start repeating in a cycle, reflect and switch strategy instead of repeating. If an action is refused or the screen does not change as expected, do not repeat the identical action: pick a different point, control, or approach from the fresh screenshot. The focus rules below apply only to text fields, not to canvas or toolbar clicks: if the intended text control is already focused, do not click again. When acting on a text field, a click, focus-changing key, and even a completed type line can invalidate the previous focus report. After each such action, emit wait 700 as the final line and end the turn for a fresh screenshot and verified focus report. Never batch type followed by press return or press space in the same turn. Use Return/Space only for the exact user-intended action after fresh focus evidence; if a safety confirmation is requested, wait for the user decision; if denied, choose an explicit visible click instead of the blind key. Interact like a human through the visible UI: click the site's own search field, type the query, pick the visible result. Do not use URL tricks, query-string deep links, or address-bar search shortcuts unless the user gave a direct link or the visible UI path already failed. Original request: {original}"
    )
}
/// Apps JayFlow can reuse deterministically: if the request names one and a
/// window of it is already open, focus that window before the brain starts
/// instead of trusting guidance to stop a second launch.
fn known_app(prompt: &str) -> Option<(&'static str, &'static [&'static str])> {
    let request = prompt.to_lowercase();
    [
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
    .find(|(_, _, words)| words.iter().any(|w| request.contains(w)))
    .map(|(label, exes, _)| (label, exes))
}
/// Background lane default (cursor isolation): posted input to the target
/// window, user pointer parked. Coverage: Notepad, Calculator, Explorer,
/// Chrome, Edge, Paint for non-drawing work (save/open). Drawing/drag/
/// canvas stays Drive — posted input cannot draw reliably there.
pub fn background_lane(prompt: &str) -> Option<&'static str> {
    let r = prompt.to_lowercase();
    if ["vẽ", "draw", "sketch", "kéo", "drag", "chơi cờ", "game"]
        .iter()
        .any(|w| r.contains(w))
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
    let request = prompt.trim().to_lowercase();
    [
        "mở notepad và nhập ",
        "mở notepad và gõ ",
        "open notepad and type ",
    ]
    .iter()
    .any(|p| request.starts_with(p) && request.len() > p.len())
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
        answer: Sender<ConsentChoice>,
    },
    /// Timed review pause before a risky action (AYDesign/Skydive spec):
    /// user approves/denies in the bubble; timeout or Stop denies.
    Confirm {
        summary: String,
        countdown_s: f64,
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
    s: Settings,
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
    if s.mode == Mode::Drive {
        if let Some(action) = quick_action(prompt) {
            return run_quick(action, tx);
        }
    }
    let enhanced;
    let prompt = if s.mode == Mode::Drive {
        let prefix = if notepad_compound(prompt) {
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
        enhanced = drive_interaction_prompt(prefix, prompt);
        enhanced.as_str()
    } else if s.mode == Mode::Background {
        enhanced = interaction_prompt("", prompt, true);
        enhanced.as_str()
    } else {
        prompt
    };
    let base_url = s.normalized_base_url()?;
    let _ = tx.send(Event::Status("Chuẩn bị runtime AI…".into()));
    let python = if crate::runtime::embedded() {
        crate::runtime::ensure()?
    } else if Path::new(&s.python).is_file() {
        PathBuf::from(&s.python)
    } else {
        crate::runtime::ensure()?
    };
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped before capture.".into());
    }
    let mut pool = WARM_BRAIN
        .lock()
        .map_err(|_| "AI runtime lock unavailable")?;
    // Reuse only our own authenticated child and only for identical model
    // configuration. The signature contains a hash, never a raw API key.
    let fingerprint = owner::sha256_hex(
        format!(
            "{:?}\0{}\0{}\0{}\0{}\0{}",
            s.provider,
            s.model,
            s.fast_model,
            base_url,
            python.display(),
            s.key
        )
        .as_bytes(),
    );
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
        let (max_tokens, max_edge, jpeg_quality) = match s.speed {
            0 => (900, 1440, 80),
            2 => (550, 1024, 66),
            _ => (700, 1280, 74),
        };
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
        if let Some(k) = s.provider.key_env() {
            if !s.key.is_empty() {
                cmd.env(k, &s.key);
            }
        }
        if s.provider.uses_base_url() {
            cmd.env(
                format!(
                    "FREEFALL_{}_BASE_URL",
                    s.provider.vendor().to_ascii_uppercase().replace('-', "_")
                ),
                &base_url,
            );
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let brain = brain::StartedBrain::start(cmd, addr, Duration::from_secs(30))?;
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
    let current = pool.as_ref().ok_or("Local brain unavailable")?;
    let addr = current.addr;
    let token = current.token.clone();
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped before capture.".into());
    }
    win::init()?;
    let target = if s.mode == Mode::Background {
        Some(win::find_target(s.target.trim())?)
    } else {
        None
    };
    let backends = win::backends(target, s.mode == Mode::Background)?;
    let monitor = win::monitor::Monitor::start()?;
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
    let endpoint_note = if s.provider.uses_base_url() && !s.provider.local() {
        format!("\nEndpoint: {base_url} — screen and text go to this host.")
    } else {
        String::new()
    };
    // A prior explicit "remember" is valid only for this model/scope and
    // the actual recipients verified by the authenticated brain.
    let consent = Gate::new(
        Some(crate::prefs::permission_path(&s)?),
        false,
        Box::new(move |q, idle| {
            let (answer, reply) = mpsc::channel();
            if ctx
                .send(Event::Consent {
                    question: format!("{q}{endpoint_note}"),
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
            if ctx2
                .send(Event::Confirm {
                    summary: summary.to_string(),
                    countdown_s,
                    answer,
                })
                .is_err()
            {
                return false;
            }
            let cap = if summary.starts_with("press return") || summary.starts_with("press space") {
                8.0
            } else {
                30.0
            };
            let wait = Duration::from_secs_f64(countdown_s.clamp(3.0, cap));
            let deadline = Instant::now() + wait;
            loop {
                if co2.load(Ordering::SeqCst) {
                    return false;
                }
                match reply.recv_timeout(Duration::from_millis(50)) {
                    Ok(v) => return v && !co2.load(Ordering::SeqCst),
                    Err(RecvTimeoutError::Timeout) => {
                        if Instant::now() >= deadline {
                            return false;
                        }
                    }
                    Err(RecvTimeoutError::Disconnected) => return false,
                }
            }
        });
    let hooks = RunHooks {
        target: target.unwrap_or(runner::FAKE_TARGET),
        user_events: hook,
        consent: Some(consent),
        confirm: Some(confirm_hook),
        auto_confirm_safe: s.auto_confirm_safe,
        owner_token: Some(token),
    };
    let _ = tx.send(Event::Status("Waiting for capture permission".into()));
    let result = runner::run_with_gui_consent(
        freefall_windows::CLIENT_NAME,
        &a,
        backends,
        hooks,
        s.drive_approved,
        |line| {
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
    fn drive_prompt_requires_fresh_focus_before_return_and_preserves_intent() {
        let original = "Nhập văn bản rồi nhấn Enter";
        let prompt = drive_interaction_prompt("", original);
        assert!(prompt.contains("Never batch type followed by press return or press space"));
        assert!(prompt.contains("even a completed type line"));
        assert!(prompt.contains("wait 700 as the final line"));
        assert!(prompt.contains("click the visible button/control explicitly"));
        assert!(prompt.contains("never launch a second instance"));
        assert!(prompt.contains("Hybrid chunking"));
        assert!(prompt.contains("apply only to text fields"));
        assert!(prompt.contains("Save flow is deterministic"));
        assert!(prompt.contains("only a receipt, not proof"));
        assert!(prompt.contains("never select all"));
        let bg = interaction_prompt("", original, true);
        assert!(bg.contains("background lane"));
        assert!(bg.contains("mouse and keyboard stay free"));
        assert!(prompt.ends_with(original));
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
