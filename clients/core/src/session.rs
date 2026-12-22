//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::{HashSet, VecDeque};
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
pub type VisualConfirm = Box<dyn FnMut(&ConfirmRequest) -> bool>;

pub type VisualFrame = Box<dyn FnMut(u32, &[u8])>;
/// Optional local capture diagnostics. Never passes pixel data to a log sink.
pub type VisualCapture = Box<dyn FnMut(&FrameMeta, Option<(Duration, bool)>)>;
/// The UI checks the exact global positions that the input backend will use.
pub type VisualBefore = Box<dyn FnMut(&WireCommand, &[plan::PlannedEvent]) -> bool>;
/// Optional desktop pointer driver. Called only after approval and budget checks.
pub type VisualPointer = Box<
    dyn FnMut(
        &WireCommand,
        Mapping,
        &[plan::PlannedEvent],
        &mut dyn crate::backend::Input,
        Instant,
    ) -> Result<&'static str, String>,
>;
pub type VisualResult = Box<dyn FnMut(&WireCommand, &CommandResult)>;
pub type VisualMessage = Box<dyn FnMut(&str)>;

/// Mappings only, no pixels. A local model can take over 20 s on its first
/// answer while frames keep arriving; 256 cover about five minutes. Whether an
/// old frame may still be acted on is checked elsewhere.
const KEEP_FRAMES: usize = 256;
const KEEP_TABLES: usize = 8;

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

pub(crate) struct ActionBudget {
    limit: u8,
    remaining: u8,
    after_seq: u32,
    after_input: Option<Instant>,
    last_sample: Option<Instant>,
    pub(crate) deadline: Option<Instant>,
}

impl ActionBudget {
    pub(crate) fn new(limit: u8) -> Self {
        Self {
            limit,
            remaining: 0,
            after_seq: 0,
            after_input: None,
            last_sample: None,
            deadline: None,
        }
    }

    pub(crate) fn arm(&mut self) {
        self.remaining = self.limit;
    }
}

type Verifier<T> = Box<dyn FnOnce(&mut Client<T>) -> bool>;

enum Verification<T: Transport> {
    Pending(Verifier<T>),
    Active(Verifier<T>),
    Checking,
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
    /// Interactive action budgets. Closed while idle, consumed before the
    /// OS call because even a failed reply can mean the app already acted.
    pub(crate) visual_action: Option<ActionBudget>,
    next_visual_browser: bool,
    verification_supported: bool,
    verification: Option<Verification<T>>,
    verification_ids: HashSet<String>,
    pub(crate) interactive_action: Option<ActionBudget>,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    pub visual_confirm: Option<VisualConfirm>,
    /// Local UI only. The JPEG and raw brain messages can contain private data.
    pub visual_frame: Option<VisualFrame>,
    pub visual_capture: Option<VisualCapture>,
    pub visual_message: Option<VisualMessage>,
    /// Called only for validated physical input. False closes this request.
    pub visual_before: Option<VisualBefore>,
    pub visual_pointer: Option<VisualPointer>,
    pub visual_result: Option<VisualResult>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
    /// Local Windows diagnostics, kept separate from the session log and wire results.
    refusals: Vec<InputRefusal>,
}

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
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            queue: VecDeque::new(),
            wake: None,
            finished: Vec::new(),
            stopped: false,
            visual_action: None,
            next_visual_browser: false,
            verification_supported: false,
            verification: None,
            verification_ids: HashSet::new(),
            interactive_action: None,
            monitor: None,
            visual_confirm: None,
            visual_frame: None,
            visual_capture: None,
            visual_message: None,
            visual_before: None,
            visual_pointer: None,
            visual_result: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
            refusals: Vec::new(),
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
        self.verification_supported = false;
        self.verification = None;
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
        if self.visual_message.is_some() {
            capabilities.push(ev::VISUAL_VERIFY.to_string());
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
            self.verification_supported =
                self.visual_message.is_some() && c.visual_actions == Some(true) && c.visual_verification == Some(true);
            return Ok(c);
        }
        Err(format!("{NOT_OURS} (no session.created from the brain)"))
    }

    /// Ask the verified local brain which window the user meant before
    /// sending a screenshot. This request never arms mouse or keyboard input.
    pub fn resolve_visual(&mut self, request: &VisualResolve) -> Result<VisualResolved, String> {
        if self.stopped
            || self.session.is_none()
            || self.cfg.owner_token.is_none()
            || self.cfg.mode != Mode::Drive
            || !self.cfg.drive_consent
            || self.visual_action.as_ref().is_none_or(|budget| budget.remaining != 0)
        {
            return Err("Visual session is not ready".into());
        }
        self.send(ev::VISUAL_RESOLVE, request)?;
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            self.poll_user()?;
            if self.stopped {
                break;
            }
            match self.pump(Duration::from_millis(50))? {
                Some(BrainEvent::VisualResolved(choice)) if choice.request_id == request.request_id => {
                    return Ok(choice);
                }
                Some(BrainEvent::Error(error)) => return Err(error.message),
                _ => {}
            }
        }
        Err("No window selection from the brain".into())
    }

    /// Opt in for one desktop request. The callback must send a fresh frame
    /// via capture_once before its local comparison can count as a match.
    pub fn arm_visual_verification(&mut self, verify: impl FnOnce(&mut Self) -> bool + 'static) -> Result<(), String> {
        if !self.verification_supported
            || self.stopped
            || self.cfg.mode != Mode::Drive
            || !self.cfg.drive_consent
            || self.binding().is_some()
            || self.verification.is_some()
            || self.visual_action.as_ref().is_none_or(|b| b.remaining != 0)
        {
            return Err("Visual verification is unavailable for this request".into());
        }
        self.verification = Some(Verification::Pending(Box::new(verify)));
        Ok(())
    }

    fn verify_visual(&mut self, request: &VisualVerify) -> Result<(), String> {
        // Remember even premature challenges so they cannot arm a later
        // request. Bound memory if a peer floods the session with new IDs.
        if self.verification_ids.len() >= 4096 {
            self.close_request();
            return Err("Too many visual verification challenges in this session".into());
        }
        if !self.verification_ids.insert(request.request_id.clone())
            || !matches!(self.verification, Some(Verification::Active(_)))
        {
            return Ok(());
        }
        self.poll_user()?;
        let Some(Verification::Active(verify)) = self.verification.take() else {
            return Ok(());
        };
        let deadline = self.visual_action.as_ref().and_then(|b| b.deadline);
        self.close_request();
        let before = self.seq;
        // Input stays disarmed, but takeover still matters while the
        // accessibility reader is running.
        self.verification = Some(Verification::Checking);
        let in_time = || deadline.is_none_or(|end| Instant::now() < end);
        let matched = !self.stopped && self.queue.is_empty() && in_time() && verify(self);
        let decision = self.poll_user()?;
        let matched = matched
            && decision == Decision::Ignore
            && !self.stopped
            && in_time()
            && matches!(self.verification, Some(Verification::Checking));
        self.close_request();
        // seq advances before transport writes. Require sent metadata too.
        let fresh = self.seq > before && self.frames.back().is_some_and(|(seq, _)| *seq == self.seq);
        let frame_seq = if fresh { self.seq } else { 0 };
        self.send(
            ev::VISUAL_VERIFIED,
            &VisualVerified {
                request_id: request.request_id.clone(),
                matched: fresh && matched,
                frame_seq,
            },
        )
    }

    /// Hint for the next text submission only. Never enables visual actions.
    pub fn mark_next_visual_browser(&mut self) {
        self.next_visual_browser = self.visual_action.is_some();
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        let browser = std::mem::take(&mut self.next_visual_browser);
        let mut data = json!({ "text": text });
        if let Some(budget) = &self.interactive_action {
            data["element_action_limit"] = budget.limit.into();
        }
        if let Some(budget) = &self.visual_action {
            data["visual_action_limit"] = budget.limit.into();
            if browser {
                data["visual_browser"] = true.into();
            }
        }
        if let Some(Verification::Pending(verify)) = self.verification.take()
            && self.visual_action.is_some()
        {
            data["visual_verify"] = true.into();
            self.send(ev::INPUT_TEXT_APPEND, &data)?;
            self.verification = Some(Verification::Active(verify));
            return Ok(());
        }
        self.send(ev::INPUT_TEXT_APPEND, &data)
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
        let plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        // Commands run in this same loop, so every input acknowledged so far
        // was posted before this instant and none during the grab.
        let captured = self.now();
        let frame = self.b.capture.grab(display, &plan)?;
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        let mut sample_info = None;
        if let Some(budget) = &mut self.visual_action
            && let Some(sample) = self.b.capture.last_sample_time()
        {
            // Re-encoding a cached PipeWire buffer gives it a new sequence
            // number. It still cannot show an input posted after it arrived.
            if budget.after_input.is_some_and(|at| sample <= at) {
                self.log.push("visual source: waiting for a post-input sample".into());
                return Ok(false);
            }
            let reused = budget.last_sample == Some(sample);
            sample_info = Some((sample.elapsed(), reused));
            budget.last_sample = Some(sample);
            self.log.push(format!(
                "visual source: frame #{} · age {} ms · reused={reused}",
                self.seq + 1,
                sample.elapsed().as_millis()
            ));
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        if let Some(show) = &mut self.visual_frame {
            show(seq, &frame.jpeg);
        }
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
        if let Some(record) = &mut self.visual_capture {
            record(&meta, sample_info);
        }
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
        let text = match self.t.recv(timeout)? {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(_)) => return Ok(None), // agent voice: not in this skeleton
            Some(Incoming::Closed) => return Err(closed(self.t.close_reason())),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text).inspect_err(|_| self.close_request())?;
        if let Some(show) = &mut self.visual_message {
            show(&text);
        }
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => {
                self.verification_supported = false;
                self.verification = None;
                self.session = Some(c.session.clone());
            }
            BrainEvent::VisualVerify(request) => self.verify_visual(request)?,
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
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) => {
                let approved = if self.visual_action.is_some() {
                    let budget = self.visual_action.take();
                    // Suspend input while the console asks the user. Poll the stop
                    // shortcut before restoring the budget, even on a refusal.
                    let answer = !self.stopped
                        && self.queue.is_empty()
                        && budget.as_ref().is_some_and(|b| b.remaining > 0)
                        && self.visual_confirm.as_mut().is_some_and(|ask| ask(r));
                    let decision = self.poll_user();
                    self.visual_action = budget;
                    let approved = answer && matches!(decision, Ok(Decision::Ignore)) && !self.stopped;
                    if !approved {
                        self.close_request();
                    }
                    decision?;
                    approved
                } else {
                    let approved = self.cfg.confirm == ConfirmPolicy::Approve && !self.stopped;
                    self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                    approved
                };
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
            BrainEvent::TaskUpdated(_) | BrainEvent::VisualResolved(_) | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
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
            if let Some(show) = &mut self.visual_result {
                show(&c, &result);
            }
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
        let outcome = self.run(c);
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: false,
                at,
                error: Some(error),
                observed: None,
            },
        }
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if self.visual_action.is_some()
            && !matches!(
                &line,
                Line::Move { .. }
                    | Line::Click { .. }
                    | Line::Double { .. }
                    | Line::Drag { .. }
                    | Line::Scroll { .. }
                    | Line::Type { .. }
                    | Line::Press { .. }
            )
        {
            return Err("unsupported interactive visual input".into());
        }
        if self.interactive_action.is_some() && !line.is_element() {
            return Err("interactive background supports only element actions".into());
        }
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
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let mapping = self
            .frames
            .iter()
            .find(|(s, _)| *s == seq)
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        let events = plan::plan(&line, &mapping)?;
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        let remaining = if let Some(budget) = &mut self.visual_action {
            if budget.remaining == 0 || seq <= budget.after_seq {
                return Err("visual action requires a new request or a fresh frame".into());
            }
            // Invalidate all pre-action frames. A partial input failure can
            // still have changed the desktop, so suspend further input.
            budget.after_seq = self.seq;
            let left = budget.remaining - 1;
            budget.remaining = 0;
            Some(left)
        } else {
            None
        };
        let started = Instant::now();
        if remaining.is_some()
            && let Some(ask) = &mut self.visual_before
        {
            // The budget is closed. Suspend the queue while the UI receives
            // input so the approval click itself doesn't trigger takeover.
            // Still process the emergency shortcut before any physical input.
            let pending = std::mem::take(&mut self.queue);
            let verification = self.verification.take();
            let accepted = ask(c, &events);
            let decision = self.poll_user();
            self.queue = pending;
            if decision? != Decision::Ignore || self.stopped {
                return Err("visual action stopped by the user".into());
            }
            if !accepted {
                return Err("visual action declined by the user".into());
            }
            self.verification = verification;
        }
        if self
            .visual_action
            .as_ref()
            .and_then(|b| b.deadline)
            .is_some_and(|end| Instant::now() >= end)
        {
            return Err("visual action expired".into());
        }
        let posted = if remaining.is_some()
            && self.cfg.mode == Mode::Drive
            && target.is_none()
            && line.point().is_some()
            && let Some(pointer) = &mut self.visual_pointer
        {
            let ack_deadline = started + Duration::from_secs(27);
            let end = self
                .visual_action
                .as_ref()
                .and_then(|b| b.deadline)
                .map_or(ack_deadline, |t| t.min(ack_deadline));
            pointer(c, mapping, &events, self.b.input.as_mut(), end)
        } else {
            self.b.input.post(&events, self.cfg.mode, target)
        };
        // Even a failed post may have sent part of the input. A pure move
        // can leave a cursor-free stream completely static.
        if let Some(budget) = &mut self.visual_action
            && !matches!(line, Line::Move { .. })
        {
            budget.after_input = Some(Instant::now());
        }
        match posted {
            Ok(via) => {
                if let (Some(budget), Some(left)) = (&mut self.visual_action, remaining) {
                    budget.remaining = left;
                }
                if self.visual_action.is_some() {
                    let action = match line {
                        Line::Move { x, y } => format!("move {x} {y}"),
                        Line::Click { x, y, .. } => format!("click {x} {y}"),
                        Line::Double { x, y } => format!("double {x} {y}"),
                        Line::Press { .. } => "press".to_owned(),
                        Line::Type { .. } => "type".to_owned(),
                        Line::Drag { .. } => "drag".to_owned(),
                        _ => "scroll".to_owned(),
                    };
                    self.log.push(format!("visual action: {action}"));
                }
                Ok(json!({ "via": via }))
            }
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                if self.cfg.platform.as_deref() == Some("windows")
                    && self.cfg.mode == Mode::Background
                    && e == "off_target_window"
                    && let Some(hint) = refusal_hint(&events)
                {
                    self.refusals.push(InputRefusal {
                        cmd_id: c.cmd_id.clone(),
                        hint,
                    });
                }
                Err(e)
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

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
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

    /// Even an unchanged UI must get a new table ID after an action or request.
    pub(crate) fn close_request(&mut self) {
        self.verification = None;
        if let Some(budget) = &mut self.visual_action {
            budget.remaining = 0;
            budget.after_seq = self.seq;
        }
        if let Some(budget) = &mut self.interactive_action {
            budget.remaining = 0;
            budget.after_seq = self.seq;
            self.tables.clear();
            self.last_table = None;
        }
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
        if let Some(budget) = &self.interactive_action {
            if budget.remaining == 0 {
                return Err("interactive action limit reached; do not retry".into());
            }
            if !c
                .frame_seq
                .or(c.seq)
                .is_some_and(|seq| seq > budget.after_seq && seq <= self.seq)
            {
                return Err("stale_target".into());
            }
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
        // A lost reply can mean the app already acted. Only reopen the
        // remaining allowance after success, with a new capture required.
        let remaining = self.interactive_action.as_ref().map(|b| b.remaining - 1);
        self.close_request();
        let via = self.b.ax.act(target, &current, &action)?;
        if let (Some(budget), Some(left)) = (&mut self.interactive_action, remaining) {
            budget.remaining = left;
        }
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
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        let visual_busy = self.visual_action.as_ref().is_some_and(|budget| {
            budget.remaining > 0
                || matches!(
                    self.verification,
                    Some(Verification::Active(_) | Verification::Checking)
                )
        });
        let busy = interrupts && (visual_busy || !self.queue.is_empty() || !self.b.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        self.close_request();
        let released = self.release_input();
        self.wake = None;
        let at = self.now();
        let mut cmd_ids = Vec::with_capacity(self.queue.len());
        for command in self.queue.drain(..) {
            let result = CommandResult {
                cmd_id: command.cmd_id.clone(),
                ok: false,
                at,
                error: Some("bad_command: interrupted by the user".into()),
                observed: None,
            };
            if let Some(show) = &mut self.visual_result {
                show(&command, &result);
            }
            cmd_ids.push(command.cmd_id);
            self.finished.push(result);
        }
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
    fn resolving_a_window_requires_idle_visual_drive_and_matches_the_reply() {
        let (transport, mut brain) = crate::transport::mem_pair();
        let (backends, handles) = crate::fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        cfg.owner_token = Some("fixture".into());
        let mut c = Client::new(cfg, transport, backends);
        let query = VisualResolve {
            request_id: "new".into(),
            text: "Deschide browserul".into(),
            apps: vec!["chrome".into(), "firefox".into()],
            selected: Some(1),
            default_browser: None,
        };
        assert!(c.resolve_visual(&query).is_err());
        c.session = Some("sess".into());
        c.visual_action = Some(ActionBudget::new(1));
        for (id, index) in [("old", 0), ("new", 1)] {
            let data = json!({"request_id":id, "action":"focus", "index":index});
            brain
                .send_text(encode(ev::VISUAL_RESOLVED, Some("sess"), 0., 1, &data))
                .unwrap();
        }
        assert_eq!(c.resolve_visual(&query).unwrap().index, Some(1));
        assert!(handles.posted.borrow().is_empty());
        let budget = c.visual_action.as_mut().unwrap();
        assert_eq!(budget.remaining, 0);
        budget.arm();
        assert!(c.resolve_visual(&query).is_err());
    }

    #[test]
    fn visual_hooks_observe_frames_messages_and_results_and_can_prevent_input() {
        use crate::safety::UserEventKind;
        use std::{
            cell::{Cell, RefCell},
            rc::Rc,
        };
        for (approve, stop, expired) in [
            (false, false, false),
            (true, true, false),
            (true, false, true),
            (true, false, false),
        ] {
            let (transport, mut brain) = crate::transport::mem_pair();
            let (backends, handles) = crate::fakes::backends(None);
            let mut cfg = ClientConfig::new("freefall-linux/0.3");
            cfg.mode = Mode::Drive;
            cfg.drive_consent = true;
            let mut c = Client::new(cfg, transport, backends);
            let mut budget = ActionBudget::new(2);
            budget.arm();
            budget.deadline = expired.then(Instant::now);
            c.visual_action = Some(budget);
            let seen = Rc::new(RefCell::new(Vec::new()));
            let frames = seen.clone();
            c.visual_frame = Some(Box::new(move |seq, jpeg| {
                assert!(!jpeg.is_empty());
                frames.borrow_mut().push(format!("frame {seq}"));
            }));
            let metadata = seen.clone();
            c.visual_capture = Some(Box::new(move |frame, _| {
                assert!(frame.captured.is_some() && frame.width > 0 && frame.height > 0);
                metadata.borrow_mut().push(format!("metadata {}", frame.seq));
            }));
            let messages = seen.clone();
            c.visual_message = Some(Box::new(move |text| {
                assert!(text.contains(ev::SAFETY_STARTED));
                messages.borrow_mut().push("message".to_owned());
            }));
            let results = seen.clone();
            c.visual_result = Some(Box::new(move |cmd, result| {
                assert_eq!(cmd.cmd_id, result.cmd_id);
                results.borrow_mut().push(format!("{} {}", cmd.cmd_id, result.ok));
            }));
            let waiting = Rc::new(Cell::new(false));
            let monitor = waiting.clone();
            c.set_user_monitor(Box::new(move || {
                if !monitor.replace(false) {
                    return vec![];
                }
                let kind = if stop {
                    UserEventKind::KeyDown { escape: true }
                } else {
                    UserEventKind::MouseDown
                };
                vec![UserEvent { kind, tag: 0, t: 1.0 }; 2]
            }));
            c.visual_before = Some(Box::new(move |cmd, events| {
                assert_eq!(cmd.cmd_id, "click");
                assert!(matches!(
                    events,
                    [
                        plan::PlannedEvent::MouseMove { .. },
                        plan::PlannedEvent::MouseDown { .. },
                        plan::PlannedEvent::MouseUp { .. }
                    ]
                ));
                waiting.set(true);
                approve
            }));
            c.capture_once().unwrap();
            brain
                .send_text(encode(ev::SAFETY_STARTED, None, 0., 1, &json!({})))
                .unwrap();
            c.pump(Duration::from_secs(1)).unwrap();
            c.queue = serde_json::from_value(json!([
                {"cmd_id":"bad", "line":"hold shift", "frame_seq":1},
                {"cmd_id":"done", "line":"done"},
                {"cmd_id":"click", "line":"click 10 10", "frame_seq":1}
            ]))
            .unwrap();
            c.run_queue().unwrap();
            let posted = approve && !stop && !expired;
            assert_eq!(c.stopped(), stop);
            assert_eq!(!handles.posted.borrow().is_empty(), posted);
            assert_eq!(c.visual_action.as_ref().unwrap().remaining, u8::from(posted));
            assert_eq!(
                seen.borrow().as_slice(),
                [
                    "frame 1",
                    "metadata 1",
                    "message",
                    "bad false",
                    "done true",
                    &format!("click {posted}")
                ]
            );
        }
    }

    #[test]
    fn a_buffered_frame_cannot_cross_a_click_even_in_a_new_request() {
        let (transport, _brain) = crate::transport::mem_pair();
        let (backends, handles) = crate::fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        let mut c = Client::new(cfg, transport, backends);
        let mut budget = ActionBudget::new(1);
        budget.arm();
        c.visual_action = Some(budget);
        handles.sample_time.replace(Some(Instant::now()));
        assert!(c.capture_once().unwrap());
        let click = serde_json::from_value(json!({"cmd_id":"first","line":"click 10 10","frame_seq":1})).unwrap();
        assert!(c.run(&click).is_ok());
        assert!(!c.capture_once().unwrap());
        c.close_request();
        assert!(!c.capture_once().unwrap());
        assert_eq!(c.seq, 1);
        // A newly delivered sample is valid even if the JPEG looks identical.
        handles
            .sample_time
            .replace(Some(Instant::now() + Duration::from_millis(1)));
        assert!(c.capture_once().unwrap());
        assert_eq!(c.seq, 2);
        assert!(c.capture_once().unwrap());
        assert!(c.log.last().unwrap().ends_with("reused=true"));
    }

    #[test]
    fn visual_verification_is_one_shot_requires_a_new_frame_and_obeys_cancellation() {
        let (transport, mut brain) = crate::transport::mem_pair();
        let (backends, handles) = crate::fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        let mut c = Client::new(cfg, transport, backends);
        c.visual_action = Some(ActionBudget::new(1));
        assert!(c.arm_visual_verification(|_| true).is_err());
        c.verification_supported = true;
        let challenge = |id: u32| {
            BrainEvent::VisualVerify(VisualVerify {
                request_id: format!("{id:032x}"),
            })
        };
        let reply = |brain: &mut crate::transport::MemTransport| loop {
            let message = brain.recv(Duration::ZERO).unwrap()?;
            if let Incoming::Text(text) = message {
                let v: Value = serde_json::from_str(&text).unwrap();
                if v["type"] == ev::VISUAL_VERIFIED {
                    return Some(v["data"].clone());
                }
            }
        };
        c.arm_visual_verification(|c| {
            assert_eq!(c.visual_action.as_ref().unwrap().remaining, 0);
            c.capture_once().unwrap()
        })
        .unwrap();
        c.handle(&challenge(1)).unwrap(); // unsolicited before submission
        c.send_text("check").unwrap();
        c.visual_action.as_mut().unwrap().arm();
        c.handle(&challenge(1)).unwrap();
        assert_eq!(c.seq, 0);
        c.handle(&challenge(2)).unwrap();
        assert_eq!(
            reply(&mut brain),
            Some(json!({"request_id":format!("{:032x}",2),"matched":true,"frame_seq":1}))
        );
        c.handle(&challenge(2)).unwrap();
        assert_eq!(reply(&mut brain), None);
        c.arm_visual_verification(|_| true).unwrap();
        c.send_text("check again").unwrap();
        c.handle(&challenge(2)).unwrap();
        c.handle(&challenge(3)).unwrap();
        assert_eq!(
            reply(&mut brain),
            Some(json!({"request_id":format!("{:032x}",3),"matched":false,"frame_seq":0}))
        );
        c.arm_visual_verification(|_| panic!("cancelled")).unwrap();
        c.send_text("cancel").unwrap();
        c.close_request();
        c.handle(&challenge(4)).unwrap();
        assert_eq!(reply(&mut brain), None);
        c.arm_visual_verification(|_| panic!("expired")).unwrap();
        c.send_text("expired").unwrap();
        c.visual_action.as_mut().unwrap().deadline = Some(Instant::now());
        c.handle(&challenge(5)).unwrap();
        assert_eq!(reply(&mut brain).unwrap()["frame_seq"], 0);

        c.visual_action.as_mut().unwrap().deadline = None;
        c.arm_visual_verification(|c| {
            c.set_user_monitor(Box::new(|| {
                vec![UserEvent {
                    kind: crate::safety::UserEventKind::MouseDown,
                    tag: 0,
                    t: 1.0,
                }]
            }));
            c.capture_once().unwrap()
        })
        .unwrap();
        c.send_text("interrupted during verification").unwrap();
        c.handle(&challenge(6)).unwrap();
        assert_eq!(reply(&mut brain).unwrap()["matched"], false);
        assert!(c.verification.is_none());
        c.monitor = None;

        c.arm_visual_verification(|_| panic!("malformed challenge")).unwrap();
        c.send_text("invalid").unwrap();
        brain
            .send_text(encode(
                ev::VISUAL_VERIFY,
                Some("sess"),
                0.,
                1,
                &json!({"request_id":"bad"}),
            ))
            .unwrap();
        assert!(c.pump(Duration::ZERO).is_err());
        assert!(c.verification.is_none());
        assert_eq!(reply(&mut brain), None);
        assert!(handles.ax_reads.borrow().is_empty());
    }

    #[test]
    fn visual_requests_require_new_frames_and_never_read_an_accessibility_tree() {
        let (transport, _brain) = crate::transport::mem_pair();
        let (backends, handles) = crate::fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        let mut c = Client::new(cfg, transport, backends);
        c.visual_action = Some(ActionBudget::new(2));
        let input = |line: &str, seq| {
            serde_json::from_value(json!({
                "cmd_id": "c1", "line": line, "frame_seq": seq, "mode":"drive"
            }))
            .unwrap()
        };
        assert!(c.capture_once().unwrap());
        assert!(c.run(&input("click 10 10", 1)).is_err());
        c.visual_action.as_mut().unwrap().arm();
        for bad in ["click 1280 800", "press #1", "hold shift", "open Firefox"] {
            assert!(c.run(&input(bad, 1)).is_err());
        }
        assert!(handles.posted.borrow().is_empty());
        assert!(c.run(&input("click 10 10", 1)).is_ok());
        assert!(c.run(&input("press a", 1)).is_err());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&input("press a", 2)).is_ok());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&input("press b", 3)).is_err());
        c.close_request();
        c.visual_action.as_mut().unwrap().arm();
        assert!(c.run(&input("press a", 3)).is_err());
        assert!(c.capture_once().unwrap());
        *handles.fail_after.borrow_mut() = Some(1);
        assert!(c.run(&input("press a", 4)).is_err());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&input("press a", 5)).is_err());
        assert!(handles.ax_reads.borrow().is_empty());
        assert!(handles.held.borrow().names().is_empty());
    }

    #[test]
    fn visual_confirmations_are_per_action_and_require_an_armed_session() {
        let (transport, _brain) = crate::transport::mem_pair();
        let (backends, _) = crate::fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        let mut c = Client::new(cfg, transport, backends);
        c.visual_action = Some(ActionBudget::new(2));
        let ask = BrainEvent::ConfirmRequest(ConfirmRequest {
            confirm_id: "one".into(),
            cmd_id: None,
            summary: "type".into(),
            countdown_s: 60.0,
        });
        c.visual_confirm = Some(Box::new(|_| panic!("idle")));
        c.handle(&ask).unwrap();
        c.visual_action.as_mut().unwrap().arm();
        c.visual_confirm = Some(Box::new(|_| true));
        c.handle(&ask).unwrap();
        assert_eq!(c.visual_action.as_ref().unwrap().remaining, 2);
        c.visual_confirm = None;
        c.handle(&ask).unwrap();
        assert_eq!(c.visual_action.as_ref().unwrap().remaining, 0);
    }

    #[test]
    fn interactive_background_requires_budget_and_a_new_frame_after_each_action() {
        use crate::privacy::AxNode;
        use crate::runner::FAKE_TARGET;

        let (transport, _brain) = crate::transport::mem_pair();
        let (backends, handles) = crate::fakes::backends(Some(FAKE_TARGET));
        let mut cfg = ClientConfig::new("freefall-linux/0.3");
        cfg.mode = Mode::Background;
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: FAKE_TARGET,
            name: "test".into(),
        };
        let mut c = Client::new(cfg, transport, backends);
        handles.tree.borrow_mut().push(AxNode {
            role: "button".into(),
            title: Some("Plus".into()),
            enabled: true,
            owner: Some(FAKE_TARGET),
            rect: [100, 100, 80, 30],
            ..Default::default()
        });
        assert!(c.capture_once().unwrap());
        let press = |seq, table: &str| {
            serde_json::from_value(json!({
                "cmd_id": format!("c{seq}"), "line": "press #1", "frame_seq": seq,
                "mode": "background", "element": {"table": table, "n": 1}
            }))
            .unwrap()
        };
        c.interactive_action = Some(ActionBudget::new(1));
        assert!(c.run(&press(1, "t1")).is_err());
        c.interactive_action.as_mut().unwrap().arm();
        assert!(c.run(&press(1, "t1")).is_ok());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&press(2, "t2")).is_err());
        assert_eq!(handles.acted.borrow().len(), 1);

        c.close_request();
        c.interactive_action = Some(ActionBudget::new(2));
        assert!(c.capture_once().unwrap());
        c.interactive_action.as_mut().unwrap().arm();
        assert!(c.run(&press(2, "t2")).is_err());
        assert!(c.run(&press(3, "t3")).is_ok());
        assert!(c.run(&press(3, "t3")).is_err());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&press(3, "t4")).is_err());
        assert!(c.run(&press(4, "t3")).is_err());
        assert!(c.run(&press(4, "t4")).is_ok());
        assert!(c.capture_once().unwrap());
        assert!(c.run(&press(5, "t5")).is_err());
        assert_eq!(handles.acted.borrow().len(), 3);

        struct LostReply(Vec<AxNode>);
        impl crate::backend::Accessibility for LostReply {
            fn tree(&mut self, _: TargetBinding, _: [f64; 4], _: [u32; 2]) -> Result<Vec<AxNode>, String> {
                Ok(self.0.clone())
            }
            fn act(&mut self, _: TargetBinding, _: &AxElement, _: &AxAction) -> Result<&'static str, String> {
                Err("lost reply".into())
            }
        }
        c.b.ax = Box::new(LostReply(handles.tree.borrow().clone()));
        c.interactive_action.as_mut().unwrap().arm();
        assert_eq!(c.run(&press(5, "t5")).unwrap_err(), "lost reply");
        assert!(c.capture_once().unwrap());
        assert!(c.run(&press(6, "t6")).unwrap_err().contains("limit reached"));
    }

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
}
