//! The core's `Accessibility` over AT-SPI: read the bound target's tree, and
//! act on its elements without the pointer (Action, Component.GrabFocus,
//! EditableText). Generic over the D-Bus seam so it is tested on any OS.

use freefall_client_core::backend::{Accessibility, AxAction};
use freefall_client_core::privacy::{AxNode, ProcessProbe, TargetBinding, element_table};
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
    /// Return the logical desktop centre of an exact visible match. This
    /// independent read leaves the session's selection and action table intact.
    pub fn verify_window_text(
        &mut self,
        target: TargetBinding,
        title: &str,
        window: [f64; 4],
        shared: [f64; 4],
        expected: &str,
    ) -> Result<Option<[f64; 2]>, String> {
        let valid = |r: [f64; 4]| r.into_iter().all(f64::is_finite) && r[2] > 0.0 && r[3] > 0.0;
        if title.trim().is_empty()
            || expected.trim().is_empty()
            || expected.chars().count() > 160
            || !valid(window)
            || !valid(shared)
        {
            return Err("invalid window text check".into());
        }

        let probe = self.probe.as_ref();
        let resolve = |src: &mut S| {
            let obj = atspi::select_window(src, target, probe, title).ok()?;
            let info = src.info(&obj).ok()?;
            let rect = info.extents?;
            // Toolkit and compositor logical coordinates may round differently.
            (info.name == title
                && !info.secure()
                && atspi::role(&info.role_name).0 == "window"
                && atspi::has_state(&info.states, atspi::state::SHOWING)
                && rect[2] > 0
                && rect[3] > 0
                && rect
                    .into_iter()
                    .zip(window)
                    .all(|(a, b)| (f64::from(a) - b).abs() <= 2.0))
            .then_some((obj, rect))
        };
        let (obj, rect) = resolve(&mut self.src).ok_or("stale_target")?;
        // Use the integral AT-SPI bounds for a one-to-one mapping.
        let region = rect.map(f64::from);
        let frame = [rect[2] as u32, rect[3] as u32];
        let snapshot = atspi::read_scoped_tree(&mut self.src, target, probe, region, frame, Some(&obj))
            .map_err(|_| "stale_target")?;
        let roots = snapshot.roots;
        if resolve(&mut self.src) != Some((obj, rect))
            || roots[0].title.as_deref() != Some(title)
            || roots[0].rect != [0, 0, i64::from(rect[2]), i64::from(rect[3])]
        {
            return Err("stale_target".into());
        }
        let (table, truncated) = element_table(&roots, target, frame);
        let point = table.iter().find_map(|e| {
            let matches =
                e.value.as_deref() == Some(expected) || (e.role != "field" && e.title.as_deref() == Some(expected));
            let x = region[0] + e.x as f64 + e.w as f64 / 2.0;
            let y = region[1] + e.y as f64 + e.h as f64 / 2.0;
            let inside = |r: [f64; 4]| x >= r[0] && y >= r[1] && x < r[0] + r[2] && y < r[1] + r[3];
            (matches && e.w > 0 && e.h > 0 && inside(window) && inside(shared)).then_some([x, y])
        });
        if (truncated || snapshot.incomplete || table.is_empty()) && point.is_none() {
            return Err("incomplete accessibility table".into());
        }
        Ok(point)
    }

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
        let snapshot = atspi::read_scoped_tree(
            &mut self.src,
            target,
            self.probe.as_ref(),
            region,
            frame,
            self.window.as_ref(),
        )?;
        self.listed = snapshot.listed;
        self.last_target = Some(target);
        Ok(snapshot.roots)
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
    use std::collections::HashMap;

    #[test]
    fn verifies_only_exact_visible_text_inside_both_rectangles() {
        let target = TargetBinding { pid: 10, start_time: 7 };
        let window = [100.0, 100.0, 400.0, 300.0];
        let mut bus = FakeBus::fixture();
        let go = obj(":1.5", "/go");
        bus.nodes.get_mut(&go).unwrap().0.description = "Description".into();
        for node in [obj(":1.5", "/secret"), obj(":1.9", "/b")] {
            bus.nodes.get_mut(&node).unwrap().0.extents = Some([110, 110, 20, 20]);
        }
        let mut ax = AtspiAx::new(bus, Box::new(Alive(HashMap::from([(10, 7)]))));
        let check = |ax: &mut AtspiAx<FakeBus>, shared, expected: &str| {
            ax.verify_window_text(target, "Freefall Fixture", window, shared, expected)
                .unwrap()
        };
        assert_eq!(check(&mut ax, window, "Ada"), Some([210.0, 122.0]));
        assert_eq!(check(&mut ax, window, "Go"), Some([150.0, 185.0]));
        for excluded in [
            "Ad",
            "ada",
            "Name",
            "Password",
            "hunter2",
            "Secret",
            "Other app",
            "Description",
        ] {
            assert_eq!(check(&mut ax, window, excluded), None);
        }
        assert_eq!(check(&mut ax, [100.0, 100.0, 50.0, 300.0], "Go"), None);
        ax.src.nodes.get_mut(&go).unwrap().0.extents = Some([110, 170, 0, 30]);
        assert_eq!(check(&mut ax, window, "Go"), None);
        ax.src.nodes.get_mut(&go).unwrap().0.extents = Some([480, 170, 80, 30]);
        assert_eq!(check(&mut ax, [0.0, 0.0, 800.0, 600.0], "Go"), None);
        assert!(ax.src.text_reads.iter().all(|node| node == &obj(":1.5", "/name")));
        assert!(ax.src.acted.is_empty());
    }

    #[test]
    fn a_partial_tree_cannot_establish_an_initial_absence() {
        let target = TargetBinding { pid: 10, start_time: 7 };
        let window = [100.0, 100.0, 400.0, 300.0];
        let mut bus = FakeBus::fixture();
        bus.nodes.remove(&obj(":1.5", "/go"));
        let mut ax = AtspiAx::new(bus, Box::new(Alive(HashMap::from([(10, 7)]))));
        assert!(
            ax.verify_window_text(target, "Freefall Fixture", window, window, "Go")
                .is_err()
        );
    }

    #[test]
    fn discards_a_match_if_the_process_changes_during_the_read() {
        use std::cell::Cell;

        struct Restart(Cell<u32>);
        impl ProcessProbe for Restart {
            fn start_time(&self, _: u32) -> Option<u64> {
                let checks = self.0.get();
                self.0.set(checks + 1);
                // One check at selection, one at the start of the walk.
                Some(if checks < 2 { 7 } else { 8 })
            }
        }
        let target = TargetBinding { pid: 10, start_time: 7 };
        let window = [100.0, 100.0, 400.0, 300.0];
        let mut bus = FakeBus::fixture();
        bus.nodes.get_mut(&obj(":1.5", "/w")).unwrap().1 = vec![obj(":1.5", "/name")];
        let mut ax = AtspiAx::new(bus, Box::new(Restart(Cell::new(0))));
        assert!(
            ax.verify_window_text(target, "Freefall Fixture", window, window, "Ada")
                .is_err()
        );
        assert_eq!(ax.src.text_reads, vec![obj(":1.5", "/name")]);
    }

    #[test]
    fn rejects_unverified_windows_before_reading_contents() {
        let target = TargetBinding { pid: 10, start_time: 7 };
        let window = [100.0, 100.0, 400.0, 300.0];
        let title = "Freefall Fixture";
        let mut ax = AtspiAx::new(FakeBus::fixture(), Box::new(Alive(HashMap::from([(10, 7)]))));
        ax.select_window(target, title).unwrap();
        let refused = |ax: &mut AtspiAx<FakeBus>, target, title: &str, expected: &str| {
            assert!(ax.verify_window_text(target, title, window, window, expected).is_err());
            assert!(!ax.src.info_reads.contains(&obj(":1.5", "/name")));
            assert!(ax.src.text_reads.is_empty());
        };
        refused(&mut ax, target, "", "Ada");
        refused(&mut ax, target, "Missing", "Ada");
        refused(&mut ax, target, title, "");
        refused(&mut ax, target, title, &"é".repeat(161));
        refused(
            &mut ax,
            TargetBinding {
                start_time: 8,
                ..target
            },
            title,
            "Ada",
        );
        let first = obj(":1.5", "/w");
        for rect in [None, Some([103, 100, 400, 300])] {
            ax.src.nodes.get_mut(&first).unwrap().0.extents = rect;
            refused(&mut ax, target, title, "Ada");
        }
        let root = obj(":1.5", "/org/a11y/atspi/accessible/root");
        let sibling = obj(":1.5", "/second");
        ax.src.nodes.get_mut(&root).unwrap().1.push(sibling.clone());
        ax.src
            .add(sibling, "frame", 23, title, [100, 100, 400, 300], vec![], None);
        refused(&mut ax, target, title, "Ada");
    }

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
