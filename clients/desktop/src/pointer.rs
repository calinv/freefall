//! Approach a target visibly and check it again before posting any button or wheel event.
use freefall_client_core::{
    backend::Input,
    plan::{Mapping, PlannedEvent as E},
    protocol::Mode,
};
use std::time::{Duration, Instant};

pub type Point = [f64; 2];

#[derive(Debug, Clone, Copy)]
pub struct Sample {
    pub pixel: [f32; 2],
    pub observed: bool,
}

fn sample(map: Mapping, p: Point, observed: bool) -> Sample {
    Sample {
        pixel: std::array::from_fn(|i| ((p[i] - map.region[i]) * f64::from(map.frame[i]) / map.region[i + 2]) as f32),
        observed,
    }
}

fn approach(start: Point, end: Point) -> impl Iterator<Item = Point> {
    let distance = (end[0] - start[0]).hypot(end[1] - start[1]);
    let n = if distance <= 1. {
        1
    } else {
        (distance / 38.).ceil().clamp(12., 32.) as u32
    };
    (1..=n).map(move |i| {
        if i == n {
            return end;
        }
        let t = i as f64 / n as f64;
        let f = t * t * (3. - 2. * t);
        std::array::from_fn(|j| start[j] + (end[j] - start[j]) * f)
    })
}

// When the user typed on a different monitor, begin the visible path at
// the edge. Absolute input must stay within the authorized stream.
fn entry(map: Mapping, from: Point) -> Point {
    std::array::from_fn(|i| {
        let origin = map.region[i];
        from[i].clamp(origin, origin + (map.region[i + 2] - 1.).max(0.))
    })
}

pub fn post(
    map: Mapping,
    events: &[E],
    input: &mut dyn Input,
    mut check: impl FnMut(&[Point]) -> Result<Option<Point>, String>,
    mut proceed: impl FnMut() -> bool,
    mut publish: impl FnMut(Sample),
    deadline: Instant,
) -> Result<&'static str, String> {
    let points: Vec<_> = events
        .iter()
        .filter_map(|e| match e {
            E::MouseMove { x, y } => Some([*x, *y]),
            _ => None,
        })
        .collect();
    let Some(&first) = points.first() else {
        return Err("Lipsește ținta cursorului.".into());
    };
    let at = check(&points)?;
    if let Some(p) = at {
        publish(sample(map, p, true))
    }
    let mut guard = || {
        if !proceed() || Instant::now() >= deadline {
            Err("Acțiunea mouse-ului a fost întreruptă.".to_string())
        } else {
            Ok(())
        }
    };
    let glide = |from: Option<Point>,
                 to: Point,
                 input: &mut dyn Input,
                 guard: &mut dyn FnMut() -> Result<(), String>,
                 publish: &mut dyn FnMut(Sample)| {
        let start = from.map_or(to, |p| entry(map, p));
        let mut via = input.name();
        for [x, y] in approach(start, to) {
            guard()?;
            via = input.post(&[E::MouseMove { x, y }], Mode::Drive, None)?;
            publish(sample(map, [x, y], false));
            std::thread::sleep(Duration::from_millis(16));
        }
        Ok::<_, String>(via)
    };
    let via = glide(at, first, input, &mut guard, &mut publish)?;
    // Re-check the active window, visible target and measured cursor after
    // motion. A tooltip, focus change or the user's own mouse can intervene.
    guard()?;
    let landed = check(&points)?;
    guard()?;
    if let Some(p) = landed {
        publish(sample(map, p, true));
        if !near(p, first) {
            return Err("Cursorul nu a ajuns la țintă. Acțiune anulată.".into());
        }
    } else if at.is_some() {
        return Err("Poziția cursorului nu mai poate fi verificată.".into());
    }

    match &events[1..] {
        [] => Ok(via),
        [
            down @ E::MouseDown { .. },
            E::MouseMove { x, y },
            up @ E::MouseUp { .. },
        ] => {
            input.post(std::slice::from_ref(down), Mode::Drive, None)?;
            let end = [*x, *y];
            let moved = (|| {
                glide(Some(first), end, input, &mut guard, &mut publish)?;
                guard()?;
                if let Some(p) = check(&points)? {
                    publish(sample(map, p, true));
                    if !near(p, end) {
                        return Err("Cursorul nu a ajuns la destinația glisării.".into());
                    }
                }
                guard()
            })();
            if moved.is_err() {
                let _ = input.post(
                    &[E::MouseMove {
                        x: first[0],
                        y: first[1],
                    }],
                    Mode::Drive,
                    None,
                );
            }
            // Always release the drag, including on an emergency stop.
            let released = input.post(std::slice::from_ref(up), Mode::Drive, None);
            moved?;
            released
        }
        rest => input.post(rest, Mode::Drive, None),
    }
}

fn near(a: Point, b: Point) -> bool {
    // KWin may report an integer position for a fractional logical point.
    (0..2).all(|i| (a[i] - b[i]).abs() <= 1.5)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cursor_from_another_monitor_enters_on_the_selected_screen() {
        let map = Mapping {
            region: [2048., 0., 1920., 1080.],
            frame: [1920, 1080],
        };
        let start = entry(map, [707., 974.]);
        assert_eq!(start, [2048., 974.]);
        let end = [3008.5, 1025.5];
        let path: Vec<_> = approach(start, end).collect();
        assert!(path.len() > 1 && path.iter().all(|p| p[0] >= 2048. && p[0] < 3968.));
        assert_eq!(path.last(), Some(&end));
        assert_eq!(entry(map, [4012., 1200.]), [3967., 1079.]);
    }

    #[test]
    fn easing_reaches_exact_endpoint_without_overshoot() {
        let path: Vec<_> = approach([10., 75.], [301.25, 8.75]).collect();
        assert_eq!(path.last(), Some(&[301.25, 8.75]));
        assert!(path.windows(2).all(|p| p[0][0] < p[1][0] && p[0][1] > p[1][1]));
    }
    #[test]
    fn trace_uses_source_frame_coordinates_on_a_scaled_left_hand_display() {
        let m = Mapping {
            region: [-1280., 100., 1280., 720.],
            frame: [1920, 1080],
        };
        let (x, y) = m.to_global(123, 555).unwrap();
        assert_eq!(sample(m, [x, y], true).pixel, [123.5, 555.5]);
        assert!(near([x.floor(), y.floor()], [x, y]));
        assert!(!near([x + 4., y], [x, y]));
    }
}

#[cfg(test)]
mod input_tests {
    use super::*;
    use freefall_client_core::{fakes::FakeInput, lines, plan};
    const MAP: Mapping = Mapping {
        region: [0., 0., 800., 600.],
        frame: [800, 600],
    };

    fn exercise(line: &str, positions: &[Point], stop_at: usize) -> (FakeInput, bool) {
        let mut input = FakeInput::default();
        let events = plan::plan(&lines::parse(line).unwrap(), &MAP).unwrap();
        let mut reads = positions.iter();
        let mut polls = 0;
        let result = post(
            MAP,
            &events,
            &mut input,
            |_| Ok(Some(*reads.next().unwrap())),
            || {
                polls += 1;
                polls != stop_at
            },
            |_| {},
            Instant::now() + Duration::from_secs(3),
        );
        (input, result.is_ok())
    }
    #[test]
    fn cursor_mismatch_or_intervention_blocks_button_and_wheel() {
        for line in ["click 40 20", "scroll 40 20 0 200"] {
            for stop in [0, 2] {
                let (input, ok) = exercise(line, &[[40., 20.], [75., 20.]], stop);
                assert!(!ok);
                assert!(
                    input
                        .posted
                        .borrow()
                        .iter()
                        .all(|(_, e)| matches!(e, E::MouseMove { .. }))
                );
            }
        }
    }
    #[test]
    fn positioning_never_repeats_a_click_or_scroll() {
        for line in ["move 40 20", "click 40 20", "scroll 40 20 0 200"] {
            let (input, ok) = exercise(line, &[[30., 20.], [40., 20.]], 0);
            assert!(ok);
            let log = input.posted.borrow();
            assert!(log.len() > 2);
            let count = log
                .iter()
                .filter(|(_, e)| matches!(e, E::MouseDown { .. } | E::Scroll { .. }))
                .count();
            assert_eq!(count, usize::from(!line.starts_with("move")));
            assert!(input.held().is_empty());
        }
    }
    #[test]
    fn interrupted_drag_releases_at_the_origin() {
        let (input, ok) = exercise("drag 40 20 300 50", &[[40., 20.], [40., 20.]], 6);
        assert!(!ok);
        assert!(input.held().is_empty());
        let log = input.posted.borrow();
        assert_eq!(log[log.len() - 2].1, E::MouseMove { x: 40.5, y: 20.5 });
        assert!(matches!(log.last().unwrap().1, E::MouseUp { .. }));
    }
}
