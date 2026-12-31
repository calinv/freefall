use crate::{
    diagnostics::Journal,
    platform::bridge,
    pointer,
    screens::{Region, Selection},
    timeline::{Step, typed},
    verification::{Evidence, Query},
};
use eframe::egui;
use freefall_client_core::{
    Client,
    consent::{self, Gate},
    owner,
    plan::PlannedEvent,
    protocol::{ConfirmRequest, Envelope, Mode, VisualResolve, VisualResolved},
    runner::{self, Args},
    safety::{Decision, EVENT_TAG, InputArbiter, KillSwitch, UserEventKind},
    session::UserMonitor,
    transport::WsTransport,
};
use serde_json::{Value, json};
use std::{
    cell::RefCell,
    net::{TcpListener, TcpStream},
    process::{Child, Command, Stdio},
    rc::Rc,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering::SeqCst},
        mpsc::{self, Receiver, Sender},
    },
    thread,
    time::{Duration, Instant},
};

const QWEN_8B: &str = "ollama:qwen3-vl:8b-instruct";
const QWEN_38: &str = "ollama:qwen3.8:27b";
pub const CHATGPT: &str = "chatgpt:";
pub const MODELS: [(&str, &str); 3] = [
    ("Qwen3-VL 8B", QWEN_8B),
    ("Qwen3.8 27B · Hermes", QWEN_38),
    ("Codex · ChatGPT", CHATGPT),
];

#[derive(Clone, Copy, PartialEq, Default)]
pub enum Engine {
    #[default]
    Freefall,
    HermesAgent,
}
impl Engine {
    fn env_value(self) -> &'static str {
        match self {
            Self::Freefall => "0",
            Self::HermesAgent => "agent",
        }
    }

    fn default_provider(self) -> &'static str {
        match self {
            Self::Freefall => QWEN_8B,
            Self::HermesAgent => QWEN_38,
        }
    }

    /// The model to use after switching to this engine. The other engine's
    /// default is replaced, an explicit Codex choice is kept.
    pub fn model_after_switch(self, model: usize) -> usize {
        if MODELS[model].1 == CHATGPT {
            return model;
        }
        MODELS
            .iter()
            .position(|(_, provider)| *provider == self.default_provider())
            .unwrap_or(0)
    }

    pub fn supports(self, provider: &str) -> bool {
        match self {
            // Only the Hermes worker states the coordinate scale Qwen3.8 needs.
            Self::Freefall => provider != QWEN_38,
            Self::HermesAgent => matches!(provider, QWEN_8B | QWEN_38 | CHATGPT),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Default)]
pub enum RunMode {
    #[default]
    Auto,
    Debug,
    Step,
}

/// Where the chosen window is, and how tall its title bar is if KWin draws it.
type Placement = (Region, Option<f64>);

// Visual plans contain one pointer gesture or one key chord. Use the same
// global logical coordinates as pointer::post, including on scaled outputs.
fn action_prompt(
    events: &[PlannedEvent],
    window: Option<Placement>,
    mode: RunMode,
    pause: bool,
    agreed: bool,
) -> Result<Option<&'static str>, &'static str> {
    let mut point = None;
    let mut alt = false;
    let mut control = false;
    let mut f4 = false;
    let mut close = false;
    for event in events {
        match event {
            PlannedEvent::MouseMove { x, y } => point = Some((*x, *y)),
            PlannedEvent::MouseDown { .. } => {
                let (x, y) = point.ok_or("Lipsește ținta cursorului.")?;
                let ([left, top, width, height], titlebar) = window.ok_or("Lipsește poziția ferestrei.")?;
                // Below a title bar drawn by KWin is only application content. Without one,
                // the application may draw its own close button, so guard its corners.
                let guarded = titlebar.unwrap_or(40.);
                let (dx, dy) = (x - left, y - top);
                if (0.0..height.min(guarded)).contains(&dy) && (0.0..width).contains(&dx) && (dx < 48. || dx >= width - 48.)
                {
                    return Ok(Some("Acțiunea din colțul de sus poate închide fereastra. O permiți?"));
                }
            }
            PlannedEvent::KeyDown { key } => match key.as_str() {
                "alt" | "option" | "rightoption" => alt = true,
                "ctrl" | "control" | "rightcontrol" | "cmd" | "rightcmd" | "super" | "win" => control = true,
                "w" | "q" => close = true,
                k => f4 |= k.strip_prefix('f').and_then(|n| n.parse::<u32>().ok()) == Some(4),
            },
            _ => {}
        }
    }
    if (alt && f4) || (control && (close || f4)) {
        return Ok(Some(
            "Scurtătura poate închide fila, fereastra sau aplicația. O permiți?",
        ));
    }
    Ok((pause || (mode == RunMode::Step && !agreed)).then_some("Permiți această acțiune?"))
}

/// Brain asks only about some texts. Debug asks about every one, unless this
/// command was just approved. Step already asks before each input.
fn write_prompt(mode: RunMode, line: &str, agreed: bool) -> Option<&'static str> {
    let types = line.split_whitespace().next() == Some("type");
    (mode == RunMode::Debug && types && !agreed).then_some("Permiți scrierea acestui text?")
}

/// Auto writes without asking. Everything else Brain wants confirmed still
/// asks, and so does text with Enter or Tab, which can submit or press a control.
/// `typing` is the command Brain last announced as plain typing.
fn writes_without_asking(mode: RunMode, typing: Option<&str>, request: &ConfirmRequest) -> bool {
    mode == RunMode::Auto
        && typing.is_some()
        && request.cmd_id.as_deref() == typing
        // Brain quotes the text and escapes control characters.
        && !["\\n", "\\r", "\\t"].iter().any(|key| request.summary.contains(key))
        && !request.summary.chars().any(char::is_control)
}

pub enum Request {
    Resolve(VisualResolve, Sender<Result<VisualResolved, String>>),
    Visual(Task),
    Switch(Value),
}

#[derive(Default)]
pub struct Task {
    pub window: Value,
    pub text: String,
    pub mode: RunMode,
    pub reveal: bool,
    pub hide: bool,
    pub expected: Option<String>,
}
#[derive(PartialEq)]
pub enum Kind {
    Control,
    Consent,
    Action,
}
pub struct Question {
    pub kind: Kind,
    pub prompt: String,
    pub reply: Sender<bool>,
    pub until: Instant,
}

fn visual_event(raw: &str, journal: &Journal) -> Option<Event> {
    let event: Envelope = serde_json::from_str(raw).ok()?;
    journal.message(&event);
    // A follow-up observation annotates an earlier proposal. Never add a
    // second step to the visual timeline or clear a blocked step's reason.
    if event.kind == "visual.trace" && event.data["phase"] == "observed" {
        return None;
    }
    Step::from_event(event).map(Box::new).map(Event::Trace)
}

pub enum Event {
    DebugNotice(String),
    Ask(Question),
    Ready(bool),
    Verified(String),
    Switched(Value),
    Frame(u32, Vec<u8>),
    Snapshot(u32),
    Trace(Box<Step>),
    Detail(String, String),
    Result(String, bool),
    Blocked(String),
    Motion(String, pointer::Sample),
    Status(String),
    End(Result<(), String>),
}
#[derive(Clone)]
struct Output {
    ctx: egui::Context,
    tx: Sender<Event>,
}
impl Output {
    fn emit(&self, event: Event) {
        let _ = self.tx.send(event);
        self.ctx.request_repaint();
    }
    fn foreground(&self) {
        self.ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
        let _ = bridge(json!({"op":"frontend","pid":std::process::id()}));
        self.ctx.request_repaint();
    }
}
#[derive(Default)]
struct Control {
    stop: AtomicBool,
    pause: AtomicBool,
    brain: Mutex<Option<Child>>,
    engine: Engine,
}
impl Control {
    fn stopped(&self) -> bool {
        self.stop.load(SeqCst)
    }
    fn shutdown(&self) {
        self.stop.store(true, SeqCst);
        let child = self.brain.lock().unwrap().take();
        if let Some(mut child) = child {
            // Closing the owner's pipe lets Brain reap the Hermes worker and
            // remove its private session directory before Brain exits.
            if self.engine != Engine::Freefall && child.stdin.take().is_some() {
                let deadline = Instant::now() + Duration::from_secs(5);
                while Instant::now() < deadline {
                    if let Ok(Some(_)) = child.try_wait() {
                        return;
                    }
                    thread::sleep(Duration::from_millis(25));
                }
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    fn launch(&self, args: &Args, token: &str, provider: &str, port: u16, log_commands: bool) -> Result<(), String> {
        let mut slot = self.brain.lock().unwrap();
        if self.stopped() {
            return Err("Sesiune anulată".into());
        }
        let mut cmd = Command::new(".venv/bin/freefall");
        cmd.args([
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            &port.to_string(),
            "--provider",
            provider,
            "--decider",
            "local",
            "--stt",
            "off",
            "--stt-language",
            "ro",
            "--only-named-hosted",
        ])
        .env("FREEFALL_OWNER_TOKEN", token)
        .env("FREEFALL_OWNER_BRAIN", &args.brain)
        .env("FREEFALL_DESKTOP_TRACE", "1")
        .env("FREEFALL_HERMES", self.engine.env_value())
        .env("FREEFALL_DESKTOP_DEBUG_EVENTS", if log_commands { "1" } else { "0" })
        .env("FREEFALL_DESKTOP_COMMAND_LOG", if log_commands { "1" } else { "0" });
        if self.engine != Engine::Freefall {
            cmd.env("FREEFALL_EXIT_WITH_APP", "1").stdin(Stdio::piped());
        } else {
            cmd.stdin(Stdio::null());
        }
        *slot = Some(
            cmd.spawn()
                .map_err(|e| format!("Nu pot porni .venv/bin/freefall · {e}"))?,
        );
        drop(slot);
        for _ in 0..150 {
            if self.stopped()
                || self
                    .brain
                    .lock()
                    .unwrap()
                    .as_mut()
                    .is_none_or(|p| !matches!(p.try_wait(), Ok(None)))
            {
                break;
            }
            if TcpStream::connect(("127.0.0.1", port)).is_ok() {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(100));
        }
        Err("Brain nu a pornit. Verifică mesajele din terminal.".into())
    }
}
fn request_status(line: String) -> Option<Event> {
    if line.starts_with("no fresh frame from the selected monitor") {
        return Some(Event::Blocked(
            "Lipsește o imagine nouă de pe monitorul selectat. Nu am trimis comanda.".into(),
        ));
    }
    let error = line.starts_with("log: brain error");
    if (error || line.contains(" ok=false "))
        && !line.starts_with("say: ")
        && line.contains("interactive action limit reached")
    {
        Some(Event::Blocked(
            "Limita de acțiuni a fost atinsă. Verifică rezultatul și cere doar pașii rămași.".into(),
        ))
    } else if line.starts_with("log: brain error max_turns") {
        Some(Event::Blocked(
            "Am atins limita de planificare. Verifică rezultatul și cere doar pașii rămași.".into(),
        ))
    } else if error && line.contains("could not read the model's reply twice in a row") {
        Some(Event::Blocked(
            "Modelul nu a dat o comandă validă după două încercări. Verifică rezultatul și cere doar pașii rămași."
                .into(),
        ))
    } else if error && line.contains("no progress") && line.contains("rejected command") {
        Some(Event::Blocked(
            "Modelul a propus comenzi invalide. Sesiunea rămâne activă. Poți reformula cererea.".into(),
        ))
    } else if error && line.contains("no progress") && !line.contains("duplicate action blocked") {
        Some(Event::Blocked(
            "Comanda s-a oprit fără progres. Sesiunea rămâne activă. Verifică rezultatul înainte să continui.".into(),
        ))
    } else if error || line.starts_with("say: ") {
        Some(Event::Status(line))
    } else {
        None
    }
}

pub struct Session {
    pub rx: Receiver<Event>,
    pub tasks: Sender<Request>,
    control: Arc<Control>,
}
impl Session {
    #[cfg(test)]
    pub fn simulated() -> (Self, Sender<Event>, Receiver<Request>) {
        let (tasks, requests) = mpsc::channel();
        let (tx, rx) = mpsc::channel();
        (
            Self {
                rx,
                tasks,
                control: Arc::default(),
            },
            tx,
            requests,
        )
    }

    pub fn start(
        ctx: egui::Context,
        provider: &'static str,
        selection: Selection,
        desktop: String,
        limit: u8,
        log_commands: bool,
        engine: Engine,
    ) -> Self {
        let (tasks, requests) = mpsc::channel();
        let (tx, rx) = mpsc::channel();
        let control = Arc::new(Control {
            engine,
            ..Control::default()
        });
        let ctl = control.clone();
        thread::spawn(move || {
            let out = Output { ctx, tx };
            let notify = out.clone();
            let worker = Worker {
                journal: Journal::open(log_commands, move |message| notify.emit(Event::DebugNotice(message))),
                out: out.clone(),
                ctl: ctl.clone(),
                monitor: Rc::new(RefCell::new(Box::new(Vec::new))),
                selection,
                desktop,
                window_region: Rc::default(),
                task: Rc::default(),
                typing: Rc::default(),
                evidence: Rc::default(),
            };
            let result = worker.run(provider, requests, limit, log_commands);
            let stop = ctl.stopped();
            worker.journal.finish(if stop { "interrupted" } else { "disconnected" });
            ctl.shutdown();
            if worker.task.borrow().hide {
                out.foreground()
            }
            out.emit(Event::End(if stop { Ok(()) } else { result }));
        });
        Self { rx, tasks, control }
    }
    pub fn pause(&self) {
        self.control.pause.store(true, SeqCst)
    }
    pub fn stop(&self) {
        self.control.stop.store(true, SeqCst)
    }
}
impl Drop for Session {
    fn drop(&mut self) {
        self.control.shutdown()
    }
}

// All session callbacks run on one worker. While awaiting a UI response keep
// draining the OS stop monitor, but never treat a dialog click as agent input.
#[derive(Clone)]
struct Worker {
    journal: Journal,
    out: Output,
    ctl: Arc<Control>,
    monitor: Rc<RefCell<UserMonitor>>,
    task: Rc<RefCell<Task>>,
    typing: Rc<RefCell<Option<String>>>,
    evidence: Rc<RefCell<Evidence>>,
    selection: Selection,
    desktop: String,
    window_region: Rc<RefCell<Option<Placement>>>,
}
impl Worker {
    fn ask(&self, kind: Kind, prompt: &str) -> bool {
        if self.ctl.stopped() {
            return false;
        }
        let action = kind == Kind::Action;
        let mut dialog = Value::Null;
        if action {
            // Remember the dialog in front, if any, before the question takes focus.
            if let Ok(mut reply) = self.check(&self.task.borrow(), None) {
                dialog = reply["dialog"].take();
            }
            self.out.foreground()
        }
        let (reply, rx) = mpsc::channel();
        // A dispatched command has a 30 s acknowledgement window. Leave
        // time for restoring the target and checking the pointer position.
        let until = Instant::now() + Duration::from_secs(if action { 20 } else { 120 });
        self.out.emit(Event::Ask(Question {
            kind,
            prompt: prompt.to_owned(),
            reply,
            until,
        }));
        let mut kill = KillSwitch::new();
        while Instant::now() < until && !self.ctl.stopped() {
            for e in self.monitor.borrow_mut()() {
                if e.tag != EVENT_TAG
                    && matches!(e.kind, UserEventKind::KeyDown { escape: true })
                    && kill.on_escape(e.t)
                {
                    self.ctl.stop.store(true, SeqCst);
                    return false;
                }
            }
            match rx.recv_timeout(Duration::from_millis(35)) {
                Ok(true) if !self.ctl.stopped() && Instant::now() < until => {
                    if action {
                        let t = self.task.borrow();
                        if let Err(error) = self.focus(&t.window, "", Some(&dialog)) {
                            self.out.emit(Event::Blocked(error));
                            return false;
                        }
                        thread::sleep(Duration::from_millis(140));
                    }
                    return !self.ctl.stopped();
                }
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                _ => return false,
            }
        }
        false
    }

    fn placement(&self, reply: &Value) -> Result<Placement, String> {
        Ok((self.selection.check_window(reply)?, reply["titlebar"].as_f64()))
    }

    /// Where input goes: a dialog of the chosen window, or the window itself.
    fn front(&self, reply: &Value) -> Result<Placement, String> {
        self.placement(if reply["dialog"].is_object() { &reply["dialog"] } else { reply })
    }

    // Check the output *before* raising a named window, then use its
    // post-activation geometry for all input checks in this request.
    // `restore` returns after an approval, to the dialog that was in front if any.
    fn focus(&self, window: &Value, text: &str, restore: Option<&Value>) -> Result<Value, String> {
        self.selection.check_layout()?;
        if window["desktop"] != self.desktop {
            return Err("Spațiul de lucru s-a schimbat. Oprește partajarea și alege din nou.".into());
        }
        let position = bridge(json!({"op":"window_region","window":window,"pid":std::process::id()}))?;
        let before = self.placement(&position)?;
        if restore.is_some() && Some(before) != *self.window_region.borrow() {
            return Err("Poziția ferestrei s-a schimbat în timpul confirmării.".into());
        }
        if self.ctl.stopped() {
            return Err("Sesiune oprită.".into());
        }
        let mut req = json!({"op":"focus","window":window,"text":text,"geometry":true});
        if let Some(dialog) = restore.filter(|dialog| dialog.is_object()) {
            req["dialog"] = dialog.clone();
        }
        let result = bridge(req)?;
        let after = self.placement(&result)?;
        self.front(&result)?;
        if restore.is_some() && before != after {
            return Err("Fereastra s-a mutat la reactivare.".into());
        }
        *self.window_region.borrow_mut() = Some(after);
        Ok(result)
    }

    fn check(&self, task: &Task, points: Option<&[pointer::Point]>) -> Result<Value, String> {
        // Layout can change after activation, including while the model thinks.
        self.selection.check_layout()?;
        if points.is_some_and(|points| points.iter().any(|p| !self.selection.contains(*p))) {
            return Err("Poziția nu se află pe un monitor partajat.".into());
        }
        let mut req = json!({"op":"check","window":task.window,"geometry":true,"verify":task.expected.is_some()});
        if let Some(p) = points {
            req["points"] = json!(p);
        }
        let reply = bridge(req)?;
        if Some(self.placement(&reply)?) != *self.window_region.borrow() {
            return Err("Poziția sau dimensiunile ferestrei s-au schimbat. Reia comanda.".into());
        }
        // A dialog can open on another monitor than its window.
        self.front(&reply)?;
        Ok(reply)
    }

    fn observe_text(
        &self,
        task: &Task,
        expected: &str,
        capture: impl FnOnce() -> Result<(), String>,
    ) -> Result<bool, String> {
        let (region, _) = self
            .window_region
            .borrow()
            .ok_or("Fereastra nu mai este disponibilă.")?;
        let validate = |point: Option<pointer::Point>| -> Result<String, String> {
            if self.ctl.stopped() {
                return Err("Verificare oprită.".into());
            }
            let reply = self.check(task, point.as_ref().map(std::slice::from_ref))?;
            reply["title"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .map(str::to_owned)
                .ok_or_else(|| "Titlul ferestrei lipsește.".into())
        };
        let title = validate(None)?;
        let q = Query {
            pid: serde_json::from_value(task.window["pid"].clone()).map_err(|_| "PID invalid.")?,
            start: task.window["start"].as_u64().ok_or("Proces invalid.")?,
            title,
            window: region,
            shared: self.selection.region(),
            expected: expected.to_owned(),
        };
        capture()?;
        let point = q.locate(|| self.ctl.stopped())?;
        if validate(point)? != q.title {
            return Err("Titlul ferestrei s-a schimbat în timpul verificării.".into());
        }
        Ok(point.is_some())
    }

    fn verify_result(&self, c: &mut Client<WsTransport>, task: &Task, expected: &str) -> Result<String, String> {
        if !self.evidence.borrow().ready() {
            return Err("Verificare neconcludentă. Lipsește o acțiune confirmată.".into());
        }
        let found = self.observe_text(task, expected, || {
            if c.capture_once()? {
                Ok(())
            } else {
                Err("Lipsește captura de după acțiune.".into())
            }
        })?;
        self.evidence.borrow().confirm(found)
    }

    // Called with input disarmed, before restoring the Freefall window.
    // Reuse a post-input frame when available. An instant shortcut can
    // complete before the regular capture loop has taken even one.
    fn preview_result(&self, c: &mut Client<WsTransport>) -> Result<(), String> {
        let task = self.task.borrow();
        if task.mode == RunMode::Auto || !self.evidence.borrow().ready() || self.ctl.stopped() || c.stopped() {
            return Ok(());
        }
        let after = self.evidence.borrow().preview_after();
        if task.expected.is_none()
            && let Some(after) = after
        {
            thread::sleep(after.saturating_duration_since(Instant::now()));
            c.poll_user()?;
            if self.ctl.stopped() || c.stopped() {
                return Ok(());
            }
            self.check(&task, None)?;
            c.poll_user()?;
            if self.ctl.stopped() || c.stopped() {
                return Ok(());
            }
            if !c.capture_once()? {
                return Err("Lipsește captura finală.".into());
            }
        }
        if let Some(seq) = self.evidence.borrow().post_input_frame() {
            eprintln!("desktop · frame #{seq} · După acțiune");
            self.out.emit(Event::Snapshot(seq));
        }
        Ok(())
    }

    fn observe(&self, c: &mut Client<WsTransport>) {
        let w = self.clone();
        c.visual_frame = Some(Box::new(move |seq, bytes| {
            w.evidence.borrow_mut().frame(seq);
            if w.task.borrow().mode != RunMode::Auto {
                w.out.emit(Event::Frame(seq, bytes.to_owned()))
            }
        }));
        let w = self.clone();
        if self.journal.enabled() {
            let journal = self.journal.clone();
            c.visual_capture = Some(Box::new(move |meta, sample| journal.capture(meta, sample)));
        }
        let approved = Rc::new(RefCell::new(None));
        let confirmed = approved.clone();
        c.visual_confirm = Some(Box::new(move |r| {
            if writes_without_asking(w.task.borrow().mode, w.typing.borrow().as_deref(), r) {
                return true;
            }
            let yes = w.ask(Kind::Action, &r.summary);
            w.journal.approval(r.cmd_id.as_deref(), yes);
            if yes {
                *confirmed.borrow_mut() = r.cmd_id.clone();
            }
            yes
        }));
        let w = self.clone();
        c.visual_before = Some(Box::new(move |cmd, events| {
            let started = Instant::now();
            let t = w.task.borrow();
            if let Some(text) = typed(cmd, t.reveal) {
                w.out.emit(Event::Detail(cmd.cmd_id.clone(), text))
            }
            let agreed = approved.borrow_mut().take().as_ref() == Some(&cmd.cmd_id);
            let pause = w.ctl.pause.swap(false, SeqCst);
            let blocked = |reason: String| {
                w.journal.blocked(&cmd.cmd_id, &reason);
                w.out.emit(Event::Blocked(reason));
                false
            };
            let pointer = matches!(events.first(), Some(PlannedEvent::MouseMove { .. }));
            // A dialog has its own corners and close button.
            let front = if pointer {
                match w.check(&t, None).and_then(|reply| w.front(&reply)) {
                    Ok(front) => Some(front),
                    Err(reason) => return blocked(reason),
                }
            } else {
                *w.window_region.borrow()
            };
            let prompt = match action_prompt(events, front, t.mode, pause, agreed) {
                Ok(prompt) => prompt,
                Err(reason) => return blocked(reason.into()),
            };
            if let Some(prompt) = prompt.or_else(|| write_prompt(t.mode, &cmd.line, agreed)) {
                let yes = w.ask(Kind::Action, &format!("{prompt}   {}", cmd.line));
                w.journal.approval(Some(&cmd.cmd_id), yes);
                if !yes {
                    // The core closes the current action budget on refusal.
                    w.out.emit(Event::Status("Pas refuzat. Poți da o nouă comandă.".into()));
                    return false;
                }
            }
            if w.ctl.stopped() {
                return false;
            }
            if !pointer && let Err(reason) = w.check(&t, None) {
                return blocked(reason);
            }
            if started.elapsed() >= Duration::from_secs(27) {
                w.out
                    .emit(Event::Blocked("Confirmarea a expirat. Acțiunea a fost anulată.".into()));
                return false;
            }
            !w.ctl.stopped()
        }));
        let w = self.clone();
        c.visual_pointer = Some(Box::new(move |cmd, map, events, input, end| {
            let task = w.task.borrow();
            let debug = task.mode != RunMode::Auto;
            if let Some(PlannedEvent::Scroll { dx, dy }) = events.last() {
                let caption = format!("Orizontal {} · Vertical {} pași", -dx, -dy);
                w.out.emit(Event::Detail(cmd.cmd_id.clone(), caption));
            }
            let mut arbiter = InputArbiter::new();
            let mut targets = Vec::new();
            let mut positions = Vec::new();
            let result = pointer::post(
                map,
                events,
                input,
                |points| {
                    if w.journal.enabled() && targets.is_empty() {
                        targets.extend_from_slice(points);
                    }
                    let reply = w.check(&task, Some(points))?;
                    let cursor = serde_json::from_value(reply["cursor"].clone()).map_err(|_| "Poziție invalidă")?;
                    if w.journal.enabled() {
                        positions.push(cursor);
                    }
                    Ok(cursor)
                },
                || {
                    for event in w.monitor.borrow_mut()() {
                        if arbiter.observe(event, true) != Decision::Ignore {
                            w.ctl.stop.store(true, SeqCst);
                        }
                    }
                    !w.ctl.stopped()
                },
                |sample| {
                    if debug {
                        w.out.emit(Event::Motion(cmd.cmd_id.clone(), sample))
                    }
                },
                end,
            );
            w.journal.pointer(cmd, map, &targets, &positions, result.is_ok());
            if let Err(ref err) = result {
                w.journal.blocked(&cmd.cmd_id, err);
                w.out.emit(Event::Blocked(err.clone()));
            }
            result
        }));
        let out = self.out.clone();
        let evidence = self.evidence.clone();
        let journal = self.journal.clone();
        c.visual_result = Some(Box::new(move |cmd, result| {
            journal.result(cmd, result);
            let via = result.observed.as_ref().and_then(|v| v["via"].as_str());
            evidence.borrow_mut().record(result.ok, via);
            out.emit(Event::Result(cmd.cmd_id.clone(), result.ok))
        }));
    }
    fn run(&self, provider: &str, requests: Receiver<Request>, limit: u8, log_commands: bool) -> Result<(), String> {
        if !self.ctl.engine.supports(provider) {
            return Err("Motorul selectat nu acceptă acest model. Qwen3.8 27B necesită Hermes Agent.".into());
        }
        let port = TcpListener::bind(("127.0.0.1", 0))
            .and_then(|l| l.local_addr())
            .map_err(|e| e.to_string())?
            .port();
        let args = Args {
            brain: format!("ws://127.0.0.1:{port}/v1/session"),
            mode: Mode::Drive,
            private: None,
            text: None,
            fake: false,
            seconds: 180,
            yes: false,
        };
        let token = owner::random_hex()?;
        let mut first = true;
        // Hold the local result until Brain accepts the matching fresh frame.
        let verification = Rc::new(RefCell::new(None));
        runner::run_visual_ui(
            freefall_linux::CLIENT_NAME,
            &args,
            limit,
            token.clone(),
            |_| self.ask(Kind::Control, "").then(|| "CONTROL".into()),
            || {
                bridge(json!({"op":"setup"}))?;
                let w = self.clone();
                let gate = Gate::new(
                    consent::default_path(),
                    false,
                    Box::new(move |q| Some(if w.ask(Kind::Consent, q) { "yes" } else { "no" }.into())),
                );
                let single = self.selection.check_layout()?;
                let region = self.selection.region();
                let source = freefall_linux::portal::DesktopSelection {
                    region,
                    separate_outputs: !single && !self.selection.all,
                };
                let (b, mut hooks) = freefall_linux::desktop_session(&args, gate, source)?;
                if b.capture.display_bounds(1) != Some(region) {
                    return Err("Sursa partajată nu corespunde selecției.".into());
                }
                self.selection.check_layout()?;
                eprintln!("desktop · {}", self.selection.label());
                let w = self.clone();
                hooks.visual_message = Some(Box::new(move |raw| {
                    if let Some(event) = visual_event(raw, &w.journal) {
                        if let Event::Trace(step) = &event {
                            let plain = step.verb == "type" && step.reason.is_none();
                            *w.typing.borrow_mut() = plain.then(|| step.cmd_id.clone());
                        }
                        w.out.emit(event)
                    }
                }));
                *self.monitor.borrow_mut() = hooks.user_events;
                let w = self.clone();
                hooks.user_events = Box::new(move || {
                    if w.ctl.stopped() {
                        freefall_linux::monitor::stop_events(0.).to_vec()
                    } else {
                        w.monitor.borrow_mut()()
                    }
                });
                self.ctl.launch(&args, &token, provider, port, log_commands)?;
                Ok((b, hooks))
            },
            |line| {
                if line.contains(": visual source: ") {
                    eprintln!("desktop · {line}");
                }
                if let Some(event) = request_status(line) {
                    self.out.emit(event)
                }
            },
            |c, failed| {
                if first {
                    self.observe(c);
                    first = false
                } else {
                    if !failed && let Err(error) = self.preview_result(c) {
                        eprintln!("desktop · previzualizare indisponibilă · {error}");
                        self.out.emit(Event::Status(
                            "Acțiune executată. Nu am putut obține imaginea de după acțiune.".into(),
                        ));
                    }
                    if self.task.borrow().expected.is_some() {
                        match verification.borrow_mut().take() {
                            Some(Ok(message)) if !failed => self.out.emit(Event::Verified(message)),
                            Some(Err(error)) => self.out.emit(Event::Blocked(error)),
                            _ if !failed => self.out.emit(Event::Blocked("Rezultatul nu a fost verificat.".into())),
                            _ => {}
                        }
                    }
                    self.journal.finish(if failed { "failed" } else { "completed" });
                    self.out.foreground()
                }
                *self.task.borrow_mut() = Task::default();
                *self.evidence.borrow_mut() = Evidence::default();
                self.ctl.pause.store(false, SeqCst);
                self.out.emit(Event::Ready(failed));
                loop {
                    c.poll_user()?;
                    if c.stopped() || self.ctl.stopped() {
                        return Ok(None);
                    }
                    match requests.try_recv() {
                        Ok(Request::Resolve(query, reply)) => {
                            let _ = reply.send(c.resolve_visual(&query));
                        }
                        Ok(Request::Switch(window)) => {
                            match self.focus(&window, "", None) {
                                Ok(_) => self.out.emit(Event::Switched(window)),
                                Err(e) => {
                                    self.out.emit(Event::Status(e));
                                    self.out.emit(Event::Ready(true));
                                }
                            }
                            continue;
                        }
                        Ok(Request::Visual(t)) => {
                            if let Some(session) = c.session.as_deref() {
                                self.journal.begin(
                                    session,
                                    t.mode,
                                    self.ctl.engine,
                                    limit,
                                    self.selection.region(),
                                    t.expected.is_some(),
                                );
                            }
                            let result = match self.focus(&t.window, &t.text, None) {
                                Ok(value) => value,
                                Err(e) => {
                                    self.journal.finish("focus_failed");
                                    self.out.foreground();
                                    self.out.emit(Event::Status(e));
                                    self.out.emit(Event::Ready(true));
                                    continue;
                                }
                            };
                            thread::sleep(Duration::from_millis(175));
                            if let Some(expected) = &t.expected {
                                let error = match self.observe_text(&t, expected, || Ok(())) {
                                    Ok(false) => None,
                                    Ok(true) => Some("Textul este deja prezent în fereastra aleasă.".to_owned()),
                                    Err(error) => Some(error),
                                };
                                if let Some(error) = error {
                                    self.journal.finish("precondition_failed");
                                    self.out.foreground();
                                    self.out
                                        .emit(Event::Blocked(format!("{error} Nu am trimis input în aplicație.")));
                                    self.out.emit(Event::Ready(true));
                                    continue;
                                }
                                let worker = self.clone();
                                let local_result = verification.clone();
                                let expected = expected.clone();
                                if c.arm_visual_verification(move |c| {
                                    let result = worker.verify_result(c, &worker.task.borrow(), &expected);
                                    let matched = result.is_ok();
                                    worker.journal.verification(matched);
                                    *local_result.borrow_mut() = Some(result);
                                    matched
                                })
                                .is_err()
                                {
                                    self.journal.finish("verification_unavailable");
                                    self.out.foreground();
                                    self.out.emit(Event::Blocked(
                                        "Brain nu acceptă verificarea pentru această sesiune.".into(),
                                    ));
                                    self.out.emit(Event::Ready(true));
                                    continue;
                                }
                            }
                            *self.task.borrow_mut() = t;
                            if result["browser"] == true {
                                c.mark_next_visual_browser()
                            }
                            return Ok(Some(result["text"].as_str().ok_or("Comandă invalidă")?.to_owned()));
                        }
                        Err(mpsc::TryRecvError::Disconnected) => return Ok(None),
                        _ => {
                            c.pump(Duration::from_millis(70))?;
                        }
                    }
                }
            },
        )
    }
}

#[test]
fn exhausted_budgets_block_success_messages() {
    for line in [
        "log: brain error max_turns: Stopped after 7 turns without finishing",
        "log: brain error stopped: Task stopped: no progress for 3 visual turns (rejected command)",
        "log: brain error stopped: Task stopped: no progress for 3 visual turns (non-command reply)",
        "log: brain error error: interactive action limit reached",
        "log: brain error error: Model call failed (ollama): the model server could not read the model's reply twice in a row",
        "cmd_1 ok=false interactive action limit reached; do not retry",
    ] {
        assert!(matches!(request_status(line.into()), Some(Event::Blocked(_))));
    }
    assert!(matches!(
        request_status("say: interactive action limit reached".into()),
        Some(Event::Status(_))
    ));
}

#[test]
fn debug_asks_once_before_any_text() {
    for line in ["type \"Test\"", "type \"Salut din Freefall\""] {
        assert!(write_prompt(RunMode::Debug, line, false).is_some());
        // Brain already asked about this command.
        assert!(write_prompt(RunMode::Debug, line, true).is_none());
        assert!(write_prompt(RunMode::Auto, line, false).is_none());
    }
    assert!(write_prompt(RunMode::Debug, "press ctrl+a", false).is_none());
    assert!(write_prompt(RunMode::Debug, "click 10 10 left", false).is_none());
}

#[test]
fn only_auto_writes_without_asking() {
    let ask = |id: Option<&str>, summary: &str| ConfirmRequest {
        confirm_id: "one".into(),
        cmd_id: id.map(Into::into),
        summary: summary.into(),
        countdown_s: 60.,
    };
    let text = ask(Some("c_2"), r#"type "Salut din Freefall""#);
    assert!(writes_without_asking(RunMode::Auto, Some("c_2"), &text));
    for mode in [RunMode::Debug, RunMode::Step] {
        assert!(!writes_without_asking(mode, Some("c_2"), &text));
    }
    // A click or key is announced with another verb, so no typing is on record.
    assert!(!writes_without_asking(RunMode::Auto, None, &ask(Some("c_2"), "press return")));
    assert!(!writes_without_asking(RunMode::Auto, None, &ask(None, "click 10 10 left")));
    assert!(!writes_without_asking(RunMode::Auto, Some("c_1"), &text));
    for summary in [r#"type "ls\n""#, r#"type "Ana\t ""#, "type \"a\nb\""] {
        assert!(!writes_without_asking(RunMode::Auto, Some("c_2"), &ask(Some("c_2"), summary)));
    }
}

#[test]
fn session_engines_restrict_hermes_to_supported_models() {
    assert_eq!(Engine::default().env_value(), "0");
    assert_eq!(Engine::HermesAgent.env_value(), "agent");
    assert!(Engine::HermesAgent.supports("ollama:qwen3-vl:8b-instruct"));
    assert!(!Engine::HermesAgent.supports("ollama:qwen3-vl:30b-a3b-instruct"));
    assert!(Engine::HermesAgent.supports("ollama:qwen3.8:27b"));
    assert!(!Engine::Freefall.supports("ollama:qwen3.8:27b"));
    assert!(!Engine::HermesAgent.supports("ollama:other"));
    assert!(Engine::HermesAgent.supports("chatgpt:"));
    assert!(!Engine::HermesAgent.supports("chatgpt:other"));
    assert!(Engine::Freefall.supports("chatgpt:"));
}

#[test]
fn agent_preserves_debug_actions_without_planner_events() {
    let trace = r#"{"type":"visual.trace","data":{"cmd_id":"a","source":"model","verb":"click","seq":1,"x":100,"y":44,"ms":200,"goal":"Alege fila"}}"#;
    assert!(
        matches!(visual_event(trace, &Journal::default()), Some(Event::Trace(step)) if step.verb == "click" && step.goal.as_deref() == Some("Alege fila"))
    );
    let observed = r#"{"type":"visual.trace","data":{"phase":"observed","cmd_id":"a","source":"model","verb":"click","seq":1,"after_seq":2,"ms":200}}"#;
    assert!(visual_event(observed, &Journal::default()).is_none());
    let plan = r#"{"type":"visual.plan","data":{"steps":["A"],"completed":0}}"#;
    assert!(visual_event(plan, &Journal::default()).is_none());
}

#[cfg(test)]
mod window_guard {
    use super::*;
    use freefall_client_core::{lines, plan};

    const WINDOW: Region = [2048., 0., 1920., 1080.];

    fn events(line: &str) -> Vec<PlannedEvent> {
        let map = plan::Mapping {
            region: WINDOW,
            frame: [1920, 1080],
        };
        plan::plan(&lines::parse(line).unwrap(), &map).unwrap()
    }

    #[test]
    fn corner_gestures_require_specific_consent_in_every_mode() {
        for line in ["click 1898 15", "double 1898 15", "drag 1898 15 500 500"] {
            let plan = events(line);
            assert_eq!(plan[0], PlannedEvent::MouseMove { x: 3946.5, y: 15.5 });
            for mode in [RunMode::Auto, RunMode::Debug, RunMode::Step] {
                for agreed in [false, true] {
                    let prompt = action_prompt(&plan, Some((WINDOW, None)), mode, false, agreed)
                        .unwrap()
                        .unwrap();
                    assert!(prompt.contains("închide fereastra"));
                }
            }
            assert!(action_prompt(&plan, None, RunMode::Auto, false, false).is_err());
            assert!(action_prompt(&plan[1..], Some((WINDOW, None)), RunMode::Auto, false, false).is_err());
        }
    }

    #[test]
    fn both_corners_follow_the_window_on_offset_displays() {
        let window = [-1400., -200., 800., 600.];
        for (x, y, guarded) in [
            (-1399., -199., true),
            (-648., -160.5, true),
            (-1352., -199., false),
            (-601., -160., false),
            (-601., -201., false),
            (-600., -199., false),
        ] {
            let mut plan = events("click 0 0");
            plan[0] = PlannedEvent::MouseMove { x, y };
            let prompt = action_prompt(&plan, Some((window, None)), RunMode::Auto, false, false).unwrap();
            assert_eq!(prompt.is_some(), guarded);
        }
    }

    #[test]
    fn a_compositor_title_bar_limits_the_guard_to_itself() {
        // Kate on KDE: the title bar is 28 px tall and the File menu starts below it.
        let window = [2048., 0., 718., 1016.];
        for (x, y, titlebar, guarded) in [
            (2071.5, 35.5, Some(28.), false),
            (2755.5, 35.5, Some(28.), false),
            (2071.5, 35.5, None, true),
            (2755.5, 27.5, Some(28.), true),
            (2060.5, 14.5, Some(28.), true),
            // Large fonts make the title bar taller than the default guard.
            (2755.5, 50.5, Some(56.), true),
        ] {
            let mut plan = events("click 0 0");
            plan[0] = PlannedEvent::MouseMove { x, y };
            let prompt = action_prompt(&plan, Some((window, titlebar)), RunMode::Auto, false, false).unwrap();
            assert_eq!(prompt.is_some(), guarded, "{x} {y} {titlebar:?}");
        }
    }

    #[test]
    fn close_shortcuts_require_consent() {
        for chord in [
            "alt+f4",
            "option+f04",
            "ctrl+shift+w",
            "control+w",
            "ctrl+f4",
            "ctrl+q",
            "cmd+w",
        ] {
            let plan = events(&format!("press {chord}"));
            let prompt = action_prompt(&plan, Some((WINDOW, None)), RunMode::Auto, false, false)
                .unwrap()
                .unwrap();
            assert!(prompt.contains("închide"));
        }
    }

    #[test]
    fn ordinary_actions_keep_pause_and_step_behavior() {
        for line in [
            "move 1898 15",
            "scroll 1898 15 0 100",
            "click 100 15",
            "drag 500 500 1898 15",
            "press ctrl+t",
            "press w",
            "press alt+tab",
        ] {
            let plan = events(line);
            let prompt = |mode, pause, agreed| action_prompt(&plan, Some((WINDOW, None)), mode, pause, agreed).unwrap();
            assert!(prompt(RunMode::Auto, false, false).is_none());
            assert!(prompt(RunMode::Step, false, true).is_none());
            assert!(prompt(RunMode::Step, false, false).is_some());
            assert!(prompt(RunMode::Debug, true, false).is_some());
        }
    }
}
