#![cfg_attr(windows, windows_subsystem = "windows")]
mod engine;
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
    error: bool,
    job: Option<Job>,
    consent: Option<(String, Sender<ConsentChoice>)>,
    since: Option<Instant>,
    duration: Option<Duration>,
    closing: bool,
    details: bool,
    hotkey: Option<windows_ui::Hotkey>,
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
    own_hwnd: Option<isize>,
    capture_protection: windows_ui::CaptureProtectionState,
    job_requires_protection: bool,
    instance_guard: Option<windows_ui::SingleInstanceGuard>,
}
fn requires_capture_protection(settings: &Settings, prompt: &str, smoke: bool) -> bool {
    !smoke
        && !settings.demo
        && !(settings.mode == Mode::Drive && engine::quick_action(prompt).is_some())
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
        let runtime_rx = if cfg!(windows) && !runtime_ready && runtime::embedded() {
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
            error: false,
            job: None,
            consent: None,
            since: None,
            duration: None,
            closing: false,
            details: false,
            hotkey: if smoke {
                None
            } else {
                Some(windows_ui::Hotkey::new(ctx.clone()))
            },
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
            own_hwnd: None,
            capture_protection: windows_ui::CaptureProtectionState::new(),
            job_requires_protection: false,
            instance_guard: None,
        };
        if smoke {
            a.prompt = "Mở ứng dụng ghi chú".into();
            a.start()
        }
        a
    }
    fn set_window_handle(&mut self, hwnd: Option<isize>) {
        if let Some(h) = hwnd.filter(|&h| h != 0) {
            self.own_hwnd = Some(h);
            if let Some(guard) = &self.instance_guard {
                guard.register_window(h);
            }
        }
    }
    fn sync_capture_protection_at(
        &mut self,
        now: Instant,
        apply_protection: impl FnOnce(bool) -> Result<(), String>,
    ) {
        let protect = self.job.is_some() && self.job_requires_protection;
        if let windows_ui::CaptureProtectionUpdate::Failed {
            error,
            attempt,
            exhausted,
        } = self.capture_protection.sync(protect, now, apply_protection)
        {
            eprintln!("jayflow: capture protection failed (attempt {attempt}): {error}");
            if attempt == 1 || exhausted {
                self.log.push(format!(
                    "Cảnh báo bảo vệ chụp màn hình: {error}{}",
                    if exhausted {
                        " (đã dừng thử lại)"
                    } else {
                        ""
                    }
                ));
            }
            if protect && exhausted {
                self.stop();
                self.error = true;
                self.status = "Đã dừng: mất bảo vệ chụp màn hình".into();
                self.answer = format!(
                    "Đã dừng phiên chụp màn hình vì bảo vệ ẩn cửa sổ thất bại sau nhiều lần thử. Chi tiết: {error}"
                );
            }
        }
    }
    fn busy(&self) -> bool {
        self.job.is_some() || self.voice.is_some()
    }
    fn start(&mut self) {
        let hwnd = self.own_hwnd;
        self.start_with_protector(|enabled| windows_ui::set_capture_protection_hwnd(hwnd, enabled));
    }
    fn start_with_protector(&mut self, apply_protection: impl FnOnce(bool) -> Result<(), String>) {
        if self.busy() {
            return;
        }
        self.error = false;
        self.answer.clear();
        self.live_message.clear();
        self.bubble_dismissed = false;
        self.log.clear();
        self.duration = None;
        self.details = false;
        self.page = Page::Home;
        // Selecting "Thao tác" and pressing its explicit action button is
        // followed by the actual-recipient + desktop-control consent screen.
        let mut settings = self.settings.clone();
        settings.drive_approved = settings.mode == Mode::Drive;
        let protect = requires_capture_protection(&settings, &self.prompt, self.smoke);
        if protect {
            if let Err(e) = self
                .capture_protection
                .preflight_enable(Instant::now(), apply_protection)
            {
                let msg = format!(
                    "Đã chặn phiên chụp màn hình vì không thể ẩn cửa sổ JayFlow khỏi ảnh chụp (tránh lộ cài đặt/API key). Chi tiết: {e}"
                );
                self.job_requires_protection = false;
                self.status = "Không thể bảo vệ cửa sổ khỏi ảnh chụp".into();
                self.log.push(format!("Cảnh báo bảo vệ chụp màn hình: {e}"));
                self.answer = msg;
                self.error = true;
                if !self.smoke {
                    self.collapsed = true;
                }
                return;
            }
        }
        if settings.drive_approved && !settings.demo && !self.smoke {
            if let Some(previous) = self.last_foreground {
                windows_ui::restore_foreground(previous);
            }
        }
        match engine::launch(settings, self.prompt.clone()) {
            Ok(job) => {
                self.job = Some(job);
                self.job_requires_protection = protect;
                self.since = Some(Instant::now());
                self.status = "Đang chuẩn bị…".into();
                if !self.smoke {
                    self.collapsed = true;
                }
            }
            Err(e) => {
                self.job_requires_protection = false;
                self.status = "Không thể bắt đầu".into();
                self.answer = e;
                self.error = true;
                if !self.smoke {
                    self.collapsed = true;
                }
            }
        }
    }
    fn stop(&mut self) {
        if let Some(j) = &self.job {
            j.stop();
            self.status = "Đang dừng…".into()
        }
        if let Some(v) = &self.voice {
            v.cancel();
        }
        if let Some((_, tx)) = self.consent.take() {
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
        let events = self
            .job
            .as_ref()
            .map(|j| j.rx.try_iter().take(150).collect::<Vec<_>>())
            .unwrap_or_default();
        for e in events {
            match e {
                Event::Status(s) => {
                    if !self
                        .job
                        .as_ref()
                        .is_some_and(|j| j.cancel.load(std::sync::atomic::Ordering::SeqCst))
                    {
                        if !self.smoke && s == "Working in selected app" {
                            self.collapsed = true;
                        }
                        self.status = translate_status(&s)
                    }
                }
                Event::Log(s) => {
                    if let Some(reply) = s.strip_prefix("reply: ") {
                        if !self.answer.is_empty() {
                            self.answer.push('\n')
                        }
                        self.answer.push_str(reply);
                    } else if let Some(reply) = s.strip_prefix("say: ") {
                        self.live_message = reply.to_owned();
                    }
                    if s.starts_with("action: acknowledged") {
                        self.status = "Đang thao tác…".into()
                    }
                    self.log.push(s);
                    if self.log.len() > 200 {
                        self.log.remove(0);
                    }
                }
                Event::Consent { question, answer } => {
                    self.collapsed = false;
                    if self
                        .job
                        .as_ref()
                        .is_some_and(|j| j.cancel.load(std::sync::atomic::Ordering::SeqCst))
                    {
                        let _ = answer.send(ConsentChoice::Deny);
                    } else {
                        self.status = "Cần bạn xác nhận".into();
                        self.consent = Some((question, answer));
                    }
                }
                Event::Finished(r) => {
                    if !self.smoke {
                        self.collapsed = true;
                    }
                    self.bubble_dismissed = false;
                    self.duration = self.since.take().map(|t| t.elapsed());
                    self.consent = None;
                    self.job = None;
                    self.job_requires_protection = false;
                    match r {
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
                            self.status = if e.contains("Stopped by you") {
                                CANCELLED_STATUS.into()
                            } else {
                                "Không thực hiện được".into()
                            };
                            self.log.push(format!("ERROR: {e}"));
                            self.answer = e;
                            self.error = true;
                        }
                    }
                }
            }
        }
    }
    fn home(&mut self, ui: &mut egui::Ui, ctx: &egui::Context) {
        let busy = self.busy();
        ui.horizontal(|ui| {
            ui.add_enabled_ui(!busy, |ui| {
                ui.selectable_value(&mut self.settings.mode, Mode::Guide, "Hướng dẫn");
            });
            ui.add_enabled_ui(!busy, |ui| {
                ui.selectable_value(&mut self.settings.mode, Mode::Drive, "Thao tác");
            });
            if self.settings.mode == Mode::Background {
                ui.label(Rich::new("Ứng dụng riêng").size(12.).color(MINT));
            }
            if self.settings.demo {
                ui.label(Rich::new("DEMO").size(10.).strong().color(AMBER));
            }
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let hint = if self.hotkey.as_ref().is_some_and(|h| h.registered) {
                    "Ctrl + Shift + Space"
                } else {
                    "Enter để chạy"
                };
                ui.label(Rich::new(hint).size(11.).color(MUTED));
            });
        });
        ui.horizontal(|ui| {
            let available = (ui.available_width() - 174.).max(160.);
            let edit = ui.add_enabled(
                !busy,
                egui::TextEdit::singleline(&mut self.prompt)
                    .hint_text("Bạn muốn làm gì?")
                    .desired_width(available)
                    .font(egui::TextStyle::Heading),
            );
            if self.focus_prompt && !busy {
                edit.request_focus();
                self.focus_prompt = false;
            }
            let mic = if self.voice.is_some() { "Xong" } else { "Nói" };
            let voice_button = egui::Button::new(Rich::new(mic).strong().color(TEXT))
                .fill(SURFACE)
                .corner_radius(10)
                .min_size(egui::vec2(62., 36.));
            if ui
                .add_enabled(
                    cfg!(windows) && self.job.is_none() && !self.settings.demo,
                    voice_button,
                )
                .on_hover_text("Bấm để ghi âm; bấm Xong để phiên âm bằng Gemini")
                .clicked()
            {
                self.begin_voice()
            }
            if busy {
                if ui
                    .add(
                        egui::Button::new(Rich::new("Dừng").strong().color(BG))
                            .fill(RED)
                            .corner_radius(10)
                            .min_size(egui::vec2(88., 36.)),
                    )
                    .clicked()
                {
                    self.stop();
                }
            } else {
                let btn = egui::Button::new(
                    Rich::new(if self.settings.mode == Mode::Guide {
                        "Hỏi"
                    } else {
                        "Chạy"
                    })
                    .strong()
                    .color(BG),
                )
                .fill(MINT)
                .corner_radius(10)
                .min_size(egui::vec2(88., 36.));
                if ui.add(btn).clicked()
                    || (edit.lost_focus() && ctx.input(|i| i.key_pressed(egui::Key::Enter)))
                {
                    self.start()
                }
            }
        });
        if busy {
            ui.horizontal(|ui| {
                ui.spinner();
                ui.label(Rich::new(&self.status).size(12.).color(MINT));
                if let Some(t) = self.since {
                    ui.label(
                        Rich::new(format!("{:.1}s", t.elapsed().as_secs_f32()))
                            .size(11.)
                            .color(MUTED),
                    );
                }
            });
            let message = if self.answer.is_empty() {
                &self.live_message
            } else {
                &self.answer
            };
            if !message.is_empty() {
                egui::Frame::new()
                    .fill(SURFACE)
                    .corner_radius(12)
                    .inner_margin(egui::Margin::same(10))
                    .show(ui, |ui| {
                        ui.label(Rich::new("JayFlow").size(10.).strong().color(MINT));
                        egui::ScrollArea::vertical()
                            .max_height(100.)
                            .stick_to_bottom(true)
                            .show(ui, |ui| {
                                ui.add(
                                    egui::Label::new(Rich::new(message).size(13.).color(TEXT))
                                        .wrap(),
                                );
                            });
                    });
            }
        } else if !self.answer.is_empty() || self.error {
            ui.add_space(3.);
            egui::Frame::new()
                .fill(SURFACE)
                .corner_radius(12)
                .inner_margin(egui::Margin::same(11))
                .show(ui, |ui| {
                    ui.label(
                        Rich::new(&self.status)
                            .size(13.)
                            .strong()
                            .color(status_tint(&self.status, self.error)),
                    );
                    egui::ScrollArea::vertical()
                        .max_height(110.)
                        .show(ui, |ui| {
                            ui.add(egui::Label::new(Rich::new(&self.answer).size(13.).color(TEXT)).selectable(true));
                        });
                    if !self.log.is_empty() {
                        ui.horizontal(|ui| {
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
                            if ui.small_button("Sao chép lỗi").on_hover_text("Sao chép thông báo và chi tiết phiên; kiểm tra dữ liệu nhạy cảm trước khi gửi").clicked() {
                                ctx.copy_text(format!("JayFlow 0.2.3\n{}\n{}\n\n{}",self.status,self.answer,self.log.join("\n")));
                                // Preserve the terminal result label when copying diagnostics.
                            }
                            if ui.small_button("Xoá").clicked() {
                                self.answer.clear();
                                self.live_message.clear();
                                self.log.clear();
                                self.error = false;
                                self.status = "Sẵn sàng".into();
                                self.details = false;
                            }
                        });
                    }
                });
        } else {
            ui.label(
                Rich::new(if self.settings.mode == Mode::Guide {
                    "Xem và giải thích màn hình, không tự thao tác."
                } else {
                    "Cho phép điều khiển chuột và bàn phím sau khi bạn xác nhận."
                })
                .size(11.)
                .color(MUTED),
            );
        }
        if busy && !self.log.is_empty() {
            if ui
                .small_button(if self.details {
                    "Ẩn chi tiết"
                } else {
                    "Chi tiết tác vụ"
                })
                .clicked()
            {
                self.details = !self.details;
            }
        }
        if let Some(warn) = self.capture_protection.warning() {
            ui.label(
                Rich::new("Cảnh báo: không ẩn được cửa sổ khỏi ảnh chụp")
                    .size(11.)
                    .color(AMBER),
            )
            .on_hover_text(warn);
        }
        if self.details {
            egui::Frame::new()
                .fill(SURFACE)
                .corner_radius(10)
                .inner_margin(egui::Margin::same(9))
                .show(ui, |ui| {
                    egui::ScrollArea::vertical()
                        .max_height(135.)
                        .stick_to_bottom(true)
                        .show(ui, |ui| {
                            for s in &self.log {
                                ui.label(Rich::new(format!("• {s}")).size(11.).color(MUTED));
                            }
                        });
                });
        }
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
                    self.settings.model = if self.settings.provider == Provider::Gemini {
                        "gemini-3.5-flash-lite".into()
                    } else {
                        String::new()
                    };
                    self.settings.fast_model.clear();
                    self.settings.key = prefs::load_key(self.settings.provider).unwrap_or_default();
                    self.settings.base_url = self.settings.provider.default_url().into();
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
                if self.settings.provider.local() {
                    ui.add(
                        egui::TextEdit::singleline(&mut self.settings.base_url)
                            .hint_text("http://127.0.0.1:1234/v1")
                            .desired_width(f32::INFINITY),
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
        } else {
            "Đang xử lý yêu cầu của bạn…"
        }
    }
    fn response_bubble(&mut self, ui: &mut egui::Ui) {
        ui.add_space(5.);
        egui::Frame::new()
            .fill(SURFACE)
            .stroke(egui::Stroke::new(1_f32, BORDER))
            .corner_radius(14)
            .inner_margin(egui::Margin::same(10))
            .show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| {
                    if self.busy() {
                        ui.spinner();
                    }
                    ui.label(
                        Rich::new(&self.status)
                            .strong()
                            .size(11.)
                            .color(status_tint(&self.status, self.error)),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if !self.busy()
                            && ui.small_button("×").on_hover_text("Ẩn phản hồi").clicked()
                        {
                            self.bubble_dismissed = true;
                        }
                        if ui
                            .small_button("Mở")
                            .on_hover_text("Mở chat và chẩn đoán")
                            .clicked()
                        {
                            self.collapsed = false;
                            self.focus_prompt = !self.busy();
                        }
                    });
                });
                egui::ScrollArea::vertical()
                    .id_salt("floating_response")
                    .max_height(86.)
                    .stick_to_bottom(self.busy())
                    .auto_shrink([false, true])
                    .show(ui, |ui| {
                        ui.add(
                            egui::Label::new(
                                Rich::new(self.bubble_message()).size(13.).color(TEXT),
                            )
                            .wrap()
                            .selectable(true),
                        );
                    });
                if let Some(warn) = self.capture_protection.warning() {
                    ui.label(
                        Rich::new("Cảnh báo: không ẩn được cửa sổ khỏi ảnh chụp")
                            .size(10.)
                            .color(AMBER),
                    )
                    .on_hover_text(warn);
                }
            });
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
        if self.hotkey.as_ref().is_some_and(|h| h.triggered()) {
            ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
            ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
            self.collapsed = if self.busy() { false } else { !self.collapsed };
            self.focus_prompt = !self.collapsed;
        }
        // Exclude only while an actual desktop session is active. Restore
        // ordinary screenshot behavior when idle, including after errors.
        let own_hwnd = self.own_hwnd;
        self.sync_capture_protection_at(Instant::now(), |enabled| {
            windows_ui::set_capture_protection_hwnd(own_hwnd, enabled)
        });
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
        if self.consent.is_some() || self.mic_question || self.page == Page::Settings {
            self.collapsed = false;
        }
        let bubble = self.collapsed && self.bubble_visible();
        let width = if self.collapsed {
            if bubble { 390. } else { 198. }
        } else {
            610.
        };
        let height = if self.collapsed {
            if bubble { 190. } else { 58. }
        } else if self.page == Page::Settings {
            595.
        } else if self.consent.is_some() || self.mic_question {
            345.
        } else if self.details {
            430.
        } else if !self.answer.is_empty() || !self.live_message.is_empty() || self.error {
            310.
        } else if busy {
            188.
        } else {
            164.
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
        if self.collapsed {
            egui::CentralPanel::default()
                .frame(egui::Frame::NONE)
                .show(ctx, |ui| {
                    egui::Frame::new()
                        .fill(BG)
                        .stroke(egui::Stroke::new(1.0_f32, BORDER))
                        .corner_radius(23)
                        .inner_margin(egui::Margin::symmetric(9, 8))
                        .show(ui, |ui| {
                            ui.horizontal(|ui| {
                                let (rect, response) = ui.allocate_exact_size(
                                    egui::vec2(34., 34.),
                                    egui::Sense::click_and_drag(),
                                );
                                for (r, c) in [
                                    (16., C::from_rgb(39, 84, 80)),
                                    (12., C::from_rgb(88, 194, 177)),
                                    (7., MINT),
                                ] {
                                    ui.painter().circle_filled(rect.center(), r, c);
                                }
                                if response.drag_started() {
                                    ctx.send_viewport_cmd(egui::ViewportCommand::StartDrag)
                                }
                                if response.clicked() {
                                    self.collapsed = false;
                                    self.focus_prompt = true;
                                }
                                ui.vertical(|ui| {
                                    ui.label(
                                        Rich::new(if busy {
                                            "JayFlow đang làm"
                                        } else {
                                            "JayFlow"
                                        })
                                        .strong()
                                        .size(13.),
                                    );
                                    if ui
                                        .add(
                                            egui::Label::new(
                                                Rich::new(if busy {
                                                    "Nhấn để xem"
                                                } else {
                                                    "Nhấn để nhập lệnh"
                                                })
                                                .size(10.)
                                                .color(MUTED),
                                            )
                                            .sense(egui::Sense::click()),
                                        )
                                        .clicked()
                                    {
                                        self.collapsed = false;
                                        self.focus_prompt = true;
                                    }
                                });
                                ui.with_layout(
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        if busy {
                                            if ui
                                                .add(
                                                    egui::Button::new(
                                                        Rich::new("Dừng").color(BG).strong(),
                                                    )
                                                    .fill(RED)
                                                    .corner_radius(10),
                                                )
                                                .clicked()
                                            {
                                                self.stop();
                                            }
                                        } else {
                                            if ui.small_button("+").clicked() {
                                                self.collapsed = false;
                                                self.focus_prompt = true;
                                            }
                                        }
                                    },
                                );
                            });
                        });
                    if bubble {
                        self.response_bubble(ui);
                    }
                });
            return;
        }
        egui::CentralPanel::default()
            .frame(
                egui::Frame::new()
                    .fill(BG)
                    .stroke(egui::Stroke::new(1.0_f32, BORDER))
                    .corner_radius(16)
                    .inner_margin(egui::Margin::same(13)),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    egui::Frame::new()
                        .fill(MINT)
                        .corner_radius(9)
                        .inner_margin(egui::Margin::symmetric(8, 3))
                        .show(ui, |ui| {
                            ui.label(Rich::new("J").size(18.).strong().color(BG));
                        });
                    let title = ui.add(
                        egui::Label::new(Rich::new("JayFlow").strong().size(17.))
                            .sense(egui::Sense::drag()),
                    );
                    if title.drag_started() {
                        ctx.send_viewport_cmd(egui::ViewportCommand::StartDrag)
                    }
                    ui.label(
                        Rich::new(if self.voice.is_some() {
                            "ĐANG NGHE"
                        } else if self.job.is_some() {
                            "ĐANG LÀM"
                        } else {
                            "AIO"
                        })
                        .size(10.)
                        .strong()
                        .color(if busy { MINT } else { MUTED }),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui
                            .small_button("×")
                            .on_hover_text("Thoát JayFlow")
                            .clicked()
                        {
                            if busy {
                                self.closing = true;
                                self.stop()
                            } else {
                                ctx.send_viewport_cmd(egui::ViewportCommand::Close)
                            }
                        }
                        if ui.small_button("–").on_hover_text("Thu nhỏ").clicked() {
                            self.collapsed = true;
                            self.page = Page::Home;
                        }
                        if ui
                            .add_enabled(!busy, egui::Button::new("Cài đặt").small())
                            .clicked()
                        {
                            self.page = if self.page == Page::Home {
                                Page::Settings
                            } else {
                                Page::Home
                            }
                        }
                    });
                });
                ui.add_space(2.);
                match self.page {
                    Page::Home => self.home(ui, ctx),
                    Page::Settings => self.settings(ui, ctx),
                }
            });
        if let Some((q, _)) = &self.consent {
            let question = q.replace("Freefall", "JayFlow");
            let mut answer = None;
            egui::Window::new(if self.settings.mode==Mode::Drive{"Cho phép điều khiển màn hình?"}else{"Cho phép chia sẻ màn hình?"}).collapsible(false).resizable(false).anchor(egui::Align2::CENTER_CENTER,egui::vec2(0.,0.)).show(ctx,|ui|{
                ui.set_max_width(550.);
                ui.label(Rich::new(if self.settings.mode==Mode::Drive{"JayFlow sẽ thấy màn hình chính, di chuyển chuột và nhập phím cho tác vụ này."}else{"JayFlow chỉ đọc và giải thích, không bấm/gõ."}).strong());
                ui.label(question);ui.label(Rich::new("Có thể dừng ngay bằng Dừng hoặc Esc hai lần. Tác vụ rủi ro cao bị từ chối.").color(AMBER).size(12.));
                ui.horizontal(|ui|{if ui.button("Không").clicked(){answer=Some(ConsentChoice::Deny)}if ui.button("Chỉ lần này").clicked(){answer=Some(ConsentChoice::Once);}if ui.add(egui::Button::new(Rich::new("Cho phép & ghi nhớ").strong().color(BG)).fill(MINT).corner_radius(9)).clicked(){answer=Some(ConsentChoice::Remember)}});
            });
            if let Some(value) = answer {
                if value != ConsentChoice::Deny && self.settings.mode == Mode::Drive {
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
                if let Some((_, tx)) = self.consent.take() {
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
fn translate_status(s: &str) -> String {
    match s {
        "Starting local brain" => "Đang kết nối AI…".into(),
        "Waiting for capture permission" => "Đang chờ cấp quyền…".into(),
        "Working in selected app" | "Working" => "Đang thao tác…".into(),
        "Listening" => "Đang nhận yêu cầu…".into(),
        "Thinking" => "Đang suy nghĩ…".into(),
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
    fn update(&mut self, ctx: &egui::Context, frame: &mut eframe::Frame) {
        if self.own_hwnd.is_none() {
            self.set_window_handle(windows_ui::window_hwnd(frame));
        }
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
    let instance_guard = if smoke {
        None
    } else {
        match windows_ui::evaluate_single_instance(
            windows_ui::SingleInstanceGuard::acquire(runtime::app_dir().ok().as_deref()),
            cfg!(windows),
        ) {
            windows_ui::StartupGuardAction::Launch(guard) => Some(guard),
            windows_ui::StartupGuardAction::ExitAlreadyRunning { focused } => {
                eprintln!(
                    "JayFlow is already running ({}).",
                    if focused {
                        "activated existing window"
                    } else {
                        "existing window not yet ready"
                    }
                );
                return Ok(());
            }
            windows_ui::StartupGuardAction::FailClosed(e) => {
                windows_ui::show_startup_error(
                    windows_ui::TITLE,
                    &format!(
                        "Không thể khởi chạy JayFlow an toàn vì bộ khóa chống mở trùng gặp lỗi:\n{e}"
                    ),
                );
                return Err(eframe::Error::AppCreation(e.into()));
            }
        }
    };
    let native = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title(windows_ui::TITLE)
            .with_inner_size(if smoke { [610., 300.] } else { [198., 58.] })
            .with_min_inner_size([180., 50.])
            .with_position(windows_ui::initial_position(if smoke {
                610.
            } else {
                198.
            }))
            .with_always_on_top()
            .with_decorations(false)
            .with_transparent(true),
        ..Default::default()
    };
    eframe::run_native(
        windows_ui::TITLE,
        native,
        Box::new(move |cc| {
            let mut app = App::new(&cc.egui_ctx, smoke);
            app.instance_guard = instance_guard;
            app.set_window_handle(windows_ui::window_hwnd(cc));
            Ok(Box::new(app))
        }),
    )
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

    #[test]
    fn real_capture_start_fails_closed_when_capture_protection_preflight_fails() {
        let ctx = egui::Context::default();
        let mut app = App::new(&ctx, true);
        app.stop();
        app.job = None;
        app.job_requires_protection = false;
        app.smoke = false;
        app.settings.demo = false;
        app.settings.mode = Mode::Drive;
        app.prompt = "Ghi chú thử nghiệm".into();
        assert!(requires_capture_protection(
            &app.settings,
            &app.prompt,
            app.smoke
        ));
        app.start_with_protector(|enabled| {
            assert!(enabled);
            Err("mock affinity error".into())
        });
        assert!(app.job.is_none(), "real capture job must not start");
        assert!(!app.job_requires_protection);
        assert!(app.error);
        assert_eq!(app.status, "Không thể bảo vệ cửa sổ khỏi ảnh chụp");
        assert!(app.answer.contains("mock affinity error"));
        assert!(
            app.capture_protection
                .warning()
                .is_some_and(|w| w.contains("mock affinity error"))
        );
        // Prevent Drop for App from invoking global shutdown_warm across parallel tests.
        app.smoke = true;
    }

    #[test]
    fn active_real_capture_stops_when_capture_protection_retries_exhaust() {
        let ctx = egui::Context::default();
        let mut app = App::new(&ctx, true);
        app.stop();
        let (_tx, rx) = mpsc::channel();
        let cancel = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        app.job = Some(Job {
            rx,
            cancel: cancel.clone(),
        });
        app.job_requires_protection = true;
        let start = Instant::now();
        app.sync_capture_protection_at(start, |_| Err("lost protection 1".into()));
        assert!(!cancel.load(std::sync::atomic::Ordering::SeqCst));
        app.sync_capture_protection_at(
            start + windows_ui::CAPTURE_PROTECTION_RETRY_INTERVAL,
            |_| Err("lost protection 2".into()),
        );
        assert!(!cancel.load(std::sync::atomic::Ordering::SeqCst));
        app.sync_capture_protection_at(
            start + windows_ui::CAPTURE_PROTECTION_RETRY_INTERVAL * 2,
            |_| Err("lost protection 3".into()),
        );
        assert!(
            cancel.load(std::sync::atomic::Ordering::SeqCst),
            "active real capture must stop when bounded retries exhaust"
        );
        assert!(app.error);
        assert_eq!(app.status, "Đã dừng: mất bảo vệ chụp màn hình");
        assert!(app.answer.contains("lost protection 3"));
    }
}
