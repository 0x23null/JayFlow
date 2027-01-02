#![cfg_attr(windows, windows_subsystem = "windows")]
mod engine;
mod guidance;
mod prefs;
#[cfg(not(windows))]
mod preview;
mod runtime;
mod voice;
mod windows_ui;
use eframe::egui::{self, Color32 as C, RichText as Rich};
use engine::{ConsentChoice, Event, Job, Provider, Settings};
use freefall_client_core::protocol::Mode;
use std::{
    sync::mpsc::{self, Receiver, Sender},
    time::{Duration, Instant},
};

const BG: C = C::from_rgb(13, 18, 27);
const SURFACE: C = C::from_rgb(24, 32, 45);
const BORDER: C = C::from_rgb(48, 61, 80);
const TEXT: C = C::from_rgb(235, 242, 249);
const MUTED: C = C::from_rgb(151, 165, 183);
const MINT: C = C::from_rgb(115, 228, 198);
const RED: C = C::from_rgb(255, 121, 136);
const AMBER: C = C::from_rgb(248, 186, 112);
const UNVERIFIED_COMPLETION: &str = "Đã kết thúc · chưa xác minh";
const CANCELLED_STATUS: &str = "Đã dừng";

/// The runner's Ok confirms only that the action loop ended, not that the
/// requested desktop outcome was observed. Keep both result surfaces honest.
fn completion_label(demo: bool) -> &'static str {
    if demo {
        "Hoàn thành mô phỏng offline"
    } else {
        UNVERIFIED_COMPLETION
    }
}

fn status_tint(status: &str, error: bool) -> C {
    match status {
        UNVERIFIED_COMPLETION | CANCELLED_STATUS => AMBER,
        _ if error => RED,
        _ => MINT,
    }
}

#[derive(PartialEq, Eq, Clone, Copy, Debug)]
enum PillState {
    Disconnected,
    Ready,
    Editing,
    Running,
    Listening,
    Paused,
}
/// Editor grows with the prompt so the full command stays visible
/// instead of clipping in a narrow single line (maintainer screenshot).
fn editor_rows(prompt: &str) -> usize {
    let lines = prompt.lines().count().max(1);
    let wrapped = prompt.chars().count() / 52 + 1;
    lines.max(wrapped).clamp(1, 3)
}
fn derive_pill_state(
    connected: bool,
    running: bool,
    listening: bool,
    paused: bool,
    editing: bool,
) -> PillState {
    if paused {
        PillState::Paused
    } else if listening {
        PillState::Listening
    } else if running {
        PillState::Running
    } else if editing {
        PillState::Editing
    } else if !connected {
        PillState::Disconnected
    } else {
        PillState::Ready
    }
}
#[derive(PartialEq, Eq)]
enum Page {
    Home,
    Settings,
}
struct App {
    settings: Settings,
    page: Page,
    top: bool,
    prompt: String,
    status: String,
    answer: String,
    live_message: String,
    bubble_dismissed: bool,
    log: Vec<String>,
    actions: usize,
    error: bool,
    job: Option<Job>,
    consent: Option<(Mode, String, Sender<ConsentChoice>)>,
    confirm: Option<(String, Instant, Sender<bool>)>,
    since: Option<Instant>,
    duration: Option<Duration>,
    closing: bool,
    details: bool,
    hotkey: Option<windows_ui::Hotkey>,
    excluded: bool,
    pill_input: (bool, bool),
    voice: Option<voice::VoiceJob>,
    mic_question: bool,
    voice_approved: bool,
    runtime_rx: Option<Receiver<Result<std::path::PathBuf, String>>>,
    runtime_ready: bool,
    smoke: bool,
    last_height: f32,
    last_width: f32,
    collapsed: bool,
    focus_prompt: bool,
    last_foreground: Option<windows_ui::Foreground>,
    save_status: String,
    run_mode: Mode,
    local_launch: bool,
    running_prompt: String,
    steer: Vec<String>,
}
impl App {
    fn new(ctx: &egui::Context, smoke: bool) -> Self {
        configure(ctx);
        let (mut settings, top) = if smoke {
            (Settings::default(), true)
        } else {
            prefs::load()
        };
        if smoke {
            settings.demo = true;
        }
        let runtime_ready = runtime::detected().is_some();
        let runtime_rx = if cfg!(windows) && !smoke && !runtime_ready && runtime::embedded() {
            let (tx, rx) = mpsc::channel();
            let c = ctx.clone();
            std::thread::spawn(move || {
                let _ = tx.send(runtime::ensure());
                c.request_repaint();
            });
            Some(rx)
        } else {
            None
        };
        let mut a = Self {
            settings,
            page: Page::Home,
            top,
            prompt: String::new(),
            status: "Sẵn sàng".into(),
            answer: String::new(),
            live_message: String::new(),
            bubble_dismissed: false,
            log: vec![],
            actions: 0,
            error: false,
            job: None,
            consent: None,
            confirm: None,
            since: None,
            duration: None,
            closing: false,
            details: false,
            hotkey: if smoke {
                None
            } else {
                Some(windows_ui::Hotkey::new(ctx.clone()))
            },
            excluded: false,
            pill_input: (false, false),
            voice: None,
            mic_question: false,
            voice_approved: false,
            runtime_rx,
            runtime_ready,
            smoke,
            last_height: 0.,
            last_width: 0.,
            collapsed: !smoke,
            focus_prompt: true,
            last_foreground: windows_ui::external_foreground(),
            save_status: String::new(),
            run_mode: Mode::Drive,
            local_launch: false,
            running_prompt: String::new(),
            steer: Vec::new(),
        };
        if smoke {
            a.prompt = "Mở ứng dụng ghi chú".into();
            a.start()
        }
        a
    }
    fn busy(&self) -> bool {
        self.job.is_some() || self.voice.is_some()
    }
    fn start(&mut self) {
        if self.busy() {
            return;
        }
        self.error = false;
        self.answer.clear();
        self.live_message.clear();
        self.bubble_dismissed = false;
        self.log.clear();
        self.actions = 0;
        self.duration = None;
        self.details = false;
        self.page = Page::Home;
        // Selecting "Thao tác" and pressing its explicit action button is
        // followed by the actual-recipient + desktop-control consent screen.
        let mut settings = self.settings.clone();
        self.local_launch = settings.mode == Mode::Drive
            && !settings.demo
            && engine::quick_action(&self.prompt).is_some();
        if self.local_launch {
            self.log
                .push("Mở ứng dụng cục bộ · không gọi AI hoặc chia sẻ màn hình".into());
        } else if settings.mode == Mode::Drive {
            if let Some(target) = engine::background_lane(&self.prompt) {
                settings.mode = Mode::Background;
                settings.target = target.into();
                self.log.push(format!(
                    "lane: background ({target}) — chuột của bạn vẫn tự do"
                ));
            } else {
                self.log
                    .push("lane: drive — agent dùng con trỏ thật, Esc×2 để dừng".into());
            }
        }
        settings.drive_approved = settings.mode == Mode::Drive;
        self.run_mode = settings.mode;
        self.running_prompt = self.prompt.clone();
        if settings.drive_approved
            && !settings.demo
            && !self.smoke
            && !self.local_launch
            && settings.validate(&self.prompt).is_ok()
        {
            if let Some(previous) = self.last_foreground {
                windows_ui::restore_foreground(previous);
            }
        }
        match engine::launch(settings, self.prompt.clone()) {
            Ok(job) => {
                self.prompt.clear();
                self.job = Some(job);
                self.since = Some(Instant::now());
                self.status = "Đang chuẩn bị…".into();
                if !self.smoke {
                    self.collapsed = true;
                }
            }
            Err(e) => {
                self.status = "Không thể bắt đầu".into();
                self.answer = e;
                self.error = true;
                if !self.smoke {
                    self.collapsed = false;
                    self.focus_prompt = true;
                }
            }
        }
    }
    fn stop(&mut self) {
        self.steer.clear();
        if let Some((_, _, answer)) = self.confirm.take() {
            let _ = answer.send(false);
        }
        if let Some(j) = &self.job {
            j.stop();
            self.status = "Đang dừng…".into()
        }
        if let Some(v) = &self.voice {
            v.cancel();
        }
        if let Some((_, _, tx)) = self.consent.take() {
            let _ = tx.send(ConsentChoice::Deny);
        }
    }
    fn begin_voice(&mut self) {
        if self.job.is_some() {
            return;
        }
        if let Some(v) = &self.voice {
            v.finish();
            self.status = "Đang nhận dạng…".into();
            return;
        }
        if !self.voice_approved {
            self.mic_question = true;
            return;
        }
        let key = if self.settings.provider == Provider::Gemini && !self.settings.key.is_empty() {
            self.settings.key.clone()
        } else {
            prefs::load_key(Provider::Gemini).unwrap_or_default()
        };
        let key = if key.is_empty() {
            std::env::var("GEMINI_API_KEY").unwrap_or_default()
        } else {
            key
        };
        match voice::start(key) {
            Ok(v) => {
                self.voice = Some(v);
                self.status = "Đang nghe…".into();
                self.error = false;
            }
            Err(e) => {
                self.status = e;
                self.error = true;
            }
        }
    }
    fn drain(&mut self) {
        if let Some(rx) = &self.runtime_rx {
            if let Ok(result) = rx.try_recv() {
                match result {
                    Ok(path) => {
                        self.settings.python = path.to_string_lossy().into();
                        self.runtime_ready = true
                    }
                    Err(e) => {
                        self.status = e;
                        self.error = true
                    }
                }
                self.runtime_rx = None;
            }
        }
        if let Some(v) = &self.voice {
            let events = v.rx.try_iter().collect::<Vec<_>>();
            for e in events {
                match e {
                    voice::VoiceEvent::Status(s) => self.status = s,
                    voice::VoiceEvent::Transcript(s) => {
                        self.prompt = s;
                        self.voice = None;
                        self.focus_prompt = true;
                        self.status = "Đã nhận giọng nói · kiểm tra rồi chạy".into();
                    }
                    voice::VoiceEvent::Error(s) => {
                        self.voice = None;
                        self.status = s;
                        self.error = true;
                    }
                }
            }
        }
        for _ in 0..150 {
            let Some(job) = self.job.as_ref() else { break };
            let cancelled = job.cancel.load(std::sync::atomic::Ordering::SeqCst);
            let e = match job.rx.try_recv() {
                Ok(e) => e,
                Err(mpsc::TryRecvError::Empty) => break,
                Err(mpsc::TryRecvError::Disconnected) => {
                    // No terminal event. Do not replay a potentially partial task.
                    self.steer.clear();
                    Event::Finished(Err(
                        "Phiên bị ngắt. Kiểm tra màn hình trước khi thử lại.".into()
                    ))
                }
            };
            match e {
                Event::Status(s) => {
                    let s = engine::rebrand(&s);
                    if !cancelled {
                        if !self.smoke && s == "Working in selected app" {
                            self.collapsed = true;
                        }
                        self.status = translate_status(&s)
                    }
                }
                Event::Log(s) => {
                    let s = engine::rebrand(&s);
                    if let Some(reply) = s.strip_prefix("reply: ") {
                        if !self.answer.is_empty() {
                            self.answer.push('\n')
                        }
                        self.answer.push_str(reply);
                        continue;
                    } else if let Some(reply) = s.strip_prefix("say: ") {
                        self.live_message = reply.to_owned();
                        continue;
                    }
                    if s == "action: acknowledged" {
                        self.actions += 1;
                        if !cancelled {
                            self.status = "Đang thao tác…".into()
                        }
                    }
                    if !self.settings.demo && !safe_stage(&s) {
                        continue;
                    }
                    let t = self.since.map(|i| i.elapsed().as_secs_f32()).unwrap_or(0.0);
                    self.log.push(format!("[t+{t:.1}s] {s}"));
                    if self.log.len() > 2000 {
                        self.log.remove(0);
                    }
                }
                Event::Consent {
                    mode,
                    question,
                    answer,
                } => {
                    self.collapsed = false;
                    if cancelled {
                        let _ = answer.send(ConsentChoice::Deny);
                    } else {
                        self.status = "Cần bạn xác nhận".into();
                        self.consent = Some((mode, question, answer));
                    }
                }
                Event::Confirm {
                    summary,
                    deadline,
                    answer,
                } => {
                    self.page = Page::Home;
                    self.collapsed = false;
                    self.bubble_dismissed = false;
                    if cancelled {
                        let _ = answer.send(false);
                    } else {
                        self.status = "Chờ bạn duyệt".into();
                        self.confirm = Some((summary, deadline, answer));
                    }
                }
                Event::Finished(r) => {
                    self.confirm = None;
                    if !self.closing && !self.steer.is_empty() {
                        let extra = self.steer.remove(0);
                        self.job = None;
                        self.consent = None;
                        self.prompt = format!(
                            "{}. Bổ sung từ người dùng trong lúc đang làm: {}",
                            self.running_prompt, extra
                        );
                        self.status = "Đang chạy lại với lệnh bổ sung…".into();
                        self.start();
                        continue;
                    }
                    if !self.smoke {
                        self.collapsed = true;
                    }
                    self.bubble_dismissed = false;
                    self.duration = self.since.take().map(|t| t.elapsed());
                    self.consent = None;
                    self.job = None;
                    if cancelled || matches!(&r, Err(e) if e == "Stopped by you.") {
                        self.status = CANCELLED_STATUS.into();
                        self.answer =
                            "Đã dừng. Kiểm tra các thao tác đã thực hiện trước khi chạy tiếp."
                                .into();
                        self.error = false;
                        break;
                    }
                    match r {
                        Ok(()) if self.local_launch => {
                            self.status = "Đã gửi lệnh mở ứng dụng".into();
                            self.answer = if engine::quick_action(&self.running_prompt)
                                == Some(engine::QuickAction::YouTube)
                            {
                                "Đã gửi yêu cầu mở YouTube đến trình duyệt mặc định. Kiểm tra thẻ vừa mở.".into()
                            } else {
                                "Windows đã nhận lệnh. Kiểm tra cửa sổ vừa mở. Không gọi AI hoặc chia sẻ màn hình.".into()
                            };
                            self.error = false;
                        }
                        Ok(()) => {
                            self.status = completion_label(self.settings.demo).into();
                            self.error = false;
                            if self.answer.is_empty() {
                                self.answer = if !self.live_message.is_empty() {
                                    self.live_message.clone()
                                } else if self.settings.demo {
                                    "Đây là bản mô phỏng. Không gọi AI, không dùng màn hình hay điều khiển máy.".into()
                                } else {
                                    "Chưa xác minh kết quả thực tế. Kiểm tra màn hình; mở Chi tiết để xem các thao tác.".into()
                                };
                            }
                        }
                        Err(e) => {
                            let e = engine::rebrand(&e);
                            self.status = "Không thực hiện được".into();
                            self.answer = match self.log.iter().rev().find(|s| s.contains("review=") || s.contains("refusal=") || s.ends_with("action: acknowledged")).map(String::as_str) {
                                Some(s) if s.ends_with("review=focus_changed") || s.ends_with("refusal=off_target_window") => "Cửa sổ đích đã thay đổi. Kiểm tra lại cửa sổ trước khi thử lại.".into(),
                                Some(s) if s.ends_with("review=expired") => "Hết giờ duyệt. Hành động đã bị hủy.".into(),
                                Some(s) if s.ends_with("review=denied") => "Bạn đã từ chối hành động.".into(),
                                Some(s) if s.ends_with("refusal=secure_field") => "Ô nhập đang được bảo vệ hoặc không thể xác minh. Hãy kiểm tra ô đang chọn.".into(),
                                _ => e,
                            };
                            self.error = true;
                        }
                    }
                }
            }
        }
    }
    // Only fixed fields and allowlisted stage telemetry can leave the UI.
    fn diagnostics(&self) -> String {
        let stages = self
            .log
            .iter()
            .filter_map(|line| {
                let (_, stage) = line.split_once("] ")?;
                safe_stage(stage).then_some(stage)
            })
            .collect::<Vec<_>>()
            .join("\n");
        format!(
            "JayFlow {}\nmode={:?} local_launch={} demo={} error={} stopped={} actions={} duration_ms={}\n{}",
            env!("CARGO_PKG_VERSION"),
            self.run_mode,
            self.local_launch,
            self.settings.demo,
            self.error,
            self.status == CANCELLED_STATUS,
            self.actions,
            self.duration.unwrap_or_default().as_millis(),
            stages
        )
    }
    fn connected(&self) -> bool {
        self.settings.demo
            || self.settings.provider.key_env().is_none()
            || !self.settings.key.is_empty()
    }
    fn pill_state(&self) -> PillState {
        derive_pill_state(
            self.connected(),
            self.job.is_some(),
            self.voice.is_some(),
            self.consent.is_some() || self.confirm.is_some(),
            !self.collapsed,
        )
    }
    /// DeskDive/Jay pill: orb + status/editor on the pill itself, gear on
    /// the pill, Stop always reserved while running. No panel-first UI.
    fn pill(&mut self, ui: &mut egui::Ui, ctx: &egui::Context) {
        let state = self.pill_state();
        let busy = self.busy();
        egui::Frame::new()
            .fill(BG)
            .stroke(egui::Stroke::new(1.0_f32, BORDER))
            .corner_radius(29)
            .inner_margin(egui::Margin::symmetric(10, 8))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    // Orb: drag body beside it, click opens editor/settings.
                    let (rect, orb) =
                        ui.allocate_exact_size(egui::vec2(36., 36.), egui::Sense::click_and_drag());
                    let tint = match state {
                        PillState::Disconnected => MUTED,
                        PillState::Running | PillState::Listening => MINT,
                        PillState::Paused => AMBER,
                        _ => MINT,
                    };
                    for (r, c) in [(17., C::from_rgb(39, 84, 80)), (12., tint), (6., BG)] {
                        ui.painter().circle_filled(rect.center(), r, c);
                    }
                    if orb.drag_started() {
                        ctx.send_viewport_cmd(egui::ViewportCommand::StartDrag)
                    }
                    if orb.clicked() {
                        self.collapsed = false;
                        self.focus_prompt = true;
                    }
                    match state {
                        PillState::Disconnected => {
                            let label = ui.add(
                                egui::Label::new(
                                    Rich::new(if self.settings.mode == Mode::Drive {
                                        "Nhập lệnh · thử “mở Notepad”"
                                    } else {
                                        "Nhập lệnh · cần thiết lập AI"
                                    }).strong().size(14.),
                                )
                                .sense(egui::Sense::click()),
                            );
                            if label.clicked() {
                                self.collapsed = false;
                                self.focus_prompt = true;
                            }
                            ui.with_layout(
                                egui::Layout::right_to_left(egui::Align::Center),
                                |ui| {
                                    if ui
                                        .add(
                                            egui::Button::new(
                                                Rich::new("Cài đặt AI").strong().color(BG),
                                            )
                                            .fill(MINT)
                                            .corner_radius(16)
                                            .min_size(egui::vec2(118., 36.)),
                                        )
                                        .clicked()
                                    {
                                        self.page = Page::Settings;
                                    }
                                },
                            );
                        }
                        PillState::Ready => {
                            let label = ui.add(
                                egui::Label::new(
                                    Rich::new("Sẵn sàng · nhấn để nhập lệnh").size(13.),
                                )
                                .sense(egui::Sense::click()),
                            );
                            if label.clicked() {
                                self.collapsed = false;
                                self.focus_prompt = true;
                            }
                            ui.with_layout(
                                egui::Layout::right_to_left(egui::Align::Center),
                                |ui| {
                                    if ui
                                        .add(egui::Button::new("⚙").corner_radius(16).min_size(egui::vec2(40., 36.)))
                                        .on_hover_text("Cài đặt AI")
                                        .clicked()
                                    {
                                        self.page = Page::Settings;
                                    }
                                },
                            );
                        }
                        PillState::Editing | PillState::Running | PillState::Listening
                        | PillState::Paused => {
                            if self.collapsed && busy {
                                // Compact running pill: status, steer, Stop reserved.
                                ui.vertical(|ui| {
                                    ui.label(
                                        Rich::new(if state == PillState::Listening {
                                            "Đang nghe…"
                                        } else if state == PillState::Paused {
                                            "Đang chờ bạn xác nhận"
                                        } else if !self.steer.is_empty() {
                                            "Đang chuyển sang lệnh bổ sung"
                                        } else if self.status == "Đang dừng…" {
                                            "Đang dừng…"
                                        } else {
                                            "JayFlow đang làm"
                                        })
                                        .strong()
                                        .size(13.),
                                    );
                                    ui.label(
                                        Rich::new(format!(
                                            "{}s · {} thao tác · Esc×2 để dừng",
                                            self.since.map(|t| t.elapsed().as_secs()).unwrap_or(0),
                                            self.actions
                                        ))
                                        .size(10.)
                                        .color(MUTED),
                                    );
                                });
                                ui.with_layout(
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        if ui
                                            .add(
                                                egui::Button::new(
                                                    Rich::new("Dừng").strong().color(BG),
                                                )
                                                .fill(RED)
                                                .corner_radius(16)
                                                .min_size(egui::vec2(72., 36.)),
                                            )
                                            .clicked()
                                        {
                                            self.stop();
                                        }
                                        if state == PillState::Listening {
                                            if ui
                                                .add(egui::Button::new("Xong").corner_radius(16).min_size(egui::vec2(62., 36.)))
                                                .clicked()
                                            {
                                                self.begin_voice();
                                            }
                                        } else if ui
                                            .add(egui::Button::new("Nhập thêm").corner_radius(16).min_size(egui::vec2(92., 36.)))
                                            .on_hover_text("Nhập yêu cầu bổ sung")
                                            .clicked()
                                        {
                                            self.collapsed = false;
                                            self.focus_prompt = true;
                                        }
                                    },
                                );
                            } else {
                                // Editor ON the pill (text-first, DeskDive style).
                                let reserved = if busy { 252. } else { 196. };
                                let available = (ui.available_width() - reserved).max(140.);
                                let rows = editor_rows(&self.prompt);
                                let edit = ui.add(
                                    egui::TextEdit::multiline(&mut self.prompt)
                                        .desired_rows(rows)
                                        .hint_text(if busy {
                                            "Nhập thêm yêu cầu…"
                                        } else {
                                            "Bạn muốn làm gì?"
                                        })
                                        .desired_width(available)
                                        .font(egui::TextStyle::Heading)
                                        .frame(false),
                                );
                                if self.focus_prompt {
                                    edit.request_focus();
                                    self.focus_prompt = false;
                                }
                                let entered = edit.has_focus()
                                    && ctx.input(|i| {
                                        i.key_pressed(egui::Key::Enter) && !i.modifiers.shift
                                    });
                                if entered {
                                    while self.prompt.ends_with('\n') {
                                        self.prompt.pop();
                                    }
                                }
                                ui.with_layout(
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        if busy {
                                            if ui
                                                .add(
                                                    egui::Button::new(
                                                        Rich::new("Dừng").strong().color(BG),
                                                    )
                                                    .fill(RED)
                                                    .corner_radius(16)
                                                    .min_size(egui::vec2(72., 36.)),
                                                )
                                                .clicked()
                                            {
                                                self.stop();
                                            }
                                            if ui
                                                .add(
                                                    egui::Button::new(
                                                        Rich::new("Gửi thêm").strong().color(BG),
                                                    )
                                                    .fill(MINT)
                                                    .corner_radius(16)
                                                    .min_size(egui::vec2(92., 36.)),
                                                )
                                                .on_hover_text("Dừng lượt hiện tại và chạy lại kèm lệnh bổ sung")
                                                .clicked()
                                                && !self.prompt.trim().is_empty()
                                                && self.prompt != self.running_prompt
                                            {
                                                self.stop();
                                                self.steer.push(std::mem::take(&mut self.prompt));
                                            }
                                        } else {
                                            if ui
                                                .add(egui::Button::new("⚙").corner_radius(16).min_size(egui::vec2(40., 36.)))
                                                .on_hover_text("Cài đặt AI")
                                                .clicked()
                                            {
                                                self.page = Page::Settings;
                                            }
                                            if ui
                                                .add(
                                                    egui::Button::new(
                                                        Rich::new(if self.settings.mode == Mode::Guide {
                                                            "Hỏi"
                                                        } else {
                                                            "Chạy"
                                                        })
                                                        .strong()
                                                        .color(BG),
                                                    )
                                                    .fill(MINT)
                                                    .corner_radius(16)
                                                    .min_size(egui::vec2(72., 36.)),
                                                )
                                                .clicked()
                                                || entered
                                            {
                                                self.start();
                                            }
                                            // Mode chip: Guide vs Drive, on the pill.
                                            let mode_label = match self.settings.mode {
                                                Mode::Guide => "Hướng dẫn",
                                                Mode::Background => "App riêng",
                                                _ => "Thao tác",
                                            };
                                            if ui
                                                .add(egui::Button::new(Rich::new(mode_label).size(11.).color(MINT)).corner_radius(16).min_size(egui::vec2(76., 36.)))
                                                .on_hover_text("Chuyển Hướng dẫn / Thao tác")
                                                .clicked()
                                            {
                                                self.settings.mode = if self.settings.mode == Mode::Guide {
                                                    Mode::Drive
                                                } else {
                                                    Mode::Guide
                                                };
                                            }
                                        }
                                    },
                                );
                            }
                        }
                    }
                });
            });
        // Outcome card below the pill; never shifts the Stop hit target.
        if self.bubble_visible() && (busy || !self.answer.is_empty() || self.error) {
            self.outcome_card(ui, ctx);
        }
    }
    fn outcome_card(&mut self, ui: &mut egui::Ui, ctx: &egui::Context) {
        // Lean DeskDive card: status line, answer, one footer row.
        // Details/log live behind the footer toggle, never clutter default.
        ui.add_space(6.);
        let border = if self.error {
            RED
        } else if self.confirm.is_some() {
            AMBER
        } else {
            C::from_rgb(66, 89, 120)
        };
        egui::Frame::new()
            .fill(C::from_rgb(15, 23, 40))
            .stroke(egui::Stroke::new(1_f32, border))
            .corner_radius(14)
            .inner_margin(egui::Margin::symmetric(14, 10))
            .show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| {
                    let dot = if self.error {
                        RED
                    } else if self.confirm.is_some() {
                        AMBER
                    } else if self.busy() {
                        MINT
                    } else {
                        MUTED
                    };
                    let (rect, _) =
                        ui.allocate_exact_size(egui::vec2(9., 9.), egui::Sense::hover());
                    ui.painter().circle_filled(rect.center(), 3., dot);
                    ui.add_sized(
                        [ui.available_width() - 36., 18.],
                        egui::Label::new(
                            Rich::new(&self.status)
                                .strong()
                                .size(12.5)
                                .color(status_tint(&self.status, self.error)),
                        )
                        .truncate()
                        .halign(egui::Align::Min),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if !self.busy() && ui.small_button("×").on_hover_text("Ẩn").clicked() {
                            self.bubble_dismissed = true;
                        }
                    });
                });
                if let Some((summary, deadline, _)) = &self.confirm {
                    let left = deadline
                        .saturating_duration_since(Instant::now())
                        .as_secs_f32()
                        .ceil() as u32;
                    ui.add_space(4.);
                    ui.label(
                        Rich::new(format!("Hành động cần duyệt · tự từ chối sau {left}s"))
                            .size(13.)
                            .color(AMBER),
                    );
                    egui::ScrollArea::vertical()
                        .id_salt("confirmation_summary")
                        .max_height(100.)
                        .show(ui, |ui| {
                            ui.add(egui::Label::new(summary).wrap());
                        });
                    ui.horizontal(|ui| {
                        let mut decision = None;
                        if ui
                            .add(
                                egui::Button::new(Rich::new("Duyệt").strong().color(BG))
                                    .fill(MINT)
                                    .corner_radius(10)
                                    .min_size(egui::vec2(84., 32.)),
                            )
                            .clicked()
                        {
                            decision = Some(true);
                        }
                        if ui
                            .add(
                                egui::Button::new("Từ chối")
                                    .corner_radius(10)
                                    .min_size(egui::vec2(84., 32.)),
                            )
                            .clicked()
                        {
                            decision = Some(false);
                        }
                        if let Some(v) = decision {
                            if let Some((_, _, answer)) = self.confirm.take() {
                                let _ = answer.send(v);
                                self.collapsed = true;
                                self.status = if v {
                                    "Đang kiểm tra lại mục tiêu…"
                                } else {
                                    "Đã từ chối"
                                }
                                .into();
                            }
                        }
                    });
                    ctx.request_repaint_after(std::time::Duration::from_millis(250));
                } else if !self.bubble_message().is_empty() {
                    ui.add_space(2.);
                    egui::ScrollArea::vertical()
                        .id_salt("outcome_card")
                        .max_height(96.)
                        .stick_to_bottom(self.busy())
                        .auto_shrink([false, true])
                        .show(ui, |ui| {
                            ui.add(
                                egui::Label::new(
                                    Rich::new(self.bubble_message()).size(13.5).color(TEXT),
                                )
                                .wrap()
                                .selectable(true),
                            );
                        });
                }
                let can_edit = !self.busy()
                    && (self.error || self.status == CANCELLED_STATUS)
                    && self.prompt.is_empty()
                    && !self.running_prompt.is_empty();
                if !self.log.is_empty() || can_edit {
                    ui.add_space(4.);
                    ui.horizontal_wrapped(|ui| {
                        if can_edit
                            && ui
                                .small_button("Sửa lệnh")
                                .on_hover_text("Đưa lệnh cũ vào ô nhập để sửa. Không tự chạy lại.")
                                .clicked()
                        {
                            self.prompt.clone_from(&self.running_prompt);
                            self.collapsed = false;
                            self.focus_prompt = true;
                            self.bubble_dismissed = true;
                        }
                        if self.log.is_empty() {
                            return;
                        }
                        if ui
                            .small_button(if self.details {
                                "Ẩn chi tiết"
                            } else {
                                "Chi tiết"
                            })
                            .clicked()
                        {
                            self.details = !self.details;
                        }
                        if !self.busy()
                            && ui
                                .small_button("Sao chép chẩn đoán")
                                .on_hover_text(
                                    "Chỉ sao chép số liệu, giai đoạn và chế độ. Không lưu tệp.",
                                )
                                .clicked()
                        {
                            ctx.copy_text(self.diagnostics());
                        }
                    });
                }
                if self.details {
                    egui::ScrollArea::vertical()
                        .id_salt("outcome_details")
                        .max_height(110.)
                        .stick_to_bottom(true)
                        .show(ui, |ui| {
                            for s in &self.log {
                                ui.label(Rich::new(s).size(11.).color(MUTED));
                            }
                        });
                }
            });
    }
    fn settings(&mut self, ui: &mut egui::Ui, ctx: &egui::Context) {
        ui.label(Rich::new("Cài đặt").strong().size(21.));
        ui.label(
            Rich::new("Chỉ thiết lập một lần. Lệnh và giọng nói dùng chung trên màn hình chính.")
                .color(MUTED)
                .size(12.),
        );
        egui::ScrollArea::vertical()
            .max_height(400.)
            .show(ui, |ui| {
                section(ui, "AI MODEL");
                let old = self.settings.provider;
                egui::ComboBox::from_id_salt("provider")
                    .selected_text(self.settings.provider.name())
                    .width(ui.available_width())
                    .show_ui(ui, |ui| {
                        for p in Provider::ALL {
                            ui.selectable_value(&mut self.settings.provider, p, p.name());
                        }
                    });
                if old != self.settings.provider {
                    self.settings.model = self.settings.provider.default_model().into();
                    self.settings.fast_model.clear();
                    self.settings.key = prefs::load_key(self.settings.provider).unwrap_or_default();
                    self.settings.base_url = self.settings.provider.default_url().into();
                }
                ui.label(Rich::new("Tốc độ hành động").size(12.).color(MUTED));
                egui::ComboBox::from_id_salt("speed")
                    .selected_text(["Chậm mà chắc", "Cân bằng", "Nhanh"][self.settings.speed.min(2) as usize])
                    .width(ui.available_width())
                    .show_ui(ui, |ui| {
                        for (v, name) in [(0u8, "Chậm mà chắc"), (1, "Cân bằng"), (2, "Nhanh")] {
                            ui.selectable_value(&mut self.settings.speed, v, name);
                        }
                    });
                if self.settings.provider == Provider::MeoAi {
                    ui.label(Rich::new("Ảnh và yêu cầu gửi đến meoai.top sau khi bạn đồng ý.").size(12.).color(MUTED));
                }
                ui.label(Rich::new("Model ID").size(12.).color(MUTED));
                ui.add(
                    egui::TextEdit::singleline(&mut self.settings.model)
                        .hint_text("ID model hỗ trợ hình ảnh")
                        .desired_width(f32::INFINITY),
                );
                if self.settings.provider.key_env().is_some() {
                    ui.label(
                        Rich::new(if self.settings.key.is_empty() {
                            "API key"
                        } else {
                            "API key · đã cấu hình"
                        })
                        .size(12.)
                        .color(MUTED),
                    );
                    ui.add(
                        egui::TextEdit::singleline(&mut self.settings.key)
                            .password(true)
                            .hint_text("Nhập API key của bạn")
                            .desired_width(f32::INFINITY),
                    );
                    ui.label(
                        Rich::new("Key lưu trong kho mã hóa của tài khoản Windows.")
                            .size(11.)
                            .color(MUTED),
                    );
                }
                if self.settings.provider.uses_base_url() {
                    ui.label(Rich::new("Base URL").size(12.).color(MUTED));
                    ui.add(
                        egui::TextEdit::singleline(&mut self.settings.base_url)
                            .hint_text(self.settings.provider.default_url())
                            .desired_width(f32::INFINITY),
                    );
                    ui.label(
                        Rich::new(if self.settings.provider.local() {
                            "Chỉ địa chỉ loopback trên máy này."
                        } else {
                            "Endpoint https:// (http:// chỉ cho loopback). \
                             DeepSeek preset: XAI247, đổi sang https://api.deepseek.com nếu dùng key DeepSeek chính hãng."
                        })
                        .size(11.)
                        .color(MUTED),
                    );
                }
                ui.collapsing("Nâng cao", |ui| {
                    ui.label(
                        Rich::new("Model quyết định nhanh (cùng provider)")
                            .size(12.)
                            .color(MUTED),
                    );
                    ui.add(
                        egui::TextEdit::singleline(&mut self.settings.fast_model)
                            .hint_text("Để trống = kiểm tra cục bộ")
                            .desired_width(f32::INFINITY),
                    );
                    ui.checkbox(&mut self.settings.demo, "Mô phỏng offline (không dùng AI)");
                    if ui
                        .checkbox(&mut self.top, "Luôn nổi trên màn hình")
                        .changed()
                    {
                        ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(if self.top {
                            egui::WindowLevel::AlwaysOnTop
                        } else {
                            egui::WindowLevel::Normal
                        }));
                    }
                    if ui
                        .checkbox(
                            &mut self.mic_question,
                            "Hiển thị thông tin quyền microphone",
                        )
                        .changed()
                    {}
                    ui.label(
                        Rich::new("Chế độ app riêng (tùy chọn), chỉ điều khiển ứng dụng đã mở.")
                            .color(MUTED)
                            .size(11.),
                    );
                    ui.add(
                        egui::TextEdit::singleline(&mut self.settings.target)
                            .hint_text("notepad")
                            .desired_width(f32::INFINITY),
                    );
                    if ui.button("Dùng chế độ app riêng").clicked() {
                        self.settings.mode = Mode::Background;
                    }
                });
                ui.separator();
                if ui.button("Xoá quyền chia sẻ màn hình đã ghi nhớ").clicked() {
                    self.save_status = match prefs::clear_permissions() {
                        Ok(n) => format!("Đã xoá {n} quyền đã ghi nhớ."),
                        Err(e) => e,
                    };
                }
                section(ui, "GIỌNG NÓI & RUNTIME");
                ui.label(
                    Rich::new(
                        "Nói dùng phiên âm Gemini. Âm thanh chỉ được ghi khi bạn bấm nút Nói.",
                    )
                    .size(12.)
                    .color(MUTED),
                );
                if self.settings.provider != Provider::Gemini
                    && ui.button("Cấu hình key Gemini cho giọng nói").clicked()
                {
                    self.settings.provider = Provider::Gemini;
                    self.settings.model = "gemini-3.5-flash-lite".into();
                    self.settings.key = prefs::load_key(Provider::Gemini).unwrap_or_default();
                }
                ui.label(
                    Rich::new(if self.runtime_ready {
                        "✓ Runtime AIO sẵn sàng"
                    } else if runtime::embedded() {
                        "Runtime nằm trong EXE, tự chuẩn bị lần đầu"
                    } else {
                        "Runtime cạnh ứng dụng hoặc dùng bản AIO"
                    })
                    .color(MINT)
                    .size(12.),
                );
            });
        ui.horizontal(|ui| {
            if ui
                .add(
                    egui::Button::new(Rich::new("Lưu cài đặt").strong().color(BG))
                        .fill(MINT)
                        .corner_radius(10),
                )
                .clicked()
            {
                match prefs::save(&self.settings, self.top) {
                    Ok(()) => {
                        self.page = Page::Home;
                        self.focus_prompt = true;
                        self.save_status.clear();
                    }
                    Err(e) => self.save_status = e,
                }
            }
            if ui.button("Quay lại").clicked() {
                self.page = Page::Home;
                self.focus_prompt = true;
            }
            if !self.save_status.is_empty() {
                ui.label(Rich::new(&self.save_status).size(11.).color(RED));
            }
        });
    }
    fn bubble_visible(&self) -> bool {
        self.busy() || (!self.bubble_dismissed && (!self.answer.is_empty() || self.error))
    }
    fn bubble_message(&self) -> &str {
        if !self.answer.is_empty() {
            &self.answer
        } else if !self.live_message.is_empty() {
            &self.live_message
        } else if self.voice.is_some() {
            "Bạn đang nói. Bấm Xong để chuyển thành văn bản."
        } else if self.actions > 0 {
            "Đã gửi thao tác. Đang chờ bước tiếp theo…"
        } else {
            "Đang xử lý yêu cầu của bạn…"
        }
    }
    fn render(&mut self, ctx: &egui::Context) {
        if !self.smoke {
            if let Some(foreground) = windows_ui::external_foreground() {
                self.last_foreground = Some(foreground);
            }
            // Small idle poll remembers the actual target before the user
            // opens the pill. The native focus guard remains authoritative.
            ctx.request_repaint_after(Duration::from_millis(250));
        }
        self.drain();
        if self
            .confirm
            .as_ref()
            .is_some_and(|(_, t, _)| Instant::now() >= *t)
        {
            if let Some((_, _, answer)) = self.confirm.take() {
                let _ = answer.send(false);
                self.status = "Hết giờ duyệt".into();
            }
        }
        if !self.smoke {
            match windows_ui::tray_poll() {
                Some(windows_ui::TrayCmd::Toggle) => {
                    self.collapsed = !self.collapsed;
                    self.focus_prompt = !self.collapsed;
                    ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
                    ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
                }
                Some(windows_ui::TrayCmd::Settings) if !self.busy() => {
                    self.collapsed = false;
                    self.page = Page::Settings;
                    ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
                }
                Some(windows_ui::TrayCmd::Quit) => {
                    if self.busy() {
                        self.closing = true;
                        self.stop();
                    } else {
                        ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                    }
                }
                None | Some(windows_ui::TrayCmd::Settings) => {}
            }
        }
        if self.hotkey.as_ref().is_some_and(|h| h.triggered()) {
            ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
            ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
            self.collapsed = if self.busy() { false } else { !self.collapsed };
            self.focus_prompt = !self.collapsed;
        }
        // Exclude only while an actual desktop session is active. Restore
        // ordinary screenshot behavior when idle, including after errors.
        let protect = self.job.is_some() && !self.settings.demo && !self.smoke;
        if self.excluded != protect && windows_ui::set_capture_protection(protect) {
            self.excluded = protect;
        }
        let busy = self.busy();
        if ctx.input(|i| i.viewport().close_requested()) && busy {
            self.closing = true;
            self.stop();
            ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose)
        }
        if self.closing && !busy {
            ctx.send_viewport_cmd(egui::ViewportCommand::Close)
        }
        if busy && ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            self.stop()
        }
        if busy || self.runtime_rx.is_some() {
            ctx.request_repaint_after(Duration::from_millis(34))
        }
        // The capture-excluded pill must not occlude the agent's own clicks:
        // while a task runs collapsed, the overlay is click-through and the
        // pointer lands on the target app. Expanding (hotkey) or a consent
        // question turns it off so Stop and answers stay clickable.
        let through = self.job.is_some()
            && self.collapsed
            && self.confirm.is_none()
            && !windows_ui::cursor_over_own_window()
            && self.consent.is_none()
            && !self.mic_question
            && self.page != Page::Settings
            && !self.smoke;
        let reviewing = self.confirm.is_some() && self.run_mode == Mode::Drive;
        if self.pill_input != (through, reviewing) && windows_ui::set_pill_input(through, reviewing)
        {
            self.pill_input = (through, reviewing);
        }
        let state = self.pill_state();
        let card = self.page == Page::Home
            && self.bubble_visible()
            && (busy || !self.answer.is_empty() || self.error);
        let (width, height) = if self.page == Page::Settings {
            (560., 595.)
        } else {
            let w = match state {
                PillState::Disconnected | PillState::Ready => 400.,
                PillState::Running | PillState::Listening | PillState::Paused if self.collapsed => {
                    470.
                }
                _ => 760.,
            };
            let mut h: f32 = 58.;
            if state == PillState::Editing || (busy && !self.collapsed) {
                h += (editor_rows(&self.prompt) - 1) as f32 * 24.;
            }
            if card {
                h += if self.confirm.is_some() { 260. } else { 180. };
                if self.details {
                    h += 120.;
                }
            }
            if self.consent.is_some() || self.mic_question {
                h = h.max(345.);
            }
            (w, h)
        };
        if !self.smoke
            && ((self.last_height - height).abs() > 1. || (self.last_width - width).abs() > 1.)
        {
            if let Some(rect) = ctx.input(|i| i.viewport().outer_rect) {
                if (self.last_width - width).abs() > 1. {
                    ctx.send_viewport_cmd(egui::ViewportCommand::OuterPosition(egui::pos2(
                        (rect.center().x - width / 2.).max(0.),
                        rect.min.y,
                    )));
                }
            }
            self.last_height = height;
            self.last_width = width;
            ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(egui::vec2(width, height)));
        }
        egui::CentralPanel::default()
            .frame(egui::Frame::NONE)
            .show(ctx, |ui| {
                if self.page == Page::Settings {
                    egui::Frame::new()
                        .fill(BG)
                        .stroke(egui::Stroke::new(1.0_f32, BORDER))
                        .corner_radius(16)
                        .inner_margin(egui::Margin::same(13))
                        .show(ui, |ui| self.settings(ui, ctx));
                } else {
                    self.pill(ui, ctx);
                }
            });
        if let Some((mode, q, _)) = &self.consent {
            let question = engine::rebrand(&q);
            let mut answer = None;
            let (title, scope) = match mode {
                Mode::Drive => (
                    "Cho phép điều khiển màn hình?",
                    "JayFlow sẽ thấy màn hình chính, di chuyển chuột và nhập phím cho tác vụ này.",
                ),
                Mode::Background => (
                    "Cho phép điều khiển ứng dụng riêng?",
                    "JayFlow sẽ xem và thao tác trong ứng dụng được chỉ định.",
                ),
                _ => (
                    "Cho phép chia sẻ màn hình?",
                    "JayFlow chỉ đọc và giải thích, không bấm/gõ.",
                ),
            };
            egui::Window::new(title)
                .collapsible(false)
                .resizable(false)
                .anchor(egui::Align2::CENTER_CENTER, egui::vec2(0., 0.))
                .show(ctx, |ui| {
                    ui.set_max_width(550.);
                    ui.label(Rich::new(scope).strong());
                    egui::ScrollArea::vertical()
                        .max_height(170.)
                        .show(ui, |ui| {
                            ui.label(question);
                        });
                    ui.label(
                        Rich::new("Bấm Dừng hoặc Esc hai lần để kết thúc.")
                            .color(AMBER)
                            .size(12.),
                    );
                    ui.horizontal(|ui| {
                        if ui.button("Không").clicked() {
                            answer = Some(ConsentChoice::Deny)
                        }
                        if ui.button("Chỉ lần này").clicked() {
                            answer = Some(ConsentChoice::Once);
                        }
                        if ui
                            .add(
                                egui::Button::new(
                                    Rich::new("Cho phép & ghi nhớ").strong().color(BG),
                                )
                                .fill(MINT)
                                .corner_radius(9),
                            )
                            .clicked()
                        {
                            answer = Some(ConsentChoice::Remember)
                        }
                    });
                });
            if let Some(value) = answer {
                if value != ConsentChoice::Deny && *mode == Mode::Drive {
                    if let Some(previous) = self.last_foreground {
                        if !windows_ui::restore_foreground(previous) {
                            self.log.push(
                                "Không thể tự trả focus; AI phải chọn lại cửa sổ đích.".into(),
                            );
                        }
                    }
                    self.collapsed = true;
                    self.focus_prompt = false;
                }
                if let Some((_, _, tx)) = self.consent.take() {
                    let _ = tx.send(value);
                }
                if value == ConsentChoice::Deny {
                    self.stop()
                }
            }
        }
        if self.mic_question {
            let mut choice = None;
            egui::Window::new("Cho phép dùng microphone?").collapsible(false).resizable(false).anchor(egui::Align2::CENTER_CENTER,egui::vec2(0.,0.)).show(ctx,|ui|{
                ui.set_max_width(470.);ui.label("JayFlow ghi âm tối đa 20 giây khi bạn bấm Nói và gửi đoạn ghi âm đến Google Gemini để phiên âm. Không ghi âm nền; không lưu file audio.");
                ui.label(Rich::new("Google free tier có thể dùng dữ liệu để cải thiện dịch vụ.").color(AMBER).size(12.));
                ui.horizontal(|ui|{if ui.button("Huỷ").clicked(){choice=Some(false)}if ui.add(egui::Button::new(Rich::new("Cho phép và nói").color(BG).strong()).fill(MINT)).clicked(){choice=Some(true)}});
            });
            if let Some(accepted) = choice {
                self.mic_question = false;
                if accepted {
                    self.voice_approved = true;
                    self.begin_voice()
                }
            }
        }
    }
}
/// Never retain arbitrary runner output (session IDs, URLs, command lines,
/// focus data, model responses or provider errors) as diagnostics.
fn safe_stage(s: &str) -> bool {
    if matches!(
        s,
        "action: acknowledged"
            | "action: refused"
            | "stage: capturing first screen frame"
            | "stage: first screen frame captured"
            | "stage: request sent to AI"
            | "brain verified: it is the brain this launch started"
            | "stopped: user cancellation"
    ) {
        return true;
    }
    let Some(fields) = s.strip_prefix("timing: ") else {
        return false;
    };
    !fields.is_empty()
        && fields.split(' ').all(|field| {
            let Some((name, value)) = field.split_once('=') else {
                return false;
            };
            match name {
                "warm" => matches!(value, "true" | "false"),
                "review" => matches!(value, "approved" | "denied" | "expired" | "focus_changed"),
                "refusal" => matches!(
                    value,
                    "off_target_window"
                        | "secure_field"
                        | "no_frame_mapping"
                        | "bad_command"
                        | "interrupted"
                        | "stale_target"
                        | "cycle_breaker"
                        | "other"
                ),
                "review_ms"
                | "obs_ms"
                | "net_ms"
                | "inf_ms"
                | "line_ms"
                | "disp_ms"
                | "app_ms"
                | "fb_ms"
                | "cmd"
                | "at_ms"
                | "brain_ready_ms"
                | "edge"
                | "jpeg"
                | "first_capture_ms"
                | "task_sent_ms"
                | "first_input_after_send_ms" => value.parse::<u32>().is_ok(),
                _ => false,
            }
        })
}

fn translate_status(s: &str) -> String {
    match s {
        "Starting local brain" => "Đang kết nối AI…".into(),
        "Waiting for capture permission" => "Đang chờ cấp quyền…".into(),
        "Working in selected app" | "Working" => "Đang thao tác…".into(),
        "Listening" => "Đang nhận yêu cầu…".into(),
        "Thinking" => "Đang suy nghĩ…".into(),
        "Planning" => "Đang lên kế hoạch…".into(),
        "Acting" => "Đang thao tác…".into(),
        "Waiting for you" => "Đang chờ bạn…".into(),
        "Speaking" => "Đang trả lời…".into(),
        _ => s.into(),
    }
}
fn section(ui: &mut egui::Ui, text: &str) {
    ui.label(Rich::new(text).color(MUTED).size(10.).strong());
}
fn configure(ctx: &egui::Context) {
    let mut fonts = egui::FontDefinitions::default();
    fonts.font_data.insert(
        "Noto Sans".into(),
        std::sync::Arc::new(egui::FontData::from_static(include_bytes!(
            "../assets/NotoSans-Regular.ttf"
        ))),
    );
    fonts
        .families
        .entry(egui::FontFamily::Proportional)
        .or_default()
        .insert(0, "Noto Sans".into());
    ctx.set_fonts(fonts);
    let mut v = egui::Visuals::dark();
    v.panel_fill = BG;
    v.window_fill = SURFACE;
    v.extreme_bg_color = SURFACE;
    v.override_text_color = Some(TEXT);
    v.selection.bg_fill = C::from_rgb(32, 105, 93);
    v.widgets.inactive.bg_fill = SURFACE;
    v.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER);
    v.widgets.hovered.bg_fill = C::from_rgb(38, 51, 65);
    v.widgets.active.bg_fill = C::from_rgb(29, 82, 75);
    v.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER);
    ctx.set_visuals(v);
    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = egui::vec2(8., 6.);
    style.spacing.button_padding = egui::vec2(11., 7.);
    style
        .text_styles
        .get_mut(&egui::TextStyle::Heading)
        .unwrap()
        .size = 16.;
    ctx.set_style(style);
}
impl Drop for App {
    fn drop(&mut self) {
        self.stop();
        engine::shutdown_warm();
    }
}
impl eframe::App for App {
    fn clear_color(&self, _visuals: &egui::Visuals) -> [f32; 4] {
        [0., 0., 0., 0.]
    }
    fn update(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        self.render(ctx)
    }
}
fn main() -> eframe::Result<()> {
    #[cfg(not(windows))]
    if let Some(path) = std::env::args()
        .skip_while(|a| a != "--render-preview")
        .nth(1)
    {
        preview::render(&path).expect("offscreen preview");
        return Ok(());
    }
    let smoke = std::env::args().any(|s| s == "--smoke-ui");
    if !smoke && !windows_ui::claim_single_instance() {
        return Ok(());
    }
    let native = eframe::NativeOptions {
        renderer: eframe::Renderer::Glow,
        viewport: egui::ViewportBuilder::default()
            .with_title(windows_ui::TITLE)
            .with_inner_size(if smoke { [600., 220.] } else { [400., 58.] })
            .with_min_inner_size([180., 50.])
            .with_position(windows_ui::initial_position(if smoke {
                600.
            } else {
                400.
            }))
            .with_always_on_top()
            .with_decorations(false)
            .with_transparent(true),
        ..Default::default()
    };
    let run = |options| {
        eframe::run_native(
            windows_ui::TITLE,
            options,
            Box::new(move |cc| Ok(Box::new(App::new(&cc.egui_ctx, smoke)))),
        )
    };
    #[cfg(not(windows))]
    return run(native);
    #[cfg(windows)]
    match run(native.clone()) {
        // A Windows VM or remote session can expose only legacy OpenGL.
        // Retry graphics initialization, never an application or job error.
        Err(
            eframe::Error::NoGlutinConfigs(..)
            | eframe::Error::Glutin(_)
            | eframe::Error::OpenGL(_),
        ) => {
            eprintln!("JayFlow: OpenGL unavailable, trying DX12");
            let mut fallback = native;
            fallback.renderer = eframe::Renderer::Wgpu;
            if let eframe::egui_wgpu::WgpuSetup::CreateNew(setup) =
                &mut fallback.wgpu_options.wgpu_setup
            {
                setup.instance_descriptor.backends = wgpu::Backends::DX12;
                setup.trace_path = None;
            }
            run(fallback)
        }
        result => result,
    }
}

#[cfg(test)]
mod overlay_tests {
    use super::*;
    #[test]
    fn real_completion_is_unverified_and_never_green() {
        assert_eq!(completion_label(false), UNVERIFIED_COMPLETION);
        assert_eq!(status_tint(completion_label(false), false), AMBER);
        assert_eq!(completion_label(true), "Hoàn thành mô phỏng offline");
        assert_eq!(status_tint(CANCELLED_STATUS, true), AMBER);
        assert_eq!(status_tint("Không thực hiện được", true), RED);
    }

    #[test]
    fn finished_event_keeps_model_answer_but_does_not_certify_it() {
        let ctx = egui::Context::default();
        let mut app = App::new(&ctx, true);
        app.stop();
        app.job = None;
        app.settings.demo = false;
        let (tx, rx) = mpsc::channel();
        app.job = Some(Job {
            rx,
            cancel: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
        });
        tx.send(Event::Log("reply: AI says result is 167".into()))
            .unwrap();
        tx.send(Event::Finished(Ok(()))).unwrap();
        app.drain();
        assert_eq!(app.status, UNVERIFIED_COMPLETION);
        assert_eq!(app.bubble_message(), "AI says result is 167");
        assert_eq!(status_tint(&app.status, app.error), AMBER);
        assert!(!app.busy());
    }

    #[test]
    fn stop_clears_steering_and_denies_pending_confirmation() {
        let ctx = egui::Context::default();
        let mut app = App::new(&ctx, true);
        let (tx, rx) = mpsc::channel();
        app.confirm = Some(("review".into(), Instant::now(), tx));
        app.steer.push("extra".into());
        app.stop();
        assert_eq!(rx.try_recv(), Ok(false));
        assert!(app.steer.is_empty());
        assert!(app.confirm.is_none());
    }
    #[test]
    fn diagnostics_exclude_content_and_interrupted_worker_does_not_restart() {
        let mut app = App::new(&egui::Context::default(), true);
        app.stop();
        app.settings.demo = false;
        app.running_prompt = "private prompt".into();
        app.settings.base_url = "private endpoint".into();
        app.settings.model = "private model".into();
        app.steer.push("do not replay".into());
        let (tx, rx) = mpsc::channel();
        app.job = Some(Job {
            rx,
            cancel: Default::default(),
        });
        for line in [
            "reply: private reply",
            "private focus",
            "timing: edge=1 private=data",
            "timing: review=private",
            "timing: refusal=private",
            "timing: cmd=2 net_ms=34 disp_ms=68",
            "timing: review_ms=122 review=approved",
            "timing: first_capture_ms=28",
        ] {
            tx.send(Event::Log(line.into())).unwrap();
        }
        drop(tx);
        app.drain();
        assert!(!app.busy() && app.error && app.steer.is_empty());
        assert!(!app.log.join("").contains("private"));
        assert!(!app.diagnostics().contains("private"));
        assert!(app.diagnostics().contains("first_capture_ms=28"));
        assert!(app.diagnostics().contains("review=approved"));
        assert!(app.diagnostics().contains("net_ms=34"));
    }

    #[test]
    fn stop_wins_over_a_queued_completion() {
        let mut app = App::new(&egui::Context::default(), true);
        let (tx, rx) = mpsc::channel();
        app.job = Some(Job {
            rx,
            cancel: Default::default(),
        });
        tx.send(Event::Log("action: acknowledged".into())).unwrap();
        tx.send(Event::Finished(Ok(()))).unwrap();
        app.stop();
        app.drain();
        assert_eq!(app.status, CANCELLED_STATUS);
        assert_eq!(app.actions, 1);
        assert!(!app.busy());
    }

    #[test]
    fn editor_grows_with_prompt() {
        assert_eq!(editor_rows(""), 1);
        assert_eq!(editor_rows("mở paint"), 1);
        assert_eq!(editor_rows(&"x".repeat(60)), 2);
        assert_eq!(editor_rows(&"x".repeat(200)), 3);
        assert_eq!(editor_rows("a\nb\nc"), 3);
    }
    #[test]
    fn pill_state_transitions_follow_deskdive_states() {
        // An exact local command has no AI credential requirement.
        assert_eq!(
            derive_pill_state(false, false, false, false, false),
            PillState::Disconnected
        );
        assert_eq!(
            derive_pill_state(false, false, false, false, true),
            PillState::Editing
        );
        assert_eq!(
            derive_pill_state(true, false, false, false, false),
            PillState::Ready
        );
        assert_eq!(
            derive_pill_state(true, false, false, false, true),
            PillState::Editing
        );
        assert_eq!(
            derive_pill_state(true, true, false, false, false),
            PillState::Running
        );
        assert_eq!(
            derive_pill_state(true, true, false, false, true),
            PillState::Running
        );
        assert_eq!(
            derive_pill_state(true, false, true, false, false),
            PillState::Listening
        );
        assert_eq!(
            derive_pill_state(true, true, false, true, false),
            PillState::Paused
        );
    }

    #[test]
    fn floating_response_preserves_live_and_finished_text() {
        let ctx = egui::Context::default();
        let mut app = App::new(&ctx, true);
        assert!(app.bubble_visible());
        app.live_message = "Đang mở Notepad".into();
        assert_eq!(app.bubble_message(), "Đang mở Notepad");
        app.stop();
        app.job = None;
        app.answer = "Đã hoàn thành".into();
        assert_eq!(app.bubble_message(), "Đã hoàn thành");
        assert!(app.bubble_visible());
        app.bubble_dismissed = true;
        assert!(!app.bubble_visible());
        assert_eq!(app.answer, "Đã hoàn thành");
        assert_eq!(translate_status("Thinking"), "Đang suy nghĩ…");
    }
}

#[cfg(all(windows, test, feature = "aio"))]
mod native_aio_tests;
