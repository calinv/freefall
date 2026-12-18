//! Pick a logical capture region before opening the portal. The portal still
//! owns permission and must return the same source the user chose here.
use crate::platform::bridge;
use serde::Deserialize;
use serde_json::{Value, json};

pub type Region = [f64; 4];

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct Screen {
    pub name: String,
    pub region: Region,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Selection {
    pub screens: Vec<Screen>,
    pub all: bool,
}

impl Selection {
    pub fn choices(value: &Value) -> Result<Vec<Self>, String> {
        let screens: Vec<Screen> =
            serde_json::from_value(value.clone()).map_err(|_| "Lista monitoarelor este invalidă.")?;
        if screens.is_empty() || screens.iter().any(|s| s.region[2] < 1. || s.region[3] < 1.) {
            return Err("Nu pot confirma monitoarele active.".into());
        }
        let mut choices: Vec<_> = screens
            .iter()
            .map(|s| Self {
                screens: vec![s.clone()],
                all: false,
            })
            .collect();
        if screens.len() > 1 {
            choices.push(Self { screens, all: true });
        }
        Ok(choices)
    }

    pub fn region(&self) -> Region {
        let [mut x, mut y, w, h] = self.screens[0].region;
        let (mut right, mut bottom) = (x + w, y + h);
        for s in &self.screens[1..] {
            let [a, b, w, h] = s.region;
            x = x.min(a);
            y = y.min(b);
            right = right.max(a + w);
            bottom = bottom.max(b + h);
        }
        [x, y, right - x, bottom - y]
    }

    pub fn label(&self) -> String {
        let [_, _, w, h] = self.region();
        let name = if self.all {
            "Toate monitoarele"
        } else {
            &self.screens[0].name
        };
        format!("{name} · {w} × {h}")
    }

    pub fn check_layout(&self) -> Result<bool, String> {
        let now = Self::choices(&bridge(json!({"op":"monitors"}))?["monitors"])?;
        if !now.contains(self) {
            return Err("Configurația monitoarelor s-a schimbat. Actualizează lista și alege din nou.".into());
        }
        Ok(now.len() == 1)
    }

    /// The bounding rectangle of staggered monitors can include empty space.
    pub fn contains(&self, point: [f64; 2]) -> bool {
        self.screens.iter().any(|screen| {
            let r = screen.region;
            (0..2).all(|i| point[i] >= r[i] && point[i] < r[i] + r[i + 2])
        })
    }

    pub fn check_window(&self, reply: &Value) -> Result<Region, String> {
        let r: Region =
            serde_json::from_value(reply["region"].clone()).map_err(|_| "Nu pot identifica poziția ferestrei.")?;
        // Window decorations may extend beyond the output. Require the
        // centre of the window inside it; input points are gated separately.
        let centre = [r[0] + r[2] / 2., r[1] + r[3] / 2.];
        if r[2] <= 0. || r[3] <= 0. || !self.contains(centre) {
            return Err(format!(
                "Mută fereastra pe {} sau oprește partajarea și alege alt monitor.",
                self.label()
            ));
        }
        Ok(r)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn individual_outputs_precede_explicit_whole_desktop() {
        let choices = Selection::choices(&json!([
            {"name":"eDP-1","region":[0,0,2048,1280]},
            {"name":"DP-2","region":[2048,0,1920,1080]}
        ]))
        .unwrap();
        assert_eq!(choices.len(), 3);
        assert_eq!(choices[1].label(), "DP-2 · 1920 × 1080");
        assert_eq!(choices[2].region(), [0., 0., 3968., 1280.]);
        let window = json!({"region":[2048,0,1920,1080]});
        assert!(choices[0].check_window(&window).is_err());
        assert!(choices[1].check_window(&window).is_ok());
        assert!(choices[2].check_window(&window).is_ok());
        assert!(choices[2].check_window(&json!({})).is_err());
        assert!(!choices[2].contains([3000., 1100.]));
        assert!(!choices[2].contains([2048., 1080.]));
        assert!(choices[2].contains([2047., 1100.]));
        assert!(choices[2].check_window(&json!({"region":[2050,1090,200,100]})).is_err());
    }
    #[test]
    fn offset_displays_and_missing_screens() {
        let choices = Selection::choices(&json!([
            {"name":"A","region":[0,0,1920,1080]},
            {"name":"B","region":[-1200,-40,1200,900]}
        ]))
        .unwrap();
        assert_eq!(choices[2].region(), [-1200., -40., 3120., 1120.]);
        assert!(Selection::choices(&json!([])).is_err());
        assert_eq!(
            Selection::choices(&json!([{"name":"A","region":[0,0,1920,1080]}]))
                .unwrap()
                .len(),
            1
        );
    }
}
