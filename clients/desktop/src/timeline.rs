use freefall_client_core::{
    lines::{self, Line},
    protocol::{Envelope, WireCommand},
};
use serde::Deserialize;
use std::collections::VecDeque;

#[derive(Debug, Deserialize)]
pub struct Step {
    pub cmd_id: String,
    pub seq: Option<u32>,
    #[serde(skip)]
    pub motion: Vec<crate::pointer::Sample>,
    pub verb: String,
    pub source: String,
    pub ms: u64,
    pub x: Option<f32>,
    pub y: Option<f32>,
    keys: Option<String>,
    chars: Option<usize>,
    pub reason: Option<String>,
    #[serde(skip)]
    pub text: Option<String>,
    #[serde(skip)]
    pub ok: Option<bool>,
    #[serde(skip)]
    pub request: usize,
}

impl Step {
    pub fn from_event(event: Envelope) -> Option<Self> {
        if event.kind != "visual.trace" {
            return None;
        }
        let step: Self = serde_json::from_value(event.data).ok()?;
        step.seq?;
        Some(step)
    }
    pub fn title(&self) -> &str {
        match self.verb.as_str() {
            "minimize" => "Minimizare",
            "switch" => "Schimbare fereastră",
            "click" => "Clic",
            "double" => "Dublu clic",
            "type" => "Scrie text",
            "press" => "Apasă taste",
            "scroll" => "Derulare",
            "done" => "Finalizare",
            "wait" => "Așteptare",
            "move" => "Mută cursorul",
            "drag" => "Trage",
            "say" => "Răspuns",
            v => v,
        }
    }
    pub fn detail(&self) -> String {
        if let Some(ref keys) = self.keys {
            return keys.to_uppercase();
        }
        if let Some(ref text) = self.text {
            return text.clone();
        }
        if let Some(chars) = self.chars {
            return format!("{chars} caractere");
        }
        if let Some((x, y)) = self.x.zip(self.y) {
            return format!("{x}, {y} px");
        }
        self.seq.map(|seq| format!("Cadrul #{seq}")).unwrap_or_default()
    }
    pub fn source_label(&self) -> &str {
        match self.source.as_str() {
            "kwin" => "KDE Plasma",
            "model" => "Model vizual",
            "keyboard" => "Tastatură",
            "instant" => "Comandă directă",
            _ => "Client",
        }
    }
    pub fn status(&self) -> &str {
        match self.reason.as_deref() {
            Some("duplicate") => "Repetiție blocată",
            Some("limit") => "Limită atinsă",
            Some("stale") => "Cadru expirat",
            Some("denied") => "Refuzată",
            Some("withdrawn") => "Retrasă",
            Some("unsupported") => "Incompatibilă",
            Some("navigation") => "Navigare blocată",
            Some("tail") => "Pas suplimentar ignorat",
            Some("premature") => "Finalizare prematură",
            Some("stopped") => "Oprită",
            Some(reason) => reason,
            None => match self.ok {
                Some(true) => "Executată",
                Some(false) => "Eșuată",
                None => "Propusă",
            },
        }
    }
}

pub fn typed(cmd: &WireCommand, reveal: bool) -> Option<String> {
    if reveal && let Ok(Line::Type { text }) = lines::parse(&cmd.line) {
        return Some(text);
    }
    None
}

#[derive(Default)]
pub struct Timeline {
    pub frames: VecDeque<(u32, Vec<u8>)>,
    pub steps: VecDeque<Step>,
    pub selected: Option<String>,
    pub request: usize,
    latest: Option<u32>,
}

impl Timeline {
    pub fn begin(&mut self) {
        self.request += 1;
        self.selected = None;
        self.latest = None;
    }
    pub fn window_action(&mut self, verb: &str, app: String) {
        self.begin();
        self.record(Step {
            cmd_id: format!("kwin_{}", self.request),
            seq: None,
            verb: verb.into(),
            source: "kwin".into(),
            ms: 0,
            x: None,
            y: None,
            chars: None,
            keys: None,
            reason: None,
            text: Some(app),
            ok: Some(true),
            request: self.request,
            motion: vec![],
        });
    }
    pub fn frame(&mut self, seq: u32, bytes: Vec<u8>) {
        self.latest = Some(seq);
        self.frames.push_back((seq, bytes));
        while self.frames.len() > 32 || self.frames.iter().map(|(_, b)| b.len()).sum::<usize>() > 48 * 1024 * 1024 {
            self.frames.pop_front();
        }
    }
    pub fn record(&mut self, mut step: Step) {
        step.request = self.request;
        if let Some(old) = self.steps.iter_mut().find(|s| s.cmd_id == step.cmd_id) {
            old.reason = step.reason;
        } else {
            self.steps.push_back(step);
            if self.steps.len() > 48
                && let Some(s) = self.steps.pop_front()
                && self.selected.as_ref() == Some(&s.cmd_id)
            {
                self.selected = None;
            }
        }
    }
    pub fn current(&self) -> Option<&Step> {
        if let Some(ref id) = self.selected {
            self.steps.iter().find(|s| &s.cmd_id == id)
        } else {
            self.steps.back().filter(|s| s.request == self.request)
        }
    }
    pub fn image(&self) -> Option<&(u32, Vec<u8>)> {
        if let Some(step) = self.current() {
            self.frames.iter().find(|(seq, _)| Some(*seq) == step.seq)
        } else {
            self.frames.back().filter(|(seq, _)| Some(*seq) == self.latest)
        }
    }
    pub fn navigate(&mut self, offset: isize) {
        let Some(s) = self.current() else { return };
        if let Some(idx) = self.steps.iter().position(|v| v.cmd_id == s.cmd_id)
            && let Some(other) = self.steps.get(idx.saturating_add_signed(offset))
        {
            self.selected = Some(other.cmd_id.clone())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn step(id: &str, seq: u32) -> Step {
        Step::from_event(serde_json::from_str(&format!(r#"{{"type":"visual.trace","data":{{"cmd_id":"{id}","source":"model","verb":"click","seq":{seq},"x":100,"y":44,"ms":200}}}}"#)).unwrap()).unwrap()
    }
    #[test]
    fn history_never_substitutes_a_newer_frame() {
        let mut t = Timeline::default();
        t.frame(1, vec![1]);
        t.record(step("a", 1));
        t.frame(2, vec![2]);
        t.record(step("b", 2));
        t.navigate(-1);
        assert_eq!(t.image().unwrap().1, [1]);
        for n in 3..35 {
            t.frame(n, vec![3]);
        }
        assert!(t.image().is_none());
    }
    #[test]
    fn new_request_does_not_show_the_previous_window() {
        let mut t = Timeline::default();
        t.frame(1, vec![1]);
        t.record(step("a", 1));
        t.begin();
        assert!(t.image().is_none());
        t.frame(2, vec![2]);
        assert_eq!(t.image().unwrap().0, 2);
    }
    #[test]
    fn refusal_updates_original_action() {
        let mut t = Timeline::default();
        t.record(step("a", 1));
        let mut denied = step("a", 1);
        denied.reason = Some("denied".into());
        t.record(denied);
        assert_eq!(t.steps.len(), 1);
        assert_eq!(t.current().unwrap().status(), "Refuzată");
    }
}
