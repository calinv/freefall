use crate::{
    backend::{CHATGPT, Engine, Event, Kind, MODELS, Question, Request, RunMode, Session, Task},
    platform::{Recording, bridge},
    screens::Selection,
    timeline::{Step, Timeline},
};
use eframe::egui::*;
use freefall_client_core::{
    owner,
    protocol::{VisualResolve, VisualResolved},
};
use serde_json::{Value, json};
use std::{
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

const BG: Color32 = Color32::from_rgb(15, 19, 23);
const PANEL: Color32 = Color32::from_rgb(24, 30, 36);
const RAISED: Color32 = Color32::from_rgb(36, 44, 52);
const FADED: Color32 = Color32::from_rgb(151, 171, 188);
const LIGHT: Color32 = Color32::from_rgb(236, 242, 248);
const MINT: Color32 = Color32::from_rgb(107, 230, 200);
const TINT: Color32 = Color32::from_rgb(29, 60, 58);
const RED: Color32 = Color32::from_rgb(255, 137, 113);
const GOLD: Color32 = Color32::from_rgb(250, 198, 116);
fn step_color(s: &Step) -> Color32 {
    if s.verb == "snapshot" {
        FADED
    } else if s.reason.is_some() || s.ok == Some(false) {
        RED
    } else if s.ok == Some(true) {
        MINT
    } else {
        GOLD
    }
}
fn log_notice(ui: &mut Ui) {
    use std::path::PathBuf;
    let directory = std::env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".local/state"))
        .join("freefall");
    ui.colored_label(GOLD, "Dacă bifezi Jurnal comenzi, ambele fișiere se salvează în toate modurile, inclusiv Auto, și rămân pe disc după Stop. Evită datele sensibile.");
    ui.label("Textul comenzilor primite de Brain");
    ui.small(directory.join("commands.jsonl").display().to_string());
    ui.label("Coordonate și număr de caractere, fără imagini, text tastat sau nume de taste");
    ui.small(directory.join("debug.jsonl").display().to_string());
    ui.small("Fișierele se refolosesc între sesiuni. Limita totală este de 6 MiB, inclusiv copiile de rezervă.");
}
fn panel() -> Frame {
    Frame::new().fill(PANEL).inner_margin(16)
}
fn action(ui: &mut Ui, name: &str, color: Color32) -> bool {
    ui.add(
        Button::new(RichText::new(name).strong().color(BG))
            .fill(color)
            .min_size(vec2(76., 32.)),
    )
    .clicked()
}
fn caption(ui: &mut Ui, s: impl Into<String>) {
    ui.label(RichText::new(s).size(12.).color(FADED));
}
fn label(v: &Value, key: &str) -> String {
    v[key].as_str().unwrap_or("").to_string()
}
fn name(w: &Value) -> String {
    label(w, "app").rsplit('.').next().unwrap_or("").to_owned()
}
fn matches(a: &Value, b: &Value) -> bool {
    ["id", "pid", "start", "desktop"].iter().all(|k| a[*k] == b[*k])
}
// Only application identifiers cross the socket. Window titles, PIDs and
// window identities stay here and are checked again before raising a window.
fn window_query(request: &Value, catalog: &Value) -> Result<VisualResolve, String> {
    let windows = catalog["windows"].as_array().ok_or("Lista ferestrelor lipsește.")?;
    if windows.len() > 256 {
        return Err("Prea multe ferestre în zona partajată.".into());
    }
    let apps = windows
        .iter()
        .map(|w| {
            let app = label(w, "app");
            let id = if app.is_empty() { label(w, "desktop_file") } else { app };
            if id.is_empty() || id.chars().any(char::is_control) || id.chars().count() > 256 {
                "unknown".into()
            } else {
                id
            }
        })
        .collect();
    Ok(VisualResolve {
        request_id: owner::random_hex()?,
        text: label(request, "text"),
        selected: windows.iter().position(|w| matches(w, &request["window"])),
        apps,
        default_browser: catalog["default_browser"]
            .as_str()
            .and_then(|id| id.strip_suffix(".desktop"))
            .map(String::from),
    })
}

fn local_choice(choice: VisualResolved, catalog: &Value) -> Result<Option<Value>, String> {
    match (choice.action.as_str(), choice.index) {
        ("focus", Some(index)) if catalog["windows"][index].is_object() => {
            Ok(Some(json!({"action":"select", "window":catalog["windows"][index]})))
        }
        ("default_browser", None) if catalog["default_browser"].is_string() => {
            Ok(Some(json!({"action":"open", "query":catalog["default_browser"]})))
        }
        ("continue", None) => Ok(None),
        ("ask", Some(index)) if catalog["windows"][index].is_object() => {
            Ok(Some(json!({"action":"clarify", "candidate":catalog["windows"][index]})))
        }
        ("ask", None) => Err(choice.message.unwrap_or_else(|| "Alege o fereastră.".into())),
        _ => Err("Brain nu a indicat o fereastră disponibilă.".into()),
    }
}

fn row(ui: &mut Ui, title: &str, detail: &str, tag: &str, active: bool, color: Color32) -> Response {
    let (r, resp) = ui.allocate_exact_size(vec2(ui.available_width(), 58.), Sense::click());
    let p = ui.painter_at(r);
    p.rect_filled(
        r,
        6.,
        if active {
            TINT
        } else if resp.hovered() {
            RAISED
        } else {
            PANEL
        },
    );
    if active {
        p.rect_filled(Rect::from_min_size(r.min, vec2(3., 58.)), 2., MINT);
    }
    p.circle_filled(r.min + vec2(14., 18.), 3.5, color);
    let clip = r.shrink2(vec2(6., 0.));
    let mut first = clip;
    first.max.x -= 56.;
    p.with_clip_rect(first).text(
        r.min + vec2(26., 18.),
        Align2::LEFT_CENTER,
        title,
        FontId::proportional(15.),
        LIGHT,
    );
    p.text(
        r.right_top() + vec2(-9., 18.),
        Align2::RIGHT_CENTER,
        tag,
        FontId::monospace(11.),
        FADED,
    );
    p.with_clip_rect(clip).text(
        r.min + vec2(26., 40.),
        Align2::LEFT_CENTER,
        detail,
        FontId::proportional(13.),
        if active { MINT } else { FADED },
    );
    resp.on_hover_cursor(CursorIcon::PointingHand)
}

// A closed pinned window must never silently turn into automatic targeting.
#[derive(Default)]
enum Target {
    #[default]
    Missing,
    Front,
    Window(Value),
}
impl Target {
    fn window(&self) -> Option<&Value> {
        match self {
            Self::Window(w) => Some(w),
            _ => None,
        }
    }
    fn label(&self) -> String {
        match self {
            Self::Front => "Prim-plan".into(),
            Self::Window(w) => name(w),
            Self::Missing => "Comandă".into(),
        }
    }
}

const CONTROL_OPS: [&str; 7] = [
    "list",
    "monitors",
    "stack",
    "geometry",
    "window_region",
    "check_points",
    "activate",
];

#[derive(Default, Clone, Copy)]
struct Capabilities {
    control: bool,
    minimize: bool,
    close: bool,
}

impl Capabilities {
    fn from_operations(operations: &Value) -> Self {
        let has = |op: &str| operations.as_array().is_some_and(|ops| ops.iter().any(|v| v == op));
        Self {
            control: CONTROL_OPS.into_iter().all(has),
            minimize: has("minimize"),
            close: has("close"),
        }
    }

    fn check(&self, action: &str) -> Result<(), String> {
        match action {
            _ if !self.control => Err("Controlul ferestrelor nu este disponibil pe acest desktop.".into()),
            "minimize" if !self.minimize => Err("Acest desktop nu permite minimizarea ferestrelor.".into()),
            "close" if !self.close => Err("Acest desktop nu permite închiderea ferestrelor.".into()),
            _ => Ok(()),
        }
    }
}

fn discover(mut call: impl FnMut(Value) -> Result<Value, String>) -> Result<Value, String> {
    let info = call(json!({"op":"capabilities"}))?;
    let operations = &info["operations"];
    if !operations.as_array().is_some_and(|ops| ops.iter().any(|v| v == "list")) {
        return Err("Acest desktop nu permite listarea și controlul ferestrelor.".into());
    }
    let mut list = call(json!({"op":"list","pid":std::process::id()}))?;
    if !list["windows"].is_array() {
        return Err("Lista ferestrelor lipsește.".into());
    }
    if Capabilities::from_operations(operations).control {
        list["monitors"] = call(json!({"op":"monitors"}))?["monitors"].take();
    }
    list["operations"] = operations.clone();
    Ok(list)
}

#[derive(Default)]
pub struct App {
    capabilities: Capabilities,
    windows: Vec<Value>,
    screens: Vec<Selection>,
    screen: usize,
    target: Target,
    desktop: String,
    session: Option<Session>,
    question: Option<Question>,
    model: usize,
    action_limit: u8,
    log_commands: bool,
    debug_notice: Option<String>,
    engine: Engine,
    mode: RunMode,
    ready: bool,
    running: bool,
    stopping: bool,
    paused: bool,
    control: String,
    escape: Option<Instant>,
    input: String,
    expected: Option<String>,
    verified: bool,
    query: String,
    message: String,
    warning: bool,
    recording: Option<Recording>,
    pending: Option<Receiver<Result<Value, String>>>,
    window_action: Option<(&'static str, Value)>,
    window_choice: Option<(Value, Value)>,
    blocked: bool,
    timeline: Timeline,
    texture: Option<(u32, TextureHandle)>,
    zoom: bool,
    replay: Option<Instant>,
    visible: bool,
    reveal: bool,
    focus: bool,
}
impl App {
    fn cloud_notice(&self) -> Option<&'static str> {
        (MODELS[self.model].1 == CHATGPT).then_some(match self.engine {
            Engine::Freefall => "Codex va trimite capturile, comenzile și textul aplicațiilor către OpenAI prin contul ChatGPT.",
            Engine::HermesAgent => "Hermes trimite capturile de ecran, comenzile și textul aplicațiilor către OpenAI prin Codex, folosind abonamentul ChatGPT.",
        })
    }

    pub fn new(ctx: &Context) -> Self {
        let mut app = Self::initial(ctx);
        app.refresh(ctx);
        app
    }
    fn initial(ctx: &Context) -> Self {
        ctx.style_mut(|s| {
            s.visuals = Visuals::dark();
            s.visuals.override_text_color = Some(LIGHT);
            s.visuals.panel_fill = BG;
            s.visuals.window_fill = PANEL;
            s.visuals.extreme_bg_color = BG;
            s.visuals.widgets.noninteractive.bg_stroke = Stroke::new(1_f32, Color32::from_rgb(49, 60, 70));
            s.visuals.widgets.inactive.weak_bg_fill = RAISED;
            s.visuals.widgets.hovered.weak_bg_fill = TINT;
            s.visuals.selection.bg_fill = TINT;
            s.visuals.selection.stroke = Stroke::new(1_f32, MINT);
            s.spacing.item_spacing = vec2(8., 8.);
            s.spacing.button_padding = vec2(11., 7.);
            s.spacing.interact_size.y = 30.;
            s.text_styles.insert(TextStyle::Body, FontId::proportional(15.));
            s.text_styles.insert(TextStyle::Button, FontId::proportional(14.));
        });
        Self {
            action_limit: 6,
            ..Self::default()
        }
    }
    fn status(&mut self, text: impl Into<String>, warn: bool) {
        self.message = text.into();
        self.warning = warn;
    }
    fn job(&mut self, ctx: &Context, work: impl FnOnce() -> Result<Value, String> + Send + 'static) {
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        let ctx = ctx.clone();
        thread::spawn(move || {
            let _ = tx.send(work());
            ctx.request_repaint();
        });
    }
    fn refresh(&mut self, ctx: &Context) {
        self.refresh_with(ctx, bridge)
    }
    fn refresh_with(&mut self, ctx: &Context, call: impl FnMut(Value) -> Result<Value, String> + Send + 'static) {
        self.capabilities = Capabilities::default();
        self.windows.clear();
        self.window_action = None;
        self.window_choice = None;
        self.job(ctx, move || discover(call))
    }
    fn apply_windows(&mut self, list: &Value) -> Result<(), String> {
        self.windows = list["windows"].as_array().ok_or("Lista ferestrelor lipsește.")?.clone();
        let caps = Capabilities::from_operations(&list["operations"]);
        caps.check("activate")?;
        let desktop = label(list, "desktop");
        if desktop.is_empty() || (self.session.is_some() && desktop != self.desktop) {
            return Err("Spațiul de lucru nu poate fi confirmat. Actualizează ferestrele.".into());
        }
        let screens = Selection::choices(&list["monitors"])?;
        if self.session.is_none() {
            self.desktop = desktop;
            self.screen = self
                .screens
                .get(self.screen)
                .and_then(|old| screens.iter().position(|s| s == old))
                .unwrap_or(0);
            self.screens = screens;
        }
        self.capabilities = caps;
        if self
            .target
            .window()
            .is_some_and(|w| !self.windows.iter().any(|a| matches(a, w)))
        {
            self.expected = None;
            self.target = Target::Missing;
            self.status("Fereastra aleasă s-a închis. Alege din nou.", true);
        } else if self.warning {
            self.status("Lista ferestrelor a fost actualizată.", false);
        }
        Ok(())
    }
    fn can_control(&self) -> bool {
        self.capabilities.control && !self.screens.is_empty() && !self.desktop.is_empty()
    }
    fn select(&mut self, ctx: &Context, target: Target) {
        if !self.can_control() {
            return;
        }
        self.expected = None;
        self.target = target;
        if self.session.is_none() {
            if self.engine != Engine::Freefall {
                let python = std::env::var_os("FREEFALL_HERMES_PYTHON")
                    .unwrap_or_else(|| ".scratch/hermes-venv/bin/python".into());
                if !std::path::Path::new(&python).is_file() {
                    self.status(
                        "Hermes lipsește. Rulează scripts/install-hermes.sh sau dezactivează Hermes.",
                        true,
                    );
                    return;
                }
                if MODELS[self.model].1 == CHATGPT
                    && !std::env::var_os("HOME")
                        .map(std::path::PathBuf::from)
                        .is_some_and(|home| home.join(".local/share/freefall/hermes-codex/auth.json").is_file())
                {
                    self.status(
                        "Conectează Hermes la ChatGPT înainte de partajare. Rulează scripts/login-hermes-codex.sh în terminal.",
                        true,
                    );
                    return;
                }
            }
            self.status("Se pregătește sesiunea…", false);
            let Some(selection) = self.screens.get(self.screen).cloned() else {
                self.status("Actualizează monitoarele înainte de autorizare.", true);
                return;
            };
            self.session = Some(Session::start(
                ctx.clone(),
                MODELS[self.model].1,
                selection,
                self.desktop.clone(),
                self.action_limit,
                self.log_commands,
                self.engine,
            ));
        } else {
            self.status(
                if matches!(self.target, Target::Front) {
                    "Folosesc fereastra din prim-plan la fiecare comandă."
                } else {
                    "Fereastră selectată"
                },
                false,
            );
            self.focus = true;
        }
    }
    fn clear_history(&mut self) {
        self.texture = None;
        self.timeline = Timeline::default();
        self.zoom = false;
        self.replay = None;
        self.reveal = false;
    }
    fn clear(&mut self) {
        self.clear_history();
        self.expected = None;
        self.target = Target::Missing;
        self.running = false;
        self.ready = false;
        self.stopping = false;
        self.paused = false;
        self.pending = None;
        self.window_action = None;
        self.window_choice = None;
        self.recording = None;
        self.question = None;
        self.control.clear();
        self.escape = None;
        self.debug_notice = None;
        self.log_commands = false;
        self.set_engine(Engine::default());
        self.input.clear();
    }
    fn set_engine(&mut self, engine: Engine) {
        if self.engine != engine {
            self.engine = engine;
            self.model = engine.model_after_switch(self.model);
        }
    }
    fn stop(&mut self) {
        if let Some(s) = &self.session {
            s.stop()
        }
        self.clear();
        self.stopping = true;
        self.status("Se oprește sesiunea…", false);
    }
    fn run_window_action(&mut self, ctx: &Context, op: &'static str, window: Value) {
        if let Err(e) = self.capabilities.check(op) {
            self.status(e, true);
            return;
        }
        if op == "switch" {
            if let Some(session) = &self.session
                && self.ready
                && session.tasks.send(Request::Switch(window)).is_ok()
            {
                self.running = true;
                self.verified = false;
                self.blocked = false;
                self.status("Schimb fereastra…", false);
            }
        } else {
            self.job(ctx, move || {
                bridge(json!({"op":op,"window":window,"pid":std::process::id()}))
            });
        }
    }
    fn mic(&mut self, ctx: &Context) {
        if let Some(rec) = self.recording.take() {
            self.status("Whisper transcrie local…", false);
            self.job(ctx, move || rec.finish().map(|text| json!({"text":text})));
        } else {
            match Recording::start() {
                Ok(rec) => {
                    self.recording = Some(rec);
                    self.status("Înregistrez vocea · maximum 60 s", false)
                }
                Err(e) => self.status(e, true),
            }
        }
    }
    fn poll(&mut self, ctx: &Context) {
        if let Some(rec) = &self.recording {
            if rec.elapsed().as_secs() >= 60 {
                self.mic(ctx)
            }
            ctx.request_repaint_after(Duration::from_millis(200));
        }
        if let Some(rx) = &self.pending {
            let result = match rx.try_recv() {
                Ok(v) => Some(v),
                Err(mpsc::TryRecvError::Disconnected) => Some(Err("Serviciul local s-a oprit".into())),
                _ => None,
            };
            if let Some(result) = result {
                self.pending = None;
                match result {
                    Err(e) => self.status(e, true),
                    Ok(v) if v["windows"].is_array() => {
                        if let Err(e) = self.apply_windows(&v) {
                            self.status(e, true);
                        }
                    }
                    Ok(v) if v["action"] == "task" && v["candidate"].is_object() => {
                        self.window_choice = Some((v["window"].clone(), v["candidate"].clone()));
                    }
                    Ok(v) if v["action"] == "task" => self.submit(ctx, v["window"].clone()),
                    Ok(v) if v["action"] == "minimize" || (self.ready && v["action"] == "select") => {
                        let op = if v["action"] == "select" { "switch" } else { "minimize" };
                        self.input.clear();
                        let w = v["window"].clone();
                        if self.mode == RunMode::Step {
                            self.window_action = Some((op, w))
                        } else {
                            self.run_window_action(ctx, op, w)
                        }
                    }
                    Ok(v) if v["minimized"] == true => {
                        let app = label(&v, "app");
                        self.status(format!("Fereastră minimizată · {app}"), false);
                        self.timeline.window_action("minimize", app);
                        self.focus = true;
                        eprintln!("desktop · minimize · confirmed");
                    }
                    Ok(v) if v["action"] == "close" => {
                        self.window_action = Some(("close", v["window"].clone()));
                        self.input.clear();
                    }
                    Ok(v) if v["window"].is_object() => {
                        self.input.clear();
                        let win = v["window"].clone();
                        self.windows.retain(|w| !matches(w, &win));
                        self.windows.insert(0, win.clone());
                        self.select(ctx, Target::Window(win));
                    }
                    Ok(v) if v["text"].is_string() => {
                        let text = label(&v, "text");
                        if text.is_empty() {
                            self.status("Nu am detectat vorbire.", true)
                        } else {
                            self.input = text;
                            self.focus = true;
                            self.status("Verifică transcrierea înainte de trimitere.", false)
                        }
                    }
                    Ok(v) => {
                        self.status(label(&v, "status"), false);
                        self.refresh(ctx)
                    }
                }
            }
        }
        while let Some(session) = &self.session {
            let event = match session.rx.try_recv() {
                Ok(e) => e,
                Err(mpsc::TryRecvError::Empty) => break,
                Err(_) => Event::End(Err("Conexiunea cu sesiunea s-a închis".into())),
            };
            if self.stopping && !matches!(event, Event::End(_)) {
                continue;
            }
            match event {
                Event::Ask(q) => {
                    self.timeline.selected = None;
                    self.zoom = false;
                    self.control.clear();
                    self.question = Some(q);
                }
                Event::Switched(win) => {
                    let app = name(&win);
                    self.timeline.window_action("switch", app.clone());
                    self.status(format!("În prim-plan · {app}"), false);
                    self.running = false;
                    self.focus = true;
                    self.windows.retain(|w| !matches(w, &win));
                    self.windows.insert(0, win.clone());
                    if !matches!(self.target, Target::Front) {
                        self.target = Target::Window(win);
                    }
                }
                Event::Verified(message) => {
                    if !self.blocked {
                        self.verified = true;
                        self.status(message, false);
                    }
                }
                Event::Ready(failed) => {
                    if self.running && !self.verified && !self.warning && !self.message.starts_with("say: ") {
                        self.status(
                            if failed {
                                "Cererea s-a oprit"
                            } else {
                                "Cerere încheiată"
                            },
                            failed,
                        )
                    } else if !self.ready {
                        self.status("Partajare activă · poți da prima comandă", false)
                    }
                    self.question = None;
                    self.ready = true;
                    self.running = false;
                    self.paused = false;
                    self.focus = true;
                }
                Event::DebugNotice(message) => self.debug_notice = Some(message),
                Event::Trace(step) => self.timeline.record(*step),
                Event::Blocked(e) => {
                    self.blocked = true;
                    self.status(e, true)
                }
                Event::Motion(id, point) => {
                    if let Some(s) = self.timeline.steps.iter_mut().find(|s| s.cmd_id == id) {
                        s.motion.push(point)
                    }
                }
                Event::Frame(seq, data) => self.timeline.frame(seq, data),
                Event::Snapshot(seq) => self.timeline.finish(seq),
                Event::Detail(id, text) => {
                    if let Some(s) = self.timeline.steps.iter_mut().find(|s| s.cmd_id == id) {
                        s.text = Some(text)
                    }
                }
                Event::Result(id, ok) => {
                    if let Some(s) = self.timeline.steps.iter_mut().find(|s| s.cmd_id == id) {
                        s.ok = Some(ok)
                    }
                }
                Event::Status(_) if self.blocked => (),
                Event::Status(msg) if msg.contains("duplicate action blocked") => {
                    self.status("Repetări blocate. Verifică rezultatul înainte să continui.", true)
                }
                Event::Status(msg) if msg.contains("visual action declined by the user") => {
                    self.status("Pas refuzat. Poți da o nouă comandă.", true)
                }
                Event::Status(msg) => self.status(&msg, !msg.starts_with("say: ")),
                Event::End(res) => {
                    self.session = None;
                    self.clear();
                    if let Err(e) = res {
                        self.status(e, true)
                    } else if !self.warning {
                        self.status("Partajare oprită", false)
                    }
                }
            }
        }
        if let Some(q) = &self.question {
            if Instant::now() >= q.until {
                self.stop()
            }
            ctx.request_repaint_after(Duration::from_millis(250));
        }
    }
    fn route(&mut self, ctx: &Context) {
        if !self.can_control() || self.input.trim().is_empty() {
            return;
        }
        let verifying = self.expected.is_some();
        if let Some(expected) = &self.expected
            && (!self.ready
                || self.target.window().is_none()
                || expected.trim().is_empty()
                || expected.chars().count() > 160
                || expected.chars().any(char::is_control))
        {
            self.status("Alege o fereastră și scrie textul așteptat (1–160 de caractere).", true);
            return;
        }
        let pid = std::process::id();
        let region = self.screens.get(self.screen).map(Selection::region);
        let desktop = self.desktop.clone();
        let front = matches!(self.target, Target::Front);
        let request = json!({
            "op":"intent", "can_minimize":true, "can_switch":self.ready, "text":self.input.trim(),
            "pid":pid, "window":self.target.window(), "region":region
        });
        let tasks = self.session.as_ref().map(|s| s.tasks.clone());
        let caps = self.capabilities;
        self.job(ctx, move || {
            // Keep can_minimize true so the local parser recognizes unsupported commands.
            let local = if !caps.minimize || !caps.close {
                let intent = bridge(request.clone())?;
                caps.check(&label(&intent, "action"))?;
                Some(intent)
            } else {
                None
            };
            let resolved = if let Some(tasks) = tasks {
                let catalog = bridge(json!({"op":"catalog", "pid":pid, "desktop":desktop, "region":region}))?;
                let query = window_query(&request, &catalog)?;
                let (reply, result) = mpsc::channel();
                tasks
                    .send(Request::Resolve(query, reply))
                    .map_err(|_| "Sesiune închisă.")?;
                let choice = result
                    .recv_timeout(Duration::from_secs(5))
                    .map_err(|_| "Brain nu a răspuns la timp.")??;
                local_choice(choice, &catalog)?
            } else {
                None
            };
            let mut intent = match resolved {
                Some(intent) if intent["action"] != "clarify" => intent,
                other => {
                    // A mention alone cannot override an explicit local operation
                    // such as minimize or close, or post input to the current app.
                    let mut intent = match local {
                        Some(intent) => intent,
                        None => bridge(request.clone())?,
                    };
                    if intent["action"] == "task"
                        && let Some(suggestion) = other
                    {
                        intent["candidate"] = suggestion["candidate"].clone();
                    }
                    intent
                }
            };
            if verifying && intent["action"] != "task" {
                return Err("Verificarea AT-SPI necesită o comandă în fereastra selectată.".into());
            }
            let next = intent["action"] == "next";
            if next || (front && intent["action"] == "task") {
                let mut top = bridge(json!({"op":"top","desktop":desktop,"region":region,"pid":pid,"next":next}))?;
                intent["window"] = top["window"].take();
                if next {
                    intent["action"] = json!("select");
                }
            } else if intent["action"] == "task" {
                intent["window"] = request["window"].clone();
            } else if intent["action"] == "open" {
                let mut result =
                    bridge(json!({"op":"open","query":intent["query"],"defer_focus":request["can_switch"]}))?;
                if request["can_switch"] == true {
                    result["action"] = json!("select");
                } else {
                    let _ = bridge(json!({"op":"frontend","pid":pid}));
                }
                return Ok(result);
            }
            Ok(intent)
        });
    }
    fn submit(&mut self, ctx: &Context, window: Value) {
        let text = self.input.trim().to_owned();
        if !self.can_control() || !self.ready || !window.is_object() {
            self.status("Activează controlul sau alege o fereastră înainte de comandă.", true);
            return;
        }
        if text.is_empty() || self.running {
            return;
        }
        if let Some(session) = &self.session {
            let app = name(&window);
            let task = Task {
                window,
                text,
                mode: self.mode,
                reveal: self.reveal,
                hide: !self.visible,
                expected: self.expected.take(),
            };
            if session.tasks.send(Request::Visual(task)).is_ok() {
                self.running = true;
                self.verified = false;
                self.blocked = false;
                self.timeline.begin();
                self.zoom = false;
                self.input.clear();
                self.status(format!("{app} · Brain analizează imaginea…"), false);
                if !self.visible {
                    ctx.send_viewport_cmd(ViewportCommand::Minimized(true))
                }
            }
        }
    }
    fn header(&mut self, ui: &mut Ui) {
        ui.horizontal_centered(|ui| {
            let (r, _) = ui.allocate_exact_size(vec2(32., 28.), Sense::hover());
            let p = r.min;
            ui.painter().add(Shape::line(
                vec![
                    p + vec2(1., 2.),
                    p + vec2(27., 2.),
                    p + vec2(14., 26.),
                    p + vec2(9., 14.),
                    p + vec2(20., 14.),
                ],
                Stroke::new(3_f32, MINT),
            ));
            ui.label(RichText::new("Freefall").strong().size(23.));
            ui.separator();
            let (status, color) = if self.stopping {
                ("Oprire…", GOLD)
            } else if self.running {
                ("În lucru", GOLD)
            } else if self.ready {
                ("Partajare activă", MINT)
            } else if self.session.is_some() {
                ("Autorizare", GOLD)
            } else {
                ("Deconectat", FADED)
            };
            ui.colored_label(color, status);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui
                    .add_enabled(
                        self.session.is_some() && !self.stopping,
                        Button::new(RichText::new("Stop").color(RED)),
                    )
                    .clicked()
                {
                    self.stop()
                }
                if ui
                    .add_enabled(
                        self.running && !self.paused && self.question.is_none(),
                        Button::new(if self.paused { "În pauză…" } else { "Pauză" }),
                    )
                    .on_hover_text("Cere confirmare înainte de următoarea acțiune")
                    .clicked()
                {
                    self.paused = true;
                    self.session.as_ref().unwrap().pause()
                }
                ui.separator();
                ui.add_enabled_ui(!self.running, |ui| {
                    for (mode, title, hint) in [
                        (RunMode::Step, "Pas cu pas", "Confirmi fiecare acțiune și vezi cadrele în memorie."),
                        (RunMode::Debug, "Debug", "Vezi cadrele și mișcarea cursorului în memorie. Confirmi orice scriere de text. Pentru salvarea jurnalelor, bifează Jurnal comenzi înainte de autorizare."),
                        (RunMode::Auto, "Auto", "Vezi pașii fără imagini. Scrie text fără aprobare. Trecerea la Auto șterge istoricul din memorie."),
                    ] {
                        let response = ui.selectable_value(&mut self.mode, mode, title);
                        if response.changed() && mode == RunMode::Auto {
                            self.clear_history();
                        }
                        response.on_hover_text(hint);
                    }
                });
                ui.separator();
                ui.add_enabled_ui(self.session.is_none(), |ui| {
                    ComboBox::from_id_salt("provider")
                        .width(166.)
                        .selected_text(MODELS[self.model].0)
                        .show_ui(ui, |ui| {
                            for (i, (name, provider)) in MODELS.iter().enumerate() {
                                ui.add_enabled_ui(self.engine.supports(provider), |ui| {
                                    ui.selectable_value(&mut self.model, i, *name);
                                });
                            }
                        })
                })
                .response
                .on_hover_text("Alege modelul înainte de autorizare");
            });
        });
    }
    fn windows(&mut self, ui: &mut Ui, ctx: &Context) {
        caption(ui, "ZONA PARTAJATĂ");
        ui.add_enabled_ui(self.session.is_none(), |ui| {
            ComboBox::from_id_salt("screen")
                .width(ui.available_width())
                .selected_text(
                    self.screens
                        .get(self.screen)
                        .map(Selection::label)
                        .unwrap_or_else(|| "Alege monitorul".into()),
                )
                .show_ui(ui, |ui| {
                    for (i, s) in self.screens.iter().enumerate() {
                        ui.selectable_value(&mut self.screen, i, s.label());
                    }
                });
        })
        .response
        .on_disabled_hover_text("Oprește partajarea pentru a schimba monitorul.");
        let front = matches!(self.target, Target::Front);
        let text = if !self.ready {
            "Activează controlul"
        } else if front {
            "Prim-plan activ"
        } else {
            "Folosește prim-planul"
        };
        let button = Button::new(RichText::new(text).strong().color(if self.ready { MINT } else { BG }))
            .fill(if self.ready { TINT } else { MINT })
            .min_size(vec2(ui.available_width(), 34.));
        if ui.add_enabled(self.can_control(), button)
            .on_hover_text("Fără selecție fixă. La fiecare comandă folosesc fereastra din prim-plan din zona partajată, în afară de Freefall.")
            .clicked()
        {
            self.select(ctx, Target::Front);
        }
        ui.separator();
        ui.horizontal(|ui| {
            ui.heading("Ferestre");
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("Actualizează").clicked() {
                    self.refresh(ctx)
                }
            });
        });

        ui.add_space(4.);
        let h = (ui.available_height() - 175.).max(95.);
        ScrollArea::vertical()
            .id_salt("windows")
            .max_height(h)
            .auto_shrink([false, false])
            .show(ui, |ui| {
                if self.windows.is_empty() {
                    caption(
                        ui,
                        if self.pending.is_some() {
                            "Caut ferestre…"
                        } else {
                            "Nicio fereastră disponibilă."
                        },
                    )
                }
                if !self.can_control() {
                    ui.disable();
                }
                let mut selected = None;
                for w in &self.windows {
                    let active = self.target.window().is_some_and(|s| matches(s, w));
                    let title = label(w, "title");
                    if row(
                        ui,
                        &name(w),
                        &title,
                        &w["pid"].to_string(),
                        active,
                        if active { MINT } else { FADED },
                    )
                    .on_hover_text(&title)
                    .clicked()
                    {
                        selected = Some(w.clone())
                    }
                }
                if let Some(w) = selected {
                    self.select(ctx, Target::Window(w))
                }
            });
        ui.separator();
        caption(ui, "APLICAȚIE");
        let input = ui.add_enabled(
            self.can_control(),
            TextEdit::singleline(&mut self.query)
                .desired_width(f32::INFINITY)
                .hint_text("Ex. Firefox, Kate…"),
        );
        ui.horizontal(|ui| {
            if (ui.add_enabled(self.can_control(), Button::new("Deschide")).clicked()
                || (input.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter))))
                && self.can_control()
                && !self.query.trim().is_empty()
            {
                let query = std::mem::take(&mut self.query);
                self.status("Deschid aplicația…", false);
                self.job(ctx, move || {
                    let result = bridge(json!({"op":"open","query":query}));
                    let _ = bridge(json!({"op":"frontend","pid":std::process::id()}));
                    result
                });
            }
            if ui
                .add_enabled(
                    self.capabilities.close && self.target.window().is_some(),
                    Button::new("Închide"),
                )
                .clicked()
            {
                self.window_action = self.target.window().cloned().map(|w| ("close", w))
            }
        });
        ui.checkbox(&mut self.visible, "Ține interfața vizibilă")
            .on_hover_text("Plasează Freefall pe alt monitor ca să nu apară în captură.");
        if ui
            .checkbox(&mut self.reveal, "Arată textul scris")
            .on_hover_text("Include textul tastat de agent în istoric. Poate conține date private.")
            .changed()
            && !self.reveal
        {
            for s in &mut self.timeline.steps {
                if s.verb == "type" {
                    s.text = None
                }
            }
        }
    }
    fn history(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.heading("Istoric");
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui
                    .selectable_label(self.timeline.selected.is_none(), "Urmărește")
                    .on_hover_text("Arată ultimul pas și imaginea de după acțiune când se încheie cererea.")
                    .clicked()
                {
                    self.timeline.selected = None
                }
            });
        });
        ui.add_enabled(
            self.session.is_none(),
            Checkbox::new(&mut self.log_commands, "Jurnal comenzi"),
        )
        .on_hover_ui(log_notice)
        .on_disabled_hover_ui(|ui| {
            ui.label("Oprește partajarea pentru a schimba salvarea jurnalelor.");
            if self.log_commands {
                log_notice(ui);
            }
        });
        if let Some(message) = &self.debug_notice {
            ui.colored_label(GOLD, format!("debug.jsonl · {message}"));
        }
        ui.add_enabled_ui(self.session.is_none(), |ui| {
            ui.horizontal(|ui| {
                let mut engine = self.engine;
                ui.selectable_value(&mut engine, Engine::Freefall, "Freefall nativ")
                    .on_hover_text("Trece la Qwen3-VL 8B, dacă nu ai ales Codex.");
                ui.selectable_value(&mut engine, Engine::HermesAgent, "Hermes Agent")
                    .on_hover_text("Trece la Qwen3.8 27B, dacă nu ai ales Codex. Poți alege apoi Qwen3-VL 8B.");
                self.set_engine(engine);
            });
        })
        .response
        .on_disabled_hover_text("Oprește partajarea pentru a schimba motorul.");
        if self.session.is_none() && self.engine == Engine::HermesAgent {
            caption(
                ui,
                self.cloud_notice()
                    .unwrap_or("Hermes folosește textul și capturile cu Qwen local pe durata sesiunii."),
            );
            if MODELS[self.model].1 == CHATGPT {
                caption(ui, "Prima conectare · rulează în terminal");
                ui.add(Label::new("scripts/login-hermes-codex.sh").selectable(true));
            }
        }
        ui.separator();
        if let Some((request, plan)) = self.timeline.plan() {
            ui.strong(format!("Plan propus · Cererea {request:02}"));
            ScrollArea::vertical()
                .id_salt(("plan", request))
                .max_height((ui.available_height() * 0.4).clamp(36., 160.))
                .show(ui, |ui| {
                    for (i, item) in plan.iter().enumerate() {
                        ui.add(Label::new(format!("{}. {item}", i + 1)).wrap());
                    }
                });
            ui.separator();
            ui.strong("Acțiuni");
        } else if self.engine == Engine::HermesAgent && self.timeline.current().is_some_and(|s| s.goal.is_some()) {
            caption(ui, "Hermes a indicat doar scopul fiecărei acțiuni.");
        }
        if self.timeline.steps.is_empty() {
            caption(ui, "Aici vor apărea acțiunile propuse, executate și blocate.");
        }
        let mut req = 0;
        ScrollArea::vertical()
            .id_salt("history")
            .stick_to_bottom(self.timeline.selected.is_none())
            .show(ui, |ui| {
                if self.question.as_ref().is_some_and(|q| q.kind == Kind::Action) {
                    ui.disable();
                }
                let current = self.timeline.current().map(|s| s.cmd_id.clone());
                for s in &self.timeline.steps {
                    if s.request != req {
                        req = s.request;
                        caption(ui, format!("CEREREA  {req:02}"))
                    }
                    let color = step_color(s);
                    if row(
                        ui,
                        s.title(),
                        &s.detail(),
                        &s.seq.map(|n| format!("#{n}")).unwrap_or_else(|| "Local".into()),
                        current.as_ref() == Some(&s.cmd_id),
                        color,
                    )
                    .on_hover_text(s.status())
                    .clicked()
                    {
                        self.timeline.selected = Some(s.cmd_id.clone());
                        self.replay = Some(Instant::now());
                    }
                    if let Some(goal) = &s.goal {
                        ui.add(Label::new(format!("Scop · {goal}")).wrap());
                    }
                }
            });
    }
    fn preview(&mut self, ui: &mut Ui, ctx: &Context) {
        let s = self.timeline.current();
        let image = self.timeline.image();
        let seq = s.and_then(|s| s.seq).or_else(|| image.map(|v| v.0));
        if self.texture.as_ref().map(|t| t.0) != image.map(|v| v.0) {
            self.texture = image.and_then(|(id, bytes)| decode(ctx, bytes).map(|t| (*id, t)));
        }
        ui.horizontal(|ui| {
            ui.heading(match (seq, s.map(|step| step.verb.as_str())) {
                (Some(n), Some("snapshot")) => format!("După acțiune · #{n}"),
                (Some(n), _) if s.is_some_and(Step::is_input) => {
                    format!("Înainte de acțiune · #{n}")
                }
                (Some(n), _) => format!("Cadru #{n}"),
                _ => "Previzualizare".into(),
            });
            if let Some((_, t)) = &self.texture {
                caption(ui, format!("{} × {}", t.size()[0], t.size()[1]))
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ui.add_enabled_ui(self.texture.is_some(), |ui| {
                    ui.toggle_value(&mut self.zoom, "Zoom 2×");
                });
            });
        });
        let (r, _) = ui.allocate_exact_size(
            vec2(ui.available_width(), (ui.available_height() - 94.).max(125.)),
            Sense::hover(),
        );
        ui.painter().rect_filled(r, 8., Color32::from_rgb(6, 9, 12));
        if let Some((_, tex)) = &self.texture {
            let original = tex.size_vec2();
            let scale = (r.width() / original.x).min(r.height() / original.y) * if self.zoom { 2. } else { 1. };
            let size = original * scale;
            ui.scope_builder(
                UiBuilder::new().max_rect(r).layout(Layout::top_down(Align::Min)),
                |ui| {
                    ScrollArea::both()
                        .id_salt(("zoom", seq))
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            let (space, _) = ui.allocate_exact_size(size.max(r.size()), Sense::hover());
                            let dst = Rect::from_center_size(space.center(), size);
                            let p = ui.painter_at(r);
                            p.image(
                                tex.id(),
                                dst,
                                Rect::from_min_max(Pos2::ZERO, pos2(1., 1.)),
                                Color32::WHITE,
                            );
                            if let Some(step) = s
                                && !step.motion.is_empty()
                            {
                                let painter = ui.painter_at(dst.intersect(r));
                                let mut count = step.motion.len();
                                if self.timeline.selected.is_some()
                                    && let Some(since) = self.replay
                                {
                                    let fraction = (since.elapsed().as_secs_f32() / 0.85).min(1.);
                                    count = 1 + ((count - 1) as f32 * fraction) as usize;
                                    if fraction < 1. {
                                        ctx.request_repaint();
                                    }
                                }
                                let points: Vec<_> = step
                                    .motion
                                    .iter()
                                    .take(count)
                                    .map(|m| dst.min + vec2(m.pixel[0], m.pixel[1]) * scale)
                                    .collect();
                                painter.add(Shape::line(points.clone(), Stroke::new(4_f32, BG)));
                                painter.add(Shape::line(points.clone(), Stroke::new(2_f32, MINT)));
                                for (m, pt) in step.motion.iter().zip(points.iter()) {
                                    if m.observed {
                                        painter.circle_filled(*pt, 5., MINT);
                                    }
                                }
                                if let Some(pt) = points.last() {
                                    painter.circle_stroke(*pt, 8., Stroke::new(2_f32, MINT));
                                    painter.circle_filled(*pt, 3., LIGHT);
                                }
                            }
                            if let Some((x, y)) = s.and_then(|s| s.x.zip(s.y)) {
                                let pt = dst.min + vec2(x, y) * scale;
                                let red = Color32::from_rgb(244, 73, 42);
                                p.circle_filled(pt, 19., red.gamma_multiply(0.25));
                                p.circle_stroke(pt, 13., Stroke::new(2_f32, red));
                                p.circle_filled(pt, 4., red);
                                let at = pos2(
                                    (pt.x + 18.).min(r.right() - 111.),
                                    (pt.y - 14.).clamp(r.top() + 3., r.bottom() - 30.),
                                );
                                let tag = Rect::from_min_size(at, vec2(106., 26.));
                                p.rect_filled(tag, 5., Color32::from_rgb(196, 55, 26));
                                p.text(
                                    tag.center(),
                                    Align2::CENTER_CENTER,
                                    format!("{x}, {y}"),
                                    FontId::monospace(13.),
                                    Color32::WHITE,
                                );
                            }
                        });
                },
            );
        } else {
            let p = ui.painter_at(r);
            for x in (0..r.width() as usize).step_by(23) {
                for y in (0..r.height() as usize).step_by(23) {
                    p.circle_filled(r.min + vec2(x as f32 + 8., y as f32 + 8.), 1., PANEL);
                }
            }
            let c = r.center();
            let icon = c - vec2(0., 45.);
            p.rect_stroke(
                Rect::from_center_size(icon, vec2(48., 32.)),
                4.,
                Stroke::new(2_f32, MINT),
                StrokeKind::Inside,
            );
            p.line_segment(
                [icon + vec2(-10., 22.), icon + vec2(10., 22.)],
                Stroke::new(2_f32, MINT),
            );
            let (title, sub) = if s.is_some_and(|s| s.verb == "switch") {
                ("Fereastră schimbată", "Sistemul a confirmat activarea.")
            } else if s.is_some_and(|s| s.verb == "minimize") {
                ("Fereastră minimizată", "Sistemul a confirmat minimizarea.")
            } else if self.mode == RunMode::Auto {
                ("Mod automat", "Selectează Debug pentru cadrele următoare.")
            } else if seq.is_some() {
                ("Cadru indisponibil", "Imaginea nu mai este în memoria sesiunii.")
            } else if self.running {
                ("Aștept imaginea…", "Fereastra aleasă trebuie să fie vizibilă.")
            } else if self.ready {
                ("Pregătit pentru comenzi", "Primul cadru apare la prima cerere.")
            } else {
                ("Activează controlul", "Poți începe fără să alegi o fereastră.")
            };
            p.text(c, Align2::CENTER_CENTER, title, FontId::proportional(20.), LIGHT);
            p.text(
                c + vec2(0., 26.),
                Align2::CENTER_CENTER,
                sub,
                FontId::proportional(14.),
                FADED,
            );
        }
        if let Some(s) = s {
            ui.horizontal(|ui| {
                ui.strong(s.source_label());
                ui.colored_label(
                    step_color(s),
                    s.status(),
                );
                if s.seq.is_some() && s.verb != "snapshot" {caption(ui, format!("{} ms", s.ms));}
                if !s.motion.is_empty(){
                    let verified=s.motion.len()>1 && s.motion.last().is_some_and(|m|m.observed) && s.ok!=Some(false);
                    ui.colored_label(MINT,if verified{"Cursor verificat"}else{"Traseu trimis"})
                        .on_hover_text("Linia arată mișcarea trimisă. Punctele verzi sunt poziții citite din sistem. Roșu indică ținta.");
                }
            });
            let desc = format!("{}  ·  {}", s.title(), s.detail());
            ui.add(Label::new(RichText::new(&desc).monospace().color(MINT)).truncate())
                .on_hover_text(&desc);
        } else {
            caption(ui, "VIZIUNEA AGENTULUI");
            ui.label("Imaginea precedă acțiunea selectată.");
        }
        ui.horizontal(|ui| {
            if ui
                .add_enabled(self.question.is_none(), Button::new("‹  Înapoi"))
                .clicked()
            {
                self.timeline.navigate(-1);
                self.replay = Some(Instant::now())
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui
                    .add_enabled(self.question.is_none(), Button::new("Înainte  ›"))
                    .clicked()
                {
                    self.timeline.navigate(1);
                    self.replay = Some(Instant::now())
                }
                caption(ui, format!("{} pași", self.timeline.steps.len()));
            });
        });
    }
    fn answer(&mut self, ctx: &Context, allow: bool) {
        let Some(q) = self.question.take() else { return };
        if allow && q.kind == Kind::Action && !self.visible {
            ctx.send_viewport_cmd(ViewportCommand::Minimized(true))
        }
        if allow && q.kind == Kind::Control {
            self.status(
                "Se pregătește partajarea. Pe Wayland confirmă accesul și scurtătura de oprire.",
                false,
            )
        }
        if !allow
            && q.kind == Kind::Action
            && let Some(s) = self.timeline.steps.back_mut()
            && s.ok.is_none()
        {
            s.reason = Some("denied".into());
        }
        let _ = q.reply.send(allow);
        if !allow && q.kind != Kind::Action {
            self.stop()
        }
    }
    fn command(&mut self, ui: &mut Ui, ctx: &Context) {
        if let Some(q) = &self.question
            && q.kind == Kind::Action
        {
            let left = q.until.saturating_duration_since(Instant::now()).as_secs();
            ui.colored_label(GOLD, format!("Confirmă pasul · {left} s"));
            ScrollArea::vertical().max_height(52.).show(ui, |ui| {
                ui.label(&q.prompt);
            });
            ui.horizontal(|ui| {
                if action(ui, "Permite acest pas", MINT) {
                    self.answer(ctx, true)
                }
                if ui.button("Refuză").clicked() {
                    self.answer(ctx, false)
                }
            });
            return;
        }
        ui.horizontal(|ui| {
            ui.strong(self.target.label());
            let message = if self.message.is_empty() {
                "Activează controlul sau selectează o fereastră din stânga."
            } else {
                &self.message
            };
            ui.add(Label::new(RichText::new(message).color(if self.warning { RED } else { FADED })).truncate())
                .on_hover_text(message);
        });
        let active = self.can_control()
            && (self.ready || self.session.is_none())
            && !self.running
            && !self.stopping
            && self.window_choice.is_none()
            && self.pending.is_none();
        ui.add_enabled_ui(active, |ui| {
            ui.horizontal(|ui| {
                let title = self
                    .recording
                    .as_ref()
                    .map(|r| format!("Stop · {} s", r.elapsed().as_secs()))
                    .unwrap_or("Voce".into());
                if ui.add_sized([108., 38.], Button::new(title)).clicked() {
                    self.mic(ctx)
                }
                let response = ui.add_sized(
                    [ui.available_width() - 104., 38.],
                    TextEdit::singleline(&mut self.input)
                        .margin(Margin::symmetric(12, 9))
                        .hint_text(if self.ready {
                            "Ex. Treci la Firefox · Schimbă fereastra"
                        } else {
                            "Ce vrei să facă agentul?"
                        }),
                );
                if self.focus && active {
                    response.request_focus();
                    self.focus = false
                }
                let send = response.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter));
                if (action(ui, "Trimite", MINT) || send) && self.recording.is_none() && active {
                    self.route(ctx);
                }
            });
        });
        ui.add_enabled_ui(active && self.ready && self.target.window().is_some(), |ui| {
            ui.horizontal(|ui| {
                let mut verify = self.expected.is_some();
                if ui.checkbox(&mut verify, "Verifică text nou prin AT-SPI").changed() {
                    self.expected = verify.then(String::new);
                }
                if let Some(expected) = &mut self.expected {
                    ui.add(
                        TextEdit::singleline(expected)
                            .hint_text("Text exact după comandă")
                            .char_limit(160),
                    );
                    caption(ui, "Permit citirea locală a ferestrei pentru această comandă.");
                } else {
                    caption(ui, "Opțional · selectează o fereastră pentru verificare locală.");
                }
            });
        });
        ui.spacing_mut().interact_size.y = 22.;
        ui.horizontal(|ui| {
            ui.spacing_mut().button_padding = vec2(6., 2.);
            caption(ui, "Acțiuni per cerere");
            ui.add_enabled_ui(self.session.is_none(), |ui| {
                ComboBox::from_id_salt("action_limit")
                    .width(54.)
                    .height(480.)
                    .selected_text(self.action_limit.to_string())
                    .show_ui(ui, |ui| {
                        for n in 1..=12 {
                            ui.selectable_value(&mut self.action_limit, n, n.to_string());
                        }
                    });
            })
            .response
            .on_disabled_hover_text("Oprește partajarea pentru a schimba limita.");
            let provider = if self.cloud_notice().is_some() {
                "OpenAI prin Codex · ecran și comenzi trimise în cloud"
            } else {
                "Ollama local · zona aleasă"
            };
            caption(
                ui,
                format!("{provider}  /  Stop rapid prin scurtătura KDE sau Esc de două ori pe X11"),
            );
        });
    }
    fn dialogs(&mut self, ctx: &Context) {
        if let Some((current, candidate)) = self.window_choice.clone() {
            Modal::new(Id::new("window_choice")).frame(panel()).show(ctx, |ui| {
                ui.set_width(440.);
                ui.heading("Ce fereastră vrei să folosești?");
                ui.label(format!(
                    "Ai menționat {}. Fereastra curentă este {}.",
                    name(&candidate),
                    name(&current)
                ));
                if ui
                    .button(format!("Doar adu {} în prim-plan", name(&candidate)))
                    .clicked()
                {
                    self.window_choice = None;
                    self.input.clear();
                    self.expected = None;
                    self.run_window_action(ctx, "switch", candidate);
                }
                if ui.button(format!("Execută comanda în {}", name(&current))).clicked() {
                    self.window_choice = None;
                    self.submit(ctx, current);
                }
                if ui.button("Anulează").clicked() {
                    self.window_choice = None;
                }
            });
        }
        if let Some((op, window)) = self.window_action.clone() {
            let (title, button, color) = match op {
                "switch" => ("Schimbi fereastra?", "Schimbă", MINT),
                "minimize" => ("Minimizezi fereastra?", "Minimizează", MINT),
                _ => ("Închizi fereastra?", "Închide", RED),
            };
            Modal::new(Id::new("close"))
                .frame(panel().corner_radius(10.))
                .show(ctx, |ui| {
                    ui.set_width(410.);
                    ui.heading(title);
                    ui.label(label(&window, "title"));
                    ui.horizontal(|ui| {
                        if ui.button("Anulează").clicked() {
                            self.window_action = None;
                        }
                        if action(ui, button, color) {
                            self.window_action = None;
                            self.run_window_action(ctx, op, window);
                        }
                    });
                });
        }
        let Some(q) = &self.question else { return };
        if q.kind == Kind::Action {
            return;
        }
        let control = q.kind == Kind::Control;
        let cloud_notice = self.cloud_notice();
        let mut answer = None;
        Modal::new(Id::new("consent")).frame(panel().inner_margin(24).corner_radius(12.)).show(ctx,|ui|{
            ui.set_width(490.);
            ui.heading(if control{"Autorizează controlul"}else{"Confirmă partajarea"});
            if control{
                ScrollArea::vertical().max_height((ctx.screen_rect().height() - 230.).max(100.)).show(ui, |ui| {
                    let app=self.target.label();
                    ui.colored_label(MINT,format!("{app}   /   {}",MODELS[self.model].0));
                    if let Some(source)=self.screens.get(self.screen){
                        ui.colored_label(if source.all {GOLD} else {MINT},source.label());
                        if !source.all && self.screens.len()>1 && std::env::var_os("WAYLAND_DISPLAY").is_some() {
                            ui.label("Sistemul poate autoriza toate monitoarele. Freefall citește și trimite către Brain doar imaginea monitorului selectat.");
                        }
                    }
                    if matches!(self.target, Target::Front) {
                        ui.label("La fiecare comandă folosesc fereastra din prim-plan din zona aleasă, cu excepția Freefall. Poți spune „Treci la Firefox” sau „Schimbă fereastra”.");
                    }
                    ui.label(format!("Se partajează întreaga zonă aleasă, inclusiv notificările. Mouse-ul și tastatura pot acționa în orice fereastră activă, chiar pe alt monitor. Limita de acțiuni per cerere rămâne {} până la oprirea sesiunii.", self.action_limit));
                    ui.label("Brain identifică aplicațiile din zona aleasă după nume. Lista rămâne pe acest dispozitiv.");
                    if self.log_commands {
                        log_notice(ui);
                    }
                    if let Some(notice) = cloud_notice {
                        ui.colored_label(GOLD, notice);
                    }
                    ui.label("Pe Wayland confirmă accesul și scurtătura de oprire. Pe X11 apasă Esc de două ori pentru oprire de urgență.");
                });
                ui.label("Scrie CONTROL pentru a continua.");
                let edit=ui.add(TextEdit::singleline(&mut self.control).desired_width(f32::INFINITY));
                if edit.lost_focus()&&ui.input(|i|i.key_pressed(Key::Enter))&&self.control=="CONTROL"{
                    answer=Some(true)
                }
                edit.request_focus();
            }else{
                ui.label(q.prompt.split("Press Enter").next().unwrap_or(&q.prompt));
            }
            ui.horizontal(|ui|{
                if ui.button("Anulează").clicked(){answer=Some(false)}
                ui.add_enabled_ui(!control||self.control=="CONTROL",|ui|{
                    if action(ui,if control{"Continuă"}else{"Accept partajarea"},MINT){answer=Some(true)}
                });
            });
        });
        if let Some(allow) = answer {
            self.answer(ctx, allow)
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &Context, _: &mut eframe::Frame) {
        self.poll(ctx);
        // Keep the stop gesture available in focused dialogs as well as in
        // the OS monitor. Ignore key repeat and never reuse a prior session.
        if self.session.is_some() && !self.stopping {
            let presses = ctx.input(|i| {
                i.events
                    .iter()
                    .filter(|e| {
                        matches!(
                            e,
                            eframe::egui::Event::Key {
                                key: Key::Escape,
                                pressed: true,
                                repeat: false,
                                ..
                            }
                        )
                    })
                    .count()
            });
            for _ in 0..presses {
                if self
                    .escape
                    .replace(Instant::now())
                    .is_some_and(|last| last.elapsed() <= Duration::from_secs(1))
                {
                    self.stop();
                    break;
                }
            }
        }
        TopBottomPanel::top("top")
            .exact_height(66.)
            .frame(panel())
            .show(ctx, |ui| self.header(ui));
        TopBottomPanel::bottom("bottom")
            .exact_height(180.)
            .frame(panel())
            .show(ctx, |ui| self.command(ui, ctx));
        SidePanel::left("apps")
            .exact_width(255.)
            .resizable(false)
            .frame(panel())
            .show(ctx, |ui| {
                ui.add_enabled_ui(
                    !self.running
                        && !self.stopping
                        && self.pending.is_none()
                        && self.recording.is_none()
                        && (self.session.is_none() || self.ready),
                    |ui| self.windows(ui, ctx),
                );
            });
        SidePanel::right("events")
            .exact_width(278.)
            .resizable(false)
            .frame(panel())
            .show(ctx, |ui| {
                self.history(ui);
            });
        CentralPanel::default()
            .frame(Frame::new().inner_margin(18).fill(BG))
            .show(ctx, |ui| {
                self.preview(ui, ctx);
            });
        self.dialogs(ctx);
    }
}
fn decode(ctx: &Context, bytes: &[u8]) -> Option<TextureHandle> {
    let mut decoder = jpeg_decoder::Decoder::new(bytes);
    decoder.set_max_decoding_buffer_size(64 * 1024 * 1024);
    let rgb = decoder.decode().ok()?;
    let info = decoder.info()?;
    if info.pixel_format != jpeg_decoder::PixelFormat::RGB24 {
        return None;
    }
    let image = ColorImage::from_rgb([info.width as usize, info.height as usize], &rgb);
    Some(ctx.load_texture("brain-frame", image, TextureOptions::LINEAR))
}

#[test]
fn shortcut_preview_switches_textures_and_preserves_the_original_frame() {
    use freefall_linux::pixels::Canvas;
    let ctx = Context::default();
    let mut app = App::initial(&ctx);
    app.mode = RunMode::Debug;
    let render = |app: &mut App| {
        let _ = ctx.run(RawInput::default(), |ctx| {
            CentralPanel::default().show(ctx, |ui| app.preview(ui, ctx));
        });
        app.texture.as_ref().unwrap().0
    };
    let mut frame = Canvas::black(160, 90);
    app.timeline.begin();
    app.timeline.frame(13, frame.jpeg(80).unwrap());
    let mut key = Step::from_event(
        serde_json::from_value(json!({
            "type":"visual.trace", "data":{
                "cmd_id":"c_1","source":"instant","verb":"press","keys":"ctrl+t","seq":13,"ms":0
            }
        }))
        .unwrap(),
    )
    .unwrap();
    key.ok = Some(true);
    app.timeline.record(key);
    assert_eq!(render(&mut app), 13);
    frame.rgb.fill(255);
    app.timeline.frame(14, frame.jpeg(80).unwrap());
    app.timeline.finish(14);
    assert_eq!(render(&mut app), 14);
    app.timeline.navigate(-1);
    assert_eq!(render(&mut app), 13);
    assert_eq!(app.timeline.current().unwrap().detail(), "CTRL+T");
    app.timeline.selected = None;
    assert_eq!(render(&mut app), 14);

    app.log_commands = true;
    app.debug_notice = Some("Coada plină".into());
    app.reveal = true;
    app.clear_history();
    assert!(app.texture.is_none() && app.timeline.image().is_none());
    assert!(app.timeline.steps.is_empty() && !app.reveal);
    assert!(app.log_commands && app.debug_notice.is_some());
    app.clear();
    assert!(!app.log_commands && app.debug_notice.is_none());
}

#[test]
fn action_selector_fits_minimum_window_for_all_providers() {
    let ctx = Context::default();
    let mut app = App::initial(&ctx);
    assert_eq!(app.action_limit, 6);
    app.action_limit = 12;
    for model in 0..MODELS.len() {
        app.model = model;
        app.expected = (model != 0).then(|| "X".repeat(160));
        let input = RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1024., 680.))),
            ..Default::default()
        };
        let _ = ctx.run(input, |ctx| {
            TopBottomPanel::bottom("bottom")
                .exact_height(180.)
                .frame(panel())
                .show(ctx, |ui| {
                    let available = ui.max_rect();
                    app.command(ui, ctx);
                    assert!(
                        available.contains_rect(ui.min_rect()),
                        "{available:?} vs {:?}",
                        ui.min_rect()
                    );
                });
        });
    }
}

#[test]
fn brain_gets_only_app_ids_and_the_pinned_index() {
    let win = json!({"app":"firefox", "title":"private page", "id":"a", "pid":2,"start":5,"desktop":"d"});
    let catalog = json!({"windows":[{"app":"chrome","id":"b"},win],"default_browser":"google-chrome.desktop"});
    let mut request = json!({"text":"deschide browserul","window":win});
    let q = window_query(&request, &catalog).unwrap();
    assert_eq!(q.apps, vec!["chrome", "firefox"]);
    assert_eq!(q.selected, Some(1));
    assert_eq!(q.default_browser.as_deref(), Some("google-chrome"));
    assert!(!serde_json::to_string(&q).unwrap().contains("private"));
    request["window"]["start"] = json!(8);
    assert_eq!(window_query(&request, &catalog).unwrap().selected, None);
    let mut reply = VisualResolved {
        request_id: q.request_id,
        action: "focus".into(),
        index: Some(1),
        message: None,
    };
    assert_eq!(local_choice(reply.clone(), &catalog).unwrap().unwrap()["window"], win);
    reply.index = Some(2);
    assert!(local_choice(reply, &catalog).is_err());
}

#[test]
fn window_switch_never_posts_visual_input_and_only_repins_after_activation() {
    let ctx = Context::default();
    let mut app = App::initial(&ctx);
    let current = json!({"app":"spotify","id":"p","pid":11,"start":23,"desktop":"d"});
    let target = json!({"app":"firefox","id":"f","pid":12,"start":24,"desktop":"d"});
    let catalog = json!({"windows":[current,target]});
    let (session, events, requests) = Session::simulated();
    app.session = Some(session);
    app.ready = true;
    app.capabilities.control = true;
    app.target = Target::Window(current.clone());
    app.input = "arata-mi fereastra firefox".into();
    let mut reply = VisualResolved {
        request_id: "r".into(),
        action: "ask".into(),
        index: Some(1),
        message: None,
    };
    let choice = local_choice(reply.clone(), &catalog).unwrap().unwrap();
    assert_eq!(choice["action"], "clarify");
    let (tx, rx) = mpsc::channel();
    app.pending = Some(rx);
    tx.send(Ok(
        json!({"action":"task","window":current,"candidate":choice["candidate"]}),
    ))
    .unwrap();
    app.poll(&ctx);
    assert_eq!(app.window_choice.take(), Some((current.clone(), target.clone())));
    assert!(requests.try_recv().is_err());

    reply.action = "focus".into();
    let (tx, rx) = mpsc::channel();
    app.pending = Some(rx);
    tx.send(Ok(local_choice(reply, &catalog).unwrap().unwrap())).unwrap();
    app.poll(&ctx);
    assert!(matches!(requests.try_recv(), Ok(Request::Switch(win)) if win == target));
    assert!(app.running && app.input.is_empty());
    assert_eq!(app.target.window(), Some(&current));
    events.send(Event::Switched(target.clone())).unwrap();
    app.poll(&ctx);
    assert_eq!(app.target.window(), Some(&target));
    assert!(!app.running && app.ready);
    assert!(requests.try_recv().is_err());
}

#[test]
fn hermes_cloud_notice_requires_explicit_codex_selection() {
    let mut app = App::initial(&Context::default());
    assert_eq!(MODELS[app.model].1, "ollama:qwen3-vl:8b-instruct");
    app.set_engine(Engine::HermesAgent);
    assert_eq!(MODELS[app.model].1, "ollama:qwen3.8:27b");
    assert!(app.cloud_notice().is_none());
    app.model = MODELS.iter().position(|(_, provider)| *provider == "chatgpt:").unwrap();
    let notice = app.cloud_notice().unwrap();
    for term in ["Hermes", "capturile", "comenzile", "OpenAI", "abonamentul ChatGPT"] {
        assert!(notice.contains(term));
    }
}

#[test]
fn engine_switch_selects_its_default_model_and_keeps_explicit_choices() {
    let mut app = App::initial(&Context::default());
    let find = |name: &str| MODELS.iter().position(|(_, provider)| *provider == name).unwrap();
    let small = find("ollama:qwen3-vl:8b-instruct");
    app.set_engine(Engine::HermesAgent);
    app.model = small;
    app.set_engine(Engine::HermesAgent);
    assert_eq!(app.model, small, "redrawing the same engine keeps the chosen model");
    app.model = find("ollama:qwen3.8:27b");
    app.stop();
    assert!(app.engine == Engine::Freefall && app.model == small);
    app.model = find("chatgpt:");
    for engine in [Engine::HermesAgent, Engine::Freefall] {
        app.set_engine(engine);
        assert_eq!(MODELS[app.model].1, "chatgpt:");
    }
}

#[test]
fn hermes_fits_history_and_resets_with_session() {
    let ctx = Context::default();
    let mut app = App::initial(&ctx);
    assert!(app.engine == Engine::Freefall);
    app.engine = Engine::HermesAgent;
    app.timeline.begin();
    let event = serde_json::from_value(json!({
        "type":"visual.trace","data":{
            "cmd_id":"a","source":"model","verb":"click","seq":1,"ms":200,
            "plan":vec!["ă".repeat(160);12], "goal":"Alege".repeat(32)
        }
    }))
    .unwrap();
    app.timeline.record(Step::from_event(event).unwrap());
    assert_eq!(app.timeline.plan().unwrap().1.len(), 12);
    assert!(app.timeline.current().unwrap().goal.is_some());
    let _ = ctx.run(
        RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(278., 434.))),
            ..Default::default()
        },
        |ctx| {
            CentralPanel::default().frame(panel()).show(ctx, |ui| {
                let available = ui.max_rect();
                app.history(ui);
                assert!(
                    available.contains_rect(ui.min_rect()),
                    "{available:?} vs {:?}",
                    ui.min_rect()
                );
            });
        },
    );
    app.stop();
    assert!(app.timeline.plan().is_none() && app.timeline.steps.is_empty());
    assert!(app.engine == Engine::Freefall);
}

#[test]
fn discovery_keeps_read_only_windows_without_authorization() {
    let list = discover(|request| match request["op"].as_str().unwrap() {
        "capabilities" => Ok(json!({"backend":"example","operations":["list"]})),
        "list" => Ok(json!({"desktop":"A","windows":[{"app":"Kate"}]})),
        other => panic!("Unexpected operation {other}"),
    })
    .unwrap();
    let mut app = App::default();
    assert!(app.apply_windows(&list).is_err());
    assert_eq!(name(&app.windows[0]), "Kate");
    let ctx = Context::default();
    app.select(&ctx, Target::Window(app.windows[0].clone()));
    app.input = "Deschide Firefox".into();
    app.route(&ctx);
    assert!(matches!(app.target, Target::Missing));
    assert!(app.session.is_none() && app.pending.is_none());
}

#[test]
fn desktop_control_requires_every_guard_but_close_and_minimize_are_independent() {
    for missing in CONTROL_OPS {
        let ops: Vec<_> = CONTROL_OPS.into_iter().filter(|op| *op != missing).collect();
        assert!(!Capabilities::from_operations(&json!(ops)).control, "{missing}");
    }
    for (enabled, disabled) in [("close", "minimize"), ("minimize", "close")] {
        let mut ops = CONTROL_OPS.to_vec();
        ops.push(enabled);
        let caps = Capabilities::from_operations(&json!(ops));
        assert!(caps.check("activate").is_ok());
        assert!(caps.check(enabled).is_ok());
        assert!(caps.check(disabled).is_err());
    }
}

#[test]
fn empty_capabilities_do_not_probe_windows() {
    assert!(
        discover(|request| {
            assert_eq!(request["op"], "capabilities");
            Ok(json!({"operations":[]}))
        })
        .is_err()
    );
}

#[test]
fn failed_refresh_revokes_control_until_retry() {
    fn available(request: Value) -> Result<Value, String> {
        match request["op"].as_str().unwrap() {
            "capabilities" => Ok(json!({"operations":CONTROL_OPS})),
            "list" => Ok(json!({"desktop":"A","windows":[]})),
            "monitors" => Ok(json!({"monitors":[{"name":"A","region":[0,0,800,600]}]})),
            other => panic!("Unexpected operation {other}"),
        }
    }

    let ctx = Context::default();
    let mut app = App::default();
    app.apply_windows(&discover(available).unwrap()).unwrap();
    assert!(app.can_control());
    app.refresh_with(&ctx, |_| Err("Serviciu indisponibil".into()));
    assert!(!app.can_control());
    let finish = |app: &mut App| {
        let deadline = Instant::now() + Duration::from_secs(5);
        while app.pending.is_some() {
            assert!(Instant::now() < deadline);
            app.poll(&ctx);
            thread::sleep(Duration::from_millis(1));
        }
    };
    finish(&mut app);
    assert!(app.warning && !app.can_control());
    app.refresh_with(&ctx, available);
    finish(&mut app);
    assert!(!app.warning && app.can_control());
}

#[test]
fn checking_a_result_requires_a_pinned_window_and_is_reset_on_target_loss() {
    let ctx = Context::default();
    let mut app = App::initial(&ctx);
    let list = json!({"desktop":"A", "windows":[], "operations":CONTROL_OPS,
                      "monitors":[{"name":"A","region":[0,0,800,600]}]});
    app.apply_windows(&list).unwrap();
    assert!(app.expected.is_none());
    app.ready = true;
    app.input = "Apasă butonul".into();
    app.target = Target::Front;
    app.expected = Some("Done".into());
    app.route(&ctx);
    assert!(app.warning && app.pending.is_none());
    app.target = Target::Window(json!({"id":"x"}));
    app.apply_windows(&list).unwrap();
    assert!(app.expected.is_none());
    app.expected = Some("Done".into());
    app.clear();
    assert!(app.expected.is_none());
}
