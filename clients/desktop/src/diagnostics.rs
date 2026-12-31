//! Optional, local-only action journal. Project selected fields explicitly:
//! envelopes, commands, replies, window titles and confirmation prompts may contain secrets.
use crate::{
    backend::{Engine, RunMode},
    debug_file,
    pointer::Point,
    screens::Region,
};
use freefall_client_core::{
    lines::{self, Line},
    plan::Mapping,
    protocol::{CommandResult, Envelope, FrameMeta, WireCommand},
};
use serde_json::{Value, json};
use std::{
    cell::{Cell, RefCell},
    rc::Rc,
    sync::mpsc::{self, SyncSender},
    thread,
    time::{Duration, Instant, SystemTime},
};

// The session worker is single-threaded. Only the file writer leaves this thread,
// using a bounded queue so a slow disk cannot delay input or the stop shortcut.
#[derive(Clone, Default)]
pub struct Journal(Option<Rc<Sink>>);

struct Sink {
    tx: SyncSender<Value>,
    dropped: Cell<u64>,
    number: Cell<u64>,
    request: RefCell<Option<Request>>,
    failed: Box<dyn Fn(String)>,
}

struct Request {
    session: String,
    number: u64,
    task: Option<u64>,
    start: Instant,
    last_seq: Option<u32>,
}

fn command_id(value: &str) -> Option<&str> {
    let digits = value.strip_prefix("c_").or_else(|| value.strip_prefix("skip_"))?;
    (!digits.is_empty() && digits.len() <= 32 && digits.bytes().all(|c| c.is_ascii_hexdigit())).then_some(value)
}

fn allowed<'a>(v: &'a Value, values: &[&str]) -> Option<&'a str> {
    v.as_str().filter(|s| values.contains(s))
}

fn fields(data: &Value, numeric: &[&str]) -> Value {
    Value::Object(
        numeric
            .iter()
            .filter_map(|&key| {
                data.get(key)
                    .filter(|v| v.is_number())
                    .map(|v| (key.to_owned(), v.clone()))
            })
            .collect(),
    )
}

fn write_entries(
    rx: mpsc::Receiver<Value>,
    mut append: impl FnMut(&Value) -> std::io::Result<()>,
    mut notify: impl FnMut(String),
) {
    let mut skipped = 0_u64;
    for mut entry in rx {
        // A failed append can be partial. Skip it and revalidate the path on the next entry.
        let dropped = entry["lost_before"].as_u64().unwrap_or_default();
        if skipped > 0 {
            entry["lost_before"] = json!(skipped + dropped);
        }
        match append(&entry) {
            Err(error) => {
                if skipped == 0 {
                    notify(format!("Scriere eșuată · {}", debug_file::describe(&error)));
                }
                skipped += 1 + dropped;
            }
            Ok(()) if skipped + dropped > 0 => {
                notify(format!("Scriere reluată · înregistrări pierdute {}", skipped + dropped));
                skipped = 0;
            }
            Ok(()) => {}
        }
    }
}

impl Journal {
    pub fn open(enabled: bool, failed: impl Fn(String) + Clone + Send + 'static) -> Self {
        if !enabled {
            return Self::default();
        }
        let (tx, rx) = mpsc::sync_channel(256);
        let notify = failed.clone();
        let writer = thread::Builder::new()
            .name("freefall-log".into())
            .spawn(move || write_entries(rx, debug_file::append, notify));
        if let Err(error) = writer {
            failed(format!("Pornire eșuată · {}", debug_file::describe(&error)));
            return Self::default();
        }
        Self::with_sink(tx, failed)
    }

    fn with_sink(tx: SyncSender<Value>, failed: impl Fn(String) + 'static) -> Self {
        Self(Some(Rc::new(Sink {
            tx,
            number: Cell::new(0),
            request: RefCell::default(),
            dropped: Cell::new(0),
            failed: Box::new(failed),
        })))
    }

    pub fn enabled(&self) -> bool {
        self.0.is_some()
    }

    pub fn begin(&self, session: &str, mode: RunMode, engine: Engine, limit: u8, region: Region, verify: bool) {
        let Some(sink) = &self.0 else { return };
        let Some(id) = session.strip_prefix("s_") else { return };
        if id.len() != 32 || !id.bytes().all(|c| c.is_ascii_hexdigit()) {
            return;
        }
        let number = sink.number.get() + 1;
        sink.number.set(number);
        *sink.request.borrow_mut() = Some(Request {
            session: session.to_owned(),
            number,
            task: None,
            start: Instant::now(),
            last_seq: None,
        });
        let mode = match mode {
            RunMode::Auto => "auto",
            RunMode::Debug => "debug",
            RunMode::Step => "step",
        };
        let engine = match engine {
            Engine::Freefall => "native",
            Engine::HermesAgent => "hermes",
        };
        self.record(
            "begin",
            json!({"mode":mode,"engine":engine,"limit":limit,"region":region,"verify":verify}),
        );
    }

    fn record(&self, event: &'static str, mut data: Value) {
        let Some(sink) = &self.0 else { return };
        let borrowed = sink.request.borrow();
        let Some(r) = borrowed.as_ref() else { return };
        data["event"] = json!(event);
        data["session_id"] = json!(r.session);
        data["request"] = json!(r.number);
        data["task_id"] = json!(r.task);
        if event == "trace" {
            data["latest_sent_seq"] = json!(r.last_seq);
        }
        data["elapsed_ms"] = json!(r.start.elapsed().as_millis());
        data["unix_ms"] = json!(
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis()
        );
        let dropped = sink.dropped.replace(0);
        if dropped > 0 {
            data["lost_before"] = json!(dropped);
        }
        if let Err(error) = sink.tx.try_send(data) {
            sink.dropped.set(dropped + 1);
            if dropped != 0 {
                return;
            }
            let message = match error {
                mpsc::TrySendError::Full(_) => "Coada de scriere este plină. Lipsesc înregistrări.",
                mpsc::TrySendError::Disconnected(_) => "Procesul de scriere s-a oprit.",
            };
            (sink.failed)(message.into());
        }
    }

    pub fn finish(&self, outcome: &'static str) {
        let Some(sink) = &self.0 else { return };
        let seq = sink.request.borrow().as_ref().and_then(|r| r.last_seq);
        self.record("end", json!({"outcome":outcome,"last_seq":seq}));
        sink.request.borrow_mut().take();
    }

    pub fn capture(&self, meta: &FrameMeta, sample: Option<(Duration, bool)>) {
        let Some(sink) = &self.0 else { return };
        if let Some(request) = sink.request.borrow_mut().as_mut() {
            request.last_seq = Some(meta.seq);
        }
        self.record("frame", json!({"seq":meta.seq,"width":meta.width,"height":meta.height,"display":meta.display,
            "captured":meta.captured,"sample_age_ms":sample.map(|(age,_)|age.as_millis()),"reused":sample.map(|(_,r)|r)}));
    }

    pub fn message(&self, envelope: &Envelope) {
        let Some(sink) = &self.0 else { return };
        let d = &envelope.data;
        {
            let mut active = sink.request.borrow_mut();
            let Some(r) = active.as_mut() else { return };
            if envelope.session.as_deref() != Some(r.session.as_str()) {
                return;
            }
            if let Some(id) = d["task_id"].as_u64() {
                if r.task.is_some_and(|task| task != id) {
                    return;
                }
                if envelope.kind == "task.updated" && d["state"] != "active" && r.task.is_none() {
                    return;
                }
                if matches!(envelope.kind.as_str(), "task.updated" | "visual.trace") {
                    r.task = Some(id);
                }
            }
        }
        let id = d["cmd_id"].as_str().and_then(command_id);
        match envelope.kind.as_str() {
            "task.updated" => {
                if let Some(state) = allowed(&d["state"], &["active", "done", "stopped"]) {
                    self.record("task", json!({"state":state}));
                }
            }
            "error" => {
                let code = allowed(
                    &d["code"],
                    &[
                        "task",
                        "instant",
                        "stopped",
                        "error",
                        "unverified",
                        "timeout",
                        "max_turns",
                        "stuck",
                        "bad_event",
                    ],
                )
                .unwrap_or("other");
                self.record("error", json!({"code":code}));
            }
            "clock.report" if id.is_some() => {
                let mut data = fields(d, &["obs", "net", "inf", "line", "disp", "app", "fb"]);
                data["cmd_id"] = json!(id);
                self.record("clock", data);
            }
            "visual.trace" if id.is_some() => {
                let Some(phase) = allowed(&d["phase"], &["proposed", "blocked", "observed"]) else {
                    return;
                };
                let mut data = fields(
                    d,
                    &[
                        "seq",
                        "ms",
                        "turn",
                        "display",
                        "width",
                        "height",
                        "after_seq",
                        "x",
                        "y",
                        "x2",
                        "y2",
                        "dx",
                        "dy",
                        "count",
                        "chars",
                    ],
                );
                data["cmd_id"] = json!(id);
                data["phase"] = json!(phase);
                data["verb"] = json!(
                    allowed(
                        &d["verb"],
                        &[
                            "move", "click", "double", "scroll", "drag", "press", "type", "inspect", "say", "done",
                            "wait"
                        ]
                    )
                    .unwrap_or("other")
                );
                data["source"] = json!(allowed(&d["source"], &["model", "keyboard", "instant"]));
                if let Some(matches) = d["literal_in_request"].as_bool() {
                    data["literal_in_request"] = json!(matches);
                }
                if let Some(reason) = allowed(
                    &d["reason"],
                    &[
                        "tail",
                        "navigation",
                        "unsupported",
                        "duplicate",
                        "opposite",
                        "invalid_text",
                        "limit",
                        "premature",
                        "stopped",
                        "denied",
                        "stale",
                        "withdrawn",
                    ],
                ) {
                    data["reason"] = json!(reason);
                }
                if let Some(button) = allowed(&d["button"], &["left", "right", "middle"]) {
                    data["button"] = json!(button);
                }
                self.record("trace", data);
            }
            _ => {}
        }
    }

    pub fn approval(&self, id: Option<&str>, granted: bool) {
        if self.enabled() {
            self.record("approval", json!({"cmd_id":id.and_then(command_id),"granted":granted}));
        }
    }

    pub fn verification(&self, matched: bool) {
        if self.enabled() {
            self.record("verification", json!({"matched":matched}));
        }
    }

    pub fn pointer(&self, cmd: &WireCommand, map: Mapping, points: &[Point], observations: &[Option<Point>], ok: bool) {
        if !self.enabled() {
            return;
        }
        let Some(id) = command_id(&cmd.cmd_id) else { return };
        self.record(
            "pointer",
            json!({"cmd_id":id,"seq":cmd.frame_seq.or(cmd.seq),"region":map.region,
            "frame_size":map.frame,"targets":points,"cursor":observations,"ok":ok}),
        );
    }

    /// Why the client withheld an input. Only a fixed code, since messages can name a window.
    pub fn blocked(&self, cmd_id: &str, message: &str) {
        if !self.enabled() {
            return;
        }
        let Some(id) = command_id(cmd_id) else { return };
        self.record("blocked", json!({"cmd_id":id,"reason":blocked_reason(message)}));
    }

    pub fn result(&self, cmd: &WireCommand, result: &CommandResult) {
        if !self.enabled() {
            return;
        }
        let Some(id) = command_id(&result.cmd_id) else { return };
        let error = result.error.as_deref().map(|message| match message {
            "visual action declined by the user" => "declined",
            "visual action stopped by the user" | "bad_command: interrupted by the user" => "interrupted",
            "no_frame_mapping" => "missing_mapping",
            "visual action requires a new request or a fresh frame" => "budget_or_stale",
            "visual action expired" => "expired",
            _ => "input_failed",
        });
        let mut data = json!({"cmd_id":id,"seq":cmd.frame_seq.or(cmd.seq),"at":result.at,"ok":result.ok,"error":error});
        // The acknowledged payload can differ from a proposal. Never infer
        // the final field contents or length from a successful input event.
        if result.ok
            && let Ok(Line::Type { text }) = lines::parse(&cmd.line)
        {
            data["input_chars"] = json!(text.chars().count());
        }
        self.record("result", data);
    }
}

fn blocked_reason(message: &str) -> &'static str {
    [
        ("prim-plan", "not_in_front"),
        ("s-au schimbat", "moved"),
        ("monitor", "monitor"),
        ("acoperi", "covered"),
        ("poziția în", "outside_window"),
    ]
    .iter()
    .find(|(part, _)| message.contains(part))
    .map_or("other", |(_, code)| code)
}

#[cfg(test)]
mod tests {
    #[test]
    fn blocked_input_is_logged_as_a_fixed_code() {
        for (message, code) in [
            ("Fereastra selectată nu mai este în prim-plan.", "not_in_front"),
            ("Poziția sau dimensiunile ferestrei s-au schimbat. Reia comanda.", "moved"),
            ("O altă fereastră poate acoperi poziția aleasă.", "covered"),
            ("Nu pot confirma poziția în fereastra aleasă.", "outside_window"),
            ("titlu privat", "other"),
        ] {
            assert_eq!(super::blocked_reason(message), code);
        }
    }

    use super::*;
    use crate::backend::RunMode;

    const SESSION: &str = "s_0123456789abcdef0123456789abcdef";
    const REGION: Region = [-1600., 0., 1600., 900.];

    fn message(kind: &str, data: Value) -> Envelope {
        serde_json::from_value(json!({"type":kind,"session":SESSION,"data":data})).unwrap()
    }

    fn image(seq: u32) -> FrameMeta {
        FrameMeta {
            seq,
            width: 800,
            height: 450,
            display: 1,
            scale: 0.5,
            changed_rect: None,
            region: None,
            windows: None,
            captured: Some(f64::from(seq)),
        }
    }

    #[test]
    fn disabled_and_idle_never_record() {
        let journal = Journal::open(false, |_| panic!("logging disabled"));
        assert!(!journal.enabled());
        assert!(RunMode::default() == RunMode::Auto);
        let (tx, rx) = mpsc::sync_channel(10);
        let journal = Journal::with_sink(tx, |_| panic!());
        journal.message(&message("task.updated", json!({"state":"active","task_id":1})));
        journal.capture(&image(1), None);
        journal.finish("disconnected");
        assert!(rx.try_recv().is_err());
    }

    #[test]
    fn proposal_landing_ack_new_frame_then_blocked_repeat_in_every_mode() {
        for (mode, label) in [
            (RunMode::Auto, "auto"),
            (RunMode::Debug, "debug"),
            (RunMode::Step, "step"),
        ] {
            let (tx, rx) = mpsc::sync_channel(32);
            let log = Journal::with_sink(tx, |_| panic!());
            log.begin(SESSION, mode, Engine::HermesAgent, 6, REGION, false);
            log.capture(&image(17), Some((Duration::from_millis(32), false)));
            log.message(&message(
                "task.updated",
                json!({"task_id":77,"title":"PRIVATE","state":"active"}),
            ));
            let id = "c_000000000001";
            let cmd: WireCommand = serde_json::from_value(json!({"cmd_id":id,"line":"PRIVATE","seq":17})).unwrap();
            let mut trace = json!({"phase":"proposed","seq":17,"cmd_id":id,"verb":"click","source":"model","x":400,"y":225,"ms":200,"turn":1,"keys":"PRIVATE"});
            trace["plan"] = json!(["PRIVATE"]);
            trace["goal"] = json!("PRIVATE");
            log.message(&message("visual.trace", trace.clone()));
            let map = Mapping {
                region: REGION,
                frame: [800, 450],
            };
            log.pointer(
                &cmd,
                map,
                &[[-799., 451.]],
                &[Some([0., 0.]), Some([-799., 451.])],
                true,
            );
            log.result(
                &cmd,
                &CommandResult {
                    cmd_id: id.into(),
                    at: 17.2,
                    ok: true,
                    observed: Some(json!({"private":"PRIVATE"})),
                    error: None,
                },
            );
            log.capture(&image(18), Some((Duration::from_millis(21), false)));
            trace["phase"] = json!("observed");
            trace["after_seq"] = json!(18);
            log.message(&message("visual.trace", trace));
            log.capture(&image(19), None);
            log.message(&message("visual.trace",json!({"phase":"blocked","cmd_id":"skip_abc","seq":18,"x":400,"y":225,"reason":"duplicate","verb":"click"})));
            log.message(&message("error", json!({"code":"unverified","message":"PRIVATE"})));
            log.message(&message(
                "task.updated",
                json!({"state":"stopped","task_id":77,"notes":["PRIVATE"]}),
            ));
            log.finish("failed");
            log.finish("interrupted");
            let entries: Vec<_> = rx.try_iter().collect();
            assert_eq!(entries.len(), 13);
            assert!(!format!("{entries:?}").contains("PRIVATE"));
            assert!(entries.iter().all(|v| v["session_id"] == SESSION && v["request"] == 1));
            assert!(entries[2..].iter().all(|v| v["task_id"] == 77));
            assert_eq!(entries[0]["mode"], label);
            assert_eq!(entries[1]["sample_age_ms"], 32);
            assert_eq!(entries[3]["x"], 400);
            assert_eq!(entries[4]["cursor"][1], json!([-799., 451.]));
            assert_eq!(entries[5]["ok"], true);
            assert_eq!(entries[7]["after_seq"], 18);
            assert_eq!(entries[9]["reason"], "duplicate");
            assert_eq!(entries[9]["latest_sent_seq"], 19);
            assert_eq!(entries[9]["seq"], 18);
            assert_eq!(entries.last().unwrap()["outcome"], "failed");
        }
    }

    #[test]
    fn requests_are_isolated_and_failures_never_include_untrusted_details() {
        let (tx, rx) = mpsc::sync_channel(32);
        let log = Journal::with_sink(tx, |_| panic!());
        for id in [42, 43] {
            log.begin(SESSION, RunMode::Auto, Engine::Freefall, 1, REGION, true);
            log.message(&message("task.updated", json!({"task_id":id,"state":"active"})));
            log.message(&message("task.updated", json!({"task_id":4,"state":"stopped"})));
            log.message(&message("visual.trace",json!({"cmd_id":"c_0001","seq":1,"phase":"proposed","verb":"type","chars":7,"text":"PRIVATE","x":"PRIVATE"})));
            log.message(&message("error", json!({"code":"PRIVATE","message":"PRIVATE"})));
            log.approval(Some("c_0001"), false);
            log.verification(false);
            log.finish("failed");
        }
        let rows: Vec<_> = rx.try_iter().collect();
        assert_eq!(rows.len(), 14);
        assert!(rows[8..].iter().all(|row| row["task_id"] == 43 && row["request"] == 2));
        assert_eq!(rows[2]["chars"], 7);
        assert!(!format!("{rows:?}").contains("PRIVATE"));
    }

    #[test]
    fn typing_logs_character_counts_only_for_acknowledged_input() {
        let (tx, rx) = mpsc::sync_channel(10);
        let log = Journal::with_sink(tx, |_| panic!());
        log.begin(SESSION, RunMode::Auto, Engine::HermesAgent, 6, REGION, false);
        let id = "c_000000000003";
        log.message(&message(
            "visual.trace",
            json!({
                "cmd_id":id, "seq":2, "phase":"blocked", "verb":"type", "chars":12,
                "literal_in_request":false, "reason":"invalid_text", "text":"450 430 Luca"
            }),
        ));
        let cmd: WireCommand = serde_json::from_value(json!({"cmd_id":id,"line":"type \"Ștef\"","seq":2})).unwrap();
        for ok in [false, true] {
            log.result(
                &cmd,
                &CommandResult {
                    cmd_id: id.into(),
                    at: 1.0,
                    ok,
                    observed: None,
                    error: None,
                },
            );
        }
        let rows: Vec<_> = rx.try_iter().collect();
        assert_eq!(rows[1]["chars"], 12);
        assert_eq!(rows[1]["reason"], "invalid_text");
        assert_eq!(rows[1]["literal_in_request"], false);
        assert!(rows[2].get("input_chars").is_none());
        assert_eq!(rows[3]["input_chars"], 4);
        assert!(!format!("{rows:?}").contains("Luca"));
        assert!(!format!("{rows:?}").contains("Ștef"));
    }

    #[test]
    fn write_errors_warn_once_and_do_not_disable_the_next_request() {
        let (tx, rx) = mpsc::sync_channel(8);
        let log = Journal::with_sink(tx, |_| panic!());
        for _ in 0..2 {
            log.begin(SESSION, RunMode::Auto, Engine::Freefall, 1, REGION, false);
            log.finish("done");
        }
        drop(log);
        let mut warnings = Vec::new();
        let mut written = Vec::new();
        write_entries(
            rx,
            |entry| {
                if entry["request"] == 1 {
                    return Err(std::io::ErrorKind::WouldBlock.into());
                }
                if entry["event"] == "begin" {
                    assert_eq!(entry["lost_before"], 2);
                }
                written.push(entry["event"].as_str().unwrap().to_owned());
                Ok(())
            },
            |msg| warnings.push(msg),
        );
        assert_eq!(warnings.len(), 2);
        assert!(warnings[0].contains("ocupat"));
        assert!(warnings[1].contains("reluată"));
        assert_eq!(written, ["begin", "end"]);
    }

    #[test]
    fn stalled_writer_only_warns_once() {
        let (tx, rx) = mpsc::sync_channel(1);
        let warnings = Rc::new(Cell::new(0));
        let copy = warnings.clone();
        let log = Journal::with_sink(tx, move |msg| {
            assert!(msg.contains("Coada"));
            copy.set(copy.get() + 1)
        });
        log.begin(SESSION, RunMode::Auto, Engine::Freefall, 1, REGION, false);
        log.capture(&image(1), None);
        log.finish("failed");
        assert_eq!(warnings.get(), 1);
        assert_eq!(rx.try_recv().unwrap()["event"], "begin");
        log.begin(SESSION, RunMode::Auto, Engine::Freefall, 1, REGION, false);
        assert_eq!(rx.try_recv().unwrap()["lost_before"], 2);
    }
}
