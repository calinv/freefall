//! The command line both client binaries share.
//!
//! ```text
//! freefall-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::consent;
use crate::disclosure;
use crate::fakes;
use crate::owner;
use crate::privacy::{CaptureScope, TargetBinding, private_display};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{ANOTHER_FREEFALL, Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// Accept the recipients the run names without being asked (real runs
    /// ask in the terminal before the first frame).
    pub yes: bool,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    parse_options(args, Entry::Headless).map(|(args, _)| args)
}

/// The Linux interactive entry point also accepts a per-request action limit.
pub fn parse_interactive_args(args: &[String]) -> Result<(Args, u8), String> {
    let (a, limit) = parse_options(args, Entry::Interactive)?;
    check_interactive(&a)?;
    Ok((a, limit))
}

#[derive(Clone, Copy, PartialEq)]
enum Entry {
    Headless,
    Interactive,
    Visual,
}

/// Only the Linux --interactive-visual entry point uses this parser.
/// Parsing alone never grants control.
pub fn parse_visual_args(args: &[String]) -> Result<(Args, u8), String> {
    parse_options(args, Entry::Visual)
}

fn check_visual(a: &Args) -> Result<(), String> {
    if a.mode != Mode::Drive || a.fake || a.yes || a.private.is_some() || a.text.is_some() {
        return Err("--interactive-visual requires --mode drive without --fake, --yes, --private or --text".into());
    }
    crate::transport::loopback_addr(&a.brain)?;
    Ok(())
}

fn parse_options(args: &[String], entry: Entry) -> Result<(Args, u8), String> {
    let mut limit = None;
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        yes: false,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--max-actions" if entry != Entry::Headless => {
                if limit.is_some() {
                    return Err("--max-actions may only be specified once".into());
                }
                limit = Some(value()?.parse::<u8>().map_err(|_| "--max-actions must be 1 to 12")?);
            }
            "--fake" => a.fake = true,
            "--yes" => a.yes = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    if entry == Entry::Visual {
        check_visual(&a)?;
    } else if a.mode == Mode::Drive {
        // Headless clients, including Windows, have no Drive consent flow.
        return Err("drive mode needs the app's consent flow, which this headless client does not have".into());
    }
    // Background acts only on a bound app, and only --private binds one: a full
    // screen session would answer every acting line with no_target_app (#1155).
    if a.mode == Mode::Background && a.private.is_none() {
        return Err("background mode acts on one app: add --private APP, for example --private notepad".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    if limit.is_some() && a.mode != Mode::Background && entry != Entry::Visual {
        return Err("--max-actions requires interactive background with --private APP".into());
    }
    let limit = limit.unwrap_or(if entry == Entry::Visual { 6 } else { 1 });
    check_limit(&a, limit)?;
    Ok((a, limit))
}

fn check_limit(a: &Args, limit: u8) -> Result<(), String> {
    if !(1..=12).contains(&limit) || (!matches!(a.mode, Mode::Background | Mode::Drive) && limit != 1) {
        return Err("--max-actions must be 1 to 12 in interactive background or visual mode".into());
    }
    Ok(())
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME] [--seconds N] [--yes]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";
/// Brain errors that refuse the request itself: the model has no key, or a
/// scripted demo model was asked to act outside dry-run.
const REFUSED_REQUEST: [&str; 2] = ["missing_key", "dry_run_only"];
/// What a run without `--text` prints: it captured nothing.
pub const NO_SCREEN_SENT: &str = "connected, no screen sent (no --text: connection check only)";
/// Printed for a brain this launch did not start: it holds no token we
/// gave it, so it cannot prove what it is.
pub const NOT_VERIFIED: &str = "brain not verified: this launch did not start the brain";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 3 when another Freefall's brain refused
/// the run, 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            if e.starts_with(ANOTHER_FREEFALL) {
                ANOTHER_FREEFALL_EXIT
            } else {
                1
            }
        }
    }
}

/// The exit code when another Freefall's brain refused this run: the Start
/// menu entry tells the user to close that Freefall instead of starting a
/// second brain that cannot get the port.
pub const ANOTHER_FREEFALL_EXIT: i32 = 3;

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    let mut hooks = RunHooks::fake();
    if !a.fake {
        hooks.consent = Some(consent::Gate::terminal(a.yes));
    }
    exit_code(run_with_output(client_name, &a, backends, hooks, |line| {
        println!("{line}")
    }))
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
    /// The consent step before the first frame. None only for `--fake`
    /// runs, which send the fixture frame, never this computer's screen.
    pub consent: Option<consent::Gate>,
    /// The owner token of the brain this run started itself (Windows starts
    /// the bundled brain). None: the token a launcher put in the environment
    /// for this brain URL, if any (`owner::from_env`).
    pub owner_token: Option<String>,
    /// Install before session.create so the brain can negotiate plan updates.
    pub visual_message: Option<crate::session::VisualMessage>,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target, no user input, no
    /// consent step.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
            consent: None,
            owner_token: None,
            visual_message: None,
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    let mut c = connect(client_name, a, backends, hooks, &mut output, a.text.is_some(), None)?;
    if let Some(text) = &a.text {
        run_task(&mut c, a.seconds, text, &mut output)?;
    }
    Ok(())
}

pub fn check_interactive(a: &Args) -> Result<(), String> {
    if a.text.is_some() {
        return Err("--interactive reads requests from stdin, omit --text".into());
    }
    match a.mode {
        Mode::DryRun => Ok(()),
        Mode::Background if a.private.as_ref().is_some_and(|s| !s.trim().is_empty()) => Ok(()),
        _ => Err("--interactive requires dry-run or background with --private APP".into()),
    }
}

/// Keep the same capture scope, recipients and connection until EOF or stop.
/// The caller waits for the next request while polling the stop monitor.
/// The second argument to `next` says whether the previous task stopped.
pub fn run_interactive(
    client_name: &str,
    a: &Args,
    max_actions: u8,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
    next: impl FnMut(&mut Client<WsTransport>, bool) -> Result<Option<String>, String>,
) -> Result<(), String> {
    check_interactive(a)?;
    check_limit(a, max_actions)?;
    let actions = (a.mode == Mode::Background).then_some(Actions::Elements(max_actions));
    let c = connect(client_name, a, backends, hooks, &mut output, true, actions)?;
    requests(c, a.seconds, output, next)
}

enum Actions {
    Elements(u8),
    Visual(u8),
}

/// Consent questions must use the controlling terminal. Stdin is a command pipe.
pub fn ask_tty(question: &str) -> Option<String> {
    use std::io::{BufRead, BufReader, Write};
    let mut tty = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open("/dev/tty")
        .ok()?;
    tty.write_all(question.as_bytes()).ok()?;
    let mut line = String::new();
    (BufReader::new(tty).read_line(&mut line).ok()? > 0).then_some(line)
}

fn confirm_visual(limit: u8, ask: impl FnOnce(&str) -> Option<String>) -> Result<(), String> {
    let question = format!(
        "Freefall will share the entire selected monitor (display 1 on X11). \
         It can move the pointer, change focus and use the keyboard in any focused window, \
         including on another monitor. Each request allows up to {limit} actions until this session ends. \
         Stop with Esc twice on X11 or the stop shortcut you confirm on Wayland.\n\
         Type CONTROL to allow this session, or press Enter to cancel: "
    );
    if ask(&question).as_deref().map(str::trim_end) != Some("CONTROL") {
        return Err("visual control requires fresh CONTROL approval".into());
    }
    Ok(())
}

/// Prompt before even opening a RemoteDesktop portal or initializing input.
/// The recipient gate remains a separate check before the first capture.
pub fn run_visual(
    client_name: &str,
    a: &Args,
    max_actions: u8,
    prepare: impl FnOnce() -> Result<(Backends, RunHooks), String>,
    output: impl FnMut(String),
    next: impl FnMut(&mut Client<WsTransport>, bool) -> Result<Option<String>, String>,
) -> Result<(), String> {
    let token = owner::from_env(&a.brain).unwrap_or_default();
    run_visual_ui(client_name, a, max_actions, token, ask_tty, prepare, output, next)
}

/// The UI must launch its own local brain with a fresh token, provide the
/// recipient gate in prepare, and obtain CONTROL separately for every session.
#[allow(clippy::too_many_arguments)]
pub fn run_visual_ui(
    client_name: &str,
    a: &Args,
    max_actions: u8,
    owner_token: String,
    ask: impl FnOnce(&str) -> Option<String>,
    prepare: impl FnOnce() -> Result<(Backends, RunHooks), String>,
    mut output: impl FnMut(String),
    next: impl FnMut(&mut Client<WsTransport>, bool) -> Result<Option<String>, String>,
) -> Result<(), String> {
    if !cfg!(target_os = "linux") {
        return Err("visual control is available only on Linux".into());
    }
    check_visual(a)?;
    check_limit(a, max_actions)?;
    if owner_token.trim().len() < 32 {
        return Err("visual control requires a local brain started by this launcher".into());
    }
    confirm_visual(max_actions, ask)?;
    let (backends, mut hooks) = prepare()?;
    hooks.owner_token = Some(owner_token);
    let c = connect(
        client_name,
        a,
        backends,
        hooks,
        &mut output,
        true,
        Some(Actions::Visual(max_actions)),
    )?;
    requests(c, a.seconds, output, next)
}

fn requests(
    mut c: Client<WsTransport>,
    seconds: u64,
    mut output: impl FnMut(String),
    mut next: impl FnMut(&mut Client<WsTransport>, bool) -> Result<Option<String>, String>,
) -> Result<(), String> {
    let mut last_result = Ok(());
    while !c.stopped() {
        let Some(text) = next(&mut c, last_result.is_err())? else {
            break;
        };
        c.poll_user()?;
        if c.stopped() {
            break;
        }
        // A terminal task refusal ends this request. A new action still
        // requires a new input line. Transport errors and timeouts are fatal.
        last_result = run_task(&mut c, seconds, &text, &mut output);
        match &last_result {
            Err(e) if e == TASK_STOPPED => output(format!("{e}; waiting for a new request")),
            Err(_) => return last_result,
            Ok(()) => {}
        }
        c.results.clear();
        c.said.clear();
        c.labels.clear();
    }
    last_result
}

fn connect(
    client_name: &str,
    a: &Args,
    backends: Backends,
    mut hooks: RunHooks,
    mut output: impl FnMut(String),
    will_capture: bool,
    actions: Option<Actions>,
) -> Result<Client<WsTransport>, String> {
    // Don't submit a task the client would abandon at once.
    if will_capture && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    // A brain this launch started proves its token before anything is sent
    // (Session::start fails otherwise); any other brain is named unverified.
    cfg.owner_token = hooks.owner_token.clone().or_else(|| owner::from_env(&a.brain));
    let verified = cfg.owner_token.is_some();
    if a.mode == Mode::Drive {
        if !matches!(actions, Some(Actions::Visual(_))) || !verified || hooks.consent.is_none() {
            return Err("drive requires visual control consent and a verified local brain".into());
        }
        cfg.drive_consent = true;
    }
    cfg.mode = a.mode;
    if let Some(name) = &a.private {
        // Select once. Capture still checks the bound instance on every frame.
        let display = if cfg.platform.as_deref() == Some("windows") {
            match backends.capture.displays().as_slice() {
                [] => return Err("no display".into()),
                [only] => only.id,
                displays => private_display(hooks.target, displays, &backends.capture.windows())
                    .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
            }
        } else {
            1
        };
        cfg.scope = CaptureScope::Private {
            display,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    c.visual_message = hooks.visual_message;
    let created = c.start(Duration::from_secs(5))?;
    if let Some(Actions::Visual(limit)) = actions {
        if created.visual_actions != Some(true) {
            return Err(
                "This brain does not support visual control. Restart it with the updated Freefall server.".into(),
            );
        }
        c.visual_action = Some(crate::session::ActionBudget::new(limit));
    }
    if let Some(Actions::Elements(limit)) = actions {
        if created.element_actions != Some(true) {
            return Err("This brain does not support verified interactive actions. Restart it with the updated Freefall server.".into());
        }
        c.interactive_action = Some(crate::session::ActionBudget::new(limit));
    }
    output(format!("session {} with {}", created.session, created.brain));
    if verified {
        output("brain verified: it is the brain this launch started".into());
    } else {
        output(format!("{NOT_VERIFIED} at {}", a.brain));
    }
    output(disclosure::line(&created, &disclosure::env_base_url));
    // No request, no frame: a bare launch (the Linux menu entry, the Windows
    // Start menu check) only checks the connection and sends no frame. The
    // binaries give such a run the fake backends, so no screen backend (on
    // Wayland, the screen-share dialog) is even opened.
    if !will_capture {
        output(NO_SCREEN_SENT.into());
        return Ok(c);
    }
    // Real runs: the user accepts the recipients before the first frame.
    if let Some(gate) = &mut hooks.consent {
        // A brain on another machine receives the screen itself.
        let mut recipients = disclosure::recipients(&created, &disclosure::env_base_url);
        recipients.extend(disclosure::brain_recipient(&a.brain));
        gate.check(&recipients, &mut output)?;
    }
    Ok(c)
}

fn run_task(
    c: &mut Client<WsTransport>,
    seconds: u64,
    text: &str,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    let sent = c.capture_once()?;
    for line in log_lines("capture", c.log.drain(..)) {
        output(line);
    }
    if !sent {
        // A refused first capture (Private-mode plan or guard) used to leave
        // no trace: the run exited 0 with nothing on screen (#793).
        if c.visual_action.is_some() {
            c.close_request();
            output("no fresh frame from the selected monitor; stopping without acting".into());
            return Err(TASK_STOPPED.into());
        }
        if c.interactive_action.is_some() {
            return Err("no fresh frame from the target app; stopping without acting".into());
        }
        output("first capture sent no frame".into());
    }
    c.send_text(text)?;
    if let Some(allowed) = c.interactive_action.as_mut().or(c.visual_action.as_mut()) {
        allowed.arm();
    }
    let start = Instant::now();
    if let Some(budget) = &mut c.visual_action {
        budget.deadline = start.checked_add(Duration::from_secs(seconds));
    }
    let outcome = wait_for_task(c, Duration::from_secs(seconds), || start.elapsed());
    c.close_request();
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        if c.interactive_action.is_some()
            && let Some(data) = &r.observed
            && let Some(via @ ("ax-press" | "ax-insert")) = data["via"].as_str()
        {
            let el = &data["element"];
            let name = el["title"].as_str().or_else(|| el["label"].as_str()).unwrap_or("");
            output(format!("action: {via} {name:?}"));
        }
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    // Windows Background input refusals, one hint per command (public #900).
    for hint in c.refusal_hints() {
        output(hint);
    }
    // The rest of the session log: capture refusals, brain errors,
    // confirmations and release failures (public #907, #806).
    for line in log_lines("log", c.log.drain(..)) {
        output(line);
    }
    outcome
}

/// Session log lines for the terminal, each with `prefix`. A run whose
/// target stays hidden logs the same refusal on every capture, so repeats
/// in a row print once with a count.
pub fn log_lines(prefix: &str, log: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut runs: Vec<(String, usize)> = Vec::new();
    for line in log {
        match runs.last_mut() {
            Some((last, n)) if *last == line => *n += 1,
            _ => runs.push((line, 1)),
        }
    }
    runs.into_iter()
        .map(|(line, n)| match n {
            1 => format!("{prefix}: {line}"),
            n => format!("{prefix}: {line} (x{n})"),
        })
        .collect()
}

const TASK_STOPPED: &str = "task stopped";

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        match event {
            Some(BrainEvent::TaskUpdated(t)) => match t.state.as_str() {
                "done" => return Ok(()),
                "stopped" => return Err(TASK_STOPPED.into()),
                _ => {}
            },
            // The brain refused the request before any task existed: no task
            // will ever end, so stop now with its words instead of waiting
            // out --seconds and saying "timed out".
            Some(BrainEvent::Error(e))
                if (c.interactive_action.is_some() || c.visual_action.is_some()) && e.code == "bad_event" =>
            {
                return Err(e.message);
            }
            Some(BrainEvent::Error(e)) if REFUSED_REQUEST.contains(&e.code.as_str()) => return Err(e.message),
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn log_lines_prefix_each_line_and_count_repeats() {
        // public #907: a hidden Private-mode target logs one refusal per
        // capture; the exit print says it once with a count.
        let log = [
            "no frame: NoTargetWindow",
            "no frame: NoTargetWindow",
            "brain error x: y",
            "no frame: NoTargetWindow",
        ];
        assert_eq!(
            log_lines("log", log.map(String::from)),
            [
                "log: no frame: NoTargetWindow (x2)",
                "log: brain error x: y",
                "log: no frame: NoTargetWindow",
            ]
        );
        assert!(log_lines("capture", Vec::new()).is_empty());
    }

    #[test]
    fn a_session_with_an_owner_token_needs_the_brains_matching_proof() {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::{Value, json};

        let token = "k".repeat(64);
        // `answer`: what the brain puts in owner_proof for the nonce it got.
        let start = |answer: fn(&str, &str) -> Option<String>| {
            let (transport, mut brain) = mem_pair();
            let brain_token = token.clone();
            let brain_side = std::thread::spawn(move || {
                let Ok(Some(Incoming::Text(create))) = brain.recv(Duration::from_secs(5)) else {
                    panic!("no session.create");
                };
                let create: Value = serde_json::from_str(&create).unwrap();
                let data = &create["data"];
                let nonce = data["owner_nonce"].as_str().unwrap().to_string();
                assert_eq!(nonce.len(), 64);
                assert_eq!(
                    data["owner_proof"].as_str().unwrap(),
                    owner::proof(&brain_token, owner::Role::App, &nonce),
                    "the client proves the token, never sends it"
                );
                assert!(!create.to_string().contains(&brain_token));
                let mut created = json!({"session": "s_1", "brain": "test"});
                if let Some(p) = answer(&brain_token, &nonce) {
                    created["owner_proof"] = p.into();
                }
                brain
                    .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                    .unwrap();
            });
            let mut cfg = ClientConfig::new("test");
            cfg.owner_token = Some(token.clone());
            let mut c = Client::new(cfg, transport, fakes::backends(None).0);
            let result = c.start(Duration::from_secs(5)).map(|_| ());
            brain_side.join().unwrap();
            result
        };
        assert_eq!(start(|t, n| Some(owner::proof(t, owner::Role::Brain, n))), Ok(()));
        let not_ours = Err(crate::session::NOT_OURS.to_string());
        assert_eq!(start(|_, _| None), not_ours, "a brain without the token");
        // The app's proof sent back (a replay) is not the brain's.
        assert_eq!(start(|t, n| Some(owner::proof(t, owner::Role::App, n))), not_ours);
    }

    #[test]
    fn nothing_the_brain_sends_before_its_proof_is_acted_on() {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::{Value, json};

        let token = "k".repeat(64);
        let (transport, mut brain) = mem_pair();
        let brain_token = token.clone();
        let brain_side = std::thread::spawn(move || {
            let Ok(Some(Incoming::Text(create))) = brain.recv(Duration::from_secs(5)) else {
                panic!("no session.create");
            };
            let create: Value = serde_json::from_str(&create).unwrap();
            let nonce = create["data"]["owner_nonce"].as_str().unwrap().to_string();
            // Before session.created: a click, an element query and a
            // confirmation. A brain that is not ours must not get any of them run.
            let click = json!({"cmds": [{"cmd_id": "c_1", "line": "click 10 10", "mode": "background"}]});
            brain
                .send_text(encode(ev::COMMANDS, Some("s_1"), 0.0, 1, &click))
                .unwrap();
            let query = json!({"query_id": "q_1"});
            brain
                .send_text(encode(ev::AX_QUERY, Some("s_1"), 0.0, 2, &query))
                .unwrap();
            let confirm = json!({"confirm_id": "k_1", "summary": "send it", "countdown_s": 5.0});
            brain
                .send_text(encode(ev::CONFIRM_REQUEST, Some("s_1"), 0.0, 3, &confirm))
                .unwrap();
            let proof = owner::proof(&brain_token, owner::Role::Brain, &nonce);
            let created = json!({"session": "s_1", "brain": "test", "owner_proof": proof});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 4, &created))
                .unwrap();
            // Everything the client sent after its session.create.
            let mut sent = Vec::new();
            while let Ok(Some(Incoming::Text(t))) = brain.recv(Duration::from_millis(300)) {
                sent.push(t);
            }
            sent
        });
        let (backends, h) = fakes::backends(Some(FAKE_TARGET));
        let mut cfg = ClientConfig::new("test");
        cfg.owner_token = Some(token);
        cfg.mode = Mode::Background;
        cfg.confirm = crate::safety::ConfirmPolicy::Approve;
        let mut c = Client::new(cfg, transport, backends);
        let created = c.start(Duration::from_secs(5)).unwrap();
        assert_eq!(created.session, "s_1");
        drop(c);
        let sent = brain_side.join().unwrap();
        assert!(sent.is_empty(), "nothing went back to the brain: {sent:?}");
        assert!(h.posted.borrow().is_empty(), "no input was posted");
        assert!(h.ax_reads.borrow().is_empty(), "no element table was read");
    }

    #[test]
    fn a_brain_that_serves_another_freefall_is_named_plainly() {
        use crate::session::ANOTHER_FREEFALL;
        assert_eq!(exit_code(Err(ANOTHER_FREEFALL.into())), ANOTHER_FREEFALL_EXIT);
        assert_eq!(exit_code(Err("cannot reach the brain: refused".into())), 1);
    }

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    /// What a stub brain received: frames, and the kinds of text messages.
    struct Received {
        plan: bool,
        frames: usize,
        kinds: Vec<String>,
        requests: Vec<serde_json::Value>,
    }

    const TEST_OWNER: &str = "local brain test token for visual sessions";

    /// A WebSocket brain on a free loopback port that answers
    /// `session.created` with `created` and ends any task at once.
    fn stub_brain(created: serde_json::Value) -> (String, std::thread::JoinHandle<Received>) {
        use crate::protocol::{encode, ev};
        use tungstenite::Message;

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("ws://{}/v1/session", listener.local_addr().unwrap());
        let handle = std::thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
            let mut ws = tungstenite::accept(stream).unwrap();
            let mut got = Received {
                plan: false,
                frames: 0,
                kinds: Vec::new(),
                requests: Vec::new(),
            };
            while let Ok(msg) = ws.read() {
                match msg {
                    Message::Binary(_) => got.frames += 1,
                    Message::Text(text) => {
                        let v: serde_json::Value = serde_json::from_str(&text).unwrap();
                        let kind = v["type"].as_str().unwrap_or_default().to_string();
                        let reply = match kind.as_str() {
                            ev::SESSION_CREATE => {
                                got.plan = v["data"]["capabilities"]
                                    .as_array()
                                    .unwrap()
                                    .iter()
                                    .any(|c| c == ev::VISUAL_PLAN);
                                assert_eq!(
                                    got.plan,
                                    v["data"]["capabilities"]
                                        .as_array()
                                        .unwrap()
                                        .iter()
                                        .any(|c| c == ev::VISUAL_VERIFY)
                                );
                                let mut response = created.clone();
                                if let Some(nonce) = v["data"]["owner_nonce"].as_str() {
                                    assert_eq!(v["data"]["drive_consent"], true);
                                    response["owner_proof"] =
                                        owner::proof(TEST_OWNER, owner::Role::Brain, nonce).into();
                                }
                                Some(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &response))
                            }
                            ev::INPUT_TEXT_APPEND => {
                                let state = if v["data"]["text"] == "refused" {
                                    "stopped"
                                } else {
                                    "done"
                                };
                                got.requests.push(v["data"].clone());
                                let task = serde_json::json!({"task_id": 1, "state": state, "title": "t"});
                                Some(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, 2, &task))
                            }
                            _ => None,
                        };
                        got.kinds.push(kind);
                        if let Some(reply) = reply {
                            ws.send(Message::text(reply)).unwrap();
                        }
                    }
                    Message::Close(_) => break,
                    _ => {}
                }
            }
            got
        });
        (url, handle)
    }

    fn anthropic_brain() -> serde_json::Value {
        serde_json::json!({
            "session": "s_1", "brain": "freefall/0.2",
            "provider": "anthropic:claude-sonnet-5", "decider": "local", "stt": "off", "voice_local": false
        })
    }

    /// The hooks of a real run, with a consent gate that answers `answers`
    /// in order and records each question.
    fn real_hooks(
        path: &std::path::Path,
        answers: &[Option<&str>],
    ) -> (RunHooks, std::rc::Rc<std::cell::RefCell<Vec<String>>>) {
        let asked = std::rc::Rc::new(std::cell::RefCell::new(Vec::new()));
        let log = asked.clone();
        let mut answers: Vec<Option<String>> = answers.iter().rev().map(|a| a.map(String::from)).collect();
        let gate = consent::Gate::new(
            Some(path.to_path_buf()),
            false,
            Box::new(move |q: &str| {
                log.borrow_mut().push(q.to_string());
                answers.pop().flatten()
            }),
        );
        let hooks = RunHooks {
            consent: Some(gate),
            ..RunHooks::fake()
        };
        (hooks, asked)
    }

    fn consent_file(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("freefall-runner-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir.join(consent::FILE)
    }

    #[test]
    fn visual_control_has_a_distinct_entry_point_and_a_bounded_budget() {
        let drive = s(&["--mode", "drive"]);
        assert!(parse_args(&drive).is_err());
        assert!(parse_interactive_args(&drive).is_err());
        assert!(parse_visual_args(&[]).is_err());
        let (a, limit) = parse_visual_args(&drive).unwrap();
        assert_eq!(limit, 6);
        assert!(check_interactive(&a).is_err());
        assert!(
            run("test", &a, fakes::backends(None).0)
                .unwrap_err()
                .contains("consent")
        );
        for bad in [
            s(&["--fake"]),
            s(&["--yes"]),
            s(&["--text", "act"]),
            s(&["--private", "pid:123"]),
            s(&["--brain", "ws://192.0.2.1:8765/v1/session"]),
            s(&["--max-actions", "0"]),
            s(&["--max-actions", "13"]),
            s(&["--max-actions", "2", "--max-actions", "3"]),
        ] {
            assert!(parse_visual_args(&[drive.clone(), bad].concat()).is_err());
        }
        for n in [1, 12] {
            let args = [drive.clone(), s(&["--max-actions", &n.to_string()])].concat();
            assert_eq!(parse_visual_args(&args).unwrap().1, n);
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn visual_ui_requires_a_token_and_fresh_consent_before_opening_backends() {
        let (a, limit) = parse_visual_args(&s(&["--mode", "drive"])).unwrap();
        for token in [String::new(), owner::random_hex().unwrap()] {
            let valid = !token.is_empty();
            let err = run_visual_ui(
                "test",
                &a,
                limit,
                token,
                |_| {
                    assert!(valid);
                    None
                },
                || panic!("no approval"),
                |_| {},
                |_, _| unreachable!(),
            )
            .unwrap_err();
            assert!(err.contains(if valid { "CONTROL" } else { "local brain" }));
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn visual_ui_negotiates_plan_only_with_a_message_handler() {
        for display in [false, true] {
            let mut hello = anthropic_brain();
            hello["visual_actions"] = true.into();
            let (url, brain) = stub_brain(hello);
            let (a, limit) = parse_visual_args(&s(&["--brain", &url, "--mode", "drive"])).unwrap();
            let mut hooks = RunHooks::fake();
            hooks.consent = Some(consent::Gate::new(None, false, Box::new(|_| Some("yes".into()))));
            if display {
                hooks.visual_message = Some(Box::new(|_| {}));
            }
            run_visual_ui(
                "test",
                &a,
                limit,
                TEST_OWNER.into(),
                |_| Some("CONTROL".into()),
                || Ok((fakes::backends(None).0, hooks)),
                |_| {},
                |_, _| Ok(None),
            )
            .unwrap();
            assert_eq!(brain.join().unwrap().plan, display);
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn visual_verification_requires_negotiation_and_is_per_request() {
        for supported in [false, true] {
            let mut hello = anthropic_brain();
            hello["visual_actions"] = true.into();
            if supported {
                hello["visual_verification"] = true.into();
            }
            let (url, brain) = stub_brain(hello);
            let (a, limit) = parse_visual_args(&s(&["--brain", &url, "--mode", "drive"])).unwrap();
            let mut hooks = RunHooks::fake();
            hooks.visual_message = Some(Box::new(|_| {}));
            hooks.consent = Some(consent::Gate::new(None, false, Box::new(|_| Some("yes".into()))));
            let mut lines = ["first", "second"].into_iter();
            run_visual_ui(
                "test",
                &a,
                limit,
                TEST_OWNER.into(),
                |_| Some("CONTROL".into()),
                || Ok((fakes::backends(None).0, hooks)),
                |_| {},
                |c, _| {
                    let line = lines.next();
                    if line == Some("first") {
                        c.mark_next_visual_browser();
                        assert_eq!(c.arm_visual_verification(|_| panic!("no challenge")).is_ok(), supported);
                    }
                    Ok(line.map(String::from))
                },
            )
            .unwrap();
            let got = brain.join().unwrap();
            assert_eq!(got.requests[0]["visual_browser"], true);
            assert_eq!(
                got.requests[0].get("visual_verify"),
                supported.then_some(&serde_json::Value::Bool(true))
            );
            assert!(got.requests[1].get("visual_verify").is_none());
        }
    }

    #[test]
    fn visual_ui_proves_the_explicit_token_before_recipient_consent_and_capture() {
        for valid in [false, true] {
            let mut hello = anthropic_brain();
            hello["visual_actions"] = true.into();
            let (url, brain) = stub_brain(hello);
            let (a, limit) = parse_visual_args(&s(&["--brain", &url, "--mode", "drive"])).unwrap();
            let mut requests = ["check"].into_iter();
            let hooks = RunHooks {
                owner_token: Some(TEST_OWNER.into()),
                consent: Some(consent::Gate::new(
                    None,
                    false,
                    Box::new(move |_| {
                        assert!(valid, "recipient prompt before verification");
                        Some("yes".into())
                    }),
                )),
                ..RunHooks::fake()
            };
            let result = run_visual_ui(
                "test",
                &a,
                limit,
                if valid {
                    TEST_OWNER.into()
                } else {
                    owner::random_hex().unwrap()
                },
                |_| Some("CONTROL".into()),
                || Ok((fakes::backends(None).0, hooks)),
                |_| {},
                |_, _| Ok(requests.next().map(String::from)),
            );
            let got = brain.join().unwrap();
            if valid {
                result.unwrap();
                assert_eq!(got.frames, 1);
            } else {
                assert_eq!(result.unwrap_err(), crate::session::NOT_OURS);
                assert_eq!(got.frames, 0);
                assert!(got.requests.is_empty());
            }
        }
    }

    #[test]
    fn visual_consent_must_be_explicit_every_session() {
        confirm_visual(6, |prompt| {
            for word in ["monitor", "pointer", "focus", "keyboard", "6 actions", "CONTROL"] {
                assert!(prompt.contains(word));
            }
            Some("CONTROL\n".into())
        })
        .unwrap();
        for answer in [
            None,
            Some(""),
            Some("yes"),
            Some("control"),
            Some("CONTROL another command"),
        ] {
            assert!(confirm_visual(6, |_| answer.map(String::from)).is_err());
        }
    }

    #[test]
    fn interactive_limit_is_explicit_and_private_background_only() {
        let args = s(&["--mode", "background", "--private", "App"]);
        assert_eq!(parse_interactive_args(&args).unwrap().1, 1);
        for n in ["0", "1", "12", "13", "-1", "abc", "256"] {
            let option = s(&["--max-actions", n]);
            let full = [args.clone(), option.clone()].concat();
            assert!(parse_args(&full).is_err());
            assert!(parse_interactive_args(&option).is_err());
            assert_eq!(parse_interactive_args(&full).is_ok(), matches!(n, "1" | "12"));
        }
        assert!(parse_interactive_args(&s(&["--mode", "background", "--max-actions", "2"])).is_err());
    }

    #[test]
    fn visual_session_requires_brain_support_before_sharing_and_sends_its_limit() {
        for supported in [false, true] {
            let mut hello = anthropic_brain();
            if supported {
                hello["visual_actions"] = true.into();
            }
            let (url, brain) = stub_brain(hello);
            let (a, _) = parse_visual_args(&s(&["--brain", &url, "--mode", "drive"])).unwrap();
            let hooks = RunHooks {
                owner_token: Some(TEST_OWNER.into()),
                consent: Some(consent::Gate::new(None, false, Box::new(|_| Some("yes".into())))),
                ..RunHooks::fake()
            };
            let result = connect(
                "test",
                &a,
                fakes::backends(None).0,
                hooks,
                |_| {},
                true,
                Some(Actions::Visual(4)),
            );
            if supported {
                let mut lines = ["browse", "go"].into_iter();
                requests(
                    result.unwrap(),
                    5,
                    |_| {},
                    |c, _| {
                        let line = lines.next();
                        if line == Some("browse") {
                            c.mark_next_visual_browser();
                        }
                        Ok(line.map(String::from))
                    },
                )
                .unwrap();
            } else {
                assert!(result.err().unwrap().contains("does not support visual control"));
            }
            let got = brain.join().unwrap();
            if supported {
                assert_eq!(got.requests[0]["visual_browser"], true);
                assert!(got.requests[1].get("visual_browser").is_none());
                assert_eq!(got.requests[0]["visual_action_limit"], 4);
                assert!(got.requests[0].get("element_action_limit").is_none());
            } else {
                assert!(got.requests.is_empty());
                assert_eq!(got.frames, 0);
            }
        }
    }

    #[test]
    fn interactive_background_rejects_an_older_brain_before_sharing() {
        let (url, brain) = stub_brain(anthropic_brain());
        let a = parse_args(&s(&["--brain", &url, "--mode", "background", "--private", "App"])).unwrap();
        let err = run_interactive(
            "test",
            &a,
            2,
            fakes::backends(Some(FAKE_TARGET)).0,
            RunHooks::fake(),
            |_| {},
            |_, _| panic!("should never request input"),
        )
        .unwrap_err();
        assert!(err.contains("does not support verified interactive actions"));
        let got = brain.join().unwrap();
        assert!(got.requests.is_empty());
        assert_eq!(got.frames, 0);
    }

    #[test]
    fn interactive_background_reports_last_outcome_and_sends_the_limit() {
        for (limit, requests, expected) in [
            (1, vec!["refused"], Err(TASK_STOPPED.to_owned())),
            (3, vec!["refused", "again"], Ok(())),
        ] {
            let mut hello = anthropic_brain();
            hello["element_actions"] = true.into();
            let (url, brain) = stub_brain(hello);
            let a = parse_args(&s(&["--brain", &url, "--mode", "background", "--private", "App"])).unwrap();
            let mut input = requests.iter();
            let mut stops = Vec::new();
            let mut lines = Vec::new();
            let result = run_interactive(
                "test",
                &a,
                limit,
                fakes::backends(Some(FAKE_TARGET)).0,
                RunHooks::fake(),
                |line| lines.push(line),
                |_, stopped| {
                    stops.push(stopped);
                    Ok(input.next().map(|s| s.to_string()))
                },
            );
            assert_eq!(result, expected);
            assert_eq!(stops, [false, true, false][..=requests.len()]);
            assert!(lines.iter().any(|s| s.starts_with(TASK_STOPPED)));
            let got = brain.join().unwrap();
            assert_eq!(got.requests.len(), requests.len());
            assert!(got.requests.iter().all(|data| data["element_action_limit"] == limit));
        }
    }

    #[test]
    fn interactive_requests_share_one_session_and_capture_again_for_each_task() {
        use crate::protocol::ev;

        let (url, brain) = stub_brain(anthropic_brain());
        let a = parse_args(&s(&["--brain", &url])).unwrap();
        let path = consent_file("interactive");
        let (hooks, asked) = real_hooks(&path, &[Some("\n")]);
        let mut requests = ["first", "second"].into_iter();
        run_interactive(
            "test",
            &a,
            1,
            fakes::backends(None).0,
            hooks,
            |_| {},
            |_, _| Ok(requests.next().map(String::from)),
        )
        .unwrap();
        let got = brain.join().unwrap();
        assert_eq!(asked.borrow().len(), 1);
        assert_eq!(got.frames, 2);
        assert!(
            got.requests
                .iter()
                .all(|data| data.get("element_action_limit").is_none())
        );
        let count = |kind: &str| got.kinds.iter().filter(|k| k.as_str() == kind).count();
        assert_eq!(count(ev::SESSION_CREATE), 1);
        assert_eq!(count(ev::INPUT_TEXT_APPEND), 2);
    }

    #[test]
    fn a_bare_launch_connects_and_sends_no_frame() {
        // The Linux menu entry runs `freefall` with no arguments: it used to
        // send one full-screen frame before looking at --text.
        let (url, brain) = stub_brain(anthropic_brain());
        let a = parse_args(&s(&["--brain", &url])).unwrap();
        let path = consent_file("bare");
        let (hooks, asked) = real_hooks(&path, &[]);
        let mut out = Vec::new();
        run_with_output("test", &a, fakes::backends(None).0, hooks, |l| out.push(l)).unwrap();
        let got = brain.join().unwrap();
        assert_eq!(got.frames, 0, "{out:?}");
        assert_eq!(got.kinds, [crate::protocol::ev::SESSION_CREATE]);
        assert!(
            out.iter().any(|l| l.starts_with("connected, no screen sent")),
            "{out:?}"
        );
        assert!(asked.borrow().is_empty(), "nothing to consent to");
    }

    #[test]
    fn a_real_run_names_the_recipients_and_waits_for_a_yes_before_the_first_frame() {
        let path = consent_file("ask");
        let args = |url: &str| parse_args(&s(&["--brain", url, "--text", "hi", "--seconds", "5"])).unwrap();

        // No one answers (no terminal): no frame, no request.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, asked) = real_hooks(&path, &[None]);
        let err = run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap_err();
        let got = brain.join().unwrap();
        assert!(err.starts_with("no screen sent"), "{err}");
        assert_eq!(got.frames, 0);
        assert_eq!(got.kinds, [crate::protocol::ev::SESSION_CREATE]);
        assert!(asked.borrow()[0].contains("to Anthropic"), "{:?}", asked.borrow());
        assert!(!path.exists());

        // Enter: the frame and the request go out, and the yes is kept.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, _) = real_hooks(&path, &[Some("\n")]);
        let mut out = Vec::new();
        run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |l| out.push(l)).unwrap();
        let got = brain.join().unwrap();
        assert!(got.frames >= 1, "{out:?}");
        assert!(out.contains(&"consent: accepted for Anthropic".to_string()), "{out:?}");

        // The same recipients on the next run: no question.
        let (url, brain) = stub_brain(anthropic_brain());
        let (hooks, asked) = real_hooks(&path, &[]);
        run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap();
        assert!(brain.join().unwrap().frames >= 1);
        assert!(asked.borrow().is_empty());

        // A hosted safety check adds OpenAI: ask again before any frame.
        let mut more = anthropic_brain();
        more["decider"] = "openai:gpt-6-luna".into();
        let (url, brain) = stub_brain(more);
        let (hooks, asked) = real_hooks(&path, &[Some("n\n")]);
        let err = run_with_output("test", &args(&url), fakes::backends(None).0, hooks, |_| {}).unwrap_err();
        assert_eq!(err, "no screen sent: you did not accept");
        assert_eq!(brain.join().unwrap().frames, 0);
        assert!(asked.borrow()[0].contains("OpenAI is new"), "{:?}", asked.borrow());
        let _ = std::fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn yes_is_a_flag() {
        assert!(parse_args(&s(&["--yes"])).unwrap().yes);
        assert!(!parse_args(&s(&[])).unwrap().yes);
    }

    #[test]
    fn a_refused_request_ends_at_once_with_the_brains_words() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let cases = [
            (
                "freefall-windows/0.2",
                "missing_key",
                "No key for OpenRouter. Run setx OPENROUTER_API_KEY <your key> in a terminal, then start Freefall again.",
            ),
            (
                "freefall-linux/0.2",
                "missing_key",
                "No key for OpenRouter. Run export OPENROUTER_API_KEY=<your key>, then start Freefall from that terminal.",
            ),
            (
                "freefall-linux/0.2",
                "dry_run_only",
                "The demo model only runs in dry run.",
            ),
        ];
        for (client, code, message) in cases {
            let (transport, mut brain) = mem_pair();
            let mut c = Client::new(ClientConfig::new(client), transport, fakes::backends(None).0);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            let error = json!({"code": code, "message": message});
            brain.send_text(encode(ev::ERROR, Some("s_1"), 1.0, 2, &error)).unwrap();
            // The clock stands still for a few reads: without the fix the
            // loop waits out the whole budget and says "timed out".
            let budget = Duration::from_secs(30);
            let mut clock = [0, 0, 0, 0].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, Err(message.to_string()), "{client} {code}");
        }
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(
            parse_args(&s(&["--mode", "background"]))
                .unwrap_err()
                .contains("--private"),
            "full screen binds no app, so background could never act"
        );
        for mode in ["dry-run", "guide"] {
            assert!(parse_args(&s(&["--mode", mode])).is_ok(), "{mode} needs no --private");
        }
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
