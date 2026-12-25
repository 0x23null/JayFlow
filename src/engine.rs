// JayFlow uses Freefall's original scope checks, consent, input arbiter and owner proof.
use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::sync::{
    Arc, OnceLock,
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
    Ollama,
    LmStudio,
    Compatible,
}
impl Provider {
    pub const ALL: [Self; 7] = [
        Self::OpenAi,
        Self::Anthropic,
        Self::Gemini,
        Self::OpenRouter,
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
            Self::Ollama => "Ollama (local)",
            Self::LmStudio => "LM Studio (local)",
            Self::Compatible => "OpenAI-compatible",
        }
    }
    pub fn vendor(self) -> &'static str {
        match self {
            Self::OpenAi => "openai",
            Self::Anthropic => "anthropic",
            Self::Gemini => "gemini",
            Self::OpenRouter => "openrouter",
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
            Self::Compatible => Some("OPENAI_COMPATIBLE_API_KEY"),
            _ => None,
        }
    }
    pub fn local(self) -> bool {
        matches!(self, Self::Ollama | Self::LmStudio | Self::Compatible)
    }
    pub fn default_url(self) -> &'static str {
        match self {
            Self::Ollama => "http://127.0.0.1:11434/v1",
            Self::LmStudio => "http://127.0.0.1:1234/v1",
            Self::Compatible => "http://127.0.0.1:8000/v1",
            _ => "",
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
        if self.provider.local() && !loopback_url(self.base_url.trim()) {
            return Err(
                "Local provider URL must be an explicit loopback HTTP(S) address with a port."
                    .into(),
            );
        }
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
    format!(
        "{prefix}Windows interaction guidance: if the intended text control is already focused, do not click again. When acting on a text field, a click, focus-changing key, and even a completed type line can invalidate the previous focus report. After each such action, emit wait 1500 as the final line and end the turn for a fresh screenshot and verified focus report. Never batch type followed by press return or press space in the same turn. Use Return/Space only for the exact user-intended action after fresh focus evidence; if a safety confirmation is requested, do not retry or find another way around it. Never assume unknown focus. Original request: {original}"
    )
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
    let guard = worker_tracker().register(cancel.clone());
    let c = cancel.clone();
    thread::Builder::new()
        .name("jayflow-session".into())
        .spawn(move || {
            let _guard = guard;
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

fn worker_tracker() -> &'static Arc<crate::brain_pool::WorkerTracker> {
    static TRACKER: OnceLock<Arc<crate::brain_pool::WorkerTracker>> = OnceLock::new();
    TRACKER.get_or_init(|| Arc::new(crate::brain_pool::WorkerTracker::new()))
}
#[cfg(windows)]
fn brain_pool() -> &'static Arc<crate::brain_pool::BrainPool<crate::brain_pool::OwnedBrain>> {
    static POOL: OnceLock<Arc<crate::brain_pool::BrainPool<crate::brain_pool::OwnedBrain>>> =
        OnceLock::new();
    POOL.get_or_init(|| Arc::new(crate::brain_pool::BrainPool::new()))
}
#[cfg(windows)]
fn effective_secrets(provider: Provider, configured_key: &str) -> Vec<String> {
    let mut secrets = Vec::new();
    if !configured_key.is_empty() {
        secrets.push(configured_key.to_string());
    }
    if let Some(env_name) = provider.key_env() {
        if let Ok(env_val) = std::env::var(env_name) {
            if !env_val.is_empty() && !secrets.iter().any(|s| s == &env_val) {
                secrets.push(env_val);
            }
        }
    }
    secrets
}
pub fn shutdown_warm() {
    #[cfg(windows)]
    {
        let _ = crate::brain_pool::orderly_shutdown(
            worker_tracker(),
            brain_pool(),
            Duration::from_secs(3),
        );
    }
    #[cfg(not(windows))]
    {
        worker_tracker().cancel_all();
        let _ = worker_tracker().wait_idle(Duration::from_secs(3));
    }
}

#[cfg(windows)]
fn real(
    s: Settings,
    prompt: &str,
    tx: &Sender<Event>,
    cancel: &Arc<AtomicBool>,
) -> Result<(), String> {
    use crate::brain_pool::{
        AcquireResult, BrainCommandArgs, OwnedBrain, StartFailure, TempConfigFile,
        build_brain_command, fingerprint_for, redact_secrets,
    };
    use freefall_client_core::{
        consent::Gate,
        owner,
        runner::{self, Args, RunHooks},
        safety::{UserEvent, UserEventKind},
    };
    use freefall_windows::win;
    use std::sync::mpsc::RecvTimeoutError;
    if s.mode == Mode::Drive {
        if let Some(action) = quick_action(prompt) {
            return run_quick(action, tx);
        }
    }
    let enhanced;
    let prompt = if s.mode == Mode::Drive {
        let prefix = if notepad_compound(prompt) {
            run_quick(QuickAction::Notepad, tx)?;
            "Notepad has already been launched locally. Inspect the actual screen and use a blank editor; do not overwrite existing text. "
        } else {
            ""
        };
        // Focus changes invalidate the brain's previous state until a fresh
        // report arrives. Do not combine a focus-changing action with typing.
        enhanced = drive_interaction_prompt(prefix, prompt);
        enhanced.as_str()
    } else {
        prompt
    };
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
    // Reuse only our own authenticated child and only for identical model
    // configuration. The fingerprint is salted per process and never stores a raw key.
    let provider_spec = s.provider.spec(&s.model)?;
    let decider_spec = if s.fast_model.trim().is_empty() {
        "local".to_string()
    } else {
        format!("structured:{}", s.provider.spec(&s.fast_model)?)
    };
    let secrets = effective_secrets(s.provider, &s.key);
    let secret_refs: Vec<&str> = secrets.iter().map(String::as_str).collect();
    let effective_key = if !s.key.is_empty() {
        s.key.as_str()
    } else {
        secrets.first().map(String::as_str).unwrap_or("")
    };
    let fingerprint = fingerprint_for(
        s.provider.vendor(),
        &s.model,
        &s.fast_model,
        s.base_url.trim(),
        &python,
        effective_key,
    )?;
    let base_url_env = s.provider.local().then(|| {
        format!(
            "FREEFALL_{}_BASE_URL",
            s.provider.vendor().to_ascii_uppercase().replace('-', "_")
        )
    });
    let acquired = brain_pool()
        .acquire(fingerprint, cancel, |cancel, shutting_down| {
            // Start our own loopback brain on an OS-assigned ephemeral port (port 0)
            // without bind-release-rebind. No API credentials are written to disk or
            // passed as CLI arguments; the session TOML lives until exit is confirmed.
            let _ = tx.send(Event::Status("Starting local brain".into()));
            let data = crate::runtime::app_dir().map_err(StartFailure::Clean)?;
            let (config, config_path) =
                TempConfigFile::create(&data).map_err(StartFailure::Clean)?;
            let token = owner::random_hex().map_err(StartFailure::Clean)?;
            let cmd = build_brain_command(&BrainCommandArgs {
                python: &python,
                config: &config_path,
                token: &token,
                data_dir: &data,
                provider_spec: &provider_spec,
                decider_spec: &decider_spec,
                key_env: s.provider.key_env(),
                key: &s.key,
                base_url_env: base_url_env.as_deref(),
                base_url: s.base_url.trim(),
            });
            let (brain, addr, config) = OwnedBrain::start_ephemeral_with_config(
                cmd,
                config,
                Duration::from_secs(30),
                cancel,
                shutting_down,
                &secret_refs,
            )?;
            Ok((brain, addr, token, config))
        })
        .map_err(|e| redact_secrets(&e, &secret_refs))?;
    let lease = match acquired {
        AcquireResult::Reused(l) => {
            let _ = tx.send(Event::Status("Đang dùng phiên AI sẵn sàng…".into()));
            l
        }
        AcquireResult::Started(l) => {
            for note in l.notes() {
                let _ = tx.send(Event::Log(redact_secrets(&note, &secret_refs)));
            }
            l
        }
    };
    let addr = lease.addr();
    let token = lease.token().to_string();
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
    // A prior explicit "remember" is valid only for this model/scope and
    // the actual recipients verified by the authenticated brain.
    let consent = Gate::new(
        Some(crate::prefs::permission_path(&s)?),
        false,
        Box::new(move |q, idle| {
            let (answer, reply) = mpsc::channel();
            if ctx
                .send(Event::Consent {
                    question: q.to_string(),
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
        seconds: 120,
        yes: false,
        show_password_managers: false,
    };
    let hooks = RunHooks {
        target: target.unwrap_or(runner::FAKE_TARGET),
        user_events: hook,
        consent: Some(consent),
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
            let line = redact_secrets(&line, &secret_refs);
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
            let _ = tx.send(Event::Log(line));
        },
    )
    .map_err(|e| redact_secrets(&e, &secret_refs));
    drop(lease);
    result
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
        assert!(prompt.contains("wait 1500 as the final line"));
        assert!(prompt.contains("do not retry or find another way around it"));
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
