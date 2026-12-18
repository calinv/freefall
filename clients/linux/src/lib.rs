//! Freefall client for Linux.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Linux backends:
//!
//! - X11 ([`x11`]): full screen from the root window (the default); Private
//!   mode pastes only the bound process's own window pixmaps (Composite,
//!   `_NET_WM_PID` plus the /proc start time) onto a black frame, and fails
//!   closed: a window shows only after the Damage extension reports the app
//!   drew into it. Drive-mode input with XTest. Esc twice from XInput2 raw events.
//! - Wayland ([`portal_dbus`]): the ScreenCast portal (monitor source for full
//!   screen, window source for Private mode) with frames from PipeWire
//!   (`pipewire` feature); drive-mode input through the RemoteDesktop portal;
//!   the GlobalShortcuts portal binds a stop shortcut that stops everything.
//! - Accessibility on both ([`atspi`], [`ax`], [`atspi_dbus`]): AT-SPI over
//!   D-Bus, only the target's own connections (pid plus start time), checked
//!   again for every bus name met while walking. Background mode acts through
//!   Action, EditableText and Component.GrabFocus, never the pointer. Password
//!   text is never read. Full-screen capture does not use AT-SPI. The desktop can separately
//!   request an explicit, local read-only text check on a selected window.
//!
//! `platform: "linux"` in session.create comes from the client name (core
//! `platform_of`). User input reaches the session through the core runner's
//! `RunHooks.user_events`; acting modes are refused without a working stop
//! monitor.
//!
//! Everything OS-specific is behind `cfg(target_os = "linux")`; the rules
//! (pixels, ownership, paint tracking, the AT-SPI walk, key maps, event
//! mapping, portal parsing) are pure and tested on any OS.

pub mod atspi;
pub mod ax;
pub mod display;
pub mod input;
pub mod keysyms;
pub mod monitor;
pub mod pixels;
pub mod portal;
pub mod proc;
pub mod target;
pub mod windows;

#[cfg(target_os = "linux")]
pub mod atspi_dbus;
#[cfg(target_os = "linux")]
pub mod portal_dbus;
#[cfg(all(target_os = "linux", feature = "pipewire"))]
pub mod pw;
#[cfg(target_os = "linux")]
pub mod x11;

use freefall_client_core::backend::Backends;
use freefall_client_core::consent::Gate;
use freefall_client_core::fakes;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};
use freefall_client_core::session::UserMonitor;

use crate::monitor::ChannelMonitor;

pub const CLIENT_NAME: &str = concat!(
    "freefall-linux/",
    env!("CARGO_PKG_VERSION_MAJOR"),
    ".",
    env!("CARGO_PKG_VERSION_MINOR")
);

fn drive_disclosure(a: &Args, area: &str) -> String {
    format!(
        "Freefall is sharing {area} with the brain at {}. \
         It can move the pointer, change focus and use the keyboard in any focused window. \
         Stop with Esc twice on X11 or the shortcut you confirmed on Wayland.",
        a.brain
    )
}

/// Shown before the first frame: what is shared, with whom, and how to stop.
pub fn disclosure(a: &Args) -> String {
    if a.mode == Mode::Drive {
        return drive_disclosure(a, "the entire selected monitor (display 1 on X11)");
    }
    let what = match &a.private {
        Some(name) if std::env::var_os("FREEFALL_WINDOW_TITLE").is_some() => {
            format!(
                "one window and its accessible controls for {name} (on Wayland, share the same window in the portal)"
            )
        }
        Some(name) => format!("only the windows of {name} (Private mode)"),
        None => "your full screen (display 1)".into(),
    };
    format!(
        "Freefall is sharing {what} with the brain at {} until this run ends. \
         Press Esc twice to stop everything (on Wayland: the stop shortcut you confirm).",
        a.brain
    )
}

/// The real backends for one run, with the app instance `--private` resolved
/// to and the user-input monitor (None when none could start).
pub struct Real {
    pub backends: Backends,
    pub target: Option<TargetBinding>,
    pub monitor: Option<ChannelMonitor>,
    /// Why no monitor started; folded into the "needs a way to stop" refusal
    /// so a portal error (for example "An app id is required") is visible.
    pub monitor_error: Option<String>,
}

/// Acting modes need a way for the user to stop the agent.
pub fn require_monitor(mode: Mode, monitor: Option<ChannelMonitor>) -> Result<ChannelMonitor, String> {
    match monitor {
        Some(m) => Ok(m),
        None if mode.posts_nothing() => Ok(ChannelMonitor::idle()),
        None => Err(format!(
            "{} mode needs a way to stop the agent (Esc twice on X11, a bound stop shortcut on Wayland), and none is available",
            mode.as_str()
        )),
    }
}

/// The refusal with why the stop monitor did not start (public #906): the
/// portal's own words, such as "An app id is required", instead of only
/// "none is available".
pub fn with_cause(why: String, cause: Option<String>) -> String {
    match cause {
        Some(c) => format!("{why}: {c}"),
        None => why,
    }
}

/// The Linux client's own flag, after the shared ones in `--help`.
pub const MAX_WIDTH_USAGE: &str = "       [--max-width N]  scale screenshots down to at most N px wide (default 1920; \
     1280 helps a slow model on this computer, public #1225)";

/// Smallest and largest `--max-width`.
pub const MAX_WIDTH_RANGE: std::ops::RangeInclusive<u32> = 320..=7680;

/// Take `--max-width N` out of the arguments (the shared parser does not know
/// it): the rest, and the width when given.
pub fn take_max_width(args: Vec<String>) -> Result<(Vec<String>, Option<u32>), String> {
    let mut rest = Vec::with_capacity(args.len());
    let mut width = None;
    let mut it = args.into_iter();
    while let Some(arg) = it.next() {
        if arg != "--max-width" {
            rest.push(arg);
            continue;
        }
        let value = it.next().ok_or("--max-width needs a value")?;
        let w: u32 = value
            .parse()
            .ok()
            .filter(|w| MAX_WIDTH_RANGE.contains(w))
            .ok_or_else(|| {
                format!(
                    "--max-width must be a number from {} to {}",
                    MAX_WIDTH_RANGE.start(),
                    MAX_WIDTH_RANGE.end()
                )
            })?;
        width = Some(w);
    }
    Ok((rest, width))
}

/// Run against the brain with the real Linux backends.
pub fn run_real(a: &Args, output: impl FnMut(String)) -> Result<(), String> {
    let (backends, hooks) = real_session(a, Gate::terminal(a.yes))?;
    runner::run_with_output(CLIENT_NAME, a, backends, hooks, output)
}

pub fn real_session(a: &Args, gate: Gate) -> Result<(Backends, RunHooks), String> {
    session_with_backends(a, gate, real_backends(a.mode, a.private.as_deref())?, disclosure(a))
}

/// Open only the requested logical display area for desktop drive.
pub fn desktop_session(
    a: &Args,
    gate: Gate,
    selection: portal::DesktopSelection,
) -> Result<(Backends, RunHooks), String> {
    if a.private.is_some() || a.mode != Mode::Drive {
        return Err("Desktop control requires non-private drive mode".into());
    }
    let real = build_backends(a.mode, None, Some(selection))?;
    session_with_backends(a, gate, real, drive_disclosure(a, "the selected screen area"))
}

fn session_with_backends(a: &Args, gate: Gate, real: Real, sharing: String) -> Result<(Backends, RunHooks), String> {
    let monitor = require_monitor(a.mode, real.monitor).map_err(|why| with_cause(why, real.monitor_error))?;
    let hooks = RunHooks {
        // Unused without --private (full screen binds nothing).
        target: real.target.unwrap_or(FAKE_TARGET),
        user_events: user_monitor(monitor),
        // What is shared, printed once the user said yes.
        consent: Some(gate.sharing(sharing)),
        owner_token: None,
        visual_message: None,
    };
    Ok((real.backends, hooks))
}

fn visual_request(line: &str) -> Option<(&str, bool)> {
    let task = line.strip_prefix("\u{1f}browser\t");
    let text = task.unwrap_or(line);
    (!text.trim().is_empty() && !is_confirmation_reply(text)).then_some((text, task.is_some()))
}

fn is_confirmation_reply(line: &str) -> bool {
    line.strip_prefix("approve ")
        .or_else(|| line.strip_prefix("deny "))
        .is_some_and(|id| id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()))
}

/// Session consent always uses the controlling terminal. Only client-generated
/// records go to stdout. Confirmations use a per-action challenge and expire.
fn interactive(a: &Args, max_actions: u8) -> Result<(), String> {
    use freefall_client_core::session::Client;
    use freefall_client_core::transport::WsTransport;
    use std::io::{BufRead, Write};
    use std::sync::mpsc::{TryRecvError, sync_channel};
    use std::time::Duration;

    let prepare = || {
        let gate = Gate::new(
            freefall_client_core::consent::default_path(),
            a.yes,
            Box::new(runner::ask_tty),
        );
        real_session(a, gate)
    };
    let (tx, rx) = sync_channel(1);
    let rx = std::rc::Rc::new(rx);
    // Start reading after consent, even when stdin and /dev/tty are the same.
    let mut sender = Some(tx);
    let next = |c: &mut Client<WsTransport>, stopped: bool| {
        if let Some(tx) = sender.take() {
            if a.mode == Mode::Drive {
                let replies = rx.clone();
                c.visual_confirm = Some(Box::new(move |r| {
                    let id = &r.confirm_id;
                    if id.len() != 32 || !id.bytes().all(|b| b.is_ascii_hexdigit()) {
                        return false;
                    }
                    let summary: String = r
                        .summary
                        .chars()
                        .map(|ch| if ch.is_control() { ' ' } else { ch })
                        .collect();
                    if writeln!(std::io::stdout(), "confirm {id} {summary}").is_err() {
                        return false;
                    }
                    replies
                        .recv_timeout(Duration::from_secs(52))
                        .is_ok_and(|reply| reply == format!("approve {id}"))
                }));
            }
            std::thread::spawn(move || {
                for line in std::io::stdin().lock().lines() {
                    let Ok(line) = line else { break };
                    if !line.trim().is_empty() && tx.send(line).is_err() {
                        break;
                    }
                }
            });
        }
        if stopped {
            writeln!(std::io::stdout(), "stopped").map_err(|e| e.to_string())?;
        }
        writeln!(std::io::stdout(), "ready").map_err(|e| e.to_string())?;
        loop {
            c.poll_user()?;
            if c.stopped() {
                return Ok(None);
            }
            match rx.try_recv() {
                // A late answer must never be treated as a fresh user task.
                Ok(line) if a.mode == Mode::Drive => {
                    let Some((text, browser)) = visual_request(&line) else {
                        continue;
                    };
                    if browser {
                        c.mark_next_visual_browser();
                    }
                    return Ok(Some(text.to_owned()));
                }
                Ok(text) => return Ok(Some(text)),
                Err(TryRecvError::Disconnected) => return Ok(None),
                Err(TryRecvError::Empty) => {
                    c.pump(Duration::from_millis(100))?;
                }
            }
        }
    };
    if a.mode == Mode::Drive {
        return runner::run_visual(CLIENT_NAME, a, max_actions, prepare, |line| eprintln!("{line}"), next);
    }
    let (backends, hooks) = if a.fake {
        (
            fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0,
            RunHooks::fake(),
        )
    } else {
        prepare()?
    };
    runner::run_interactive(
        CLIENT_NAME,
        a,
        max_actions,
        backends,
        hooks,
        |line| eprintln!("{line}"),
        next,
    )
}

/// The core's `UserMonitor`: the session polls it between brain messages and
/// before every command.
pub fn user_monitor(mut monitor: ChannelMonitor) -> UserMonitor {
    Box::new(move || monitor.drain())
}

/// The binary: `--fake` runs the fake backends on any OS; otherwise the real
/// Linux backends (Linux only).
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let visual = args.first().is_some_and(|arg| arg == "--interactive-visual");
    let (args, max_width) = match take_max_width(args) {
        Ok(split) => split,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    if let Some(width) = max_width {
        pixels::set_frame_width(width);
    }
    let window = args.first().is_some_and(|arg| arg == "--interactive-window");
    let requests = visual || window || args.first().is_some_and(|arg| arg == "--interactive");
    let parsed = if visual {
        runner::parse_visual_args(&args[1..])
    } else if requests {
        runner::parse_interactive_args(&args[1..])
    } else {
        runner::parse_args(&args).map(|a| (a, 1))
    };
    let (a, max_actions) = match parsed {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            if e.starts_with("usage:") || e.contains("\nusage:") {
                eprintln!("{MAX_WIDTH_USAGE}");
                eprintln!(
                    "       --interactive as first flag: one request per line (dry-run or background --private APP)"
                );
                eprintln!(
                    "       --interactive-window as first flag requires --private pid:N, FREEFALL_WINDOW_TITLE and FREEFALL_WINDOW_START (process start ticks)"
                );
                eprintln!(
                    "       --interactive-visual --mode drive requires a launcher-owned local brain and terminal approval for monitor, pointer and keyboard access"
                );
                eprintln!(
                    "       [--max-actions N] 1 to 12 per request for private background (default 1) or visual (default 6)"
                );
            }
            return 2;
        }
    };
    if window
        && (a.fake
            || std::env::var_os("FREEFALL_WINDOW_TITLE").is_none()
            || std::env::var_os("FREEFALL_WINDOW_START").is_none())
    {
        eprintln!("--interactive-window requires real backends, FREEFALL_WINDOW_TITLE and FREEFALL_WINDOW_START");
        return 2;
    }
    if requests {
        return runner::exit_code(interactive(&a, max_actions));
    }
    let print = |line: String| println!("{line}");
    // A run without --text only checks the connection: it builds no screen
    // backend at all (on Wayland that would open the screen-share dialog and
    // a PipeWire stream), so the fake ones stand in and no frame is sent.
    let result = if a.fake || a.text.is_none() {
        let backends = fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0;
        runner::run_with_output(CLIENT_NAME, &a, backends, RunHooks::fake(), print)
    } else {
        run_real(&a, print)
    };
    runner::exit_code(result)
}

/// The Linux backends for this session.
pub fn real_backends(mode: Mode, private: Option<&str>) -> Result<Real, String> {
    build_backends(mode, private, None)
}

fn build_backends(
    mode: Mode,
    private: Option<&str>,
    desktop: Option<portal::DesktopSelection>,
) -> Result<Real, String> {
    #[cfg(target_os = "linux")]
    {
        linux::build(mode, private, desktop)
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (mode, private, desktop);
        Err("the real Linux backends run on Linux only; use --fake here".into())
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use freefall_client_core::backend::{Accessibility, AxAction, Input};
    use freefall_client_core::privacy::{AxNode, ProcessProbe};
    use freefall_client_core::protocol::AxElement;

    use crate::display::{self, DisplayServer};
    use crate::proc::ProcProbe;
    use crate::target::{self, Candidate};

    /// How long `--private NAME` waits for the app to register on the AT-SPI
    /// bus after `DbusSource::connect` turned accessibility on, and how often
    /// it looks (see [`target::resolve_waiting`]).
    const REGISTER_WAIT: std::time::Duration = std::time::Duration::from_secs(5);
    const REGISTER_POLL: std::time::Duration = std::time::Duration::from_millis(250);

    fn atspi_candidates(src: &mut atspi_dbus::DbusSource, probe: &ProcProbe) -> Vec<Candidate> {
        src.app_names()
            .into_iter()
            .filter_map(|(pid, name)| {
                let start_time = probe.start_time(pid)?;
                let mut names = crate::proc::names(pid);
                names.push(name);
                Some(Candidate {
                    binding: TargetBinding { pid, start_time },
                    names,
                })
            })
            .collect()
    }

    fn selected_window(
        private: Option<&str>,
        mode: Mode,
        title: Option<String>,
        start: Option<String>,
    ) -> Result<Option<(TargetBinding, String)>, String> {
        if title.is_none() && start.is_none() {
            return Ok(None);
        }
        if mode == Mode::Drive {
            return Err("window selection cannot use global input".into());
        }
        let pid = private
            .and_then(|q| q.strip_prefix("pid:"))
            .and_then(|p| p.parse().ok())
            .ok_or("window selection requires --private pid:N")?;
        let title = title
            .filter(|t| !t.trim().is_empty())
            .ok_or("missing FREEFALL_WINDOW_TITLE")?;
        let start_time = start
            .and_then(|s| s.parse().ok())
            .ok_or("invalid FREEFALL_WINDOW_START")?;
        Ok(Some((TargetBinding { pid, start_time }, title)))
    }

    pub fn build(mode: Mode, private: Option<&str>, desktop: Option<portal::DesktopSelection>) -> Result<Real, String> {
        let env = |name| std::env::var_os(name).map(|v| v.into_string().unwrap_or_default());
        let selection = selected_window(
            private,
            mode,
            env("FREEFALL_WINDOW_TITLE"),
            env("FREEFALL_WINDOW_START"),
        )?;
        let server = display::detect(&|k| std::env::var(k).ok());
        let probe = ProcProbe;
        let (monitor, tx) = ChannelMonitor::new();
        // AT-SPI only in Private mode: full screen reads no app's tree, so it
        // neither connects to the accessibility bus nor turns it on.
        let mut atspi = match private {
            Some(_) => Some(
                atspi_dbus::DbusSource::connect()
                    .map_err(|err| format!("Private mode needs the AT-SPI bus (at-spi2-core): {err}"))?,
            ),
            None => None,
        };
        match server {
            DisplayServer::None => Err("no graphical session (DISPLAY or WAYLAND_DISPLAY is not set)".into()),
            DisplayServer::X11 => {
                let x = x11::X11::connect()?;
                let target = match (private, atspi.as_mut()) {
                    (Some(name), Some(a)) => Some(target::resolve_waiting(name, REGISTER_WAIT, REGISTER_POLL, || {
                        // Scoped runs need the accessibility tree even if X already sees the window.
                        let mut candidates = if selection.is_none() {
                            x.candidates(&probe)
                        } else {
                            Vec::new()
                        };
                        candidates.extend(atspi_candidates(a, &probe));
                        candidates
                    })?),
                    _ => None,
                };
                let ax = ax_backend(atspi, target, selection.as_ref())?;
                let mut capture = x11::X11Capture::new(x, target)?;
                if let Some(desktop) = desktop {
                    capture.select_region(desktop.region)?;
                }
                if let Some((_, title)) = selection {
                    capture.select_window(&title)?;
                }
                let input: Box<dyn Input> = if mode == Mode::Drive {
                    Box::new(x11::XTestInput::new(x11::X11::connect()?)?)
                } else {
                    Box::new(input::ElementsOnly)
                };
                let (monitor, monitor_error) = match x11::start_monitor(tx) {
                    Ok(()) => (Some(monitor), None),
                    Err(err) => (None, Some(err)),
                };
                Ok(Real {
                    backends: Backends {
                        capture: Box::new(capture),
                        ax,
                        input,
                        probe: Box::new(ProcProbe),
                    },
                    target,
                    monitor,
                    monitor_error,
                })
            }
            DisplayServer::Wayland => {
                let target = match (private, atspi.as_mut()) {
                    (Some(name), Some(a)) => Some(target::resolve_waiting(name, REGISTER_WAIT, REGISTER_POLL, || {
                        atspi_candidates(a, &probe)
                    })?),
                    _ => None,
                };
                let ax = ax_backend(atspi, target, selection.as_ref())?;
                let portal = portal_dbus::Portal::connect()?;
                let mut session = match desktop {
                    Some(selection) => portal.start_desktop(selection)?,
                    None => portal.start(target.is_some(), mode == Mode::Drive)?,
                };
                let frames = frame_source(session.fd.take().ok_or("no PipeWire remote")?, &session.stream)?;
                let session = std::rc::Rc::new(session);
                let capture = portal_dbus::PortalCapture::new(session.clone(), frames, target);
                let input: Box<dyn Input> = if mode == Mode::Drive {
                    Box::new(portal_dbus::RemoteInput::new(session))
                } else {
                    Box::new(input::ElementsOnly)
                };
                // No bound stop shortcut means no monitor: acting modes are refused.
                let (monitor, monitor_error) = match portal_dbus::start_shortcut_monitor(tx) {
                    Ok(()) => (Some(monitor), None),
                    Err(err) => (None, Some(err)),
                };
                Ok(Real {
                    backends: Backends {
                        capture: Box::new(capture),
                        ax,
                        input,
                        probe: Box::new(ProcProbe),
                    },
                    target,
                    monitor,
                    monitor_error,
                })
            }
        }
    }

    fn ax_backend(
        atspi: Option<atspi_dbus::DbusSource>,
        target: Option<TargetBinding>,
        selection: Option<&(TargetBinding, String)>,
    ) -> Result<Box<dyn Accessibility>, String> {
        let Some(src) = atspi else {
            return Ok(Box::new(NoAccessibility));
        };
        let mut ax = ax::AtspiAx::new(src, Box::new(ProcProbe));
        if let Some((expected, title)) = selection {
            if Some(*expected) != target {
                return Err("selected process has exited or changed".into());
            }
            ax.select_window(*expected, title)?;
        }
        Ok(Box::new(ax))
    }

    #[test]
    fn selection_requires_complete_process_and_window_identity() {
        let select = |private, title: &str, start: &str| {
            selected_window(private, Mode::Background, Some(title.into()), Some(start.into()))
        };
        assert!(select(None, "Doc", "7").is_err());
        assert!(select(Some("editor"), "Doc", "7").is_err());
        assert!(select(Some("pid:10"), "", "7").is_err());
        assert!(select(Some("pid:10"), "Doc", "bad").is_err());
        assert_eq!(
            select(Some("pid:10"), "Doc", "7").unwrap(),
            Some((TargetBinding { pid: 10, start_time: 7 }, "Doc".into()))
        );
        assert!(selected_window(None, Mode::Drive, None, None).unwrap().is_none());
    }

    /// Full screen: no target, so no app's tree is ever read.
    struct NoAccessibility;

    impl Accessibility for NoAccessibility {
        fn tree(&mut self, _t: TargetBinding, _r: [f64; 4], _f: [u32; 2]) -> Result<Vec<AxNode>, String> {
            Ok(Vec::new())
        }
        fn act(&mut self, _t: TargetBinding, _e: &AxElement, _a: &AxAction) -> Result<&'static str, String> {
            Err("no_target_app".into())
        }
    }

    #[cfg(feature = "pipewire")]
    fn frame_source(
        fd: zbus::zvariant::OwnedFd,
        stream: &crate::portal::Stream,
    ) -> Result<Box<dyn portal_dbus::FrameSource>, String> {
        Ok(Box::new(pw::PipeWireFrames::start(fd, stream)?))
    }

    #[cfg(not(feature = "pipewire"))]
    fn frame_source(
        _fd: zbus::zvariant::OwnedFd,
        _stream: &crate::portal::Stream,
    ) -> Result<Box<dyn portal_dbus::FrameSource>, String> {
        Err("this build has no PipeWire support (Wayland capture); rebuild with --features pipewire".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::protocol::platform_of;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn browser_hint_is_removed_before_filtering_late_replies() {
        let prefix = "\u{1f}browser\t";
        assert_eq!(visual_request(&format!("{prefix}go")), Some(("go", true)));
        assert_eq!(visual_request("browser\tgo"), Some(("browser\tgo", false)));
        assert_eq!(visual_request(prefix), None);
        for action in ["approve", "deny"] {
            let reply = format!("{action} {}", "a".repeat(32));
            assert_eq!(visual_request(&reply), None);
            assert_eq!(visual_request(&format!("{prefix}{reply}")), None);
        }
    }

    #[test]
    fn max_width_is_taken_out_before_the_shared_parser() {
        // public #1225: a slow local model answers with smaller screenshots.
        let (rest, width) = take_max_width(s(&["--mode", "guide", "--max-width", "1280", "--text", "hi"])).unwrap();
        assert_eq!(rest, s(&["--mode", "guide", "--text", "hi"]));
        assert_eq!(width, Some(1280));
        assert!(runner::parse_args(&rest).is_ok(), "the shared parser never sees it");
        let (rest, width) = take_max_width(s(&["--fake"])).unwrap();
        assert_eq!((rest, width), (s(&["--fake"]), None));
        // The last one wins, as for the shared flags.
        assert_eq!(
            take_max_width(s(&["--max-width", "800", "--max-width", "960"]))
                .unwrap()
                .1,
            Some(960)
        );
        for bad in [
            &["--max-width"][..],
            &["--max-width", "0"],
            &["--max-width", "100"],
            &["--max-width", "wide"],
        ] {
            assert!(take_max_width(s(bad)).is_err(), "{bad:?}");
        }
        assert!(MAX_WIDTH_USAGE.contains("--max-width"));
    }

    #[test]
    fn the_frame_width_defaults_to_1920_and_follows_the_flag() {
        assert_eq!(pixels::MAX_FRAME_WIDTH, 1920);
        let before = pixels::frame_width();
        pixels::set_frame_width(1280);
        let canvas = pixels::Canvas::black(1920, 1080);
        let fitted = canvas.fit_width(pixels::frame_width());
        assert_eq!((fitted.width, fitted.height), (960, 540), "a whole factor: 1920 / 2");
        pixels::set_frame_width(before);
    }

    #[test]
    fn client_name_reports_the_package_release() {
        let release = CLIENT_NAME.strip_prefix("freefall-linux/").unwrap();
        assert!(release.split('.').eq(env!("CARGO_PKG_VERSION").split('.').take(2)));
    }

    #[test]
    fn disclosure_platform_and_the_stop_monitor_rule() {
        let full = runner::parse_args(&["--fake".to_string()]).unwrap();
        assert!(disclosure(&full).contains("full screen") && disclosure(&full).contains("Esc twice"));
        let private = runner::parse_args(&["--private".to_string(), "gedit".to_string()]).unwrap();
        assert!(disclosure(&private).contains("only the windows of gedit"));
        assert_eq!(platform_of(CLIENT_NAME), Some("linux"));
        assert!(require_monitor(Mode::DryRun, None).is_ok());
        assert!(require_monitor(Mode::Drive, None).is_err());
        let (drive, _) = runner::parse_visual_args(&s(&["--mode", "drive"])).unwrap();
        for word in ["monitor", "pointer", "keyboard", "focused window"] {
            assert!(disclosure(&drive).contains(word));
        }
        assert!(require_monitor(Mode::Guide, None).is_ok());
        assert!(
            require_monitor(Mode::Background, None)
                .unwrap_err()
                .contains("stop the agent")
        );
        assert!(require_monitor(Mode::Background, Some(ChannelMonitor::new().0)).is_ok());
        // public #906: the portal's reason reaches the refusal.
        let why = require_monitor(Mode::Background, None).unwrap_err();
        let full = with_cause(why.clone(), Some("An app id is required".into()));
        assert!(
            full.starts_with(&why) && full.ends_with(": An app id is required"),
            "{full}"
        );
        assert_eq!(with_cause(why.clone(), None), why);
        let (m, tx) = ChannelMonitor::new();
        let mut poll = user_monitor(m);
        tx.send(monitor::Signal::Stop).unwrap();
        let events = poll();
        assert_eq!(events.len(), 2, "a stop reaches the session as Esc twice");
        assert!(poll().is_empty());
        #[cfg(not(target_os = "linux"))]
        assert!(real_backends(Mode::DryRun, None).err().unwrap().contains("Linux only"));
    }

    #[test]
    fn a_dry_run_without_a_stop_monitor_keeps_running() {
        use freefall_client_core::safety::Decision;
        use freefall_client_core::transport::{Transport, mem_pair};
        use freefall_client_core::{Client, ClientConfig};
        use std::time::Duration;

        // Wayland without GlobalShortcuts, or a cancelled bind dialog: no monitor.
        for mode in [Mode::DryRun, Mode::Guide] {
            let (client_end, mut brain) = mem_pair();
            let created = r#"{"type":"session.created","id":"e","session":"s_1","ts":1.0,"data":{"session":"s_1","brain":"freefall/0.2"}}"#;
            brain.send_text(created.into()).unwrap();
            let mut cfg = ClientConfig::new(CLIENT_NAME);
            cfg.mode = mode;
            let mut c = Client::new(cfg, client_end, fakes::backends(None).0);
            c.set_user_monitor(user_monitor(require_monitor(mode, None).unwrap()));
            c.start(Duration::from_secs(1)).unwrap();
            for frame in 1..=3 {
                assert_eq!(
                    c.poll_user().unwrap(),
                    Decision::Ignore,
                    "{} poll {frame}",
                    mode.as_str()
                );
                assert!(c.capture_once().unwrap(), "{} frame {frame} sent", mode.as_str());
            }
            assert!(!c.stopped());
        }
    }
}
