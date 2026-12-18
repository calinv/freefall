//! Optional, one-request local observations. No accessibility data goes on the wire.
use crate::{platform::local_command, screens::Region};
use freefall_client_core::privacy::TargetBinding;
use freefall_linux::{atspi_dbus::DbusSource, ax::AtspiAx, proc::ProcProbe};
use serde::{Deserialize, Serialize};
use std::{
    io::{self, Read},
    process::Stdio,
    time::{Duration, Instant},
};

pub const ARG: &str = "--verify-window-text";
const UNAVAILABLE: &str = "Nu pot verifica textul prin AT-SPI în fereastra aleasă.";
const MAX_BYTES: u64 = 8192;

#[derive(Serialize, Deserialize)]
pub struct Query {
    pub pid: u32,
    pub start: u64,
    pub title: String,
    pub window: Region,
    pub shared: Region,
    pub expected: String,
}

pub fn read_once() -> Result<(), ()> {
    let q: Query = serde_json::from_reader(io::stdin().take(MAX_BYTES)).map_err(|_| ())?;
    let target = TargetBinding {
        pid: q.pid,
        start_time: q.start,
    };
    let src = DbusSource::connect_read_only().map_err(|_| ())?;
    let mut observer = AtspiAx::new(src, Box::new(ProcProbe));
    let point = observer
        .verify_window_text(target, &q.title, q.window, q.shared, &q.expected)
        .map_err(|_| ())?;
    serde_json::to_writer(io::stdout(), &point).map_err(|_| ())
}

impl Query {
    // The D-Bus walk may involve many calls to a stalled app. Keep a single
    // wall-clock deadline, including connection setup, and reap on cancellation.
    pub fn locate(&self, mut cancelled: impl FnMut() -> bool) -> Result<Option<[f64; 2]>, String> {
        let start = Instant::now();
        let data = serde_json::to_vec(self).map_err(|_| UNAVAILABLE)?;
        if data.len() > MAX_BYTES as usize || cancelled() {
            return Err(UNAVAILABLE.into());
        }
        let mut child = local_command(&std::env::current_exe().map_err(|_| UNAVAILABLE)?)
            .arg(ARG)
            .stdin(Stdio::piped())
            .spawn()
            .map_err(|_| UNAVAILABLE)?;
        let result = (|| {
            use io::Write;
            child
                .stdin
                .take()
                .ok_or(UNAVAILABLE)?
                .write_all(&data)
                .map_err(|_| UNAVAILABLE)?;
            while !cancelled() && start.elapsed() < Duration::from_secs(5) {
                if let Some(status) = child.try_wait().map_err(|_| UNAVAILABLE)? {
                    if status.success() {
                        return serde_json::from_reader(child.stdout.take().ok_or(UNAVAILABLE)?)
                            .map_err(|_| UNAVAILABLE);
                    }
                    break;
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            Err(UNAVAILABLE)
        })();
        if result.is_err() {
            let _ = child.kill();
            let _ = child.wait();
        }
        result.map_err(String::from)
    }
}

/// A successful no-op or a stale capture cannot confirm the effect of an input.
#[derive(Default)]
pub struct Evidence {
    frame: u32,
    posted_at: Option<u32>,
    preview_after: Option<Instant>,
    rejected: bool,
}

impl Evidence {
    pub fn frame(&mut self, seq: u32) {
        self.frame = seq;
        if self.preview_after.is_some_and(|at| Instant::now() >= at) {
            self.preview_after = None;
        }
    }

    pub fn record(&mut self, ok: bool, via: Option<&str>) {
        if !ok {
            self.rejected = true;
        } else if via.is_some_and(|s| !s.is_empty() && s != "noop") {
            self.posted_at = Some(self.frame);
            // A buffer delivered immediately after a shortcut can still
            // show the previous UI. This delay is for preview only.
            self.preview_after = Some(Instant::now() + Duration::from_millis(250));
        }
    }

    pub fn ready(&self) -> bool {
        !self.rejected && self.posted_at.is_some()
    }

    pub fn preview_after(&self) -> Option<Instant> {
        self.preview_after.filter(|_| self.ready())
    }

    pub fn post_input_frame(&self) -> Option<u32> {
        self.posted_at
            .filter(|&seq| !self.rejected && self.frame > seq)
            .map(|_| self.frame)
    }

    pub fn confirm(&self, found: bool) -> Result<String, String> {
        if self.post_input_frame().is_none() {
            return Err("Verificare neconcludentă. Lipsește o acțiune confirmată sau un cadru nou.".into());
        }
        if !found {
            return Err(format!(
                "AT-SPI · textul așteptat nu a fost observat după acțiune (cadru #{}).",
                self.frame
            ));
        }
        Ok(format!(
            "AT-SPI · text nou confirmat în fereastra aleasă (cadru #{}).",
            self.frame
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_fresh_frame_after_the_last_input_can_support_a_match() {
        let mut e = Evidence {
            frame: 2,
            ..Default::default()
        };
        e.record(true, Some("noop"));
        assert!(!e.ready());
        e.record(true, Some("xtest"));
        assert!(e.confirm(true).is_err());
        e.frame += 1;
        assert!(e.confirm(false).is_err());
        assert!(e.confirm(true).unwrap().contains("#3"));
        e.record(true, Some("xtest"));
        assert!(e.confirm(true).is_err());
        e.record(false, None);
        e.frame += 1;
        assert!(e.confirm(true).is_err());
    }

    #[test]
    fn preview_waits_for_a_frame_after_the_last_input() {
        let mut e = Evidence::default();
        e.frame(13);
        e.record(true, Some("noop"));
        assert!(e.preview_after().is_none());
        e.record(true, Some("portal"));
        assert!(e.preview_after().is_some());
        assert_eq!(e.post_input_frame(), None);
        e.preview_after = Some(Instant::now());
        e.frame(14);
        e.record(true, Some("noop"));
        assert!(e.preview_after().is_none());
        assert_eq!(e.post_input_frame(), Some(14));
        e.record(true, Some("portal"));
        assert_eq!(e.post_input_frame(), None);
        e.record(false, None);
        e.frame(15);
        assert!(e.preview_after().is_none());
        assert_eq!(e.post_input_frame(), None);
    }
}
