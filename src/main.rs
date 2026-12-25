#![cfg_attr(windows, windows_subsystem = "windows")]
mod engine;
use eframe::egui::{self, Color32 as C, RichText as R};
use engine::{Event, Job, Provider, Settings};
use freefall_client_core::protocol::Mode;
use std::{
    sync::mpsc::Sender,
    time::{Duration, Instant},
};

const BG: C = C::from_rgb(12, 16, 25);
const CARD: C = C::from_rgb(22, 28, 41);
const EDGE: C = C::from_rgb(46, 57, 76);
const TEXT: C = C::from_rgb(229, 235, 247);
const MUTED: C = C::from_rgb(143, 159, 184);
const ACCENT: C = C::from_rgb(111, 223, 196);
const WARN: C = C::from_rgb(242, 187, 113);
const DANGER: C = C::from_rgb(249, 122, 137);

struct App {
    settings: Settings,
    prompt: String,
    status: String,
    log: Vec<String>,
    job: Option<Job>,
    consent: Option<(String, Sender<bool>)>,
    since: Option<Instant>,
    duration: Option<Duration>,
    show_settings: bool,
    top: bool,
    error: bool,
    closing: bool,
    smoke: bool,
}
impl App {
    fn new(ctx: &egui::Context, smoke: bool) -> Self {
        let mut visuals = egui::Visuals::dark();
        visuals.panel_fill = BG;
        visuals.window_fill = CARD;
        visuals.extreme_bg_color = BG;
        visuals.override_text_color = Some(TEXT);
        visuals.selection.bg_fill = C::from_rgb(31, 91, 82);
        visuals.widgets.inactive.bg_fill = CARD;
        visuals.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, EDGE);
        visuals.widgets.hovered.bg_fill = C::from_rgb(37, 50, 66);
        visuals.widgets.active.bg_fill = C::from_rgb(30, 72, 68);
        visuals.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, EDGE);
        ctx.set_visuals(visuals);
        let mut style = (*ctx.style()).clone();
        style.spacing.item_spacing = egui::vec2(9., 9.);
        style.spacing.button_padding = egui::vec2(12., 7.);
        ctx.set_style(style);
        let mut a = Self {
            settings: Settings::default(),
            prompt: String::new(),
            status: "Ready for a request".into(),
            log: vec![],
            job: None,
            consent: None,
            since: None,
            duration: None,
            show_settings: false,
            top: true,
            error: false,
            closing: false,
            smoke,
        };
        if smoke {
            a.prompt = "Show me a sample workflow".into();
            a.start();
        }
        a
    }
    fn start(&mut self) {
        if self.job.is_some() {
            return;
        }
        self.error = false;
        self.log.clear();
        self.duration = None;
        match engine::launch(self.settings.clone(), self.prompt.clone()) {
            Ok(job) => {
                self.job = Some(job);
                self.since = Some(Instant::now());
                self.status = "Starting".into();
            }
            Err(e) => {
                self.status = e;
                self.error = true;
            }
        }
    }
    fn stop(&mut self) {
        if let Some(j) = &self.job {
            j.stop();
            self.status = "Stopping safely…".into()
        }
        if let Some((_, tx)) = self.consent.take() {
            let _ = tx.send(false);
        }
    }
    fn drain(&mut self) {
        let events = self
            .job
            .as_ref()
            .map(|j| j.rx.try_iter().take(100).collect::<Vec<_>>())
            .unwrap_or_default();
        for e in events {
            match e {
                Event::Status(s) => {
                    if !self
                        .job
                        .as_ref()
                        .is_some_and(|j| j.cancel.load(std::sync::atomic::Ordering::SeqCst))
                    {
                        self.status = s
                    }
                }
                Event::Log(s) => {
                    self.log.push(s);
                    if self.log.len() > 180 {
                        self.log.remove(0);
                    }
                }
                Event::Consent { question, answer } => {
                    if self
                        .job
                        .as_ref()
                        .is_some_and(|j| j.cancel.load(std::sync::atomic::Ordering::SeqCst))
                    {
                        let _ = answer.send(false);
                    } else {
                        self.status = "Your permission is required".into();
                        self.consent = Some((question, answer));
                    }
                }
                Event::Finished(r) => {
                    self.duration = self.since.take().map(|t| t.elapsed());
                    self.consent = None;
                    self.job = None;
                    match r {
                        Ok(()) => {
                            self.status = if self.settings.demo {
                                "Offline fixture complete".into()
                            } else {
                                "Session ended".into()
                            };
                            self.error = false;
                        }
                        Err(e) => {
                            self.status = e;
                            self.error = true;
                        }
                    }
                }
            }
        }
    }
    fn pill(ui: &mut egui::Ui, s: &str, color: C) {
        egui::Frame::new()
            .fill(color.gamma_multiply(0.15))
            .stroke(egui::Stroke::new(1.0_f32, color.gamma_multiply(0.5)))
            .corner_radius(8)
            .inner_margin(egui::Margin::symmetric(8, 4))
            .show(ui, |ui| {
                ui.label(R::new(s).size(11.).strong().color(color));
            });
    }
    fn section(ui: &mut egui::Ui, text: &str) {
        ui.label(R::new(text).size(11.).strong().color(MUTED));
    }
}
impl App {
    fn render(&mut self, ctx: &egui::Context) {
        self.drain();
        let busy = self.job.is_some();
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
        if busy {
            ctx.request_repaint_after(Duration::from_millis(35))
        }
        if self.smoke && !busy && self.duration.is_some() {
            ctx.request_repaint_after(Duration::from_secs(1));
        }
        egui::CentralPanel::default().frame(egui::Frame::new().fill(BG).inner_margin(egui::Margin::same(18))).show(ctx,|ui|{
            egui::ScrollArea::vertical().show(ui,|ui|{
            ui.horizontal(|ui|{
                egui::Frame::new().fill(ACCENT).corner_radius(9).inner_margin(egui::Margin::symmetric(9,5)).show(ui,|ui|{ui.label(R::new("J").strong().size(24.).color(BG));});
                ui.vertical(|ui|{ui.label(R::new("JayFlow").size(24.).strong());ui.label(R::new("YOUR DESKTOP, ONE REQUEST AWAY").size(9.).color(MUTED));});
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center),|ui|{Self::pill(ui,"MVP 0.1.1",ACCENT);});
            });
            ui.add_space(7.);
            ui.horizontal(|ui|{
                Self::pill(ui,if self.settings.demo{"OFFLINE DEMO"}else{"PRIVATE APP"},if self.settings.demo{WARN}else{ACCENT});
                if busy{Self::pill(ui,"RUNNING",ACCENT);}
                let label=if self.show_settings{"Hide settings"}else{"Model & settings"};
                if ui.button(label).clicked(){self.show_settings=!self.show_settings;}
            });
            ui.add_enabled_ui(!busy,|ui|{if self.show_settings{
                egui::Frame::new().fill(CARD).stroke(egui::Stroke::new(1.0_f32,EDGE)).corner_radius(10).inner_margin(egui::Margin::same(12)).show(ui,|ui|{
                    Self::section(ui,"SESSION");
                    ui.horizontal(|ui|{ui.selectable_value(&mut self.settings.demo,true,"Offline demo");ui.add_enabled_ui(cfg!(windows),|ui|{ui.selectable_value(&mut self.settings.demo,false,"Windows agent");});});
                    let old=self.settings.provider;
                    Self::section(ui,"PLANNER MODEL");
                    egui::ComboBox::from_id_salt("provider").selected_text(self.settings.provider.name()).width(ui.available_width()).show_ui(ui,|ui|{for p in Provider::ALL{ui.selectable_value(&mut self.settings.provider,p,p.name());}});
                    if old!=self.settings.provider{self.settings.model=if self.settings.provider==Provider::Gemini{"gemini-3.5-flash-lite".into()}else{String::new()};self.settings.fast_model.clear();self.settings.key.clear();self.settings.base_url=self.settings.provider.default_url().into();}
                    ui.add(egui::TextEdit::singleline(&mut self.settings.model).hint_text("Model ID (from provider catalog)").desired_width(f32::INFINITY));
                    if self.settings.provider.key_env().is_some(){ui.add(egui::TextEdit::singleline(&mut self.settings.key).password(true).hint_text("API key (optional: use environment variable)").desired_width(f32::INFINITY));}
                    if self.settings.provider.local(){ui.add(egui::TextEdit::singleline(&mut self.settings.base_url).hint_text("http://127.0.0.1:1234/v1").desired_width(f32::INFINITY));}
                    ui.add(egui::TextEdit::singleline(&mut self.settings.fast_model).hint_text("Fast decision model (blank = local checks)").desired_width(f32::INFINITY));
                    if !self.settings.demo {
                        Self::section(ui,"INCLUDED AI RUNTIME");
                        if std::path::Path::new(&self.settings.python).is_file(){
                            ui.label(R::new("Ready · bundled runtime detected").color(ACCENT).strong());
                        }else{
                            ui.label(R::new("Runtime missing. Extract the entire portable ZIP and reopen JayFlow.").color(WARN));
                            ui.add(egui::TextEdit::singleline(&mut self.settings.python).hint_text("brain\\python\\python.exe (advanced)").desired_width(f32::INFINITY));
                        }
                    }
                    if ui.checkbox(&mut self.top,"Keep window on top").changed(){ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(if self.top{egui::WindowLevel::AlwaysOnTop}else{egui::WindowLevel::Normal}));}
                    ui.label(R::new("Keys stay in memory. Model and data recipients are verified per session.").color(MUTED).size(11.));
                });
            }});
            ui.add_space(6.);
            egui::Frame::new().fill(CARD).stroke(egui::Stroke::new(1.0_f32,EDGE)).corner_radius(13).inner_margin(egui::Margin::same(13)).show(ui,|ui|{
                ui.label(R::new("What would you like to do?").size(17.).strong());
                ui.label(R::new("Type naturally. Vietnamese and English requests are supported by the chosen model.").color(MUTED).size(12.));
                ui.add_enabled_ui(!busy,|ui|{
                    ui.add(egui::TextEdit::multiline(&mut self.prompt).desired_rows(3).desired_width(f32::INFINITY).hint_text("e.g. Help me format the text in Notepad…"));
                    if !self.settings.demo{
                        Self::section(ui,"BOUND APP · EXECUTABLE NAME");
                        ui.add(egui::TextEdit::singleline(&mut self.settings.target).hint_text("notepad").desired_width(f32::INFINITY));
                        ui.horizontal_wrapped(|ui|{
                            ui.selectable_value(&mut self.settings.mode,Mode::DryRun,"Preview");
                            ui.selectable_value(&mut self.settings.mode,Mode::Guide,"Guide");
                            ui.selectable_value(&mut self.settings.mode,Mode::Background,"Act in app");
                        });
                        ui.label(R::new(match self.settings.mode{Mode::Background=>"Only the selected app can receive input. High-risk confirmations are refused.",Mode::Guide=>"Explain only. Input is not posted.",_=>"Plan only. Input is not posted."}).color(MUTED).size(11.));
                    }else{
                        ui.label(R::new("Offline fixture · scripted workflow, no AI calls or screen access.").color(WARN).size(11.));
                    }
                });
                ui.horizontal(|ui|{
                    if busy{if ui.add(egui::Button::new(R::new("Stop").strong().color(BG)).fill(DANGER).min_size(egui::vec2(100.,34.))).clicked(){self.stop()}}
                    else{if ui.add(egui::Button::new(R::new("Run request  >").strong().color(BG)).fill(ACCENT).min_size(egui::vec2(130.,34.))).clicked()||ctx.input(|i|i.modifiers.ctrl&&i.key_pressed(egui::Key::Enter)){self.start()}}
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center),|ui|{ui.label(R::new(if busy{"Esc to stop"}else{"Ctrl + Enter"}).color(MUTED).size(11.));});
                });
            });
            ui.add_space(4.);
            egui::Frame::new().fill(CARD).stroke(egui::Stroke::new(1.0_f32,EDGE)).corner_radius(10).inner_margin(egui::Margin::same(12)).show(ui,|ui|{
                ui.horizontal(|ui|{Self::pill(ui,if self.error{"STOPPED / ERROR"}else if busy{"ACTIVE"}else if self.duration.is_some(){"COMPLETE"}else{"READY"},if self.error{DANGER}else{ACCENT});if busy{ui.spinner();}
                    if let Some(t)=self.since.map(|t|t.elapsed()).or(self.duration){ui.label(R::new(format!("{:.1}s",t.as_secs_f32())).color(MUTED).monospace());}});
                ui.label(R::new(&self.status).size(14.).strong().color(if self.error{DANGER}else{TEXT}));
                ui.separator();
                Self::section(ui,"SESSION ACTIVITY");
                egui::ScrollArea::vertical().max_height(200.).stick_to_bottom(true).show(ui,|ui|{
                    if self.log.is_empty(){ui.label(R::new("The next session's actions and results will appear here.").color(MUTED).size(12.));}
                    for log in &self.log{ui.horizontal(|ui|{ui.label(R::new("•").color(ACCENT));ui.label(R::new(log).size(12.));});}
                });
            });
            ui.add_space(4.);
            ui.horizontal_wrapped(|ui|{ui.label(R::new("PRIVATE BY DEFAULT").size(10.).strong().color(ACCENT));ui.label(R::new("No Drive mode  ·  consent before screen sharing  ·  no saved API keys").size(10.).color(MUTED));});
            });
        });
        if let Some((q, _)) = &self.consent {
            let question = q.clone();
            let mut answer = None;
            egui::Window::new("Allow screen access?").collapsible(false).resizable(false).anchor(egui::Align2::CENTER_CENTER,egui::vec2(0.,0.)).show(ctx,|ui|{
                ui.set_max_width(440.);ui.label(R::new(format!("Only app: {}",self.settings.target)).strong());ui.label(question);
                ui.label(R::new("Only approve if you recognize the actual recipients. The selected app and its visible contents may be sent to them.").color(WARN));
                ui.horizontal(|ui|{if ui.button("Do not share").clicked(){answer=Some(false)}if ui.add(egui::Button::new("Allow this session").fill(C::from_rgb(28,105,90))).clicked(){answer=Some(true)}})
            });
            if let Some(value) = answer {
                if let Some((_, tx)) = self.consent.take() {
                    let _ = tx.send(value);
                }
                if !value {
                    self.stop()
                }
            }
        }
    }
}
impl eframe::App for App {
    fn update(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        self.render(ctx)
    }
}
#[cfg(not(windows))]
mod preview;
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
    let native = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("JayFlow • Desktop Agent")
            .with_inner_size([530., 650.])
            .with_min_inner_size([460., 560.])
            .with_always_on_top(),
        ..Default::default()
    };
    eframe::run_native(
        "JayFlow",
        native,
        Box::new(move |cc| Ok(Box::new(App::new(&cc.egui_ctx, smoke)))),
    )
}
