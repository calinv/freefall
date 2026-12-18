//! The core's `Accessibility` over AT-SPI: read the bound target's tree, and
//! act on its elements without the pointer (Action, Component.GrabFocus,
//! EditableText). Generic over the D-Bus seam so it is tested on any OS.

use freefall_client_core::backend::{Accessibility, AxAction};
use freefall_client_core::privacy::{AxNode, ProcessProbe, TargetBinding};
use freefall_client_core::protocol::AxElement;

use crate::atspi::{self, Listed, PRESS_ACTIONS, Source};

pub struct AtspiAx<S: Source> {
    pub src: S,
    probe: Box<dyn ProcessProbe>,
    /// Objects behind the last tree read (the session re-reads right before acting).
    listed: Vec<Listed>,
    last_target: Option<TargetBinding>,
    window: Option<atspi::ObjRef>,
}

impl<S: Source> AtspiAx<S> {
    pub fn select_window(&mut self, target: TargetBinding, title: &str) -> Result<(), String> {
        self.window = Some(atspi::select_window(&mut self.src, target, self.probe.as_ref(), title)?);
        self.last_target = None;
        Ok(())
    }

    pub fn new(src: S, probe: Box<dyn ProcessProbe>) -> Self {
        AtspiAx {
            src,
            probe,
            listed: Vec::new(),
            last_target: None,
            window: None,
        }
    }
}

impl<S: Source> Accessibility for AtspiAx<S> {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.last_target = None;
        let (roots, listed) = atspi::read_scoped_tree(
            &mut self.src,
            target,
            self.probe.as_ref(),
            region,
            frame,
            self.window.as_ref(),
        )?;
        self.listed = listed;
        self.last_target = Some(target);
        Ok(roots)
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        if self.last_target != Some(target) || self.probe.start_time(target.pid) != Some(target.start_time) {
            return Err("stale_target".into());
        }
        let rect = [element.x, element.y, element.w, element.h];
        let found = atspi::find(
            &self.listed,
            &element.role,
            element.title.as_ref(),
            element.label.as_ref(),
            rect,
        )
        .ok_or("stale_target")?
        .obj
        .clone();
        match action {
            AxAction::Press => self.src.do_action(&found, &PRESS_ACTIONS).map(|_| "ax-press"),
            AxAction::Focus => self.src.grab_focus(&found).map(|_| "ax-focus"),
            AxAction::Insert(text) => self.src.insert_text(&found, text).map(|_| "ax-insert"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::atspi::tests::{Alive, FakeBus, obj};
    use freefall_client_core::privacy::element_table;
    use std::collections::HashMap;

    #[test]
    fn window_selection_pins_one_tree_even_after_rename_and_refuses_replacement() {
        let target = TargetBinding { pid: 10, start_time: 7 };
        let mut bus = FakeBus::fixture();
        let root = obj(":1.5", "/org/a11y/atspi/accessible/root");
        let first = obj(":1.5", "/w");
        let second = obj(":1.5", "/second");
        let secret = obj(":1.5", "/sibling-text");
        bus.nodes.get_mut(&root).unwrap().1.push(second.clone());
        bus.add(
            second.clone(),
            "frame",
            23,
            "Freefall Fixture",
            [100, 100, 400, 300],
            vec![secret.clone()],
            None,
        );
        bus.add(
            secret.clone(),
            "text",
            61,
            "Private",
            [110, 110, 200, 24],
            vec![],
            Some("sibling text"),
        );
        let mut ax = AtspiAx::new(bus, Box::new(Alive(HashMap::from([(10, 7)]))));
        assert!(ax.select_window(target, "Freefall Fixture").is_err());
        assert!(ax.select_window(target, "Missing").is_err());
        ax.src.nodes.get_mut(&second).unwrap().0.name = "Sibling".into();
        assert!(
            ax.select_window(TargetBinding { pid: 10, start_time: 8 }, "Freefall Fixture")
                .is_err()
        );
        ax.select_window(target, "Freefall Fixture").unwrap();

        ax.src.nodes.get_mut(&first).unwrap().0.name = "Renamed".into();
        ax.src.nodes.get_mut(&second).unwrap().0.name = "Freefall Fixture".into();
        let region = [100.0, 100.0, 400.0, 300.0];
        let roots = ax.tree(target, region, [400, 300]).unwrap();
        assert_eq!(roots.len(), 1);
        assert_eq!(roots[0].title.as_deref(), Some("Renamed"));
        assert!(!ax.src.info_reads.contains(&secret));
        assert!(!ax.src.text_reads.contains(&secret));
        let (table, _) = element_table(&roots, target, [400, 300]);
        let go = table.iter().find(|e| e.title.as_deref() == Some("Go")).unwrap();
        assert_eq!(ax.act(target, go, &AxAction::Press), Ok("ax-press"));
        let mut sibling = table
            .iter()
            .find(|e| e.title.as_deref() == Some("Name"))
            .unwrap()
            .clone();
        sibling.title = Some("Private".into());
        assert!(ax.act(target, &sibling, &AxAction::Focus).is_err());

        ax.src.nodes.get_mut(&root).unwrap().1.retain(|o| o != &first);
        assert!(ax.tree(target, region, [400, 300]).is_err());
        assert!(ax.act(target, go, &AxAction::Press).is_err());
        assert_eq!(ax.src.acted, vec![("press".into(), obj(":1.5", "/go"))]);
    }

    #[test]
    fn acts_on_the_listed_object_and_refuses_stale_ones() {
        let target = TargetBinding { pid: 10, start_time: 7 };
        let mut ax = AtspiAx::new(FakeBus::fixture(), Box::new(Alive(HashMap::from([(10, 7)]))));
        let region = [100.0, 100.0, 400.0, 300.0];
        let roots = ax.tree(target, region, [400, 300]).unwrap();
        let (table, _) = element_table(&roots, target, [400, 300]);
        let go = table.iter().find(|e| e.title.as_deref() == Some("Go")).unwrap().clone();
        let name = table
            .iter()
            .find(|e| e.title.as_deref() == Some("Name"))
            .unwrap()
            .clone();
        assert_eq!(ax.act(target, &go, &AxAction::Press), Ok("ax-press"));
        assert_eq!(ax.act(target, &name, &AxAction::Focus), Ok("ax-focus"));
        assert_eq!(ax.act(target, &name, &AxAction::Insert("hi".into())), Ok("ax-insert"));
        assert_eq!(
            ax.src.acted,
            vec![
                ("press".into(), obj(":1.5", "/go")),
                ("focus".into(), obj(":1.5", "/name")),
                ("insert hi".into(), obj(":1.5", "/name"))
            ]
        );
        let mut moved = go.clone();
        moved.x += 5;
        assert_eq!(ax.act(target, &moved, &AxAction::Press), Err("stale_target".into()));
        let other = TargetBinding { pid: 20, start_time: 9 };
        assert_eq!(ax.act(other, &go, &AxAction::Press), Err("stale_target".into()));
        // A password field is never in the table, so it can not be typed into.
        let pw = AxElement {
            role: "field".into(),
            title: Some("Password".into()),
            x: 10,
            y: 40,
            w: 200,
            h: 24,
            ..Default::default()
        };
        assert_eq!(
            ax.act(target, &pw, &AxAction::Insert("x".into())),
            Err("stale_target".into())
        );
    }
}
