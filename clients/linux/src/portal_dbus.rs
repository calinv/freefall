//! Wayland backends over xdg-desktop-portal (Linux only): ScreenCast capture
//! (frames from PipeWire), RemoteDesktop input for drive mode, and the
//! GlobalShortcuts stop shortcut.
//!
//! Never run on real Linux by its author: cross-checked from macOS. Needs a
//! portal backend (GNOME, KDE, wlroots, Hyprland) and, for frames, the
//! `pipewire` feature.

use std::collections::HashMap;
use std::rc::Rc;
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Capture, Frame, Input};
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::{DisplayInfo, Mode};
use zbus::blocking::Connection;
use zbus::proxy::CacheProperties;
use zbus::zvariant::{ObjectPath, OwnedFd, OwnedObjectPath, OwnedValue, Value};

use crate::input::{self, Op};
use crate::keysyms;
use crate::monitor;
use crate::pixels::{self, Canvas, PixelFormat};
use crate::portal::{self, DESTINATION, OBJECT, Stream};

fn e<E: std::fmt::Display>(err: E) -> String {
    format!("portal: {err}")
}

type Options<'a> = HashMap<&'a str, Value<'a>>;

/// One portal session on the session bus (closed when dropped).
pub struct Portal {
    conn: Connection,
    tokens: u32,
}

/// A portal method call itself (not the user's answer) must not hang.
const CALL_TIMEOUT: Duration = Duration::from_secs(10);
/// How long a Response may take: the user may be looking at a picker.
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(120);

impl Portal {
    pub fn connect() -> Result<Portal, String> {
        let conn = zbus::blocking::connection::Builder::session()
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        Ok(Portal { conn, tokens: 0 })
    }

    // Must be the connection's first portal call. Older portals lack the
    // Registry, so report its error only if the stop shortcut also fails.
    fn register(&self, app_id: &str) -> Result<(), String> {
        self.conn
            .call_method(
                Some(DESTINATION),
                OBJECT,
                Some("org.freedesktop.host.portal.Registry"),
                "Register",
                &(app_id, Options::new()),
            )
            .map(|_| ())
            .map_err(e)
    }

    fn token(&mut self) -> String {
        self.tokens += 1;
        format!("freefall_{}_{}", std::process::id(), self.tokens)
    }

    /// Call a portal method that answers through a Request object, and wait
    /// for its Response (the user may be looking at a dialog).
    fn request<B>(
        &self,
        iface: &str,
        method: &str,
        token: &str,
        body: &B,
    ) -> Result<HashMap<String, OwnedValue>, String>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        let unique = self
            .conn
            .unique_name()
            .ok_or("no unique name on the session bus")?
            .to_string();
        let path = portal::request_path(&unique, token);
        let proxy = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy>::new(&self.conn)
            .destination(DESTINATION)
            .map_err(e)?
            .path(path)
            .map_err(e)?
            .interface("org.freedesktop.portal.Request")
            .map_err(e)?
            .cache_properties(CacheProperties::No)
            .build()
            .map_err(e)?;
        // Subscribe before the call so the Response can not be missed; wait
        // for it on a helper thread so a portal that never answers times out.
        let mut responses = proxy.receive_signal("Response").map_err(e)?;
        let (answer, answered) = std::sync::mpsc::channel();
        std::thread::Builder::new()
            .name("freefall-portal-response".into())
            .spawn(move || {
                let _ = answer.send(responses.next());
            })
            .map_err(|err| format!("portal thread: {err}"))?;
        self.conn
            .call_method(Some(DESTINATION), OBJECT, Some(iface), method, body)
            .map_err(e)?;
        let msg = match answered.recv_timeout(RESPONSE_TIMEOUT) {
            Ok(Some(msg)) => msg,
            Ok(None) => return Err("the portal went away".into()),
            Err(_) => {
                return Err(format!(
                    "the portal did not answer {method} within {} s",
                    RESPONSE_TIMEOUT.as_secs()
                ));
            }
        };
        let (code, results): (u32, HashMap<String, OwnedValue>) = msg.body().deserialize().map_err(e)?;
        portal::response(code)?;
        Ok(results)
    }

    fn session_handle(results: &HashMap<String, OwnedValue>) -> Result<OwnedObjectPath, String> {
        let v = results.get("session_handle").ok_or("no session handle")?;
        let s: String = match &**v {
            Value::Str(s) => s.to_string(),
            Value::ObjectPath(p) => p.to_string(),
            _ => return Err("bad session handle".into()),
        };
        OwnedObjectPath::try_from(s).map_err(e)
    }

    fn create_session(&mut self, iface: &str) -> Result<OwnedObjectPath, String> {
        let token = self.token();
        let session_token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        o.insert("session_handle_token", Value::from(session_token.as_str()));
        let r = self.request(iface, "CreateSession", &token, &(o,))?;
        Self::session_handle(&r)
    }

    /// Start a screencast (and, for drive mode, remote input in the same
    /// session). Shows the compositor's picker.
    pub fn start(self, private: bool, remote: bool) -> Result<PortalSession, String> {
        self.start_session(private, remote, None)
    }

    pub fn start_desktop(self, selection: portal::DesktopSelection) -> Result<PortalSession, String> {
        self.start_session(false, true, Some(selection))
    }

    fn start_session(
        mut self,
        private: bool,
        remote: bool,
        desktop: Option<portal::DesktopSelection>,
    ) -> Result<PortalSession, String> {
        const SC: &str = "org.freedesktop.portal.ScreenCast";
        const RD: &str = "org.freedesktop.portal.RemoteDesktop";
        // Screen sharing and shortcuts use different D-Bus connections.
        // Identify Freefall in both dialogs even when launched by a terminal.
        let _ = self.register(&monitor::app_id(std::env::var("FREEFALL_APP_ID").ok()));
        let session = self.create_session(if remote { RD } else { SC })?;
        let handle = ObjectPath::from(&session);
        if remote {
            let token = self.token();
            let mut o = Options::new();
            o.insert("handle_token", Value::from(token.as_str()));
            o.insert("types", Value::from(portal::DEVICE_KEYBOARD | portal::DEVICE_POINTER));
            self.request(RD, "SelectDevices", &token, &(&handle, o))?;
        }
        let token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        o.insert("types", Value::from(portal::source_type(private)));
        let multiple = desktop.is_some_and(|s| s.separate_outputs);
        o.insert("multiple", Value::from(multiple));
        // Desktop drive draws its own debug cursor. Keep text under the pointer readable.
        let cursor = if desktop.is_some() {
            portal::CURSOR_HIDDEN
        } else {
            portal::CURSOR_EMBEDDED
        };
        o.insert("cursor_mode", Value::from(cursor));
        if self.request(SC, "SelectSources", &token, &(&handle, o)).is_err() {
            // Retry without the option (the portal defaults to a hidden cursor).
            let token = self.token();
            let mut o = Options::new();
            o.insert("handle_token", Value::from(token.as_str()));
            o.insert("types", Value::from(portal::source_type(private)));
            o.insert("multiple", Value::from(multiple));
            self.request(SC, "SelectSources", &token, &(&handle, o))?;
        }
        let token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        let results = self.request(if remote { RD } else { SC }, "Start", &token, &(&handle, "", o))?;
        let streams = results
            .get("streams")
            .map(|v| parse_streams(v, desktop.is_some()))
            .unwrap_or_default();
        let stream = if let Some(selection) = desktop {
            let selected = selection.select_stream(&streams).inspect_err(|_| {
                let sources: Vec<_> = streams.iter().map(|s| (s.position, s.size, s.source_type)).collect();
                eprintln!("desktop · requested {selection:?} · KDE (position, size, type) {sources:?}");
            })?;
            eprintln!(
                "desktop · KDE · {} source(s) · selected {:?} {:?}",
                streams.len(),
                selected.position,
                selected.size
            );
            selected
        } else {
            streams.into_iter().next().ok_or("the portal started no stream")?
        };
        if remote {
            let required = portal::DEVICE_KEYBOARD | portal::DEVICE_POINTER;
            let devices = results
                .get("devices")
                .and_then(|v| u32::try_from(v).ok())
                .unwrap_or_default();
            if devices & required != required {
                return Err("RemoteDesktop requires both keyboard and pointer access".into());
            }
            if !private && stream.source_type.is_some_and(|t| t != portal::SOURCE_MONITOR) {
                return Err("visual control requires a monitor source".into());
            }
        }
        if private && stream.source_type.is_some_and(|t| t != portal::SOURCE_WINDOW) {
            return Err("Private mode needs a window, and a whole screen was picked".into());
        }
        let fd: OwnedFd = self
            .conn
            .call_method(
                Some(DESTINATION),
                OBJECT,
                Some(SC),
                "OpenPipeWireRemote",
                &(&handle, Options::new()),
            )
            .map_err(e)?
            .body()
            .deserialize()
            .map_err(e)?;
        Ok(PortalSession {
            conn: self.conn,
            handle: session,
            stream,
            fd: Some(fd),
        })
    }
}

fn parse_streams(v: &Value, desktop: bool) -> Vec<Stream> {
    let v = if let Value::Value(inner) = v { &**inner } else { v };
    let Value::Array(items) = v else { return Vec::new() };
    let mut out = Vec::new();
    for item in items.iter() {
        let item = if let Value::Value(inner) = item { &**inner } else { item };
        let Value::Structure(s) = item else { continue };
        let (Some(Value::U32(node)), Some(Value::Dict(props))) = (s.fields().first(), s.fields().get(1)) else {
            continue;
        };
        let mut stream = Stream {
            node: *node,
            ..Default::default()
        };
        for (k, val) in props.iter() {
            let val = if let Value::Value(inner) = val { &**inner } else { val };
            let pair = |v: &Value| match v {
                Value::Structure(p) => match p.fields() {
                    [Value::I32(a), Value::I32(b)] => Some([*a, *b]),
                    _ => None,
                },
                _ => None,
            };
            match (k, val) {
                (Value::Str(k), v) if k.as_str() == "position" => {
                    stream.position = pair(v);
                    if desktop && stream.position.is_none() {
                        return Vec::new();
                    }
                }
                (Value::Str(k), v) if k.as_str() == "size" => stream.size = pair(v),
                (Value::Str(k), Value::U32(t)) if k.as_str() == "source_type" => stream.source_type = Some(*t),
                (Value::Str(k), _) if desktop && k.as_str() == "source_type" => return Vec::new(),
                (Value::Str(k), Value::U64(n)) if k.as_str() == "pipewire-serial" => stream.serial = Some(*n),
                _ => {}
            }
        }
        out.push(stream);
    }
    if desktop && out.len() != items.len() {
        return Vec::new();
    }
    out
}

/// BindShortcuts results: `shortcuts` is `a(sa{sv})`; each id with its
/// `trigger_description` (empty when the compositor gives none).
fn parse_shortcuts(v: &Value) -> Vec<(String, String)> {
    let v = if let Value::Value(inner) = v { &**inner } else { v };
    let Value::Array(items) = v else { return Vec::new() };
    let mut out = Vec::new();
    for item in items.iter() {
        let item = if let Value::Value(inner) = item { &**inner } else { item };
        let Value::Structure(s) = item else { continue };
        let (Some(Value::Str(id)), Some(Value::Dict(props))) = (s.fields().first(), s.fields().get(1)) else {
            continue;
        };
        let mut trigger = String::new();
        for (k, val) in props.iter() {
            let val = if let Value::Value(inner) = val { &**inner } else { val };
            if let (Value::Str(k), Value::Str(t)) = (k, val)
                && k.as_str() == "trigger_description"
            {
                trigger = t.to_string();
            }
        }
        out.push((id.to_string(), trigger));
    }
    out
}

/// A started screencast (and remote desktop) session.
pub struct PortalSession {
    conn: Connection,
    handle: OwnedObjectPath,
    pub stream: Stream,
    /// The PipeWire remote; taken by the frame source.
    pub fd: Option<OwnedFd>,
}

impl PortalSession {
    fn notify<B>(&self, method: &str, body: &B) -> Result<(), String>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        self.conn
            .call_method(
                Some(DESTINATION),
                OBJECT,
                Some("org.freedesktop.portal.RemoteDesktop"),
                method,
                body,
            )
            .map(|_| ())
            .map_err(e)
    }
}

impl Drop for PortalSession {
    fn drop(&mut self) {
        let _ = self.conn.call_method(
            Some(DESTINATION),
            &self.handle,
            Some("org.freedesktop.portal.Session"),
            "Close",
            &(),
        );
    }
}

// ------------------------------------------------------------------ frames

/// The newest frame PipeWire delivered.
#[derive(Debug, Clone)]
pub struct RawFrame {
    pub sampled_at: Instant,
    pub width: u32,
    pub height: u32,
    pub stride: usize,
    pub format: PixelFormat,
    pub data: Vec<u8>,
}

pub trait FrameSource {
    fn latest(&self) -> Option<RawFrame>;
}

/// Capture over a portal stream.
pub struct PortalCapture {
    session: Rc<PortalSession>,
    frames: Box<dyn FrameSource>,
    last_sample_time: Option<Instant>,
    /// Private mode: the app instance the user picked the window for.
    target: Option<TargetBinding>,
}

impl PortalCapture {
    pub fn new(session: Rc<PortalSession>, frames: Box<dyn FrameSource>, target: Option<TargetBinding>) -> Self {
        PortalCapture {
            session,
            frames,
            last_sample_time: None,
            target,
        }
    }

    fn frame_size(&self) -> Option<[u32; 2]> {
        self.frames.latest().map(|f| [f.width, f.height])
    }

    fn bounds(&self, size: Option<[u32; 2]>) -> Option<[f64; 4]> {
        let b = self.session.stream.bounds(size)?;
        // A window stream is its own display: origin at 0,0.
        Some(if self.target.is_some() {
            [0.0, 0.0, b[2], b[3]]
        } else {
            b
        })
    }
}

impl Capture for PortalCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        let size = self.frame_size();
        let Some(b) = self.bounds(size) else { return Vec::new() };
        let scale = size.map(|f| f[0] as f64 / b[2]).unwrap_or(1.0);
        vec![DisplayInfo {
            id: 1,
            width_pt: b[2],
            height_pt: b[3],
            scale,
            origin: [b[0], b[1]],
        }]
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == 1).then(|| self.bounds(self.frame_size())).flatten()
    }

    fn windows(&self) -> Vec<WindowInfo> {
        match self.target {
            Some(t) => portal::private_window(&self.session.stream, t, self.frame_size()),
            None => Vec::new(),
        }
    }

    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let f = self.frames.latest().ok_or("no frame from the compositor yet")?;
        let bounds = self.bounds(Some([f.width, f.height])).ok_or("unknown stream size")?;
        let rgb = pixels::to_rgb(&f.data, f.width, f.height, f.stride, f.format)?;
        let full = Canvas {
            width: f.width,
            height: f.height,
            rgb,
        };
        // The plan's region in buffer pixels (HiDPI buffers are larger than points).
        let region = [
            plan.region[0] - bounds[0],
            plan.region[1] - bounds[1],
            plan.region[2],
            plan.region[3],
        ];
        let r = pixels::to_canvas(region, [0.0, 0.0, bounds[2], bounds[3]], [f.width, f.height]);
        let mut canvas = Canvas::black(r[2].max(1) as u32, r[3].max(1) as u32);
        canvas.paste(&full.rgb, full.width, full.height, -r[0], -r[1], [0, 0, r[2], r[3]]);
        let owner = match (plan.keep.is_some(), self.target) {
            (false, _) => None,
            // The compositor streams only the picked window.
            (true, Some(t)) if self.session.stream.source_type == Some(portal::SOURCE_WINDOW) => Some(t),
            (true, _) => return Err("Private mode without a window stream".into()),
        };
        let canvas = canvas.fit_width(pixels::frame_width());
        let frame = Frame {
            jpeg: canvas.jpeg(pixels::JPEG_QUALITY)?,
            width: canvas.width,
            height: canvas.height,
            owner,
        };
        self.last_sample_time = Some(f.sampled_at);
        Ok(frame)
    }

    fn last_sample_time(&self) -> Option<Instant> {
        self.last_sample_time
    }
}

// ------------------------------------------------------------------ drive-mode input

/// RemoteDesktop portal input for drive mode (the user allowed it in the
/// compositor's dialog).
pub struct RemoteInput {
    session: Rc<PortalSession>,
}

impl RemoteInput {
    pub fn new(session: Rc<PortalSession>) -> Self {
        RemoteInput { session }
    }
}

impl Input for RemoteInput {
    fn name(&self) -> &'static str {
        "portal-remote-desktop"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return input::ElementsOnly.post(events, mode, target);
        }
        let s = &self.session;
        let handle = ObjectPath::from(&s.handle);
        let origin = s.stream.position.unwrap_or([0, 0]);
        for op in input::ops(events)? {
            match op {
                Op::Motion { x, y } => s.notify(
                    "NotifyPointerMotionAbsolute",
                    &(
                        &handle,
                        Options::new(),
                        s.stream.node,
                        x - origin[0] as f64,
                        y - origin[1] as f64,
                    ),
                )?,
                Op::Button { button, press } => s.notify(
                    "NotifyPointerButton",
                    &(&handle, Options::new(), keysyms::evdev_button(button), press as u32),
                )?,
                Op::Scroll { x_button, count } => {
                    let axis: u32 = if x_button >= 6 { 1 } else { 0 };
                    let steps = if x_button == 4 || x_button == 6 {
                        -(count as i32)
                    } else {
                        count as i32
                    };
                    s.notify("NotifyPointerAxisDiscrete", &(&handle, Options::new(), axis, steps))?
                }
                Op::Key { keysym, press } => s.notify(
                    "NotifyKeyboardKeysym",
                    &(&handle, Options::new(), keysym as i32, press as u32),
                )?,
                Op::Sleep { ms } => std::thread::sleep(std::time::Duration::from_millis(ms)),
            }
        }
        Ok("hid-events")
    }
}

// ------------------------------------------------------------------ stop shortcut

/// Bind the stop shortcut through the GlobalShortcuts portal and report its
/// activations from a thread. Fails when the portal backend lacks it.
pub fn start_shortcut_monitor(tx: Sender<monitor::Signal>) -> Result<(), String> {
    const GS: &str = "org.freedesktop.portal.GlobalShortcuts";
    let mut p = Portal::connect()?;
    // GNOME requires a registered host app for GlobalShortcuts (#906).
    let app_id = monitor::app_id(std::env::var("FREEFALL_APP_ID").ok());
    let registered = p.register(&app_id);
    let session = p.create_session(GS)?;
    let token = p.token();
    let mut o = Options::new();
    o.insert("handle_token", Value::from(token.as_str()));
    let mut props: HashMap<&str, Value> = HashMap::new();
    props.insert("description", Value::from("Stop Freefall (everything it is doing)"));
    props.insert("preferred_trigger", Value::from(monitor::STOP_SHORTCUT_TRIGGER));
    let shortcuts = vec![(monitor::STOP_SHORTCUT_ID, props)];
    let results = p
        .request(
            GS,
            "BindShortcuts",
            &token,
            &(ObjectPath::from(&session), shortcuts, "", o),
        )
        .map_err(|err| monitor::bind_error(err, &app_id, &registered))?;
    // Only a shortcut the compositor bound to real keys can stop the agent.
    let bound = results.get("shortcuts").map(|v| parse_shortcuts(v)).unwrap_or_default();
    let trigger = monitor::bound_trigger(&bound).map_err(|err| monitor::bind_error(err, &app_id, &registered))?;
    let proxy = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy>::new(&p.conn)
        .destination(DESTINATION)
        .map_err(e)?
        .path(OBJECT)
        .map_err(e)?
        .interface(GS)
        .map_err(e)?
        .cache_properties(CacheProperties::No)
        .build()
        .map_err(e)?;
    let activated = proxy.receive_signal("Activated").map_err(e)?;
    std::thread::Builder::new()
        .name("freefall-stop-shortcut".into())
        .spawn(move || {
            let _keep = (p, session.clone());
            for msg in activated {
                let Ok((handle, id, _ts, _o)) = msg
                    .body()
                    .deserialize::<(OwnedObjectPath, String, u64, HashMap<String, OwnedValue>)>()
                else {
                    continue;
                };
                if handle != session {
                    continue;
                }
                if let Some(ev) = monitor::shortcut_activated(&id)
                    && tx.send(ev).is_err()
                {
                    return;
                }
            }
        })
        .map_err(|err| format!("shortcut thread: {err}"))?;
    eprintln!("Stop Freefall · {trigger}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shortcut_response_uses_the_keys_reported_by_the_portal() {
        let response = |trigger| {
            let props = HashMap::from([
                ("description", Value::from("Stop Freefall")),
                ("trigger_description", Value::from(trigger)),
            ]);
            parse_shortcuts(&Value::Value(Box::new(Value::from(vec![(
                monitor::STOP_SHORTCUT_ID,
                props,
            )]))))
        };
        assert_eq!(
            monitor::bound_trigger(&response("Alt+Shift+F8")).unwrap(),
            "Alt+Shift+F8"
        );
        assert!(monitor::bound_trigger(&response("")).is_err());
    }

    fn streams(props: HashMap<&'static str, Value<'static>>) -> Vec<Stream> {
        parse_streams(&Value::Value(Box::new(Value::from(vec![(99u32, props)]))), false)
    }

    #[test]
    fn kde_returns_one_node_per_output_for_a_single_monitor_request() {
        let props = |x: i32, w: i32, h: i32| {
            HashMap::from([
                ("source_type", Value::from(portal::SOURCE_MONITOR)),
                ("position", Value::from((x, 0i32))),
                ("size", Value::from((w, h))),
            ])
        };
        let response = Value::Value(Box::new(Value::from(vec![
            (63u32, props(0, 2048, 1280)),
            (24u32, props(2048, 1920, 1080)),
        ])));
        let outputs = parse_streams(&response, true);
        assert_eq!(outputs.len(), 2);
        let selection = portal::DesktopSelection {
            region: [2048., 0., 1920., 1080.],
            separate_outputs: true,
        };
        let chosen = selection.select_stream(&outputs).unwrap();
        assert_eq!(chosen.node, 24);
        assert_eq!(chosen.position, Some([2048, 0]));
    }

    #[test]
    fn desktop_picker_rejects_malformed_optional_metadata() {
        for key in ["position", "source_type"] {
            let props = HashMap::from([(key, Value::from("invalid"))]);
            let result = Value::from(vec![(99u32, props)]);
            assert!(parse_streams(&result, true).is_empty());
            assert_eq!(parse_streams(&result, false).len(), 1);
        }
    }

    #[test]
    fn a_stream_keeps_its_pipewire_serial() {
        let props = HashMap::from([
            ("source_type", Value::from(portal::SOURCE_MONITOR)),
            ("pipewire-serial", Value::from(4242u64)),
        ]);
        let want = Stream {
            node: 99,
            source_type: Some(portal::SOURCE_MONITOR),
            serial: Some(4242),
            ..Default::default()
        };
        assert_eq!(streams(props), vec![want]);
    }

    #[test]
    fn a_stream_without_a_serial_still_parses() {
        let props = HashMap::from([("size", Value::from((1920i32, 1080i32)))]);
        let want = Stream {
            node: 99,
            size: Some([1920, 1080]),
            ..Default::default()
        };
        assert_eq!(streams(props), vec![want]);
    }
}
