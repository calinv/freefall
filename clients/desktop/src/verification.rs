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
    pub frame: u32,
    posted_at: Option<u32>,
    rejected: bool,
}

impl Evidence {
    pub fn record(&mut self, ok: bool, via: Option<&str>) {
        if !ok {
            self.rejected = true;
        } else if via.is_some_and(|s| !s.is_empty() && s != "noop") {
            self.posted_at = Some(self.frame);
        }
    }

    pub fn ready(&self) -> bool {
        !self.rejected && self.posted_at.is_some()
    }

    pub fn confirm(&self, found: bool) -> Result<String, String> {
        if !self.ready() || !self.posted_at.is_some_and(|seq| self.frame > seq) {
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
}
