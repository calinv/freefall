use freefall_client_core::{
    lines::{self, Line},
    protocol::{Envelope, WireCommand},
};
use serde::Deserialize;
use std::{collections::VecDeque, sync::Arc};

fn description(value: &serde_json::Value) -> Option<String> {
    let text = value.as_str()?;
    (!text.trim().is_empty() && text.chars().count() <= 160 && !text.chars().any(char::is_control))
        .then(|| text.trim().to_owned())
}

#[derive(Debug, Default, Deserialize)]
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
    pub goal: Option<String>,
    #[serde(skip)]
    plan: Option<Arc<[String]>>,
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
        // Invalid optional descriptions must never suppress an action or its refusal.
        let goal = description(&event.data["goal"]);
        let plan = event.data["plan"]
            .as_array()
            .filter(|items| (1..=12).contains(&items.len()))
            .and_then(|items| items.iter().map(description).collect::<Option<Vec<_>>>());
        let mut step: Self = serde_json::from_value(event.data).ok()?;
        step.goal = goal;
        step.plan = plan.map(Into::into);
        step.seq?;
        (step.verb != "snapshot").then_some(step)
    }
    pub fn is_input(&self) -> bool {
        matches!(
            self.verb.as_str(),
            "move" | "click" | "double" | "drag" | "scroll" | "type" | "press" | "el_press" | "el_type"
        )
    }
    pub fn title(&self) -> &str {
        match self.verb.as_str() {
            "snapshot" => "După acțiune",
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
        if self.verb == "snapshot" {
            return "Cadru primit";
        }
        match self.reason.as_deref() {
            Some("duplicate") => "Repetiție blocată",
            Some("opposite") => "Stare deja atinsă",
            Some("invalid_text") => "Argumente de tastare invalide",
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
            verb: verb.into(),
            source: "kwin".into(),
            text: Some(app),
            ok: Some(true),
            ..Step::default()
        });
    }
    pub fn finish(&mut self, seq: u32) {
        if self.latest != Some(seq) || self.frames.back().map(|f| f.0) != Some(seq) {
            return;
        }
        // A terminal "done" may already refer to the new frame. Compare with
        // the most recent executed input, even when history is pinned.
        let input = self
            .steps
            .iter()
            .rev()
            .find(|s| s.request == self.request && s.ok == Some(true) && s.reason.is_none() && s.is_input());
        if input.and_then(|s| s.seq).is_none_or(|n| n >= seq) {
            return;
        }
        self.record(Step {
            cmd_id: format!("snapshot_{}", self.request),
            seq: Some(seq),
            verb: "snapshot".into(),
            source: "client".into(),
            ..Step::default()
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
        // Share the initial proposal across the request, including snapshots.
        // This keeps it available even after its first action leaves history.
        if let Some(last) = self.steps.back().filter(|s| s.request == self.request) {
            if last.plan.is_some() {
                step.plan.clone_from(&last.plan);
            } else if step.plan.is_some() {
                for prior in self.steps.iter_mut().rev().take_while(|s| s.request == self.request) {
                    prior.plan.clone_from(&step.plan);
                }
            }
        }
        if let Some(old) = self
            .steps
            .iter_mut()
            .find(|s| s.cmd_id == step.cmd_id && s.request == self.request)
        {
            if step.goal.is_some() {
                old.goal = step.goal;
            }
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
    pub fn plan(&self) -> Option<(usize, &[String])> {
        let step = self.current()?;
        Some((step.request, step.plan.as_deref()?))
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

    #[test]
    fn plan_follows_request_and_goal_survives_refusal() {
        let mut t = Timeline::default();
        t.begin();
        let event = serde_json::from_value(serde_json::json!({
            "type":"visual.trace","data":{
                "cmd_id":"a","source":"model","verb":"click","seq":1,"ms":200,
                "plan":["Caută", "Alege"], "goal":"Deschide lista"
            }
        }))
        .unwrap();
        t.record(Step::from_event(event).unwrap());
        let mut blocked = step("a", 1);
        blocked.reason = Some("denied".into());
        t.record(blocked);
        assert_eq!(t.current().unwrap().goal.as_deref(), Some("Deschide lista"));
        assert_eq!(t.current().unwrap().status(), "Refuzată");
        let mut click = step("b", 1);
        click.ok = Some(true);
        t.record(click);
        t.frame(2, vec![]);
        t.finish(2);
        assert_eq!(t.current().unwrap().verb, "snapshot");
        assert!(t.current().unwrap().goal.is_none());
        assert_eq!(t.plan().unwrap().1, ["Caută", "Alege"]);
        t.begin();
        assert!(t.plan().is_none());
        t.record(step("c", 2));
        assert!(t.plan().is_none());
        t.navigate(-1);
        assert_eq!(t.plan().unwrap().0, 1);
        t.selected = None;
        assert!(t.plan().is_none());
    }

    #[test]
    fn malformed_descriptions_do_not_hide_actions() {
        for plan in [
            serde_json::json!(42),
            serde_json::json!([]),
            serde_json::json!(vec!["x"; 13]),
            serde_json::json!(["x\ny"]),
        ] {
            let event = serde_json::from_value(serde_json::json!({
                "type":"visual.trace","data":{
                    "cmd_id":"a","source":"model","verb":"click","seq":1,"ms":200,
                    "plan":plan,"goal":"ă".repeat(161)
                }
            }))
            .unwrap();
            let step = Step::from_event(event).unwrap();
            assert!(step.goal.is_none() && step.plan.is_none());
        }
    }

    fn clicked() -> Timeline {
        let mut t = Timeline::default();
        t.begin();
        t.frame(1, vec![1]);
        let mut click = step("a", 1);
        click.ok = Some(true);
        click.motion.push(crate::pointer::Sample {
            pixel: [100., 44.],
            observed: true,
        });
        t.record(click);
        t
    }

    #[test]
    fn follow_shows_clean_snapshot_and_preserves_input_for_navigation() {
        let mut t = clicked();
        t.frame(2, vec![2]);
        assert_eq!(t.image().unwrap().0, 1);
        t.finish(2);
        t.finish(2);
        assert_eq!(t.steps.len(), 2);
        assert!(t.selected.is_none());
        let snapshot = t.current().unwrap();
        assert_eq!(snapshot.title(), "După acțiune");
        assert_eq!(snapshot.status(), "Cadru primit");
        assert_eq!(snapshot.source, "client");
        assert_eq!((snapshot.x, snapshot.y, snapshot.ok), (None, None, None));
        assert!(snapshot.motion.is_empty());
        assert_eq!(t.image().unwrap().1, [2]);
        t.navigate(-1);
        assert_eq!(t.image().unwrap().1, [1]);
        assert_eq!(t.current().unwrap().motion[0].pixel, [100., 44.]);
        t.navigate(1);
        assert_eq!(t.current().unwrap().verb, "snapshot");
    }

    #[test]
    fn snapshot_after_done_respects_pinned_selection() {
        let mut t = clicked();
        t.selected = Some("a".into());
        t.frame(2, vec![2]);
        let mut done = step("b", 2);
        done.verb = "done".into();
        done.ok = Some(true);
        t.record(done);
        t.finish(2);
        assert_eq!(t.image().unwrap().0, 1);
        t.selected = None;
        assert_eq!(t.current().unwrap().verb, "snapshot");
        t.navigate(-1);
        assert_eq!(t.current().unwrap().verb, "done");
    }

    #[test]
    fn snapshot_requires_latest_frame_after_current_request_input() {
        let mut t = clicked();
        t.finish(1);
        t.frame(2, vec![]);
        t.frame(3, vec![]);
        t.finish(2);
        assert_eq!(t.steps.len(), 1);
        t.begin();
        t.frame(4, vec![]);
        t.finish(4);
        t.frame(5, vec![]);
        let mut failed = step("b", 4);
        failed.ok = Some(false);
        t.record(failed);
        t.finish(5);
        let mut done = step("c", 4);
        done.verb = "done".into();
        done.ok = Some(true);
        t.record(done);
        t.finish(5);
        assert_eq!(t.steps.len(), 3);
    }

    #[test]
    fn snapshots_share_history_limits() {
        let mut t = clicked();
        t.frame(2, vec![]);
        t.finish(2);
        t.navigate(0);
        for seq in 3..35 {
            t.frame(seq, vec![]);
        }
        assert!(t.image().is_none());
        for seq in 3..51 {
            t.record(step(&format!("c_{seq}"), seq));
        }
        assert_eq!(t.steps.len(), 48);
        assert!(t.selected.is_none());
    }

    #[test]
    fn snapshots_are_local_only() {
        let event = serde_json::from_str(
            r#"{"type":"visual.trace","data":{"cmd_id":"s","source":"client","verb":"snapshot","seq":2,"ms":0}}"#,
        )
        .unwrap();
        assert!(Step::from_event(event).is_none());
    }
}
