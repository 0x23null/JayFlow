//! Warm-brain lifecycle management for JayFlow (issue #6).
//!
//! Keeps the pool mutex strictly scoped to inspecting, swapping, or removing
//! the handle so task execution and process startup never block shutdown.
//! Enforces a single active session lease so concurrent callers never displace
//! a running task's brain. Uses an OS-assigned ephemeral loopback port
//! (port 0) handed directly back from the owned Python process instead of
//! bind-release-rebind, retains each session config file until process exit
//! is confirmed, redacts configured and effective environment secrets in
//! startup errors, salts the reuse fingerprint with per-process randomness,
//! and shuts down orderly.

#[cfg(any(windows, test))]
use freefall_client_core::owner;
#[cfg(any(windows, test))]
use std::io::{BufRead, BufReader, Read, Write};
#[cfg(any(windows, test))]
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpStream};
#[cfg(any(windows, test))]
use std::path::{Path, PathBuf};
#[cfg(any(windows, test))]
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
#[cfg(any(windows, test))]
use std::sync::{OnceLock, mpsc};
#[cfg(any(windows, test))]
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

#[cfg(any(windows, test))]
const KEEP_LINES: usize = 200;
#[cfg(any(windows, test))]
pub const GRACEFUL_STOP_WAIT: Duration = Duration::from_millis(500);
#[cfg(any(windows, test))]
pub const FORCE_STOP_WAIT: Duration = Duration::from_secs(5);
#[cfg(any(windows, test))]
pub const PORT_PREFIX: &str = "JAYFLOW_BRAIN_PORT ";

/// Strict per-session brain configuration. Kept alive while the warm brain
/// runs (and while its exit remains unconfirmed) and removed only after the
/// brain process is confirmed exited or replaced.
#[cfg(any(windows, test))]
pub const SESSION_CONFIG_TOML: &[u8] =
    b"confirmations = true\nrisk_check = \"mutating\"\ndrive_allowed = false\npointer = \"\"\ngrounder = \"\"\nmax_seconds = 120.0\n";

/// Static bootstrap script for the pinned Freefall v0.3.1 Python runtime.
///
/// Upstream v0.3.1 `cli.py:cmd_serve` prints `args.port` literally (`0` when
/// `--port 0` is passed), and AIO runs the pinned MSI runtime instead of
/// `vendor/freefall/src/freefall/`. This bootstrapper reuses the existing
/// Freefall CLI/Hub helpers, binds port 0 directly, and prints the actual
/// bound port only after the listening socket is live.
///
/// Intentional omissions relative to upstream Freefall v0.3.1 `cli.cmd_serve` /
/// `server.serve` (all out of scope for JayFlow's owned single-app brain):
/// - `local_speech.preload(cfg.stt)`: JayFlow handles optional push-to-talk
///   explicitly in `src/voice.rs`; `SESSION_CONFIG_TOML` configures no STT and
///   `--only-named-hosted` keeps brain STT disabled.
/// - `pointer` lane (`dexter`) setup/logging: `SESSION_CONFIG_TOML` pins
///   `pointer = ""` and `grounder = ""`.
/// - Local MCP control socket (`_start_windows_control` / `socket_path` /
///   `hub.cancel_control()`): JayFlow runs a private owner-authenticated brain
///   (`FREEFALL_OWNER_TOKEN`) strictly for its own WebSocket session, does not
///   expose MCP control, and avoids creating `~/.freefall/control-<port>.json`
///   or an extra loopback listener.
/// - `--runs-dir` session logging: not used by JayFlow.
#[cfg(any(windows, test))]
pub const EPHEMERAL_BRAIN_SCRIPT: &str = r#"import asyncio, sys
from websockets.asyncio.server import serve as ws_serve
from freefall import cli, server as srv
from freefall.config import ConfigError
from freefall.safety.egress import keep_unnamed_local
from freefall.typed_text import scrub_console

def main():
    scrub_console()
    parser = cli.build_parser()
    args = parser.parse_args(["serve", "--host", "127.0.0.1", "--port", "0", *sys.argv[1:]])
    try:
        cfg = cli._config_from_args(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 2
    if getattr(args, "only_named_hosted", False):
        cfg.kept_local += keep_unnamed_local(cfg, "this brain sends data only to hosted services you named")
    print(cli.interpreter_line(), flush=True)
    if cfg.provider_note:
        print(f"note: {cfg.provider_note}", flush=True)
    for note in cli.serve_notes(cfg):
        print(f"note: {note}", flush=True)
    if __import__("os").environ.get("FREEFALL_EXIT_WITH_APP") == "1":
        cli.exit_with_app()

    async def run():
        hub = srv.Hub(cfg, owner_token=srv.take_owner_token())
        async with ws_serve(
            hub.websocket,
            "127.0.0.1",
            0,
            max_size=8 << 20,
            origins=[None],
            logger=srv.ws_logger(),
        ) as ws_server:
            sockets = ws_server.sockets or ()
            if not sockets:
                raise RuntimeError("brain socket list empty")
            port = sockets[0].getsockname()[1]
            if not isinstance(port, int) or port <= 0:
                raise RuntimeError(f"invalid bound port: {port!r}")
            print(f"JAYFLOW_BRAIN_PORT {port}", flush=True)
            await asyncio.Future()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        return 0
    return 0

raise SystemExit(main())
"#;

/// Replaces every non-empty secret value (longest first) with `[redacted]`.
#[cfg(any(windows, test))]
pub fn redact_secrets(text: &str, secrets: &[&str]) -> String {
    let mut active: Vec<&str> = secrets.iter().copied().filter(|s| !s.is_empty()).collect();
    if active.is_empty() {
        return text.to_string();
    }
    active.sort_unstable_by(|a, b| b.len().cmp(&a.len()));
    active.dedup();
    let mut out = text.to_string();
    for secret in active {
        out = out.replace(secret, "[redacted]");
    }
    out
}

/// Process-local salted fingerprint for warm-brain reuse.
/// Never stores raw API keys or an unsalted key hash.
#[cfg(any(windows, test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BrainFingerprint(String);

#[cfg(any(windows, test))]
#[cfg_attr(not(windows), allow(dead_code))]
fn process_salt() -> Result<&'static str, String> {
    static PROCESS_SALT: OnceLock<Result<String, String>> = OnceLock::new();
    PROCESS_SALT
        .get_or_init(owner::random_hex)
        .as_deref()
        .map_err(Clone::clone)
}

#[cfg(any(windows, test))]
pub fn fingerprint_with_salt(
    salt: &str,
    vendor: &str,
    model: &str,
    fast_model: &str,
    base_url: &str,
    python: &Path,
    key: &str,
) -> BrainFingerprint {
    let python_str = python.to_string_lossy();
    let fields = [
        salt,
        vendor,
        model,
        fast_model,
        base_url,
        python_str.as_ref(),
        key,
        salt,
    ];
    let mut input = Vec::new();
    for field in fields {
        let bytes = field.as_bytes();
        input.extend_from_slice(&(bytes.len() as u64).to_be_bytes());
        input.extend_from_slice(bytes);
    }
    BrainFingerprint(owner::sha256_hex(&input))
}

#[cfg(any(windows, test))]
#[cfg_attr(not(windows), allow(dead_code))]
pub fn fingerprint_for(
    vendor: &str,
    model: &str,
    fast_model: &str,
    base_url: &str,
    python: &Path,
    key: &str,
) -> Result<BrainFingerprint, String> {
    let salt = process_salt()?;
    Ok(fingerprint_with_salt(
        salt, vendor, model, fast_model, base_url, python, key,
    ))
}

/// Parses a single stdout line announcing the OS-assigned loopback port.
#[cfg(any(windows, test))]
pub fn parse_port_line(line: &str) -> Option<u16> {
    let port: u16 = line.trim().strip_prefix(PORT_PREFIX)?.parse().ok()?;
    (port > 0).then_some(port)
}

/// Temporary strict session TOML file owned by a warm brain instance.
#[cfg(any(windows, test))]
pub struct TempConfigFile {
    path: PathBuf,
    removed: AtomicBool,
}

#[cfg(any(windows, test))]
impl TempConfigFile {
    pub fn create(data_dir: &Path) -> Result<(Self, PathBuf), String> {
        std::fs::create_dir_all(data_dir).map_err(|e| e.to_string())?;
        let path = data_dir.join(format!("session-{}.toml", owner::random_hex()?));
        let mut f = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .map_err(|e| e.to_string())?;
        if let Err(e) = f.write_all(SESSION_CONFIG_TOML) {
            drop(f);
            let _ = std::fs::remove_file(&path);
            return Err(e.to_string());
        }
        drop(f);
        let returned_path = path.clone();
        Ok((
            Self {
                path,
                removed: AtomicBool::new(false),
            },
            returned_path,
        ))
    }

    pub fn remove(&self) {
        if !self.removed.swap(true, Ordering::SeqCst) {
            let _ = std::fs::remove_file(&self.path);
        }
    }

    /// Marks the file as intentionally retained when the owning brain process
    /// could not be confirmed exited, avoiding deleting config under a live
    /// process.
    pub fn retain_unresolved(&self) {
        if !self.removed.swap(true, Ordering::SeqCst) {
            eprintln!(
                "jayflow: retaining session config {} because brain exit was not confirmed",
                self.path.display()
            );
        }
    }
}

#[cfg(any(windows, test))]
impl Drop for TempConfigFile {
    fn drop(&mut self) {
        self.remove();
    }
}

/// Inputs used to construct the owned Python brain command line and env.
#[cfg(any(windows, test))]
pub struct BrainCommandArgs<'a> {
    pub python: &'a Path,
    pub config: &'a Path,
    pub token: &'a str,
    pub data_dir: &'a Path,
    pub provider_spec: &'a str,
    pub decider_spec: &'a str,
    pub key_env: Option<&'a str>,
    pub key: &'a str,
    pub base_url_env: Option<&'a str>,
    pub base_url: &'a str,
}

#[cfg(any(windows, test))]
pub fn build_brain_command(args: &BrainCommandArgs<'_>) -> Command {
    let mut cmd = Command::new(args.python);
    // -I: isolated so user site-packages/PYTHONPATH cannot inject code.
    // Note: do NOT place "--" after `-c <script>`; Python passes every
    // argument following the script directly into `sys.argv[1:]`.
    cmd.args([
        "-I",
        "-B",
        "-c",
        EPHEMERAL_BRAIN_SCRIPT,
        "--only-named-hosted",
    ]);
    for (k, _) in std::env::vars_os() {
        if k.to_string_lossy()
            .to_ascii_uppercase()
            .starts_with("FREEFALL_")
        {
            cmd.env_remove(k);
        }
    }
    cmd.env("FREEFALL_OWNER_TOKEN", args.token)
        .env("FREEFALL_EXIT_WITH_APP", "1")
        .env("FREEFALL_DATA_DIR", args.data_dir)
        .arg("--config")
        .arg(args.config)
        .arg("--provider")
        .arg(args.provider_spec)
        .arg("--decider")
        .arg(args.decider_spec);
    if let Some(k) = args.key_env {
        if !args.key.is_empty() {
            cmd.env(k, args.key);
        }
    }
    if let Some(env_name) = args.base_url_env {
        cmd.env(env_name, args.base_url);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    cmd
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StopOutcome {
    AlreadyStopped,
    GracefulExit,
    ForcedKill(String),
    TimedOut(String),
}

#[cfg(any(windows, test))]
impl StopOutcome {
    pub fn confirmed_exited(&self) -> bool {
        !matches!(self, Self::TimedOut(_))
    }
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ProcessState {
    Running,
    StopAttempted,
    ConfirmedExited,
}

#[cfg(any(windows, test))]
pub trait BrainProcess: Send + 'static {
    fn is_reusable(&mut self) -> bool;
    fn notes(&self) -> Vec<String>;
    fn stop(&mut self) -> StopOutcome;
}

/// Real child Python brain process spawned with port-0 ephemeral binding.
#[cfg(any(windows, test))]
pub struct OwnedBrain {
    child: Child,
    output: Arc<Mutex<Vec<String>>>,
    readers: Vec<JoinHandle<()>>,
    state: ProcessState,
}

/// Result of a failed brain startup attempt.
#[cfg(any(windows, test))]
pub enum StartFailure<P: BrainProcess> {
    /// No live child remains (spawn failed, child exited, or stop confirmed exit).
    Clean(String),
    /// Child spawned and stop could not confirm exit; caller must quarantine
    /// both `process` and `config` so retries cannot spawn another live brain.
    UnconfirmedStop {
        message: String,
        process: P,
        config: TempConfigFile,
    },
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> StartFailure<P> {
    #[cfg(test)]
    pub fn message(&self) -> &str {
        match self {
            Self::Clean(msg) => msg,
            Self::UnconfirmedStop { message, .. } => message,
        }
    }
}

#[cfg(any(windows, test))]
impl OwnedBrain {
    pub fn start_ephemeral(
        cmd: Command,
        wait: Duration,
        cancel: &AtomicBool,
        shutting_down: &AtomicBool,
        secrets: &[&str],
    ) -> Result<(Self, SocketAddr), String> {
        Self::start_ephemeral_inner(cmd, None, wait, cancel, shutting_down, secrets, Self::stop)
            .map(|(brain, addr, _)| (brain, addr))
            .map_err(|err| match err {
                StartFailure::Clean(msg) => msg,
                StartFailure::UnconfirmedStop { message, .. } => message,
            })
    }

    /// Starts an ephemeral brain that owns `config`. If spawning fails or the
    /// child is confirmed exited before returning an error, `config` drops and
    /// deletes the file normally. If a post-spawn stop cannot confirm exit, BOTH
    /// `OwnedBrain` and `TempConfigFile` are returned in `StartFailure::UnconfirmedStop`
    /// so `BrainPool` quarantines the handle and blocks replacement spawns.
    pub fn start_ephemeral_with_config(
        cmd: Command,
        config: TempConfigFile,
        wait: Duration,
        cancel: &AtomicBool,
        shutting_down: &AtomicBool,
        secrets: &[&str],
    ) -> Result<(Self, SocketAddr, TempConfigFile), StartFailure<Self>> {
        let (brain, addr, config) = Self::start_ephemeral_inner(
            cmd,
            Some(config),
            wait,
            cancel,
            shutting_down,
            secrets,
            Self::stop,
        )?;
        Ok((brain, addr, config.expect("config passed in")))
    }

    fn start_ephemeral_inner(
        mut cmd: Command,
        config: Option<TempConfigFile>,
        wait: Duration,
        cancel: &AtomicBool,
        shutting_down: &AtomicBool,
        secrets: &[&str],
        stop_fn: impl FnOnce(&mut Self) -> StopOutcome,
    ) -> Result<(Self, SocketAddr, Option<TempConfigFile>), StartFailure<Self>> {
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| {
                StartFailure::Clean(format!(
                    "cannot start the local brain ({}): {}",
                    cmd.get_program().to_string_lossy(),
                    redact_secrets(&e.to_string(), secrets)
                ))
            })?;
        let output = Arc::new(Mutex::new(Vec::new()));
        let (port_tx, port_rx) = mpsc::channel();
        let mut readers = Vec::new();
        if let Some(out) = child.stdout.take() {
            readers.push(read_lines_with_port(out, output.clone(), Some(port_tx)));
        } else {
            drop(port_tx);
        }
        if let Some(err) = child.stderr.take() {
            readers.push(read_lines_with_port(err, output.clone(), None));
        }
        let mut brain = Self {
            child,
            output,
            readers,
            state: ProcessState::Running,
        };
        let deadline = Instant::now() + wait;
        let mut bound_addr: Option<SocketAddr> = None;
        let fail_unconfirmed = |brain: Self,
                                config: Option<TempConfigFile>,
                                msg: String,
                                prefix: &str,
                                suffix: &str|
         -> StartFailure<Self> {
            let message = format!(
                "{prefix} and exit was not confirmed (quarantined; session config retained): {}{suffix}",
                redact_secrets(&msg, secrets)
            );
            match config {
                Some(config) => StartFailure::UnconfirmedStop {
                    message,
                    process: brain,
                    config,
                },
                None => StartFailure::Clean(message),
            }
        };
        loop {
            if cancel.load(Ordering::SeqCst) || shutting_down.load(Ordering::SeqCst) {
                return match stop_fn(&mut brain) {
                    StopOutcome::TimedOut(msg) => Err(fail_unconfirmed(
                        brain,
                        config,
                        msg,
                        "Stopped before local brain became ready",
                        "",
                    )),
                    _ => Err(StartFailure::Clean(
                        "Stopped before local brain became ready.".into(),
                    )),
                };
            }
            if let Ok(Some(status)) = brain.child.try_wait() {
                brain.state = ProcessState::ConfirmedExited;
                let _ = brain.join_readers(FORCE_STOP_WAIT);
                return Err(StartFailure::Clean(format!(
                    "the brain exited ({}) before it became ready.{}",
                    describe(status),
                    brain.printed_redacted(secrets)
                )));
            }
            if bound_addr.is_none() {
                match port_rx.try_recv() {
                    Ok(port) => {
                        bound_addr = Some(SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), port));
                    }
                    Err(mpsc::TryRecvError::Disconnected) => {
                        // Give the child a brief moment to report its exit status if it just died.
                        std::thread::sleep(Duration::from_millis(50));
                        let exit = brain.child.try_wait().ok().flatten();
                        let printed = brain.printed_redacted(secrets);
                        if let Some(status) = exit {
                            brain.state = ProcessState::ConfirmedExited;
                            let _ = brain.join_readers(FORCE_STOP_WAIT);
                            return Err(StartFailure::Clean(format!(
                                "the brain exited ({}) without reporting a listening port.{printed}",
                                describe(status)
                            )));
                        }
                        return match stop_fn(&mut brain) {
                            StopOutcome::TimedOut(msg) => Err(fail_unconfirmed(
                                brain,
                                config,
                                msg,
                                "the brain closed stdout without reporting a listening port",
                                &printed,
                            )),
                            _ => Err(StartFailure::Clean(format!(
                                "the brain closed stdout without reporting a listening port.{printed}"
                            ))),
                        };
                    }
                    Err(mpsc::TryRecvError::Empty) => {}
                }
            }
            if let Some(addr) = bound_addr {
                if TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok() {
                    return Ok((brain, addr, config));
                }
            }
            if Instant::now() >= deadline {
                let printed = brain.printed_redacted(secrets);
                return match stop_fn(&mut brain) {
                    StopOutcome::TimedOut(msg) => Err(fail_unconfirmed(
                        brain,
                        config,
                        msg,
                        &format!("the brain did not become ready within {} s", wait.as_secs()),
                        &printed,
                    )),
                    _ => Err(StartFailure::Clean(format!(
                        "the brain did not become ready within {} s, so it was stopped.{printed}",
                        wait.as_secs()
                    ))),
                };
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    pub fn stop_with_timeouts(&mut self, graceful: Duration, force: Duration) -> StopOutcome {
        if self.state == ProcessState::ConfirmedExited {
            return StopOutcome::AlreadyStopped;
        }
        let pid = self.child.id();
        match self.child.try_wait() {
            Ok(Some(_)) => {
                self.state = ProcessState::ConfirmedExited;
                let _ = self.join_readers(force);
                return StopOutcome::AlreadyStopped;
            }
            Ok(None) => {}
            Err(e) => {
                eprintln!("jayflow: try_wait failed before stop (pid {pid}): {e}");
            }
        }
        // Track attempt separately so Drop retries and config is retained if exit stays unconfirmed.
        self.state = ProcessState::StopAttempted;
        // Close stdin first so FREEFALL_EXIT_WITH_APP=1 triggers orderly exit.
        drop(self.child.stdin.take());
        let graceful_deadline = Instant::now() + graceful;
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) => {
                    self.state = ProcessState::ConfirmedExited;
                    if let Err(pipe_msg) = self.join_readers(force) {
                        eprintln!("jayflow: {pipe_msg}");
                    }
                    return StopOutcome::GracefulExit;
                }
                Ok(None) if Instant::now() >= graceful_deadline => break,
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => {
                    eprintln!("jayflow: try_wait failed before kill (pid {pid}): {e}");
                    break;
                }
            }
        }
        let msg = format!(
            "forced brain kill (pid {pid}) after {} ms without graceful exit",
            graceful.as_millis()
        );
        eprintln!("jayflow: {msg}");
        if let Err(kill_err) = self.child.kill() {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                self.state = ProcessState::ConfirmedExited;
                let _ = self.join_readers(force);
                return StopOutcome::GracefulExit;
            }
            let err_msg = format!("failed to kill brain (pid {pid}): {kill_err}");
            eprintln!("jayflow: {err_msg}");
            return StopOutcome::TimedOut(err_msg);
        }
        let force_deadline = Instant::now() + force;
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) => {
                    self.state = ProcessState::ConfirmedExited;
                    let remaining = force_deadline.saturating_duration_since(Instant::now());
                    if let Err(pipe_msg) = self.join_readers(remaining) {
                        eprintln!("jayflow: {pipe_msg}");
                    }
                    return StopOutcome::ForcedKill(msg);
                }
                Ok(None) if Instant::now() >= force_deadline => {
                    let timeout_msg = format!(
                        "brain (pid {pid}) did not stop within {} s after forced kill",
                        force.as_secs()
                    );
                    eprintln!("jayflow: {timeout_msg}");
                    return StopOutcome::TimedOut(timeout_msg);
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => {
                    let err_msg = format!("try_wait failed after kill (pid {pid}): {e}");
                    eprintln!("jayflow: {err_msg}");
                    return StopOutcome::TimedOut(err_msg);
                }
            }
        }
    }

    fn join_readers(&mut self, timeout: Duration) -> Result<(), String> {
        let readers = std::mem::take(&mut self.readers);
        if readers.is_empty() {
            return Ok(());
        }
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            for reader in readers {
                let _ = reader.join();
            }
            let _ = tx.send(());
        });
        rx.recv_timeout(timeout).map_err(|_| {
            format!(
                "brain output pipe remained open {} s after exit",
                timeout.as_secs()
            )
        })
    }

    fn printed_redacted(&self, secrets: &[&str]) -> String {
        let lines = self.output.lock().unwrap_or_else(|e| e.into_inner());
        if lines.is_empty() {
            return " It printed nothing.".into();
        }
        let mut text = String::from(" Its output:");
        for line in lines.iter() {
            text.push_str("\nbrain: ");
            text.push_str(&redact_secrets(line, secrets));
        }
        text
    }
}

#[cfg(any(windows, test))]
impl BrainProcess for OwnedBrain {
    fn is_reusable(&mut self) -> bool {
        if self.state != ProcessState::Running {
            return false;
        }
        match self.child.try_wait() {
            Ok(None) => true,
            Ok(Some(_)) => {
                self.state = ProcessState::ConfirmedExited;
                false
            }
            Err(_) => false,
        }
    }

    fn notes(&self) -> Vec<String> {
        let lines = self.output.lock().unwrap_or_else(|e| e.into_inner());
        lines
            .iter()
            .filter(|l| l.starts_with("note:"))
            .cloned()
            .collect()
    }

    fn stop(&mut self) -> StopOutcome {
        self.stop_with_timeouts(GRACEFUL_STOP_WAIT, FORCE_STOP_WAIT)
    }
}

#[cfg(any(windows, test))]
impl Drop for OwnedBrain {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(any(windows, test))]
fn read_lines_with_port(
    stream: impl Read + Send + 'static,
    output: Arc<Mutex<Vec<String>>>,
    mut port_tx: Option<mpsc::Sender<u16>>,
) -> JoinHandle<()> {
    std::thread::spawn(move || {
        let mut reader = BufReader::new(stream);
        let mut buf = Vec::new();
        while matches!(reader.read_until(b'\n', &mut buf), Ok(n) if n > 0) {
            let line = String::from_utf8_lossy(&buf).trim_end().to_string();
            buf.clear();
            let parsed_port = port_tx.as_ref().and_then(|_| parse_port_line(&line));
            {
                let mut lines = output.lock().unwrap_or_else(|e| e.into_inner());
                lines.push(line);
                if lines.len() > KEEP_LINES {
                    lines.remove(0);
                }
            }
            // Send the port only after recording earlier startup lines so notes() is populated.
            if let Some(port) = parsed_port {
                if let Some(tx) = port_tx.take() {
                    let _ = tx.send(port);
                }
            }
        }
    })
}

#[cfg(any(windows, test))]
fn describe(status: ExitStatus) -> String {
    match status.code() {
        Some(code) => format!("exit code {code}"),
        None => "stopped by a signal".into(),
    }
}

#[cfg(any(windows, test))]
struct WarmInner<P: BrainProcess> {
    process: Option<P>,
    config: Option<TempConfigFile>,
    stop_attempted: bool,
}

/// Shared handle to a single warm brain instance.
/// Task workers hold a `BrainLease<P>` without holding the pool mutex.
#[cfg(any(windows, test))]
pub struct WarmBrain<P: BrainProcess> {
    pub addr: SocketAddr,
    pub token: String,
    pub fingerprint: BrainFingerprint,
    inner: Mutex<WarmInner<P>>,
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> WarmBrain<P> {
    fn new(
        process: P,
        addr: SocketAddr,
        token: String,
        fingerprint: BrainFingerprint,
        config: TempConfigFile,
    ) -> Self {
        Self {
            addr,
            token,
            fingerprint,
            inner: Mutex::new(WarmInner {
                process: Some(process),
                config: Some(config),
                stop_attempted: false,
            }),
        }
    }

    /// Quarantines a process whose startup stop did not confirm exit. It is
    /// never reusable, keeps `config` alive until exit is confirmed, and
    /// blocks replacement acquires until a retry confirms exit.
    fn quarantined(process: P, config: TempConfigFile, fingerprint: BrainFingerprint) -> Self {
        Self {
            addr: SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0),
            token: String::new(),
            fingerprint,
            inner: Mutex::new(WarmInner {
                process: Some(process),
                config: Some(config),
                stop_attempted: true,
            }),
        }
    }

    pub fn is_reusable(&self) -> bool {
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        !inner.stop_attempted
            && inner
                .process
                .as_mut()
                .is_some_and(BrainProcess::is_reusable)
    }

    pub fn notes(&self) -> Vec<String> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .process
            .as_ref()
            .map(BrainProcess::notes)
            .unwrap_or_default()
    }

    /// Deliberately stops the child process first, and deletes the temp config
    /// only after exit is confirmed. If stop times out or fails, both the
    /// process handle and config remain intact so a later stop/Drop can retry.
    pub fn stop(&self) -> StopOutcome {
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        inner.stop_attempted = true;
        let outcome = match inner.process.as_mut() {
            Some(process) => process.stop(),
            None => StopOutcome::AlreadyStopped,
        };
        if outcome.confirmed_exited() {
            inner.process = None;
            if let Some(config) = inner.config.take() {
                config.remove();
            }
        }
        outcome
    }
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> Drop for WarmBrain<P> {
    fn drop(&mut self) {
        let outcome = self.stop();
        if !outcome.confirmed_exited() {
            let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(config) = inner.config.take() {
                config.retain_unresolved();
            }
        }
    }
}

/// Exclusive one-session lease on the warm brain. Released automatically when
/// dropped; if the brain exited or failed to stay reusable, the lease evicts
/// it from the pool on drop (stopping it outside the pool mutex).
#[cfg(any(windows, test))]
pub struct BrainLease<P: BrainProcess> {
    pool: Arc<BrainPool<P>>,
    brain: Arc<WarmBrain<P>>,
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> BrainLease<P> {
    #[cfg_attr(not(windows), allow(dead_code))]
    pub fn addr(&self) -> SocketAddr {
        self.brain.addr
    }

    #[cfg_attr(not(windows), allow(dead_code))]
    pub fn token(&self) -> &str {
        &self.brain.token
    }

    pub fn notes(&self) -> Vec<String> {
        self.brain.notes()
    }
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> Drop for BrainLease<P> {
    fn drop(&mut self) {
        let reusable = self.brain.is_reusable();
        let evicted = {
            let mut state = self.pool.state.lock().unwrap_or_else(|e| e.into_inner());
            state.active_lease = false;
            if !reusable
                && state
                    .current
                    .as_ref()
                    .is_some_and(|cur| Arc::ptr_eq(cur, &self.brain))
            {
                state.current.take()
            } else {
                None
            }
        };
        if let Some(brain) = evicted {
            let _ = brain.stop();
        }
    }
}

#[cfg(any(windows, test))]
pub enum AcquireResult<P: BrainProcess> {
    Reused(BrainLease<P>),
    Started(BrainLease<P>),
}

#[cfg(any(windows, test))]
struct PoolState<P: BrainProcess> {
    current: Option<Arc<WarmBrain<P>>>,
    active_lease: bool,
}

#[cfg(any(windows, test))]
struct LeaseGuard<'a, P: BrainProcess> {
    pool: &'a BrainPool<P>,
    armed: bool,
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> LeaseGuard<'_, P> {
    fn disarm(&mut self) {
        self.armed = false;
    }
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> Drop for LeaseGuard<'_, P> {
    fn drop(&mut self) {
        if self.armed {
            let mut state = self.pool.state.lock().unwrap_or_else(|e| e.into_inner());
            state.active_lease = false;
        }
    }
}

/// Manages at most one warm brain with a strict one-session lease while
/// keeping mutex critical sections tiny.
#[cfg(any(windows, test))]
pub struct BrainPool<P: BrainProcess> {
    state: Mutex<PoolState<P>>,
    shutting_down: AtomicBool,
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> Default for BrainPool<P> {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> BrainPool<P> {
    pub const fn new() -> Self {
        Self {
            state: Mutex::new(PoolState {
                current: None,
                active_lease: false,
            }),
            shutting_down: AtomicBool::new(false),
        }
    }

    pub fn is_shutting_down(&self) -> bool {
        self.shutting_down.load(Ordering::SeqCst)
    }

    pub fn acquire<F>(
        self: &Arc<Self>,
        fingerprint: BrainFingerprint,
        cancel: &AtomicBool,
        start: F,
    ) -> Result<AcquireResult<P>, String>
    where
        F: FnOnce(
            &AtomicBool,
            &AtomicBool,
        ) -> Result<(P, SocketAddr, String, TempConfigFile), StartFailure<P>>,
    {
        if self.is_shutting_down() {
            return Err("App is shutting down.".into());
        }
        let stale = {
            let mut state = self
                .state
                .lock()
                .map_err(|_| "AI runtime lock unavailable")?;
            if self.is_shutting_down() {
                return Err("App is shutting down.".into());
            }
            if state.active_lease {
                return Err(
                    "Another AI task is already active; wait for it to finish or stop it first."
                        .into(),
                );
            }
            state.active_lease = true;
            if let Some(existing) = state.current.as_ref() {
                if existing.fingerprint == fingerprint && existing.is_reusable() {
                    return Ok(AcquireResult::Reused(BrainLease {
                        pool: Arc::clone(self),
                        brain: Arc::clone(existing),
                    }));
                }
            }
            state.current.take()
        };
        let mut lease_guard = LeaseGuard {
            pool: self,
            armed: true,
        };
        if let Some(old) = stale {
            let outcome = old.stop();
            if !outcome.confirmed_exited() {
                // Keep the unconfirmed brain registered so shutdown can retry
                // stopping it; refuse to spawn a second brain alongside it.
                let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
                state.current = Some(old);
                return Err(
                    "Previous local brain did not confirm exit; refusing to start a replacement."
                        .into(),
                );
            }
        }
        if cancel.load(Ordering::SeqCst) || self.is_shutting_down() {
            return Err("Stopped before starting local brain.".into());
        }
        let (process, addr, token, config) = match start(cancel, &self.shutting_down) {
            Ok(started) => started,
            Err(StartFailure::Clean(msg)) => return Err(msg),
            Err(StartFailure::UnconfirmedStop {
                message,
                process,
                config,
            }) => {
                // Keep the child handle and config quarantined in the pool so
                // subsequent acquires cannot spawn another brain until exit is confirmed.
                let quarantined = Arc::new(WarmBrain::quarantined(process, config, fingerprint));
                let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
                state.current = Some(quarantined);
                return Err(message);
            }
        };
        let candidate = Arc::new(WarmBrain::new(process, addr, token, fingerprint, config));
        if cancel.load(Ordering::SeqCst) || self.is_shutting_down() {
            let outcome = candidate.stop();
            if !outcome.confirmed_exited() {
                let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
                state.current = Some(candidate);
                return Err(
                    "Stopped before local brain became ready and exit was not confirmed (quarantined; session config retained)."
                        .into(),
                );
            }
            return Err("Stopped before local brain became ready.".into());
        }
        {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if self.is_shutting_down() {
                drop(state);
                let outcome = candidate.stop();
                if !outcome.confirmed_exited() {
                    let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
                    state.current = Some(candidate);
                    return Err(
                        "App is shutting down and brain exit was not confirmed (quarantined; session config retained)."
                            .into(),
                    );
                }
                return Err("App is shutting down.".into());
            }
            state.current = Some(Arc::clone(&candidate));
        }
        lease_guard.disarm();
        Ok(AcquireResult::Started(BrainLease {
            pool: Arc::clone(self),
            brain: candidate,
        }))
    }

    pub fn begin_shutdown(&self) {
        self.shutting_down.store(true, Ordering::SeqCst);
    }

    /// Deliberately takes and stops the active warm brain using a blocking
    /// mutex lock (never `try_lock`). Stops the process even if a timed-out
    /// worker still retains a `BrainLease<P>`. If exit is not confirmed, the
    /// handle stays registered so a later call can retry stopping it.
    pub fn shutdown_only(&self) -> Option<StopOutcome> {
        self.begin_shutdown();
        let brain = {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            state.current.take()
        }?;
        let outcome = brain.stop();
        if !outcome.confirmed_exited() {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if state.current.is_none() {
                state.current = Some(brain);
            }
        }
        Some(outcome)
    }
}

struct TrackerState {
    next_id: u64,
    active: Vec<(u64, Arc<AtomicBool>)>,
}

/// Tracks active session worker threads so shutdown can cancel and join-wait
/// within a bounded deadline without holding the brain pool lock.
pub struct WorkerTracker {
    state: Mutex<TrackerState>,
    idle: Condvar,
}

impl Default for WorkerTracker {
    fn default() -> Self {
        Self::new()
    }
}

impl WorkerTracker {
    pub const fn new() -> Self {
        Self {
            state: Mutex::new(TrackerState {
                next_id: 1,
                active: Vec::new(),
            }),
            idle: Condvar::new(),
        }
    }

    pub fn register(self: &Arc<Self>, cancel: Arc<AtomicBool>) -> WorkerGuard {
        let id = {
            let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let id = state.next_id;
            state.next_id += 1;
            state.active.push((id, cancel));
            id
        };
        WorkerGuard {
            tracker: Arc::clone(self),
            id,
        }
    }

    pub fn cancel_all(&self) {
        let flags: Vec<Arc<AtomicBool>> = {
            let state = self.state.lock().unwrap_or_else(|e| e.into_inner());
            state
                .active
                .iter()
                .map(|(_, flag)| Arc::clone(flag))
                .collect()
        };
        for flag in flags {
            flag.store(true, Ordering::SeqCst);
        }
    }

    /// Waits until no workers remain active or `timeout` elapses.
    /// Returns the number of workers still active when returning.
    pub fn wait_idle(&self, timeout: Duration) -> usize {
        let deadline = Instant::now() + timeout;
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        while !state.active.is_empty() {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            let (next, _) = self
                .idle
                .wait_timeout(state, remaining)
                .unwrap_or_else(|e| e.into_inner());
            state = next;
        }
        state.active.len()
    }

    #[cfg(test)]
    pub fn active_count(&self) -> usize {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .active
            .len()
    }
}

pub struct WorkerGuard {
    tracker: Arc<WorkerTracker>,
    id: u64,
}

impl Drop for WorkerGuard {
    fn drop(&mut self) {
        let mut state = self.tracker.state.lock().unwrap_or_else(|e| e.into_inner());
        state.active.retain(|(id, _)| *id != self.id);
        if state.active.is_empty() {
            self.tracker.idle.notify_all();
        }
    }
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ShutdownReport {
    pub remaining_workers: usize,
    pub stop_outcome: Option<StopOutcome>,
}

/// Performs orderly shutdown: reject new brains, cancel active workers, wait
/// up to `worker_timeout`, log if workers remain, then stop the warm brain.
#[cfg(any(windows, test))]
pub fn orderly_shutdown<P: BrainProcess>(
    tracker: &WorkerTracker,
    pool: &BrainPool<P>,
    worker_timeout: Duration,
) -> ShutdownReport {
    pool.begin_shutdown();
    tracker.cancel_all();
    let remaining_workers = tracker.wait_idle(worker_timeout);
    if remaining_workers > 0 {
        eprintln!(
            "jayflow: {remaining_workers} worker(s) did not stop within {} ms; stopping brain directly",
            worker_timeout.as_millis()
        );
    }
    let stop_outcome = pool.shutdown_only();
    ShutdownReport {
        remaining_workers,
        stop_outcome,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;
    use std::sync::atomic::AtomicUsize;

    struct FakeBrain {
        alive: Arc<AtomicBool>,
        stop_calls: Arc<AtomicUsize>,
        stop_events: Arc<Mutex<Vec<String>>>,
        label: String,
        config_path: PathBuf,
        notes: Vec<String>,
        outcomes: VecDeque<StopOutcome>,
        default_outcome: StopOutcome,
    }

    impl FakeBrain {
        fn new(
            alive: Arc<AtomicBool>,
            stop_calls: Arc<AtomicUsize>,
            stop_events: Arc<Mutex<Vec<String>>>,
            label: &str,
            config_path: PathBuf,
            notes: Vec<String>,
            default_outcome: StopOutcome,
        ) -> Self {
            Self {
                alive,
                stop_calls,
                stop_events,
                label: label.into(),
                config_path,
                notes,
                outcomes: VecDeque::new(),
                default_outcome,
            }
        }
    }

    impl BrainProcess for FakeBrain {
        fn is_reusable(&mut self) -> bool {
            self.alive.load(Ordering::SeqCst)
        }

        fn notes(&self) -> Vec<String> {
            self.notes.clone()
        }

        fn stop(&mut self) -> StopOutcome {
            self.stop_calls.fetch_add(1, Ordering::SeqCst);
            let outcome = self
                .outcomes
                .pop_front()
                .unwrap_or_else(|| self.default_outcome.clone());
            if outcome.confirmed_exited() {
                self.alive.store(false, Ordering::SeqCst);
            }
            let existed = self.config_path.exists();
            self.stop_events
                .lock()
                .unwrap()
                .push(format!("{}:config_existed={existed}", self.label));
            outcome
        }
    }

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "jayflow-brain-pool-{name}-{}",
            owner::random_hex().unwrap()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn salted_fingerprint_is_key_sensitive_and_not_unsalted() {
        let py = Path::new("/tmp/python");
        let a1 = fingerprint_with_salt(
            "salt-a",
            "gemini",
            "gemini-3.5-flash-lite",
            "",
            "",
            py,
            "secret-key",
        );
        let a2 = fingerprint_with_salt(
            "salt-a",
            "gemini",
            "gemini-3.5-flash-lite",
            "",
            "",
            py,
            "secret-key",
        );
        let b = fingerprint_with_salt(
            "salt-b",
            "gemini",
            "gemini-3.5-flash-lite",
            "",
            "",
            py,
            "secret-key",
        );
        let other_key = fingerprint_with_salt(
            "salt-a",
            "gemini",
            "gemini-3.5-flash-lite",
            "",
            "",
            py,
            "other-key",
        );
        let other_model =
            fingerprint_with_salt("salt-a", "gemini", "other-model", "", "", py, "secret-key");
        let unsalted = owner::sha256_hex(b"secret-key");
        assert_eq!(a1, a2);
        assert_ne!(a1, b);
        assert_ne!(a1, other_key);
        assert_ne!(a1, other_model);
        assert_ne!(a1.0, unsalted);
        assert!(!a1.0.contains("secret-key"));
    }

    #[test]
    fn redact_secrets_scrubs_configured_and_env_keys() {
        let input = "auth failed for short-key and env-key-longer-value; repeat short-key";
        let scrubbed = redact_secrets(input, &["", "short-key", "env-key-longer-value", "key"]);
        assert!(!scrubbed.contains("short-key"));
        assert!(!scrubbed.contains("env-key-longer-value"));
        assert!(scrubbed.contains("[redacted]"));
        assert_eq!(redact_secrets("unchanged", &["", ""]), "unchanged");
    }

    #[test]
    fn parse_port_line_accepts_valid_and_rejects_invalid() {
        assert_eq!(parse_port_line("JAYFLOW_BRAIN_PORT 54321"), Some(54321));
        assert_eq!(parse_port_line("JAYFLOW_BRAIN_PORT 8765\r\n"), Some(8765));
        assert_eq!(parse_port_line("JAYFLOW_BRAIN_PORT 0"), None);
        assert_eq!(parse_port_line("JAYFLOW_BRAIN_PORT 70000"), None);
        assert_eq!(parse_port_line("JAYFLOW_BRAIN_PORT abc"), None);
        assert_eq!(parse_port_line("note: JAYFLOW_BRAIN_PORT 1234"), None);
        assert_eq!(parse_port_line(""), None);
    }

    #[test]
    fn pool_select_reuse_and_replace_keeps_temp_config_until_replaced() {
        let dir = temp_dir("reuse-replace");
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let events = Arc::new(Mutex::new(Vec::new()));
        let stop_calls_1 = Arc::new(AtomicUsize::new(0));
        let stop_calls_2 = Arc::new(AtomicUsize::new(0));
        let cancel = AtomicBool::new(false);
        let fp1 = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");
        let fp2 = fingerprint_with_salt("s", "openai", "m2", "", "", Path::new("py"), "k2");

        let (cfg1, cfg1_path) = TempConfigFile::create(&dir).unwrap();
        let events1 = events.clone();
        let stops1 = stop_calls_1.clone();
        let l1 = match pool
            .acquire(fp1.clone(), &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        stops1,
                        events1,
                        "b1",
                        cfg1_path.clone(),
                        vec!["note: ready".into()],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40001)),
                    "tok1".into(),
                    cfg1,
                ))
            })
            .unwrap()
        {
            AcquireResult::Started(lease) => lease,
            AcquireResult::Reused(_) => panic!("expected Started"),
        };
        assert!(cfg1_path.exists(), "config must live while warm brain runs");
        assert_eq!(l1.notes(), vec!["note: ready"]);
        let l1_addr = l1.addr();
        drop(l1);

        // Same fingerprint reuses the running brain without restart or config deletion.
        let l1_again = match pool
            .acquire(fp1, &cancel, |_, _| panic!("must reuse warm brain"))
            .unwrap()
        {
            AcquireResult::Reused(lease) => lease,
            AcquireResult::Started(_) => panic!("expected Reused"),
        };
        assert_eq!(l1_again.addr(), l1_addr);
        assert!(cfg1_path.exists());
        assert_eq!(stop_calls_1.load(Ordering::SeqCst), 0);
        drop(l1_again);

        // Switching provider/model replaces the brain and removes the old config only after stop.
        let (cfg2, cfg2_path) = TempConfigFile::create(&dir).unwrap();
        let events2 = events.clone();
        let stops2 = stop_calls_2.clone();
        let l2 = match pool
            .acquire(fp2, &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        stops2,
                        events2,
                        "b2",
                        cfg2_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40002)),
                    "tok2".into(),
                    cfg2,
                ))
            })
            .unwrap()
        {
            AcquireResult::Started(lease) => lease,
            AcquireResult::Reused(_) => panic!("expected Started"),
        };
        assert_eq!(stop_calls_1.load(Ordering::SeqCst), 1);
        assert!(!cfg1_path.exists(), "old config removed on replacement");
        assert!(
            cfg2_path.exists(),
            "new config alive while replacement runs"
        );
        assert_eq!(
            *events.lock().unwrap(),
            vec!["b1:config_existed=true".to_string()]
        );
        drop(l2);

        assert_eq!(pool.shutdown_only(), Some(StopOutcome::GracefulExit));
        assert_eq!(stop_calls_2.load(Ordering::SeqCst), 1);
        assert!(!cfg2_path.exists(), "config removed on shutdown");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn concurrent_acquire_rejected_without_stopping_active_lease() {
        let dir = temp_dir("concurrent-lease");
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let cancel = AtomicBool::new(false);
        let fp_a = fingerprint_with_salt("s", "gemini", "a", "", "", Path::new("py"), "ka");
        let fp_b = fingerprint_with_salt("s", "openai", "b", "", "", Path::new("py"), "kb");

        let (cfg_a, cfg_a_path) = TempConfigFile::create(&dir).unwrap();
        let stops_a = stop_calls.clone();
        let lease_a = match pool
            .acquire(fp_a.clone(), &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        stops_a,
                        Arc::new(Mutex::new(vec![])),
                        "a",
                        cfg_a_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40051)),
                    "ta".into(),
                    cfg_a,
                ))
            })
            .unwrap()
        {
            AcquireResult::Started(l) => l,
            AcquireResult::Reused(_) => panic!("expected Started"),
        };

        // While lease_a is active, another caller cannot displace or reuse it.
        let p2 = pool.clone();
        let fp_a_clone = fp_a.clone();
        let fp_b_clone = fp_b.clone();
        let (err_same, err_diff) = std::thread::spawn(move || {
            let c = AtomicBool::new(false);
            let r_same = p2.acquire(fp_a_clone, &c, |_, _| panic!("must reject concurrent"));
            let r_diff = p2.acquire(fp_b_clone, &c, |_, _| panic!("must reject concurrent"));
            (r_same.err().unwrap(), r_diff.err().unwrap())
        })
        .join()
        .unwrap();
        assert!(err_same.contains("already active"), "{err_same}");
        assert!(err_diff.contains("already active"), "{err_diff}");
        assert_eq!(stop_calls.load(Ordering::SeqCst), 0);
        assert!(cfg_a_path.exists());

        drop(lease_a);

        // Once lease_a is dropped, replacement succeeds cleanly.
        let (cfg_b, cfg_b_path) = TempConfigFile::create(&dir).unwrap();
        let lease_b = pool
            .acquire(fp_b, &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        Arc::new(AtomicUsize::new(0)),
                        Arc::new(Mutex::new(vec![])),
                        "b",
                        cfg_b_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40052)),
                    "tb".into(),
                    cfg_b,
                ))
            })
            .unwrap();
        assert!(matches!(lease_b, AcquireResult::Started(_)));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert!(!cfg_a_path.exists());
        assert!(cfg_b_path.exists());
        drop(lease_b);
        pool.shutdown_only();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unconfirmed_stop_retains_temp_config_and_retries_until_confirmed() {
        let dir = temp_dir("unconfirmed-stop");
        let (cfg, cfg_path) = TempConfigFile::create(&dir).unwrap();
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let mut proc = FakeBrain::new(
            Arc::new(AtomicBool::new(true)),
            stop_calls.clone(),
            Arc::new(Mutex::new(vec![])),
            "slow",
            cfg_path.clone(),
            vec![],
            StopOutcome::GracefulExit,
        );
        proc.outcomes
            .push_back(StopOutcome::TimedOut("still running".into()));
        proc.outcomes
            .push_back(StopOutcome::ForcedKill("killed on retry".into()));

        let brain = WarmBrain::new(
            proc,
            SocketAddr::from(([127, 0, 0, 1], 40060)),
            "tok".into(),
            fingerprint_with_salt("s", "g", "m", "", "", Path::new("py"), "k"),
            cfg,
        );
        let first = brain.stop();
        assert!(matches!(first, StopOutcome::TimedOut(_)));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert!(
            cfg_path.exists(),
            "temp config must remain while exit is unconfirmed"
        );
        assert!(!brain.is_reusable());

        let second = brain.stop();
        assert!(matches!(second, StopOutcome::ForcedKill(_)));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 2);
        assert!(
            !cfg_path.exists(),
            "temp config deleted after confirmed exit"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn drop_after_unconfirmed_stop_retries_and_retains_config_if_still_unconfirmed() {
        let dir = temp_dir("drop-unresolved");
        let (cfg, cfg_path) = TempConfigFile::create(&dir).unwrap();
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let brain = WarmBrain::new(
            FakeBrain::new(
                Arc::new(AtomicBool::new(true)),
                stop_calls.clone(),
                Arc::new(Mutex::new(vec![])),
                "stuck",
                cfg_path.clone(),
                vec![],
                StopOutcome::TimedOut("stuck".into()),
            ),
            SocketAddr::from(([127, 0, 0, 1], 40061)),
            "tok".into(),
            fingerprint_with_salt("s", "g", "m", "", "", Path::new("py"), "k"),
            cfg,
        );
        assert!(matches!(brain.stop(), StopOutcome::TimedOut(_)));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert!(cfg_path.exists());
        drop(brain);
        assert_eq!(stop_calls.load(Ordering::SeqCst), 2);
        assert!(
            cfg_path.exists(),
            "Drop must not delete temp config if exit remained unconfirmed"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn pool_evicts_exited_brain_and_starts_fresh() {
        let dir = temp_dir("evict-exited");
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");
        let cancel = AtomicBool::new(false);
        let alive1 = Arc::new(AtomicBool::new(true));
        let (cfg1, cfg1_path) = TempConfigFile::create(&dir).unwrap();
        let l1 = match pool
            .acquire(fp.clone(), &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        alive1.clone(),
                        Arc::new(AtomicUsize::new(0)),
                        Arc::new(Mutex::new(vec![])),
                        "b1",
                        cfg1_path.clone(),
                        vec![],
                        StopOutcome::AlreadyStopped,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40011)),
                    "t1".into(),
                    cfg1,
                ))
            })
            .unwrap()
        {
            AcquireResult::Started(l) => l,
            AcquireResult::Reused(_) => panic!("expected Started"),
        };
        alive1.store(false, Ordering::SeqCst);
        // Dropping the lease evicts the dead brain automatically.
        drop(l1);
        assert!(!cfg1_path.exists());

        let (cfg2, cfg2_path) = TempConfigFile::create(&dir).unwrap();
        let l2 = match pool
            .acquire(fp, &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        Arc::new(AtomicUsize::new(0)),
                        Arc::new(Mutex::new(vec![])),
                        "b2",
                        cfg2_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40012)),
                    "t2".into(),
                    cfg2,
                ))
            })
            .unwrap()
        {
            AcquireResult::Started(l) => l,
            AcquireResult::Reused(_) => panic!("expected Started"),
        };
        assert_ne!(l2.addr().port(), 40011);
        assert!(cfg2_path.exists());
        drop(l2);
        pool.shutdown_only();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn pool_lock_is_not_held_during_task_execution_and_orderly_shutdown_stops_brain() {
        let dir = temp_dir("orderly");
        let tracker = Arc::new(WorkerTracker::new());
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let (cfg, cfg_path) = TempConfigFile::create(&dir).unwrap();
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");

        let (ready_tx, ready_rx) = mpsc::channel();
        let t_tracker = tracker.clone();
        let t_pool = pool.clone();
        let t_stops = stop_calls.clone();
        let t_cfg_path = cfg_path.clone();
        let worker = std::thread::spawn(move || {
            let cancel = Arc::new(AtomicBool::new(false));
            let _guard = t_tracker.register(cancel.clone());
            let _lease = t_pool
                .acquire(fp, &cancel, |_, _| {
                    Ok((
                        FakeBrain::new(
                            Arc::new(AtomicBool::new(true)),
                            t_stops,
                            Arc::new(Mutex::new(vec![])),
                            "b1",
                            t_cfg_path,
                            vec![],
                            StopOutcome::GracefulExit,
                        ),
                        SocketAddr::from(([127, 0, 0, 1], 40020)),
                        "t1".into(),
                        cfg,
                    ))
                })
                .unwrap();
            ready_tx.send(()).unwrap();
            while !cancel.load(Ordering::SeqCst) {
                std::thread::sleep(Duration::from_millis(10));
            }
        });

        ready_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(tracker.active_count(), 1);
        let report = orderly_shutdown(&tracker, &pool, Duration::from_secs(2));
        worker.join().unwrap();
        assert_eq!(report.remaining_workers, 0);
        assert_eq!(report.stop_outcome, Some(StopOutcome::GracefulExit));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert!(!cfg_path.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn orderly_shutdown_forces_brain_stop_when_worker_exceeds_timeout() {
        let dir = temp_dir("worker-timeout");
        let tracker = Arc::new(WorkerTracker::new());
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let (cfg, cfg_path) = TempConfigFile::create(&dir).unwrap();
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");

        let (release_tx, release_rx) = mpsc::channel();
        let (ready_tx, ready_rx) = mpsc::channel();
        let t_tracker = tracker.clone();
        let t_pool = pool.clone();
        let t_stops = stop_calls.clone();
        let t_cfg_path = cfg_path.clone();
        let worker = std::thread::spawn(move || {
            let cancel = Arc::new(AtomicBool::new(false));
            let _guard = t_tracker.register(cancel.clone());
            let _lease = t_pool
                .acquire(fp, &cancel, |_, _| {
                    Ok((
                        FakeBrain::new(
                            Arc::new(AtomicBool::new(true)),
                            t_stops,
                            Arc::new(Mutex::new(vec![])),
                            "stuck",
                            t_cfg_path,
                            vec![],
                            StopOutcome::ForcedKill("forced".into()),
                        ),
                        SocketAddr::from(([127, 0, 0, 1], 40021)),
                        "t1".into(),
                        cfg,
                    ))
                })
                .unwrap();
            ready_tx.send(()).unwrap();
            let _ = release_rx.recv_timeout(Duration::from_secs(5));
        });

        ready_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        let report = orderly_shutdown(&tracker, &pool, Duration::from_millis(80));
        assert_eq!(report.remaining_workers, 1);
        assert!(matches!(
            report.stop_outcome,
            Some(StopOutcome::ForcedKill(_))
        ));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert!(!cfg_path.exists());
        let _ = release_tx.send(());
        worker.join().unwrap();
        assert_eq!(tracker.active_count(), 0);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn startup_failure_cleans_up_temp_config_and_does_not_poison_pool() {
        let dir = temp_dir("startup-fail");
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let cancel = AtomicBool::new(false);
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");

        let (cfg_fail, fail_path) = TempConfigFile::create(&dir).unwrap();
        let err = pool.acquire(fp.clone(), &cancel, |_, _| {
            let _owned = cfg_fail;
            Err(StartFailure::Clean("simulated startup failure".into()))
        });
        assert!(err.is_err());
        assert!(
            !fail_path.exists(),
            "temp config cleaned up on startup error"
        );

        let (cfg_ok, ok_path) = TempConfigFile::create(&dir).unwrap();
        let ok = pool
            .acquire(fp, &cancel, |_, _| {
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        Arc::new(AtomicUsize::new(0)),
                        Arc::new(Mutex::new(vec![])),
                        "ok",
                        ok_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40030)),
                    "tok".into(),
                    cfg_ok,
                ))
            })
            .unwrap();
        assert!(matches!(ok, AcquireResult::Started(_)));
        assert!(ok_path.exists());
        drop(ok);
        pool.shutdown_only();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unconfirmed_startup_quarantines_process_and_blocks_subsequent_acquire_until_exit_confirmed()
    {
        let dir = temp_dir("startup-quarantine");
        let pool = Arc::new(BrainPool::<FakeBrain>::new());
        let cancel = AtomicBool::new(false);
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");

        let alive = Arc::new(AtomicBool::new(true));
        let stop_calls = Arc::new(AtomicUsize::new(0));
        let (cfg_bad, bad_path) = TempConfigFile::create(&dir).unwrap();
        let mut bad = FakeBrain::new(
            alive,
            stop_calls.clone(),
            Arc::new(Mutex::new(vec![])),
            "stuck-startup",
            bad_path.clone(),
            vec![],
            StopOutcome::GracefulExit,
        );
        bad.outcomes
            .push_back(StopOutcome::TimedOut("still alive on retry".into()));
        bad.outcomes.push_back(StopOutcome::GracefulExit);

        let err1 = pool
            .acquire(fp.clone(), &cancel, |_, _| {
                Err(StartFailure::UnconfirmedStop {
                    message: "startup timed out and exit was not confirmed".into(),
                    process: bad,
                    config: cfg_bad,
                })
            })
            .err()
            .expect("unconfirmed startup must fail");
        assert!(err1.contains("not confirmed"));
        assert!(
            bad_path.exists(),
            "quarantined config must remain until exit is confirmed"
        );

        let spawns = AtomicUsize::new(0);
        let err2 = pool
            .acquire(fp.clone(), &cancel, |_, _| {
                spawns.fetch_add(1, Ordering::SeqCst);
                panic!("must not spawn while quarantined brain exit is unconfirmed")
            })
            .err()
            .expect("second acquire must fail while quarantined");
        assert!(err2.contains("refusing to start a replacement"));
        assert_eq!(stop_calls.load(Ordering::SeqCst), 1);
        assert_eq!(spawns.load(Ordering::SeqCst), 0);
        assert!(bad_path.exists());

        // Third acquire retries stop, confirms exit, deletes old config, and spawns replacement.
        let (cfg_new, new_path) = TempConfigFile::create(&dir).unwrap();
        let lease = pool
            .acquire(fp, &cancel, |_, _| {
                spawns.fetch_add(1, Ordering::SeqCst);
                Ok((
                    FakeBrain::new(
                        Arc::new(AtomicBool::new(true)),
                        Arc::new(AtomicUsize::new(0)),
                        Arc::new(Mutex::new(vec![])),
                        "replacement",
                        new_path.clone(),
                        vec![],
                        StopOutcome::GracefulExit,
                    ),
                    SocketAddr::from(([127, 0, 0, 1], 40031)),
                    "tok2".into(),
                    cfg_new,
                ))
            })
            .expect("third acquire succeeds after exit confirmed");
        assert_eq!(stop_calls.load(Ordering::SeqCst), 2);
        assert_eq!(spawns.load(Ordering::SeqCst), 1);
        assert!(!bad_path.exists(), "old config removed once exit confirmed");
        assert!(new_path.exists());
        drop(lease);
        pool.shutdown_only();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn build_brain_command_strips_freefall_env_and_uses_port_zero_bootstrap() {
        let cmd = build_brain_command(&BrainCommandArgs {
            python: Path::new("python.exe"),
            config: Path::new("session.toml"),
            token: "tok123",
            data_dir: Path::new("data"),
            provider_spec: "gemini:gemini-3.5-flash-lite",
            decider_spec: "local",
            key_env: Some("GEMINI_API_KEY"),
            key: "fixture-key",
            base_url_env: Some("FREEFALL_OLLAMA_BASE_URL"),
            base_url: "http://127.0.0.1:11434/v1",
        });
        let args: Vec<_> = cmd
            .get_args()
            .map(|a| a.to_string_lossy().into_owned())
            .collect();
        assert_eq!(&args[..3], ["-I", "-B", "-c"]);
        assert_eq!(args[3], EPHEMERAL_BRAIN_SCRIPT);
        assert_eq!(args[4], "--only-named-hosted");
        assert!(args.windows(2).any(|w| w == ["--config", "session.toml"]));
        assert!(
            args.windows(2)
                .any(|w| w == ["--provider", "gemini:gemini-3.5-flash-lite"])
        );
        assert!(args.windows(2).any(|w| w == ["--decider", "local"]));
        assert!(!args.contains(&"--port".to_string()));
        assert!(!args.contains(&"--".to_string()));

        let envs: Vec<_> = cmd.get_envs().collect();
        assert!(envs.contains(&("FREEFALL_OWNER_TOKEN".as_ref(), Some("tok123".as_ref()))));
        assert!(envs.contains(&("FREEFALL_EXIT_WITH_APP".as_ref(), Some("1".as_ref()))));
        assert!(envs.contains(&("GEMINI_API_KEY".as_ref(), Some("fixture-key".as_ref()))));
        assert!(envs.contains(&(
            "FREEFALL_OLLAMA_BASE_URL".as_ref(),
            Some("http://127.0.0.1:11434/v1".as_ref())
        )));
    }

    #[cfg(unix)]
    #[test]
    fn ephemeral_brain_script_is_valid_python_syntax() {
        let status = Command::new("python3")
            .args([
                "-c",
                "import sys; compile(sys.stdin.read(), 'ephemeral_brain.py', 'exec')",
            ])
            .stdin(Stdio::piped())
            .spawn()
            .and_then(|mut child| {
                child
                    .stdin
                    .as_mut()
                    .unwrap()
                    .write_all(EPHEMERAL_BRAIN_SCRIPT.as_bytes())?;
                child.wait()
            })
            .expect("python3 syntax check");
        assert!(
            status.success(),
            "EPHEMERAL_BRAIN_SCRIPT failed syntax check"
        );
    }

    #[cfg(unix)]
    #[test]
    fn startup_error_redacts_synthetic_secret_in_brain_output() {
        let secret = "synthetic-api-key-9f8e7d";
        let mut cmd = Command::new("python3");
        cmd.args([
            "-c",
            "import sys; print('boom key=synthetic-api-key-9f8e7d', file=sys.stderr, flush=True); sys.exit(1)",
        ]);
        let cancel = AtomicBool::new(false);
        let shutting_down = AtomicBool::new(false);
        let err = OwnedBrain::start_ephemeral(
            cmd,
            Duration::from_secs(10),
            &cancel,
            &shutting_down,
            &[secret],
        )
        .err()
        .expect("startup should fail");
        assert!(
            err.contains("[redacted]"),
            "expected redacted marker in: {err}"
        );
        assert!(!err.contains(secret), "secret leaked in error: {err}");
    }

    #[cfg(unix)]
    #[test]
    fn startup_cancel_with_unconfirmed_stop_retains_temp_config_across_error_propagation() {
        let dir = temp_dir("startup-unconfirmed");
        let (config, config_path) = TempConfigFile::create(&dir).unwrap();
        let secret = "synthetic-secret-xyz";
        let mut cmd = Command::new("python3");
        cmd.args(["-c", "import time; time.sleep(30)"]);
        let cancel = AtomicBool::new(true);
        let shutting_down = AtomicBool::new(false);
        let err = OwnedBrain::start_ephemeral_inner(
            cmd,
            Some(config),
            Duration::from_secs(5),
            &cancel,
            &shutting_down,
            &[secret],
            |_| StopOutcome::TimedOut(format!("simulated unconfirmed stop {secret}")),
        )
        .err()
        .expect("cancel should fail");
        let (message, process, retained_config) = match err {
            StartFailure::UnconfirmedStop {
                message,
                process,
                config,
            } => (message, process, config),
            StartFailure::Clean(msg) => panic!("expected UnconfirmedStop, got Clean({msg})"),
        };
        assert!(
            message.contains("quarantined; session config retained"),
            "expected quarantine notice in: {message}"
        );
        assert!(
            message.contains("[redacted]"),
            "expected redaction in: {message}"
        );
        assert!(
            !message.contains(secret),
            "secret leaked in error: {message}"
        );
        assert!(
            config_path.exists(),
            "session config must be retained when startup stop is unconfirmed"
        );
        // Dropping the returned process cleanly stops the sleeping test child;
        // retain_unresolved ensures config stays until explicitly removed below.
        drop(process);
        assert!(config_path.exists());
        retained_config.remove();
        assert!(!config_path.exists());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn startup_timeout_with_unconfirmed_stop_avoids_stopped_claim_and_quarantines() {
        let dir = temp_dir("startup-timeout-unconfirmed");
        let (config, config_path) = TempConfigFile::create(&dir).unwrap();
        let secret = "synthetic-timeout-secret";
        let mut cmd = Command::new("python3");
        cmd.args(["-c", "import time; time.sleep(30)"]);
        let cancel = AtomicBool::new(false);
        let shutting_down = AtomicBool::new(false);
        let err = OwnedBrain::start_ephemeral_inner(
            cmd,
            Some(config),
            Duration::from_millis(80),
            &cancel,
            &shutting_down,
            &[secret],
            |_| StopOutcome::TimedOut(format!("timeout stop unresolved {secret}")),
        )
        .err()
        .expect("timeout should fail");
        assert!(
            !err.message().contains("so it was stopped"),
            "must not claim process was stopped when exit is unconfirmed: {}",
            err.message()
        );
        assert!(err.message().contains("[redacted]"));
        assert!(!err.message().contains(secret));
        let (process, retained_config) = match err {
            StartFailure::UnconfirmedStop {
                process, config, ..
            } => (process, config),
            StartFailure::Clean(msg) => panic!("expected UnconfirmedStop, got Clean({msg})"),
        };
        assert!(config_path.exists());
        let pool = Arc::new(BrainPool::<OwnedBrain>::new());
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");
        let _ = pool.acquire(fp.clone(), &cancel, |_, _| {
            Err(StartFailure::UnconfirmedStop {
                message: "quarantined".into(),
                process,
                config: retained_config,
            })
        });
        assert!(config_path.exists());
        let report = pool.shutdown_only();
        assert!(matches!(report, Some(StopOutcome::ForcedKill(_))));
        assert!(!config_path.exists());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn startup_cancel_with_confirmed_stop_removes_temp_config() {
        let dir = temp_dir("startup-confirmed");
        let (config, config_path) = TempConfigFile::create(&dir).unwrap();
        let mut cmd = Command::new("python3");
        cmd.args(["-c", "import time; time.sleep(30)"]);
        let cancel = AtomicBool::new(true);
        let shutting_down = AtomicBool::new(false);
        let err = OwnedBrain::start_ephemeral_with_config(
            cmd,
            config,
            Duration::from_secs(5),
            &cancel,
            &shutting_down,
            &[],
        )
        .err()
        .expect("cancel should fail");
        assert!(matches!(err, StartFailure::Clean(_)));
        assert!(
            err.message()
                .contains("Stopped before local brain became ready")
        );
        assert!(
            !config_path.exists(),
            "session config must be removed after confirmed exit"
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn startup_spawn_failure_removes_temp_config() {
        let dir = temp_dir("startup-spawn-fail");
        let (config, config_path) = TempConfigFile::create(&dir).unwrap();
        let cmd = Command::new("definitely-missing-jayflow-python-binary");
        let cancel = AtomicBool::new(false);
        let shutting_down = AtomicBool::new(false);
        let err = OwnedBrain::start_ephemeral_with_config(
            cmd,
            config,
            Duration::from_secs(1),
            &cancel,
            &shutting_down,
            &[],
        )
        .err()
        .expect("missing executable should fail");
        assert!(matches!(err, StartFailure::Clean(_)));
        assert!(err.message().contains("cannot start the local brain"));
        assert!(
            !config_path.exists(),
            "session config must be removed when spawn never started a child"
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn owned_brain_binds_ephemeral_port_zero_and_exits_gracefully_on_stdin_close() {
        let script = r#"
import socket, sys, time
print("note: startup test note", flush=True)
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen(4)
port = s.getsockname()[1]
print(f"JAYFLOW_BRAIN_PORT {port}", flush=True)
sys.stdin.buffer.read()
s.close()
"#;
        let mut cmd = Command::new("python3");
        cmd.args(["-u", "-c", script]);
        let cancel = AtomicBool::new(false);
        let shutting_down = AtomicBool::new(false);
        let (mut brain, addr) =
            OwnedBrain::start_ephemeral(cmd, Duration::from_secs(10), &cancel, &shutting_down, &[])
                .unwrap();
        assert_ne!(addr.port(), 0);
        assert_eq!(brain.notes(), vec!["note: startup test note"]);
        assert!(brain.is_reusable());
        let outcome = brain.stop_with_timeouts(Duration::from_secs(2), Duration::from_secs(2));
        assert_eq!(outcome, StopOutcome::GracefulExit);
        assert!(TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn owned_brain_forces_kill_when_stdin_close_is_ignored() {
        let script = r#"
import socket, time
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen(4)
print(f"JAYFLOW_BRAIN_PORT {s.getsockname()[1]}", flush=True)
time.sleep(30)
"#;
        let mut cmd = Command::new("python3");
        cmd.args(["-u", "-c", script]);
        let cancel = AtomicBool::new(false);
        let shutting_down = AtomicBool::new(false);
        let (mut brain, addr) =
            OwnedBrain::start_ephemeral(cmd, Duration::from_secs(10), &cancel, &shutting_down, &[])
                .unwrap();
        let outcome = brain.stop_with_timeouts(Duration::from_millis(120), Duration::from_secs(3));
        assert!(
            matches!(outcome, StopOutcome::ForcedKill(_)),
            "expected ForcedKill, got {outcome:?}"
        );
        assert!(TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_err());
    }

    fn verify_owner_session(addr: SocketAddr, owner_token: Option<&str>) -> Result<(), String> {
        use freefall_client_core::{Client, ClientConfig, fakes, transport::WsTransport};
        let mut cfg = ClientConfig::new("jayflow-brain-smoke");
        cfg.owner_token = owner_token.map(str::to_string);
        let transport = WsTransport::connect(&owner::url(addr), Duration::from_secs(5))?;
        let mut client = Client::new(cfg, transport, fakes::backends(None).0);
        let _created = client.start(Duration::from_secs(10))?;
        Ok(())
    }

    /// Launches the exact production `EPHEMERAL_BRAIN_SCRIPT` against the
    /// pinned Freefall v0.3.1 runtime (no credentials, `fake:demo`/`fake:scripted`),
    /// proving port-0 announcement, owner-authenticated `session.create`,
    /// unauthenticated rejection, reuse on second acquire, replacement on
    /// changed config, temp config lifecycle, and graceful stdin shutdown.
    #[test]
    fn pinned_runtime_ephemeral_brain_roundtrip_reuse_replace_and_shutdown() {
        if std::env::var("JAYFLOW_BRAIN_E2E").as_deref() != Ok("1") {
            eprintln!("skipped: set JAYFLOW_BRAIN_E2E=1 with JAYFLOW_TEST_BRAIN_PYTHON");
            return;
        }
        let python = std::env::var_os("JAYFLOW_TEST_BRAIN_PYTHON")
            .map(PathBuf::from)
            .or_else(crate::runtime::detected)
            .expect(
                "JAYFLOW_BRAIN_E2E=1 requires JAYFLOW_TEST_BRAIN_PYTHON pointing to python.exe",
            );
        assert!(
            python.is_file(),
            "pinned runtime python not found: {}",
            python.display()
        );

        let data_dir = temp_dir("pinned-v031-e2e");
        let tracker = Arc::new(WorkerTracker::new());
        let pool = Arc::new(BrainPool::<OwnedBrain>::new());
        let cancel = AtomicBool::new(false);

        let start_with = |provider_spec: &'static str, data: &Path| {
            let py = python.clone();
            let d = data.to_path_buf();
            move |c: &AtomicBool, sd: &AtomicBool| -> Result<_, StartFailure<OwnedBrain>> {
                let (cfg, cfg_path) = TempConfigFile::create(&d).map_err(StartFailure::Clean)?;
                let token = owner::random_hex().map_err(StartFailure::Clean)?;
                let cmd = build_brain_command(&BrainCommandArgs {
                    python: &py,
                    config: &cfg_path,
                    token: &token,
                    data_dir: &d,
                    provider_spec,
                    decider_spec: "local",
                    key_env: None,
                    key: "",
                    base_url_env: None,
                    base_url: "",
                });
                let (brain, addr, cfg) = OwnedBrain::start_ephemeral_with_config(
                    cmd,
                    cfg,
                    Duration::from_secs(30),
                    c,
                    sd,
                    &[],
                )?;
                Ok((brain, addr, token, cfg, cfg_path))
            }
        };

        let fp1 = fingerprint_with_salt("e2e", "fake", "demo", "", "", &python, "");
        let mut cfg1_path = PathBuf::new();
        let l1 = match pool
            .acquire(fp1.clone(), &cancel, |c, sd| {
                let (b, a, t, cfg, path) = start_with("fake:demo", &data_dir)(c, sd)?;
                cfg1_path = path;
                Ok((b, a, t, cfg))
            })
            .expect("first pinned brain start")
        {
            AcquireResult::Started(l) => l,
            AcquireResult::Reused(_) => panic!("first acquire must start"),
        };
        let addr1 = l1.addr();
        let tok1 = l1.token().to_string();
        assert_ne!(addr1.port(), 0);
        assert!(cfg1_path.exists());
        verify_owner_session(addr1, Some(&tok1)).expect("owner-authenticated session.create");
        let wrong_token = "0".repeat(64);
        assert!(
            verify_owner_session(addr1, Some(&wrong_token)).is_err(),
            "wrong owner token must be rejected"
        );
        assert!(
            verify_owner_session(addr1, None).is_err(),
            "unauthenticated session must be rejected"
        );
        drop(l1);

        // Second acquire with identical fingerprint must reuse warm brain.
        let l2 = match pool
            .acquire(fp1, &cancel, |_, _| panic!("second acquire must reuse"))
            .expect("second acquire reuse")
        {
            AcquireResult::Reused(l) => l,
            AcquireResult::Started(_) => panic!("second acquire must reuse"),
        };
        assert_eq!(l2.addr(), addr1);
        assert_eq!(l2.token(), tok1);
        assert!(cfg1_path.exists());
        verify_owner_session(addr1, Some(&tok1)).expect("reused session.create");
        drop(l2);

        // Changed config must stop brain 1 cleanly, delete cfg1, and start brain 2.
        let fp2 = fingerprint_with_salt("e2e", "fake", "scripted", "", "", &python, "");
        let mut cfg2_path = PathBuf::new();
        let l3 = match pool
            .acquire(fp2, &cancel, |c, sd| {
                let (b, a, t, cfg, path) = start_with("fake:scripted", &data_dir)(c, sd)?;
                cfg2_path = path;
                Ok((b, a, t, cfg))
            })
            .expect("replacement pinned brain start")
        {
            AcquireResult::Started(l) => l,
            AcquireResult::Reused(_) => panic!("changed config must replace"),
        };
        let addr2 = l3.addr();
        let tok2 = l3.token().to_string();
        assert_ne!(addr2.port(), 0);
        assert!(!cfg1_path.exists(), "old temp config must be removed");
        assert!(cfg2_path.exists(), "new temp config must remain active");
        assert!(
            TcpStream::connect_timeout(&addr1, Duration::from_millis(250)).is_err(),
            "replaced brain port must be closed"
        );
        verify_owner_session(addr2, Some(&tok2)).expect("replacement session.create");
        drop(l3);

        // Orderly shutdown closes stdin and exits the pinned v0.3.1 brain cleanly.
        let report = orderly_shutdown(&tracker, &pool, Duration::from_secs(3));
        assert_eq!(report.remaining_workers, 0);
        assert!(
            report
                .stop_outcome
                .as_ref()
                .is_some_and(StopOutcome::confirmed_exited),
            "expected confirmed exit, got {:?}",
            report.stop_outcome
        );
        assert!(!cfg2_path.exists(), "replacement config removed on stop");
        assert!(
            TcpStream::connect_timeout(&addr2, Duration::from_millis(250)).is_err(),
            "stopped brain port must be closed"
        );
        let _ = std::fs::remove_dir_all(&data_dir);
    }
}
