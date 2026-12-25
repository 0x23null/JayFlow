//! Warm-brain lifecycle management for JayFlow (issue #6).
//!
//! Keeps the pool mutex strictly scoped to inspecting, swapping, or removing
//! the handle so task execution and process startup never block shutdown.
//! Uses an OS-assigned ephemeral loopback port (port 0) handed directly back
//! from the owned Python process instead of bind-release-rebind, ties each
//! session config file's lifetime to its warm brain, salts the reuse
//! fingerprint with per-process randomness, and shuts down orderly.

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
/// runs and removed only when that brain stops or is replaced.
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
pub trait BrainProcess: Send + 'static {
    fn is_alive(&mut self) -> bool;
    fn notes(&self) -> Vec<String>;
    fn stop(&mut self) -> StopOutcome;
}

/// Real child Python brain process spawned with port-0 ephemeral binding.
#[cfg(any(windows, test))]
pub struct OwnedBrain {
    child: Child,
    output: Arc<Mutex<Vec<String>>>,
    readers: Vec<JoinHandle<()>>,
    stopped: bool,
}

#[cfg(any(windows, test))]
impl OwnedBrain {
    pub fn start_ephemeral(
        mut cmd: Command,
        wait: Duration,
        cancel: &AtomicBool,
        shutting_down: &AtomicBool,
    ) -> Result<(Self, SocketAddr), String> {
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| {
                format!(
                    "cannot start the local brain ({}): {e}",
                    cmd.get_program().to_string_lossy()
                )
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
            stopped: false,
        };
        let deadline = Instant::now() + wait;
        let mut bound_addr: Option<SocketAddr> = None;
        loop {
            if cancel.load(Ordering::SeqCst) || shutting_down.load(Ordering::SeqCst) {
                brain.stop();
                return Err("Stopped before local brain became ready.".into());
            }
            if let Ok(Some(status)) = brain.child.try_wait() {
                brain.stopped = true;
                let _ = brain.join_readers(FORCE_STOP_WAIT);
                return Err(format!(
                    "the brain exited ({}) before it became ready.{}",
                    describe(status),
                    brain.printed()
                ));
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
                        brain.stop();
                        let reason = match exit {
                            Some(status) => format!(
                                "the brain exited ({}) without reporting a listening port.",
                                describe(status)
                            ),
                            None => "the brain closed stdout without reporting a listening port."
                                .to_string(),
                        };
                        return Err(format!("{reason}{}", brain.printed()));
                    }
                    Err(mpsc::TryRecvError::Empty) => {}
                }
            }
            if let Some(addr) = bound_addr {
                if TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok() {
                    return Ok((brain, addr));
                }
            }
            if Instant::now() >= deadline {
                brain.stop();
                return Err(format!(
                    "the brain did not become ready within {} s, so it was stopped.{}",
                    wait.as_secs(),
                    brain.printed()
                ));
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    pub fn stop_with_timeouts(&mut self, graceful: Duration, force: Duration) -> StopOutcome {
        if self.stopped {
            return StopOutcome::AlreadyStopped;
        }
        self.stopped = true;
        let pid = self.child.id();
        // Close stdin first so FREEFALL_EXIT_WITH_APP=1 triggers orderly exit.
        drop(self.child.stdin.take());
        let graceful_deadline = Instant::now() + graceful;
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) => {
                    return match self.join_readers(force) {
                        Ok(()) => StopOutcome::GracefulExit,
                        Err(msg) => {
                            eprintln!("jayflow: {msg}");
                            StopOutcome::TimedOut(msg)
                        }
                    };
                }
                Ok(None) if Instant::now() >= graceful_deadline => break,
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(_) => break,
            }
        }
        let msg = format!(
            "forced brain kill (pid {pid}) after {} ms without graceful exit",
            graceful.as_millis()
        );
        eprintln!("jayflow: {msg}");
        let _ = self.child.kill();
        let force_deadline = Instant::now() + force;
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) | Err(_) => break,
                Ok(None) if Instant::now() >= force_deadline => {
                    let timeout_msg = format!(
                        "brain (pid {pid}) did not stop within {} s after forced kill",
                        force.as_secs()
                    );
                    eprintln!("jayflow: {timeout_msg}");
                    return StopOutcome::TimedOut(timeout_msg);
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
            }
        }
        let remaining = force_deadline.saturating_duration_since(Instant::now());
        if let Err(pipe_msg) = self.join_readers(remaining) {
            eprintln!("jayflow: {pipe_msg}");
            return StopOutcome::TimedOut(pipe_msg);
        }
        StopOutcome::ForcedKill(msg)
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

    fn printed(&self) -> String {
        let lines = self.output.lock().unwrap_or_else(|e| e.into_inner());
        if lines.is_empty() {
            return " It printed nothing.".into();
        }
        let mut text = String::from(" Its output:");
        for line in lines.iter() {
            text.push_str("\nbrain: ");
            text.push_str(line);
        }
        text
    }
}

#[cfg(any(windows, test))]
impl BrainProcess for OwnedBrain {
    fn is_alive(&mut self) -> bool {
        !self.stopped && matches!(self.child.try_wait(), Ok(None))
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
}

/// Shared handle to a single warm brain instance.
/// Task workers hold an `Arc<WarmBrain<P>>` without holding the pool mutex.
#[cfg(any(windows, test))]
pub struct WarmBrain<P: BrainProcess> {
    #[cfg_attr(not(windows), allow(dead_code))]
    pub addr: SocketAddr,
    #[cfg_attr(not(windows), allow(dead_code))]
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
            }),
        }
    }

    pub fn is_alive(&self) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .process
            .as_mut()
            .is_some_and(BrainProcess::is_alive)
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

    /// Deliberately stops the child process first, then deletes the temp config.
    pub fn stop(&self) -> StopOutcome {
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let outcome = match inner.process.take() {
            Some(mut process) => process.stop(),
            None => StopOutcome::AlreadyStopped,
        };
        if let Some(config) = inner.config.take() {
            config.remove();
        }
        outcome
    }
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> Drop for WarmBrain<P> {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(any(windows, test))]
pub enum AcquireResult<P: BrainProcess> {
    Reused(Arc<WarmBrain<P>>),
    Started(Arc<WarmBrain<P>>),
}

#[cfg(any(windows, test))]
impl<P: BrainProcess> AcquireResult<P> {
    pub fn handle(&self) -> &Arc<WarmBrain<P>> {
        match self {
            Self::Reused(h) | Self::Started(h) => h,
        }
    }
}

/// Manages at most one warm brain while keeping mutex critical sections tiny.
#[cfg(any(windows, test))]
pub struct BrainPool<P: BrainProcess> {
    state: Mutex<Option<Arc<WarmBrain<P>>>>,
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
            state: Mutex::new(None),
            shutting_down: AtomicBool::new(false),
        }
    }

    pub fn is_shutting_down(&self) -> bool {
        self.shutting_down.load(Ordering::SeqCst)
    }

    pub fn acquire<F>(
        &self,
        fingerprint: BrainFingerprint,
        cancel: &AtomicBool,
        start: F,
    ) -> Result<AcquireResult<P>, String>
    where
        F: FnOnce(
            &AtomicBool,
            &AtomicBool,
        ) -> Result<(P, SocketAddr, String, TempConfigFile), String>,
    {
        if self.is_shutting_down() {
            return Err("App is shutting down.".into());
        }
        let stale = {
            let mut guard = self
                .state
                .lock()
                .map_err(|_| "AI runtime lock unavailable")?;
            if self.is_shutting_down() {
                return Err("App is shutting down.".into());
            }
            if let Some(existing) = guard.as_ref() {
                if existing.fingerprint == fingerprint && existing.is_alive() {
                    return Ok(AcquireResult::Reused(Arc::clone(existing)));
                }
            }
            guard.take()
        };
        if let Some(old) = stale {
            old.stop();
        }
        if cancel.load(Ordering::SeqCst) || self.is_shutting_down() {
            return Err("Stopped before starting local brain.".into());
        }
        let (process, addr, token, config) = start(cancel, &self.shutting_down)?;
        let candidate = Arc::new(WarmBrain::new(process, addr, token, fingerprint, config));
        if cancel.load(Ordering::SeqCst) || self.is_shutting_down() {
            candidate.stop();
            return Err("Stopped before local brain became ready.".into());
        }
        let (result, displaced) = {
            let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if self.is_shutting_down() {
                drop(guard);
                candidate.stop();
                return Err("App is shutting down.".into());
            }
            if let Some(existing) = guard.as_ref() {
                if existing.fingerprint == candidate.fingerprint && existing.is_alive() {
                    (AcquireResult::Reused(Arc::clone(existing)), Some(candidate))
                } else {
                    let old = guard.replace(Arc::clone(&candidate));
                    (AcquireResult::Started(candidate), old)
                }
            } else {
                *guard = Some(Arc::clone(&candidate));
                (AcquireResult::Started(candidate), None)
            }
        };
        if let Some(old) = displaced {
            old.stop();
        }
        Ok(result)
    }

    pub fn invalidate_if_exited(&self, handle: &Arc<WarmBrain<P>>) {
        if handle.is_alive() {
            return;
        }
        let removed = {
            let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if guard.as_ref().is_some_and(|cur| Arc::ptr_eq(cur, handle)) {
                guard.take()
            } else {
                None
            }
        };
        if let Some(brain) = removed {
            brain.stop();
        }
    }

    pub fn begin_shutdown(&self) {
        self.shutting_down.store(true, Ordering::SeqCst);
    }

    /// Deliberately takes and stops the active warm brain using a blocking
    /// mutex lock (never `try_lock`). Stops the process even if a timed-out
    /// worker still retains an `Arc<WarmBrain<P>>` clone.
    pub fn shutdown_only(&self) -> Option<StopOutcome> {
        self.begin_shutdown();
        let brain = {
            let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
            guard.take()
        };
        brain.map(|b| b.stop())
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
    use std::sync::atomic::AtomicUsize;

    struct FakeBrain {
        alive: Arc<AtomicBool>,
        stop_calls: Arc<AtomicUsize>,
        stop_events: Arc<Mutex<Vec<String>>>,
        label: String,
        config_path: PathBuf,
        notes: Vec<String>,
        outcome: StopOutcome,
    }

    impl BrainProcess for FakeBrain {
        fn is_alive(&mut self) -> bool {
            self.alive.load(Ordering::SeqCst)
        }

        fn notes(&self) -> Vec<String> {
            self.notes.clone()
        }

        fn stop(&mut self) -> StopOutcome {
            self.stop_calls.fetch_add(1, Ordering::SeqCst);
            self.alive.store(false, Ordering::SeqCst);
            let existed = self.config_path.exists();
            self.stop_events
                .lock()
                .unwrap()
                .push(format!("{}:config_existed={existed}", self.label));
            self.outcome.clone()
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
        let pool = BrainPool::<FakeBrain>::new();
        let events = Arc::new(Mutex::new(Vec::new()));
        let stop_calls_1 = Arc::new(AtomicUsize::new(0));
        let stop_calls_2 = Arc::new(AtomicUsize::new(0));
        let cancel = AtomicBool::new(false);
        let fp1 = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");
        let fp2 = fingerprint_with_salt("s", "openai", "m2", "", "", Path::new("py"), "k2");

        let (cfg1, cfg1_path) = TempConfigFile::create(&dir).unwrap();
        let events1 = events.clone();
        let stops1 = stop_calls_1.clone();
        let h1 = pool
            .acquire(fp1.clone(), &cancel, |_, _| {
                Ok((
                    FakeBrain {
                        alive: Arc::new(AtomicBool::new(true)),
                        stop_calls: stops1,
                        stop_events: events1,
                        label: "b1".into(),
                        config_path: cfg1_path.clone(),
                        notes: vec!["note: ready".into()],
                        outcome: StopOutcome::GracefulExit,
                    },
                    SocketAddr::from(([127, 0, 0, 1], 40001)),
                    "tok1".into(),
                    cfg1,
                ))
            })
            .unwrap();
        assert!(matches!(h1, AcquireResult::Started(_)));
        assert!(cfg1_path.exists(), "config must live while warm brain runs");
        assert_eq!(h1.handle().notes(), vec!["note: ready"]);

        // Same fingerprint reuses the running brain without restart or config deletion.
        let h1_again = pool
            .acquire(fp1, &cancel, |_, _| panic!("must reuse warm brain"))
            .unwrap();
        assert!(matches!(h1_again, AcquireResult::Reused(_)));
        assert!(Arc::ptr_eq(h1.handle(), h1_again.handle()));
        assert!(cfg1_path.exists());
        assert_eq!(stop_calls_1.load(Ordering::SeqCst), 0);

        // Switching provider/model replaces the brain and removes the old config only after stop.
        let (cfg2, cfg2_path) = TempConfigFile::create(&dir).unwrap();
        let events2 = events.clone();
        let stops2 = stop_calls_2.clone();
        let h2 = pool
            .acquire(fp2, &cancel, |_, _| {
                Ok((
                    FakeBrain {
                        alive: Arc::new(AtomicBool::new(true)),
                        stop_calls: stops2,
                        stop_events: events2,
                        label: "b2".into(),
                        config_path: cfg2_path.clone(),
                        notes: vec![],
                        outcome: StopOutcome::GracefulExit,
                    },
                    SocketAddr::from(([127, 0, 0, 1], 40002)),
                    "tok2".into(),
                    cfg2,
                ))
            })
            .unwrap();
        assert!(matches!(h2, AcquireResult::Started(_)));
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

        drop(h1);
        drop(h1_again);
        assert_eq!(pool.shutdown_only(), Some(StopOutcome::GracefulExit));
        assert_eq!(stop_calls_2.load(Ordering::SeqCst), 1);
        assert!(!cfg2_path.exists(), "config removed on shutdown");
        drop(h2);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn pool_evicts_exited_brain_and_starts_fresh() {
        let dir = temp_dir("evict-exited");
        let pool = BrainPool::<FakeBrain>::new();
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");
        let cancel = AtomicBool::new(false);
        let alive1 = Arc::new(AtomicBool::new(true));
        let (cfg1, cfg1_path) = TempConfigFile::create(&dir).unwrap();
        let h1 = pool
            .acquire(fp.clone(), &cancel, |_, _| {
                Ok((
                    FakeBrain {
                        alive: alive1.clone(),
                        stop_calls: Arc::new(AtomicUsize::new(0)),
                        stop_events: Arc::new(Mutex::new(vec![])),
                        label: "b1".into(),
                        config_path: cfg1_path.clone(),
                        notes: vec![],
                        outcome: StopOutcome::AlreadyStopped,
                    },
                    SocketAddr::from(([127, 0, 0, 1], 40011)),
                    "t1".into(),
                    cfg1,
                ))
            })
            .unwrap();
        alive1.store(false, Ordering::SeqCst);

        let (cfg2, cfg2_path) = TempConfigFile::create(&dir).unwrap();
        let h2 = pool
            .acquire(fp, &cancel, |_, _| {
                Ok((
                    FakeBrain {
                        alive: Arc::new(AtomicBool::new(true)),
                        stop_calls: Arc::new(AtomicUsize::new(0)),
                        stop_events: Arc::new(Mutex::new(vec![])),
                        label: "b2".into(),
                        config_path: cfg2_path.clone(),
                        notes: vec![],
                        outcome: StopOutcome::GracefulExit,
                    },
                    SocketAddr::from(([127, 0, 0, 1], 40012)),
                    "t2".into(),
                    cfg2,
                ))
            })
            .unwrap();
        assert!(matches!(h2, AcquireResult::Started(_)));
        assert!(!Arc::ptr_eq(h1.handle(), h2.handle()));
        assert!(!cfg1_path.exists());
        assert!(cfg2_path.exists());
        // Calling invalidate_if_exited on the old handle must not evict the new handle.
        pool.invalidate_if_exited(h1.handle());
        assert!(cfg2_path.exists());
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
            let acquired = t_pool
                .acquire(fp, &cancel, |_, _| {
                    Ok((
                        FakeBrain {
                            alive: Arc::new(AtomicBool::new(true)),
                            stop_calls: t_stops,
                            stop_events: Arc::new(Mutex::new(vec![])),
                            label: "b1".into(),
                            config_path: t_cfg_path,
                            notes: vec![],
                            outcome: StopOutcome::GracefulExit,
                        },
                        SocketAddr::from(([127, 0, 0, 1], 40020)),
                        "t1".into(),
                        cfg,
                    ))
                })
                .unwrap();
            let _handle = acquired.handle().clone();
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
            let acquired = t_pool
                .acquire(fp, &cancel, |_, _| {
                    Ok((
                        FakeBrain {
                            alive: Arc::new(AtomicBool::new(true)),
                            stop_calls: t_stops,
                            stop_events: Arc::new(Mutex::new(vec![])),
                            label: "stuck".into(),
                            config_path: t_cfg_path,
                            notes: vec![],
                            outcome: StopOutcome::ForcedKill("forced".into()),
                        },
                        SocketAddr::from(([127, 0, 0, 1], 40021)),
                        "t1".into(),
                        cfg,
                    ))
                })
                .unwrap();
            let _held_arc = acquired.handle().clone();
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
        let pool = BrainPool::<FakeBrain>::new();
        let cancel = AtomicBool::new(false);
        let fp = fingerprint_with_salt("s", "gemini", "m1", "", "", Path::new("py"), "k1");

        let (cfg_fail, fail_path) = TempConfigFile::create(&dir).unwrap();
        let err = pool.acquire(fp.clone(), &cancel, |_, _| {
            let _owned = cfg_fail;
            Err("simulated startup failure".into())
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
                    FakeBrain {
                        alive: Arc::new(AtomicBool::new(true)),
                        stop_calls: Arc::new(AtomicUsize::new(0)),
                        stop_events: Arc::new(Mutex::new(vec![])),
                        label: "ok".into(),
                        config_path: ok_path.clone(),
                        notes: vec![],
                        outcome: StopOutcome::GracefulExit,
                    },
                    SocketAddr::from(([127, 0, 0, 1], 40030)),
                    "tok".into(),
                    cfg_ok,
                ))
            })
            .unwrap();
        assert!(matches!(ok, AcquireResult::Started(_)));
        assert!(ok_path.exists());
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
            OwnedBrain::start_ephemeral(cmd, Duration::from_secs(10), &cancel, &shutting_down)
                .unwrap();
        assert_ne!(addr.port(), 0);
        assert_eq!(brain.notes(), vec!["note: startup test note"]);
        assert!(brain.is_alive());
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
            OwnedBrain::start_ephemeral(cmd, Duration::from_secs(10), &cancel, &shutting_down)
                .unwrap();
        let outcome = brain.stop_with_timeouts(Duration::from_millis(120), Duration::from_secs(3));
        assert!(
            matches!(outcome, StopOutcome::ForcedKill(_)),
            "expected ForcedKill, got {outcome:?}"
        );
        assert!(TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_err());
    }
}
