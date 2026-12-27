//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::{HashMap, VecDeque};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{AxAction, Backends};
use crate::lines::{self, Line};
use crate::media::{self, MediaKind};
use crate::owner;
use crate::plan::{self, Mapping};
use crate::privacy::{self, CaptureScope, FrameGuard, TargetBinding};
use crate::protocol::*;
use crate::safety::{self, ConfirmPolicy, Decision, InputArbiter, UserEvent};
use crate::transport::{Incoming, Transport};
use crate::typed::without_typed_text;

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "freefall-windows/0.2".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// The token the launcher started the brain with. Set: `start` sends
    /// the owner proof and fails unless the brain proves the same token, so
    /// nothing is captured for a program that only holds the port.
    pub owner_token: Option<String>,
    /// Black out password manager windows in every frame (on by default;
    /// `--show-password-managers` turns it off).
    pub hide_password_managers: bool,
    /// Auto-approve safe press return/space confirms (search/dialog default).
    pub auto_confirm_safe: bool,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            owner_token: None,
            hide_password_managers: true,
            auto_confirm_safe: false,
        }
    }
}

/// `start` with an owner token, when the brain did not prove it holds it.
pub const NOT_OURS: &str = "brain not verified: the program at the brain's address did not prove it is the brain \
     this launch started, so nothing was sent. Another program may hold the port; close Freefall and start it again";

/// The brain's close reason when it serves only the app that started it
/// (in the brain's server/__init__.py).
const OWNER_ONLY_REASON: &str = "serves only the app that started it";

/// Said instead of a bare close when another Freefall's brain holds the port.
pub const ANOTHER_FREEFALL: &str = "another Freefall is running, and its brain serves only the Freefall that started it, \
     so this run sent nothing. Close that Freefall first (on Windows, the \"Freefall brain\" window on the taskbar), \
     then start Freefall again";

fn closed(reason: Option<String>) -> String {
    match reason {
        Some(r) => format!("brain closed the session: {r}"),
        None => "brain closed the session".into(),
    }
}

/// A session refused because another Freefall started the brain gets the
/// plain words; any other error stays as it is.
fn another_freefall(error: String) -> String {
    if error.contains(OWNER_ONLY_REASON) {
        ANOTHER_FREEFALL.into()
    } else {
        error
    }
}

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;

/// A key name as the planner reads it: Return or Space, under any alias.
fn submit_key(key: &str) -> Option<&'static str> {
    match key {
        "return" | "enter" | "ret" | "↩" => Some("return"),
        "space" | "spacebar" => Some("space"),
        _ => None,
    }
}

/// Lines whose keys go into the focused field: typing, Return with any
/// modifiers (Ctrl+Return can submit a form), Space with Shift at most
/// (Ctrl+Space and Win+Space are shortcuts), pressed or held.
fn into_focused_field(line: &Line) -> bool {
    match line {
        Line::Type { .. } => true,
        Line::Press { keys } => {
            keys.iter().any(|k| submit_key(k) == Some("return"))
                || (keys.iter().any(|k| submit_key(k) == Some("space"))
                    && keys.iter().all(|k| submit_key(k) == Some("space") || k == "shift"))
        }
        Line::Hold { key } => submit_key(key).is_some(),
        _ => false,
    }
}

/// Typed text that leaves the field (Tab, backtab, Escape or another control
/// character but a line break) and then types or presses more.
fn leaves_field_then_types(line: &Line) -> bool {
    let Line::Type { text } = line else {
        return false;
    };
    let breaks = ['\n', '\r'];
    match text
        .char_indices()
        .find(|(_, ch)| ch.is_control() && !breaks.contains(ch))
    {
        Some((i, ch)) => text[i + ch.len_utf8()..]
            .chars()
            .any(|c| breaks.contains(&c) || !c.is_control()),
        None => false,
    }
}

const KEEP_FRAMES: usize = 64;
const MAX_RECOVERIES: u32 = 6;
/// Refusals the model can recover from with a fresh frame. Safety stops
/// (secure field, consent, user stop, mode gate) are never recoverable.
fn recoverable(error: &str) -> bool {
    error == "no_frame_mapping"
        || error.starts_with("unknown_element")
        || error.starts_with("stale_element")
        || error.starts_with("off_target_window")
        || error.starts_with("bad_command:")
            && !error.contains("stopped by the user")
            && !error.contains("interrupted by the user")
            && !error.contains("nothing is posted")
}
/// Safe auto-enter: press return/space only, never secure/destructive.
fn safe_auto_confirm(summary: &str, secure_focus: bool) -> bool {
    if secure_focus {
        return false;
    }
    let s = summary.to_ascii_lowercase();
    let key = s.starts_with("press return") || s.starts_with("press space");
    let risky = [
        "send",
        "delete",
        "pay",
        "password",
        "credential",
        "purchase",
        "transfer",
        "remove",
        "erase",
        "submit payment",
        "confirm order",
    ]
    .iter()
    .any(|w| s.contains(w));
    key && !risky
}
const KEEP_TABLES: usize = 8;

/// MiniSkydive `_detect_cycle` (agent/runtime.py): a repeating action
/// signature cycle of length 1-3 means the agent is spinning (e.g. saved,
/// then keeps saving). Returns the cycle length.
fn detect_cycle(sigs: &[String]) -> Option<usize> {
    (1..=3)
        .find(|&len| sigs.len() >= 2 * len && sigs[sigs.len() - len..] == sigs[sigs.len() - 2 * len..sigs.len() - len])
}

/// Action signature: verb + coarse target, typed text excluded.
fn action_signature(line: &str) -> String {
    without_typed_text(line)
}

/// MiniSkydive visual diff (64x36 grayscale, ratio of changed cells),
/// adapted to sampled JPEG bytes: identical/near-identical frames are
/// reused instead of re-uploaded.
fn frame_diff_ratio(a: &[u8], b: &[u8]) -> f64 {
    if a == b {
        return 0.0;
    }
    let n = a.len().max(b.len());
    if n == 0 {
        return 0.0;
    }
    let step = (n / 2304).max(1);
    let (mut diff, mut total) = (0usize, 0usize);
    let mut i = 0;
    while i < n {
        total += 1;
        let x = a.get(i).copied().unwrap_or(0) as i32;
        let y = b.get(i).copied().unwrap_or(0) as i32;
        if (x - y).abs() >= 15 {
            diff += 1;
        }
        i += step;
    }
    diff as f64 / total.max(1) as f64
}

/// Frame reuse gate (Paint flower 28 Dec: reuse skipped re-upload x100+,
/// thin ink diff <1.5% blinded the model to its own drawing). Reuse is
/// only for a truly idle screen: never after executed actions, never in
/// a drawing task, never when a fresh frame was forced.
fn frame_reuse_allowed(actions_since_frame: u64, drawing_task: bool, force_fresh: bool, drive_mode: bool) -> bool {
    // Drive tasks: reuse still fired x13/x14 in the 101s flower run and
    // starved the brain of post-action frames. Never reuse in Drive.
    !drive_mode && actions_since_frame == 0 && !drawing_task && !force_fresh
}

/// No-op lines never enter cycle signatures and never reset streaks
/// (flower 101s: click/wait/drag/wait loop, wait reset escalation).
fn is_noop_line(line: &str) -> bool {
    matches!(
        lines::parse(line),
        Ok(lines::Line::Wait { .. } | lines::Line::Move { .. })
    )
}

/// Palette sweep: many clicks along one toolbar row at varying x means
/// the model is hunting colors/tools one click at a time (flower run:
/// ~40 clicks at y=84). Pick once, then draw.
fn palette_sweep(clicks: &[(i64, i64)]) -> bool {
    let Some(&(_, y)) = clicks.last() else { return false };
    let mut xs: Vec<i64> = clicks
        .iter()
        .rev()
        .take(10)
        .filter(|(_, cy)| (cy - y).abs() <= 6)
        .map(|(x, _)| *x)
        .collect();
    xs.sort_unstable();
    xs.dedup();
    xs.len() >= 6
}

/// Cycle escalation: 1st refusal feedback, 2nd-3rd force fresh frame +
/// explicit replan/finish, 4th stop with honest partial instead of
/// spinning for 100+ commands.
fn cycle_escalation(streak: u32) -> u8 {
    match streak {
        0 | 1 => 0,
        2 | 3 => 1,
        _ => 2,
    }
}

fn is_drawing_line(line: &str) -> bool {
    matches!(
        lines::parse(line),
        Ok(lines::Line::Drag { .. } | lines::Line::Hold { .. })
    ) || parse_shape_verb(line).is_some_and(|r| r.is_ok())
}

/// Overlay ink verbs (MiniSkydive prompts.py): zero OS clicks, TTL 2-20s.
/// Returns (verb, rest) for ellipse/label/caption/clear lines.
fn ink_verb(line: &str) -> Option<(&str, &str)> {
    let (verb, rest) = line.trim().split_once(char::is_whitespace).unwrap_or((line.trim(), ""));
    matches!(verb, "ellipse" | "circle" | "label" | "caption" | "clear").then_some((verb, rest.trim()))
}

/// Client shape verbs (MiniSkydive circle/ellipse/stroke, flower4 log:
/// model looped clicking the ellipse tool). Model emits via note lines:
/// `note shape ellipse X1 Y1 X2 Y2`, `note shape line ...`,
/// `note shape rect ...`, `note stroke X1 Y1 X2 Y2 ...` (bare forms too).
/// Executed client-side as a paced freehand path; no toolbar click.
#[derive(Debug, Clone, PartialEq)]
pub struct ShapeVerb {
    pub kind: String,
    pub points: Vec<(i64, i64)>,
}

pub fn ellipse_points(x1: i64, y1: i64, x2: i64, y2: i64) -> Vec<(i64, i64)> {
    let (cx, cy) = ((x1 + x2) as f64 / 2.0, (y1 + y2) as f64 / 2.0);
    let (rx, ry) = (
        ((x2 - x1) as f64 / 2.0).abs().max(1.0),
        ((y2 - y1) as f64 / 2.0).abs().max(1.0),
    );
    (0..=48)
        .map(|i| {
            let t = i as f64 / 48.0 * std::f64::consts::TAU;
            ((cx + rx * t.cos()).round() as i64, (cy + ry * t.sin()).round() as i64)
        })
        .collect()
}

pub fn parse_shape_verb(line: &str) -> Option<Result<ShapeVerb, String>> {
    let t = line.trim().trim_matches('"');
    let t = t.strip_prefix("note ").unwrap_or(t).trim().trim_matches('"');
    let mut it = t.split_whitespace();
    let first = it.next()?;
    let (kind, rest): (String, Vec<&str>) = match first {
        "shape" => {
            let k = it.next()?;
            (k.to_string(), it.collect())
        }
        "stroke" => ("stroke".into(), it.collect()),
        _ => return None,
    };
    if !matches!(kind.as_str(), "ellipse" | "circle" | "line" | "rect" | "stroke") {
        return Some(Err(format!("bad_command: unknown shape {kind}")));
    }
    let nums: Result<Vec<i64>, _> = rest.iter().map(|w| w.trim_matches(',').parse::<i64>()).collect();
    let nums = match nums {
        Ok(n) => n,
        Err(_) => return Some(Err("bad_command: shape coordinates must be integers".into())),
    };
    if nums.len() % 2 != 0 || nums.len() < 4 {
        return Some(Err("bad_command: shape needs X1 Y1 X2 Y2 [more points]".into()));
    }
    let pts: Vec<(i64, i64)> = nums.chunks(2).map(|c| (c[0], c[1])).collect();
    let points = match kind.as_str() {
        "ellipse" | "circle" => ellipse_points(pts[0].0, pts[0].1, pts[1].0, pts[1].1),
        "rect" => {
            let (x1, y1) = pts[0];
            let (x2, y2) = pts[1];
            vec![(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
        }
        _ => pts,
    };
    Some(Ok(ShapeVerb { kind, points }))
}


/// Flower checklist order for shape-ack / refusal feedback (flower5 log:
/// model repeated the stem because nothing told it what was already done).
pub const FLOWER_PARTS: [&str; 9] = [
    "stem", "leaf-left", "leaf-right", "petal-top", "petal-upper-left",
    "petal-upper-right", "petal-lower-left", "petal-lower-right", "center",
];

pub fn next_part_hint(executed: usize) -> String {
    match FLOWER_PARTS.get(executed) {
        Some(part) => format!(
            "checklist progress {executed}/9 parts executed; NEXT part is {part} — draw it now with DIFFERENT coordinates, do not repeat a previous shape"
        ),
        None => "checklist complete 9/9; verify the flower is recognizable in the fresh screenshot and finish".into(),
    }
}

const POINTER_REFUSAL_HINT: &str =
    "Background pointer input refused. Check that the requested point is inside the target window and unobstructed.";
const KEYBOARD_REFUSAL_HINT: &str = "Background keyboard/text input refused. Check that the target window is still open and the intended field is selected.";

struct InputRefusal {
    cmd_id: String,
    hint: &'static str,
}

/// Only attribute refusals when the plan identifies exactly one input family.
fn refusal_hint(events: &[plan::PlannedEvent]) -> Option<&'static str> {
    let (mut pointer, mut keys) = (false, false);
    for e in events {
        match e {
            plan::PlannedEvent::MouseMove { .. }
            | plan::PlannedEvent::MouseDown { .. }
            | plan::PlannedEvent::MouseUp { .. }
            | plan::PlannedEvent::Scroll { .. } => pointer = true,
            plan::PlannedEvent::KeyDown { .. }
            | plan::PlannedEvent::KeyUp { .. }
            | plan::PlannedEvent::Unicode { .. } => keys = true,
            plan::PlannedEvent::Sleep { .. } => {}
        }
    }
    match (pointer, keys) {
        (true, false) => Some(POINTER_REFUSAL_HINT),
        (false, true) => Some(KEYBOARD_REFUSAL_HINT),
        _ => None,
    }
}

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    b: Backends,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    frames: VecDeque<(u32, Mapping)>,
    recoveries: u32,
    guard: FrameGuard,
    tables: VecDeque<(String, Vec<AxElement>)>,
    last_table: Option<(Vec<AxElement>, [u32; 2])>,
    table_serial: u32,
    arbiter: InputArbiter,
    /// Commands not finished yet, the running one first.
    queue: VecDeque<WireCommand>,
    /// When the `wait` at the front of the queue is over.
    wake: Option<Instant>,
    /// Results not sent yet.
    finished: Vec<CommandResult>,
    stopped: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    /// GUI review hook for confirm.request (summary, countdown_s) -> approved.
    /// None: headless policy (deny unless Approve). A denied/timed-out review
    /// is logged; guidance tells the model to click explicitly instead.
    confirm_hook: Option<Box<dyn FnMut(&str, f64) -> bool + Send>>,
    /// Clicking Duyệt/Từ chối is not a takeover: ignore non-Esc user
    /// input briefly after a confirm decision (Paint flower 28 Dec:
    /// approve click NACKed cmd6 as interrupted-by-user, task died).
    confirm_grace_until: Option<Instant>,
    /// The last pixel click this client posted, with the frame it was in:
    /// a password field under it has focus for the `type` after it.
    clicked: Option<((i64, i64), Mapping)>,
    /// The last element line acted on a password field (`focus #N`,
    /// `press #N`, a confirmed `type #N`).
    secure_focus: bool,
    last_desktop_focus: Option<crate::backend::FocusSafety>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
    /// cmd_id -> redacted command line, for full-log descriptions.
    pub cmd_lines: Vec<(String, String)>,
    wrong_process_streak: u32,
    sig_history: VecDeque<String>,
    cycle_refusals: u32,
    soft_pause: Arc<AtomicBool>,
    last_frame_jpeg: Vec<u8>,
    last_frame_at: Option<Instant>,
    results_at_last_frame: usize,
    actions_executed: u64,
    actions_at_last_frame: u64,
    drawing_task: bool,
    force_fresh_frame: bool,
    cycle_streak: u32,
    cycle_refusals_by_sig: HashMap<String, u32>,
    drag_executions: HashMap<String, u32>,
    shapes_executed: Vec<String>,
    palette_clicks: VecDeque<(i64, i64)>,
    toolbar_clicks_since_drag: u32,
    last_cmd_line: String,
    same_cmd_streak: u32,
    /// Local Windows diagnostics, kept separate from the session log and wire results.
    refusals: Vec<InputRefusal>,
    /// What [`Client::keep_alive`] read and did not act on, oldest first;
    /// `pump` hands it over before reading the socket again.
    unread: VecDeque<Result<Incoming, String>>,
}

/// Messages `keep_alive` holds at most; past that it stops reading (TCP holds
/// the brain back) until `pump` catches up.
const KEEP_UNREAD: usize = 256;

impl<T: Transport> Client<T> {
    pub fn new(cfg: ClientConfig, t: T, b: Backends) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        Client {
            cfg,
            t,
            b,
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            frames: VecDeque::new(),
            recoveries: 0,
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            queue: VecDeque::new(),
            wake: None,
            finished: Vec::new(),
            stopped: false,
            monitor: None,
            confirm_hook: None,
            confirm_grace_until: None,
            clicked: None,
            secure_focus: false,
            last_desktop_focus: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
            cmd_lines: Vec::new(),
            wrong_process_streak: 0,
            sig_history: VecDeque::new(),
            cycle_refusals: 0,
            soft_pause: Arc::new(AtomicBool::new(false)),
            last_frame_jpeg: Vec::new(),
            last_frame_at: None,
            results_at_last_frame: 0,
            actions_executed: 0,
            actions_at_last_frame: 0,
            drawing_task: false,
            force_fresh_frame: false,
            cycle_streak: 0,
            cycle_refusals_by_sig: HashMap::new(),
            drag_executions: HashMap::new(),
            shapes_executed: Vec::new(),
            palette_clicks: VecDeque::new(),
            toolbar_clicks_since_drag: 0,
            last_cmd_line: String::new(),
            same_cmd_streak: 0,
            refusals: Vec::new(),
            unread: VecDeque::new(),
        }
    }

    /// Read the brain socket for up to `timeout` without acting on anything:
    /// reading is what answers the brain's keepalive pings (the WebSocket
    /// library sends the pong on its next read). What arrives is held for
    /// `pump`, so a wait outside the session loop (the consent question) keeps
    /// the session open and acts on nothing before the user said yes. Stops
    /// reading once the brain closed or the socket failed.
    pub fn keep_alive(&mut self, timeout: Duration) {
        if self.unread.len() >= KEEP_UNREAD || matches!(self.unread.back(), Some(Ok(Incoming::Closed)) | Some(Err(_))) {
            return;
        }
        match self.t.recv(timeout) {
            Ok(None) => {}
            Ok(Some(m)) => self.unread.push_back(Ok(m)),
            Err(e) => self.unread.push_back(Err(e)),
        }
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![CAPABILITIES[0].to_string()];
        if target_app.is_some() {
            capabilities.push(CAPABILITIES[1].to_string()); // element tables need a bound target
        }
        // The brain uses the first display until the frame metadata arrives.
        let mut displays = self.b.capture.displays();
        if self.cfg.platform.as_deref() == Some("windows")
            && let CaptureScope::Private { display, .. } = self.cfg.scope
            && let Some(index) = displays.iter().position(|d| d.id == display)
        {
            displays[..=index].rotate_right(1);
        }
        let mut create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays,
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.b.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
            owner_nonce: None,
            owner_proof: None,
        };
        let mut expected = None;
        if let Some(token) = &self.cfg.owner_token {
            let nonce = owner::random_hex()?;
            create.owner_proof = Some(owner::proof(token, owner::Role::App, &nonce));
            expected = Some(owner::proof(token, owner::Role::Brain, &nonce));
            create.owner_nonce = Some(nonce);
        }
        self.send(ev::SESSION_CREATE, &create)?;
        let deadline = Instant::now() + timeout;
        let Some(expected) = expected else {
            while Instant::now() < deadline {
                let event = self.pump(deadline - Instant::now()).map_err(another_freefall)?;
                if let Some(BrainEvent::SessionCreated(c)) = event {
                    return Ok(c);
                }
            }
            return Err("no session.created from the brain".into());
        };
        // Until the brain proves the token, nothing it sends is acted on:
        // only session.created is read and every other event is dropped (no
        // command runs, no element table or confirmation reply goes out), as
        // in the Mac app. A brain started with a token closes a session that
        // does not prove it; one that does not answer is no more ours.
        while Instant::now() < deadline {
            let text = match self.t.recv(deadline - Instant::now()) {
                Ok(None) | Ok(Some(Incoming::Binary(_))) => continue,
                Ok(Some(Incoming::Text(t))) => t,
                Ok(Some(Incoming::Closed)) => {
                    let why = closed(self.t.close_reason());
                    return Err(another_freefall(format!("{NOT_OURS} ({why})")));
                }
                Err(e) => return Err(format!("{NOT_OURS} ({e})")),
            };
            let Ok(BrainEvent::SessionCreated(c)) = BrainEvent::parse(&text) else {
                continue;
            };
            if !c.owner_proof.as_deref().is_some_and(|p| owner::matches(p, &expected)) {
                return Err(NOT_OURS.into());
            }
            self.handle(&BrainEvent::SessionCreated(c.clone()))?;
            return Ok(c);
        }
        Err(format!("{NOT_OURS} (no session.created from the brain)"))
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent.
    pub fn capture_once(&mut self) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        // Live layout first (#748): bounds, windows and input must agree
        // with the OS right now, not with startup coordinates.
        self.b.capture.refresh();
        let display = self.cfg.scope.display();
        let bounds = self.b.capture.display_bounds(display).ok_or("unknown display")?;
        let windows = self.b.capture.windows();
        let mut plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        if self.cfg.hide_password_managers {
            // Read before the grab; the backend reads again after it (CapturePlan::hidden_after_grab).
            plan.hide = privacy::hidden_rects(
                &self.b.capture.password_manager_windows_for(plan.target_pid),
                plan.region,
            );
            plan.hide_password_managers = true;
        }
        // Commands run in this same loop, so every input acknowledged so far
        // was posted before this instant and none during the grab.
        let captured = self.now();
        let frame = self.b.capture.grab(display, &plan)?;
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        // Diff-gated frame reuse (MiniSkydive): unchanged screen + no new
        // action since last frame => brain already has this exact frame;
        // skip re-upload. Any fresh action forces a real frame.
        if self.last_frame_jpeg.len() > 65536
            && frame_reuse_allowed(
                self.actions_executed - self.actions_at_last_frame,
                self.drawing_task,
                self.force_fresh_frame,
                self.cfg.mode == Mode::Drive,
            )
            && self.results.len() == self.results_at_last_frame
            && self.last_frame_at.is_some_and(|t| t.elapsed() < Duration::from_secs(2))
            && frame_diff_ratio(&self.last_frame_jpeg, &frame.jpeg) < 0.015
        {
            self.log.push("frame reuse: screen unchanged, skipped re-upload".into());
            return Ok(false);
        }
        self.last_frame_jpeg = frame.jpeg.clone();
        self.last_frame_at = Some(Instant::now());
        self.results_at_last_frame = self.results.len();
        self.actions_at_last_frame = self.actions_executed;
        self.force_fresh_frame = false;
        // Send genuine foreground focus before the frame can cause the brain
        // to plan. The existing brain safety gate rejects missing/stale focus;
        // it must see an OS-derived report, not a guessed model target.
        if self.cfg.mode == Mode::Drive && self.cfg.drive_consent && self.binding().is_none() {
            if let Some(pointer) = self.b.input.pointer() {
                let report = self.b.ax.desktop_focus_report();
                let safety = match &report {
                    Ok(_) => crate::backend::FocusSafety::PlainText,
                    Err(reason) => *reason,
                };
                if self.last_desktop_focus != Some(safety) {
                    self.log.push(format!("desktop focus report: {safety:?}"));
                    self.last_desktop_focus = Some(safety);
                }
                if safety == crate::backend::FocusSafety::WrongProcess {
                    self.wrong_process_streak += 1;
                    if self.wrong_process_streak == 3 {
                        self.log.push(
                            "focus loop: WrongProcess x3 — target app lost foreground; refocus it before typing".into(),
                        );
                    }
                } else {
                    self.wrong_process_streak = 0;
                }
                let mut focus = report.ok();
                if let Some(f) = &mut focus {
                    f.after_cmd = self.results.last().map(|r| r.cmd_id.clone());
                }
                let state = ClientState {
                    held: self.b.input.held(),
                    frontmost_app: None,
                    pointer,
                    drive_consent: Some(true),
                    ax_focus: focus,
                };
                self.send(ev::CLIENT_STATE, &state)?;
            }
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: None,
            region: private.then_some(plan.region),
            windows: plan.windows,
            captured: Some(captured),
        };
        self.send(ev::FRAME_META, &meta)?;
        self.frames.push_back((
            seq,
            Mapping {
                region: plan.region,
                frame: size,
            },
        ));
        while self.frames.len() > KEEP_FRAMES {
            self.frames.pop_front();
        }
        if let Some(target) = self.binding() {
            self.send_table(target, seq, plan.region, size)?;
        }
        Ok(true)
    }

    fn send_table(&mut self, target: TargetBinding, seq: u32, region: [f64; 4], size: [u32; 2]) -> Result<(), String> {
        let tree = self.b.ax.tree(target, region, size)?;
        let (elements, truncated) = privacy::element_table(&tree, target, size);
        if self.last_table.as_ref() == Some(&(elements.clone(), size))
            && let Some((table, _)) = self.tables.back()
        {
            let table = table.clone();
            return self.send(
                ev::AX_ELEMENTS,
                &AxElements {
                    table,
                    frame_seq: seq,
                    frame: size,
                    elements: None,
                    truncated: None,
                    unchanged: Some(true),
                },
            );
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), elements.clone()));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((elements.clone(), size));
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
            },
        )
    }

    /// Receive and handle at most one message, and carry on after a `wait`
    /// that is over. Returns early when a `wait` ends before `timeout`.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let left = |t: Instant| t.saturating_duration_since(Instant::now());
        let timeout = self.wake.map_or(timeout, |t| timeout.min(left(t)));
        let incoming = match self.unread.pop_front() {
            Some(unread) => Some(unread?),
            None => self.t.recv(timeout)?,
        };
        let text = match incoming {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(_)) => return Ok(None), // agent voice: not in this skeleton
            Some(Incoming::Closed) => return Err(closed(self.t.close_reason())),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text)?;
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Label(l) => {
                if matches!(l.label.as_str(), "Paused" | "Listening") {
                    // The task ended. As on macOS, what is left never runs and
                    // nothing stays held; the brain forgets its holds here too.
                    self.queue.clear();
                    self.wake = None;
                    self.release_input();
                }
                self.labels.push(l.label.clone());
            }
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self
                .log
                .push(without_typed_text(&format!("brain error {}: {}", e.code, e.message))),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) => {
                // Timed review pause: a GUI hook asks the user (approve /
                // deny / countdown timeout). Headless keeps deny-by-default.
                // Chess run 28 Dec: auto-deny of "press return (focused
                // element unknown)" killed the task with no user chance.
                let auto = self.cfg.auto_confirm_safe && safe_auto_confirm(&r.summary, self.secure_focus);
                if auto {
                    self.log
                        .push(format!("auto-confirm safe action: {}", without_typed_text(&r.summary)));
                }
                let approved = !self.stopped
                    && (auto
                        || match self.confirm_hook.as_mut() {
                            Some(hook) => hook(&without_typed_text(&r.summary), r.countdown_s),
                            None => self.cfg.confirm == ConfirmPolicy::Approve,
                        });
                self.confirm_grace_until = Some(Instant::now() + Duration::from_millis(2500));
                // The summary is the line asked about: a typed value prints as its length.
                self.log
                    .push(without_typed_text(&format!("confirm {:?}: {}", approved, r.summary)));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; without one, nothing (no other app is read).
                let (elements, frame) = match (self.binding(), self.frames.back().map(|(_, m)| *m)) {
                    (Some(target), Some(m)) => {
                        let tree = self.b.ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    _ => (Vec::new(), None),
                };
                let app = match &self.cfg.scope {
                    CaptureScope::Private { name, .. } => Some(name.clone()),
                    CaptureScope::FullScreen { .. } => None,
                };
                self.send(
                    ev::AX_RESULT,
                    &AxResult {
                        query_id: q.query_id.clone(),
                        app,
                        elements,
                        frame,
                    },
                )?;
            }
            BrainEvent::TaskUpdated(_) | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
            if self.soft_pause.load(Ordering::SeqCst) {
                let deadline = Instant::now() + Duration::from_secs(6);
                while self.soft_pause.load(Ordering::SeqCst) && Instant::now() < deadline {
                    if self.poll_user()? != Decision::Ignore {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(50));
                }
                self.log.push("soft-pause: dispatch held at command boundary".into());
            }
            // The user moves first: a takeover or Esc twice since the last
            // command NACKs the rest, which then never run.
            if self.poll_user()? != Decision::Ignore {
                break;
            }
            if let Ok(Line::Wait { ms }) = lines::parse(&c.line)
                && !self.stopped
            {
                let now = Instant::now();
                if now < *self.wake.get_or_insert(now + Duration::from_millis(ms)) {
                    break;
                }
                self.wake = None;
            }
            let result = self.execute(&c);
            self.finished.push(result);
            self.queue.pop_front();
        }
        self.send_results()
    }

    fn send_results(&mut self) -> Result<(), String> {
        if self.finished.is_empty() {
            return Ok(());
        }
        let results = std::mem::take(&mut self.finished);
        self.results.extend(results.iter().cloned());
        self.send(ev::COMMAND_RESULTS, &CommandResults { results })
    }

    fn execute(&mut self, c: &WireCommand) -> CommandResult {
        self.cmd_lines.push((c.cmd_id.clone(), without_typed_text(&c.line)));
        // Progress watchdog: identical command repeated = loop, log it so
        // the full log shows where the task spun (Paint save, 28 Dec).
        if c.line == self.last_cmd_line {
            self.same_cmd_streak += 1;
            if self.same_cmd_streak >= 3 {
                self.log.push(format!(
                    "watchdog: same command repeated {}x: {}",
                    self.same_cmd_streak,
                    without_typed_text(&c.line)
                ));
            }
        } else {
            self.last_cmd_line = c.line.clone();
            self.same_cmd_streak = 1;
        }
        if !matches!(lines::parse(&c.line), Ok(lines::Line::Wait { .. })) {
            self.actions_executed += 1;
        }
        if is_drawing_line(&c.line) {
            self.drawing_task = true;
        }
        if is_drawing_line(&c.line) {
            self.toolbar_clicks_since_drag = 0;
        }
        if let Ok(lines::Line::Click { x, y, .. }) = lines::parse(&c.line) {
            // Toolbar guard (flower3 log: click 960,89 tool loop): after
            // tool/color picked (2 toolbar clicks), forbid more toolbar
            // clicks until a canvas drag proves a part was drawn.
            if y <= 140 {
                self.toolbar_clicks_since_drag += 1;
                if self.toolbar_clicks_since_drag > 2 {
                    self.force_fresh_frame = true;
                    self.log.push(format!(
                        "toolbar guard: refusing toolbar click #{} without canvas drag {}",
                        self.toolbar_clicks_since_drag,
                        without_typed_text(&c.line)
                    ));
                    return CommandResult {
                        cmd_id: c.cmd_id.clone(),
                        ok: true,
                        at: self.now(),
                        error: None,
                        observed: Some(
                            json!({"via":"toolbar-guard","hint":"tool/color already selected; toolbar clicks are blocked until you draw a part on the canvas with a drag at varied coordinates, then verify ink in the fresh screenshot. Checklist: stem, leaves, 5 petals, center — draw the next missing part now"}),
                        ),
                    };
                }
            }
            self.palette_clicks.push_back((x, y));
            while self.palette_clicks.len() > 12 {
                self.palette_clicks.pop_front();
            }
            let clicks: Vec<(i64, i64)> = self.palette_clicks.iter().copied().collect();
            if palette_sweep(&clicks) {
                self.palette_clicks.clear();
                self.force_fresh_frame = true;
                self.log.push(format!(
                    "palette sweep: refusing row-hunting click {}",
                    without_typed_text(&c.line)
                ));
                return CommandResult {
                    cmd_id: c.cmd_id.clone(),
                    ok: true,
                    at: self.now(),
                    error: None,
                    observed: Some(json!({
                        "via": "palette-sweep",
                        "hint": "you are clicking along the toolbar/palette row repeatedly; pick the color/tool ONCE from the fresh screenshot, then draw on the canvas; do not sweep the palette",
                    })),
                };
            }
        }
        // Cycle detection length 1-3 (MiniSkydive): ABAB spinning is a
        // loop even when no single command repeats 4x consecutively.
        if !is_noop_line(&c.line) {
            self.sig_history.push_back(action_signature(&c.line));
            while self.sig_history.len() > 12 {
                self.sig_history.pop_front();
            }
        }
        let sigs: Vec<String> = self.sig_history.iter().cloned().collect();
        if is_drawing_line(&c.line) {
            let n = self.drag_executions.entry(action_signature(&c.line)).or_insert(0);
            if *n >= 2 {
                self.force_fresh_frame = true;
                self.last_frame_jpeg.clear();
                self.log.push(format!(
                    "drag guard: refusing identical drag #{} {}",
                    *n + 1,
                    without_typed_text(&c.line)
                ));
                return CommandResult {
                    cmd_id: c.cmd_id.clone(),
                    ok: true,
                    at: self.now(),
                    error: None,
                    observed: Some(
                        json!({"via":"drag-guard","hint":format!("identical shape/drag already executed twice; that stroke exists. {}. Coordinates are screenshot FRAME PIXELS, not 0-1000: on a 1920x1080 frame the center is 960,540 (500 is left of center). Worked flower on 1920x1080: stem note shape line 960 860 960 600; petal-top note shape ellipse 900 360 1020 500; center note shape ellipse 920 500 1000 580 — scale proportionally to the actual screenshot size", next_part_hint(self.shapes_executed.len()))}),
                    ),
                };
            }
            *n += 1;
        }
        if self.same_cmd_streak < 4 && !is_noop_line(&c.line) && detect_cycle(&sigs).is_some() {
            self.cycle_refusals += 1;
            let key = action_signature(&c.line);
            let cum = self.cycle_refusals_by_sig.entry(key).or_insert(0);
            *cum += 1;
            self.cycle_streak = (*cum).max(self.cycle_streak + 1);
            let level = cycle_escalation(self.cycle_streak);
            self.log.push(format!(
                "cycle breaker: refusing cyclic repeat #{} of {}",
                self.cycle_streak,
                without_typed_text(&c.line)
            ));
            if level == 2 {
                self.log
                    .push("cycle breaker: stopping task with honest partial after repeated cycle".into());
                return CommandResult {
                    cmd_id: c.cmd_id.clone(), ok: false, at: self.now(),
                    error: Some("cycle_breaker: repeated action cycle persisted after replan prompts; stopping with partial progress instead of spinning".into()),
                    observed: None,
                };
            }
            if level == 1 {
                self.force_fresh_frame = true;
                self.last_frame_jpeg.clear();
            }
            let state_summary = format!(
                "STATE SUMMARY: {} commands executed, cycle refusals total {}, recent actions [{}]. Reflector: is the goal visibly achieved in the fresh screenshot? If yes finish; if no, name the missing part and do exactly that next with different coordinates/control.",
                self.actions_executed,
                self.cycle_refusals,
                sigs.iter().rev().take(6).cloned().collect::<Vec<_>>().join(" | ")
            );
            let hint_owned;
            let hint = if level == 1 {
                hint_owned = format!(
                    "STOP repeating: a fresh screenshot is forced next. Replan explicitly from it: either the goal is already visibly achieved and you finish now, or you choose a DIFFERENT control/point/strategy. Repeating this cycle again will stop the task with partial progress. {state_summary}"
                );
                &hint_owned
            } else {
                "your recent actions form a repeating cycle; reflect: verify whether the goal is already achieved and finish if so, otherwise switch strategy/control instead of repeating"
            };
            return CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at: self.now(),
                error: None,
                observed: Some(json!({ "via": "cycle-breaker", "hint": hint })),
            };
        }
        // cycle_streak cumulative: wait/no-op/other never reset escalation.
        if self.same_cmd_streak >= 4 {
            // Loop breaker (Paint save 28 Dec: file saved, agent kept
            // saving): refuse the repeat as recoverable feedback so the
            // model verifies the goal state and finishes.
            self.log.push(format!(
                "loop breaker: refusing repeat #{} of {}",
                self.same_cmd_streak,
                without_typed_text(&c.line)
            ));
            self.force_fresh_frame = true;
            return CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at: self.now(),
                error: None,
                observed: Some(json!({
                    "via": "loop-breaker",
                    "hint": "you already did this repeatedly; verify whether the goal is already achieved (e.g. dialog closed, title shows filename) and finish if so, otherwise choose a different action",
                })),
            };
        }
        let outcome = match self.run(c) {
            Err(error) if recoverable(&error) && self.recoveries < MAX_RECOVERIES => {
                // One refused command must not kill the whole task: the
                // brain stops on any ok=false (maintainer runs 28 Dec 2026:
                // off_target_window, no_frame_mapping). Convert recoverable
                // refusals to feedback; the next frame shows the unchanged
                // screen and the model can choose another action. Bounded,
                // and safety refusals never take this path.
                self.recoveries += 1;
                self.log.push(format!(
                    "recoverable refusal {}/{MAX_RECOVERIES}: {error}",
                    self.recoveries
                ));
                Ok(json!({
                    "via": "refused-recoverable",
                    "refused": error,
                    "hint": "that action did not happen; look at the fresh screenshot and choose a different action or point",
                }))
            }
            other => other,
        };
        let mut outcome = outcome;
        if let Ok(v) = &mut outcome {
            if self.last_frame_at.is_some_and(|t| t.elapsed() > Duration::from_secs(2)) {
                if let Some(o) = v.as_object_mut() {
                    o.insert("stale_frame_note".into(), json!("post-action frame may be stale; do NOT blindly repeat a toggle/save action, wait and re-check the fresh screenshot"));
                }
            }
        }
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => {
                self.log.push(format!(
                    "recovery aborted: {error} (recoveries {}/{MAX_RECOVERIES}, recoverable={})",
                    self.recoveries,
                    recoverable(&error)
                ));
                CommandResult {
                    cmd_id: c.cmd_id.clone(),
                    ok: false,
                    at,
                    error: Some(error),
                    observed: None,
                }
            }
        }
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        if let Some(shape) = parse_shape_verb(&c.line) {
            let shape = shape?;
            let target = self.binding();
            safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
            let seq = c.frame_seq.or(c.seq);
            let mapping = seq
                .and_then(|q| self.frames.iter().find(|(s, _)| *s == q).map(|(_, m)| *m))
                .or_else(|| self.frames.back().map(|(_, m)| *m))
                .ok_or("no_frame_mapping")?;
            let events = plan::path_events(&mapping, &shape.points)?;
            if self.cfg.mode == Mode::DryRun {
                let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
                return Ok(json!({"via":"dry-run","shape":shape.kind,"planned":planned}));
            }
            let via = self.post(&c.cmd_id, &events, target)?;
            self.toolbar_clicks_since_drag = 0;
            self.force_fresh_frame = true;
            self.log.push(format!(
                "shape: {} {} points executed client-side",
                shape.kind,
                shape.points.len()
            ));
            let (lx, ly) = *shape.points.last().unwrap();
            let cursor = mapping.to_global(lx, ly).ok();
            self.shapes_executed.push(shape.kind.clone());
            let hint = format!(
                "executed {} shape at frame-pixel coords (frame {}x{}; center {},{}). Ink should be visible in the fresh screenshot; if not, the brush may be too thin/white — pick a thicker dark brush ONCE, then continue. {}",
                shape.kind,
                mapping.frame[0], mapping.frame[1],
                mapping.frame[0] / 2, mapping.frame[1] / 2,
                next_part_hint(self.shapes_executed.len())
            );
            return Ok(match cursor {
                Some((x, y)) => json!({"via":via,"shape":shape.kind,"cursor":[x,y],"hint":hint}),
                None => json!({"via":via,"shape":shape.kind,"hint":hint}),
            });
        }
        if let Some((verb, rest)) = ink_verb(&c.line) {
            // Overlay ink: rendering only, zero OS clicks. Absent ink in
            // the next screenshot is never a reason to retry (capture-
            // excluded), per MiniSkydive reflector rule.
            self.log.push(format!("ink: {verb} {rest}"));
            return Ok(json!({ "via": "ink", "verb": verb }));
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if line.is_element() {
            return self.run_element(c, &line);
        }
        if matches!(&line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target } = &line {
            return self.open(target);
        }
        let mapping = if plan::needs_mapping(&line) {
            let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
            // Chess run 28 Dec: cmd30 died no_frame_mapping after 29 ok —
            // the named frame had aged out of the retained set. Fall back
            // to the newest mapping (same display geometry in practice)
            // instead of failing; recovery covers the rest.
            let mapping = self
                .frames
                .iter()
                .find(|(s, _)| *s == seq)
                .map(|(_, m)| *m)
                .or_else(|| self.frames.back().map(|(_, m)| *m))
                .ok_or("no_frame_mapping")?;
            Some(mapping)
        } else {
            None
        };
        let events = match mapping {
            Some(mapping) => plan::plan(&line, &mapping)?,
            None => plan::plan_unmapped(&line)?,
        };
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        // Fail closed: typing into a password field needs the user's yes on
        // this very line, whatever the brain could name. Nothing is typed;
        // the brain asks and sends the line again with `confirmed`.
        // Return submits the field and Space presses what has focus, so they
        // need the yes too; text that leaves the field with Tab and goes on
        // lands in a field this read never saw, so it needs one whatever the
        // focus (found in review).
        // On a frame this client no longer holds (or none named), those
        // lines stay refused even with the yes, as before keys and text ran
        // without their frame: credentials are only typed against the frame
        // the user saw. Keys and text into any other field still run.
        let frame_retained = c
            .frame_seq
            .or(c.seq)
            .is_some_and(|seq| self.frames.iter().any(|(s, _)| *s == seq));
        if mapping.is_none()
            && !frame_retained
            && (leaves_field_then_types(&line) || (into_focused_field(&line) && self.types_into_secure()))
        {
            return Err("no_frame_mapping".into());
        }
        if c.confirmed != Some(true)
            && (leaves_field_then_types(&line) || (into_focused_field(&line) && self.types_into_secure()))
        {
            return Err(privacy::SECURE_FIELD.into());
        }
        let via = self.post(&c.cmd_id, &events, target)?;
        // JayFlow integration: report the global point this command acted
        // on so the GUI can animate a synthetic cursor there. Display only;
        // no permission or execution change.
        let cursor = match (&line, mapping) {
            (
                Line::Move { x, y } | Line::Click { x, y, .. } | Line::Double { x, y } | Line::Scroll { x, y, .. },
                Some(m),
            ) => m.to_global(*x, *y).ok(),
            (Line::Drag { x2, y2, .. }, Some(m)) => m.to_global(*x2, *y2).ok(),
            _ => None,
        };
        match line {
            Line::Click { x, y, .. } | Line::Double { x, y } => {
                self.clicked = Some(((x, y), mapping.expect("click requires a frame mapping")));
                self.secure_focus = false;
            }
            _ => {}
        }
        Ok(match cursor {
            Some((x, y)) => json!({ "via": via, "cursor": [x, y] }),
            None => json!({ "via": via }),
        })
    }

    fn post(
        &mut self,
        cmd_id: &str,
        events: &[plan::PlannedEvent],
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        self.b.input.post(events, self.cfg.mode, target).inspect_err(|e| {
            // Part of the events may have gone out: let go of anything
            // the agent still holds before reporting the failure.
            let released = self.release_input();
            if !released.is_empty() {
                self.log.push(format!("released after a failed post: {released:?}"));
            }
            if self.cfg.platform.as_deref() == Some("windows")
                && self.cfg.mode == Mode::Background
                && e == "off_target_window"
                && let Some(hint) = refusal_hint(events)
            {
                self.refusals.push(InputRefusal {
                    cmd_id: cmd_id.to_string(),
                    hint,
                });
            }
        })
    }

    /// Whether keys would land in a password field of the bound target: the
    /// last element line focused one, it has keyboard focus, or the last
    /// click landed in one. Reads roles, frames and focus only (no value).
    /// Fails closed: a read that fails (a timeout, a dead bus) or no frame
    /// to read it for counts as a password field. In explicitly consented
    /// desktop Drive, a native backend can verify only the real focused text
    /// control locally; unknown or secure focus is still blocked.
    fn types_into_secure(&mut self) -> bool {
        if self.secure_focus {
            return true;
        }
        let Some(target) = self.binding() else {
            if self.cfg.mode == Mode::Drive && self.cfg.drive_consent {
                let focus = self.b.ax.desktop_focus_safety();
                if focus == crate::backend::FocusSafety::PlainText {
                    return false;
                }
                self.log.push(format!("desktop focus unverified/secure: {focus:?}"));
            }
            return true;
        };
        let (clicked, m) = match self.clicked {
            Some((p, m)) => (Some(p), m),
            None => match self.frames.back() {
                Some((_, m)) => (None, *m),
                None => return true,
            },
        };
        match self.b.ax.tree(target, m.region, m.frame) {
            Ok(tree) => privacy::types_into_secure(&tree, target, clicked),
            Err(e) => {
                self.log
                    .push(format!("focus read failed, counted as a password field: {e}"));
                true
            }
        }
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.b.input.let_go()
        } else {
            self.b.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }
    pub fn set_confirm_hook(&mut self, hook: Box<dyn FnMut(&str, f64) -> bool + Send>) {
        self.confirm_hook = Some(hook);
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    /// MiniSkydive set_soft_pause: pause dispatch at the next command
    /// boundary (<=6s) without killing the session/KV cache. Steering
    /// sets this before superseding the task.
    pub fn soft_pause_handle(&self) -> Arc<AtomicBool> {
        self.soft_pause.clone()
    }
    pub fn set_soft_pause(&self, paused: bool) {
        self.soft_pause.store(paused, Ordering::SeqCst);
    }

    pub fn poll_user(&mut self) -> Result<Decision, String> {
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; the clients
    /// have no launcher yet, so acting says so instead of acknowledging it.
    fn open(&self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        if let CaptureScope::Private { name: target, .. } = &self.cfg.scope
            && app(name) != app(target)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        Err("bad_command: this client cannot open apps or folders yet".into())
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Value, String> {
        let target = self.binding().ok_or("no_target_app")?;
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        let (_, table) = self.tables.iter().find(|(t, _)| *t == r.table).ok_or("stale_target")?;
        let el = table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?;
        // Re-read: the element must still be there with the same role, name and frame.
        let m = self.frames.back().map(|(_, m)| *m).ok_or("no_frame_mapping")?;
        let tree = self.b.ax.tree(target, m.region, m.frame)?;
        let (now, _) = privacy::element_table(&tree, target, m.frame);
        let same = |e: &AxElement| {
            e.role == el.role
                && (
                    e.title.as_ref(),
                    e.label.as_ref(),
                    e.placeholder.as_ref(),
                    e.id.as_ref(),
                ) == (
                    el.title.as_ref(),
                    el.label.as_ref(),
                    el.placeholder.as_ref(),
                    el.id.as_ref(),
                )
                && (e.x - el.x).abs() <= 1
                && (e.y - el.y).abs() <= 1
                && (e.w - el.w).abs() <= 1
                && (e.h - el.h).abs() <= 1
        };
        let current = now.into_iter().find(same).ok_or("stale_target")?;
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        if current.enabled == Some(false) && action != AxAction::Focus {
            return Err("element_disabled".into());
        }
        // Background mode must not steal foreground focus (#747): a Focus
        // action (or Press on a text field, which focuses) is refused
        // recoverably so the planner can use coordinates or ask for Drive.
        // Dry-run above already planned it without posting anything.
        // A password row: every element line on it would focus it (`type #N`
        // focuses it before the keys), so in Background it is refused here,
        // before the `secure_field` check, whether or not the line carries the
        // yes: the user is never asked for a line that cannot run.
        let secure_row = current.role == privacy::SECURE_ROLE;
        if self.cfg.mode == Mode::Background && secure_row {
            return Err(privacy::SECURE_BACKGROUND_FOCUS.into());
        }
        if self.cfg.mode == Mode::Background
            && (matches!(action, AxAction::Focus)
                || (matches!(action, AxAction::Press)
                    && matches!(current.role.as_str(), "field" | "combobox" | "document")))
        {
            return Err(
                "background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode"
                    .into(),
            );
        }
        let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
        if self.cfg.mode == Mode::DryRun {
            let verb = match action {
                AxAction::Press => "press",
                AxAction::Focus => "focus",
                AxAction::Insert(_) => "insert",
            };
            return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{n}")], "element": read_back }));
        }
        // Focus moves to this element (or stays where it was if acting fails).
        self.clicked = None;
        let secure = current.role == privacy::SECURE_ROLE;
        if secure && let AxAction::Insert(text) = &action {
            // Never typed into without the user's yes on this line. With it:
            // AX focus, then the keys (a password field's value is never read
            // or set through accessibility).
            if c.confirmed != Some(true) {
                return Err(privacy::SECURE_FIELD.into());
            }
            self.b.ax.act(target, &current, &AxAction::Focus)?;
            self.secure_focus = true;
            let events = plan::plan(&Line::Type { text: text.clone() }, &m)?;
            let via = self.post(&c.cmd_id, &events, Some(target))?;
            return Ok(json!({ "via": via, "element": read_back }));
        }
        let via = self.b.ax.act(target, &current, &action)?;
        self.secure_focus = secure;
        Ok(json!({ "via": via, "element": read_back }))
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover follows the macOS client: it applies while commands are in
    /// flight or the agent holds a key or button, and not in background or
    /// guide mode (the user keeps working elsewhere there). Esc twice applies
    /// in every mode. Both let go of whatever the agent holds.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        let escape = matches!(e.kind, crate::safety::UserEventKind::KeyDown { escape: true });
        if !escape && self.confirm_grace_until.is_some_and(|t| Instant::now() < t) {
            self.log
                .push("confirm grace: ignored user input right after confirm decision".into());
            return Ok(Decision::Ignore);
        }
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        let busy = interrupts && (!self.queue.is_empty() || !self.b.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        let released = self.release_input();
        self.wake = None;
        let cmd_ids: Vec<String> = self.queue.drain(..).map(|c| c.cmd_id).collect();
        let at = self.now();
        self.finished.extend(cmd_ids.iter().map(|id| CommandResult {
            cmd_id: id.clone(),
            ok: false,
            at,
            error: Some("bad_command: interrupted by the user".into()),
            observed: None,
        }));
        let nack = InputNack {
            scope,
            cmd_ids,
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        self.send_results()?;
        Ok(d)
    }

    /// `client.state` with the pointer and held keys. `frontmost` is the
    /// frontmost app instance; only the target's name is ever sent.
    pub fn send_state(
        &mut self,
        held: Vec<String>,
        pointer: Point,
        frontmost: Option<TargetBinding>,
    ) -> Result<(), String> {
        let state = ClientState {
            held,
            frontmost_app: privacy::frontmost_for_wire(frontmost, &self.cfg.scope),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            ax_focus: None,
        };
        self.send(ev::CLIENT_STATE, &state)
    }

    /// The CLI prints these once at exit, after releasing input.
    pub fn refusal_hints(&self) -> impl Iterator<Item = String> + '_ {
        self.refusals.iter().map(|r| format!("{}: {}", r.cmd_id, r.hint))
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        let _ = self.release_input();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refusal_hint_needs_one_unambiguous_input_family() {
        use crate::lines::parse;
        use crate::plan::plan;
        let m = Mapping {
            region: [0.0, 0.0, 10.0, 10.0],
            frame: [10, 10],
        };
        let planned = |l: &str| plan(&parse(l).unwrap(), &m).unwrap();
        assert_eq!(refusal_hint(&planned("click 1 1")), Some(POINTER_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned(r#"type "x""#)), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("press a")), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("wait 10")), None, "sleeps only");
        assert_eq!(refusal_hint(&[]), None, "nothing to post");
        let mixed = [planned("click 1 1"), planned("press a")].concat();
        assert_eq!(refusal_hint(&mixed), None, "both families: no guess");
    }

    #[test]
    fn only_non_safety_refusals_are_recoverable() {
        assert!(recoverable("no_frame_mapping"));
        assert!(recoverable("off_target_window: JayFlow controls are protected"));
        assert!(recoverable("bad_command: unknown line"));
        assert!(!recoverable("bad_command: stopped by the user"));
        assert!(!recoverable("secure_field"));
        assert!(!recoverable("consent_denied"));
        assert!(recoverable("unknown_element: #3"));
        assert!(!recoverable("no_target_app"));
        assert!(!recoverable("bad_command: interrupted by the user"));
        assert!(safe_auto_confirm(
            "press return (the focused element is unknown)",
            false
        ));
        assert!(safe_auto_confirm("press space", false));
        assert!(!safe_auto_confirm("press return to send message", false));
        assert!(!safe_auto_confirm("press return (password field)", true));
        assert!(!safe_auto_confirm("click delete", false));
    }

    #[test]
    fn cycle_detection_lengths_1_to_3() {
        let v = |xs: &[&str]| xs.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(detect_cycle(&v(&["click 1 2", "click 1 2"])), Some(1));
        assert_eq!(
            detect_cycle(&v(&["click 1 2", "press ctrl+s", "click 1 2", "press ctrl+s"])),
            Some(2)
        );
        assert_eq!(detect_cycle(&v(&["a", "b", "c", "a", "b", "c"])), Some(3));
        assert_eq!(detect_cycle(&v(&["a", "b", "c", "d"])), None);
    }
    #[test]
    fn flower_loop_guards() {
        // Frame reuse: never after actions, drawing, or forced fresh.
        assert!(frame_reuse_allowed(0, false, false, false));
        assert!(!frame_reuse_allowed(0, false, false, true), "never reuse in Drive");
        assert!(!frame_reuse_allowed(1, false, false, false));
        assert!(!frame_reuse_allowed(0, true, false, false));
        assert!(!frame_reuse_allowed(0, false, true, false));
        assert!(is_drawing_line("drag 960 410 960 604"));
        assert!(!is_drawing_line("click 960 540"));
        // Palette sweep y=84 varying x (flower run).
        let sweep: Vec<(i64, i64)> = (0..8).map(|i| (864 + i * 35, 84)).collect();
        assert!(palette_sweep(&sweep));
        assert!(!palette_sweep(&[(864, 84), (899, 84), (960, 540)]));
        // Escalation: feedback, replan, stop.
        assert_eq!(cycle_escalation(1), 0);
        assert_eq!(cycle_escalation(2), 1);
        assert_eq!(cycle_escalation(3), 1);
        assert_eq!(cycle_escalation(4), 2);
    }
    #[test]
    fn flower_101s_log_sequence_cycle() {
        let seq = [
            "click 796 88 left",
            "wait 500",
            "drag 960 324 960 756",
            "wait 500",
            "click 796 88 left",
            "wait 500",
            "drag 960 324 960 756",
            "wait 500",
        ];
        let sigs: Vec<String> = seq
            .iter()
            .filter(|l| !is_noop_line(l))
            .map(|l| action_signature(l))
            .collect();
        assert_eq!(sigs.len(), 4, "waits excluded from signatures");
        assert_eq!(detect_cycle(&sigs), Some(2), "click/drag cycle detected despite waits");
        assert!(is_noop_line("wait 500"));
        assert!(!is_noop_line("click 796 88 left"));
        assert_eq!(cycle_escalation(4), 2);
    }
    #[test]
    fn shape_verbs_parse_and_path() {
        let e = parse_shape_verb("note shape ellipse 900 300 1020 420")
            .unwrap()
            .unwrap();
        assert_eq!(e.kind, "ellipse");
        assert_eq!(e.points.len(), 49);
        assert_eq!(e.points.first(), e.points.last(), "ellipse closed");
        let l = parse_shape_verb("shape line 960 604 960 864").unwrap().unwrap();
        assert_eq!(l.points, vec![(960, 604), (960, 864)]);
        let st = parse_shape_verb("note stroke 1 2 3 4 5 6").unwrap().unwrap();
        assert_eq!(st.points.len(), 3);
        let r = parse_shape_verb("note shape rect 10 10 50 40").unwrap().unwrap();
        assert_eq!(r.points.len(), 5);
        assert!(parse_shape_verb("note PARTS: stem=PENDING").is_none());
        assert!(parse_shape_verb("click 1 2").is_none());
        assert!(parse_shape_verb("note shape ellipse 1 2 3").unwrap().is_err());
        assert!(is_drawing_line("note shape ellipse 900 300 1020 420"));
        // flower5: checklist feedback + frame-pixel center (not NORM1000)
        assert!(next_part_hint(0).contains("NEXT part is stem"));
        assert!(next_part_hint(1).contains("leaf-left"));
        assert!(next_part_hint(9).contains("complete"));
        let m = crate::plan::Mapping { region: [0.0, 0.0, 1920.0, 1080.0], frame: [1920, 1080] };
        assert_eq!(m.to_global(960, 540).unwrap(), (960.5, 540.5));
        assert!(m.to_global(500, 780).unwrap().0 < 960.0, "500 is left of center");
    }
    #[test]
    fn frame_diff_and_ink_verbs() {
        assert_eq!(frame_diff_ratio(&[1, 2, 3], &[1, 2, 3]), 0.0);
        assert!(frame_diff_ratio(&vec![0u8; 4096], &vec![255u8; 4096]) > 0.9);
        assert_eq!(ink_verb("ellipse 500 500 80 40"), Some(("ellipse", "500 500 80 40")));
        assert_eq!(ink_verb("click 1 2"), None);
    }
}
