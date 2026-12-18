use serde_json::{Value, json};
use std::io::{self, Read, Write};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

pub(crate) fn local_command(program: &Path) -> Command {
    let mut command = Command::new(program);
    for (name, _) in std::env::vars_os() {
        if name.as_encoded_bytes().starts_with(b"FREEFALL_OWNER_") {
            command.env_remove(name);
        }
    }
    command.stdout(Stdio::piped()).stderr(Stdio::null());
    command
}

pub fn bridge(request: Value) -> Result<Value, String> {
    invoke(request, &[])
}

fn invoke(request: Value, audio: &[u8]) -> Result<Value, String> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let python = root.join(".scratch/voice/bin/python");
    let mut helper = local_command(if python.is_file() {
        &python
    } else {
        Path::new("python3")
    })
    .current_dir(root)
    .args(["-m", "clients.linux.scripts.desktop_bridge"])
    .stdin(Stdio::piped())
    .spawn()
    .map_err(|e| format!("Nu pot porni Python: {e}"))?;
    let mut input = helper.stdin.take().unwrap();
    let sent = writeln!(input, "{request}").and_then(|_| input.write_all(audio));
    drop(input);
    let output = helper.wait_with_output().map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err("Procesul auxiliar Freefall s-a oprit.".into());
    }
    let reply: Value = serde_json::from_slice(&output.stdout).map_err(|_| "Răspuns local invalid.")?;
    if let Some(error) = reply["error"].as_str() {
        return Err(error.into());
    }
    sent.map_err(|e| e.to_string())?;
    Ok(reply)
}

pub struct Recording {
    child: Child,
    reader: Option<JoinHandle<io::Result<Vec<u8>>>>,
    started: Instant,
}

impl Recording {
    pub fn start() -> Result<Self, String> {
        let child = local_command(Path::new("parec"))
            .args([
                "--raw",
                "--rate=16000",
                "--channels=1",
                "--format=s16le",
                "--latency-msec=50",
            ])
            .stdin(Stdio::null())
            .spawn()
            .map_err(|e| format!("Nu pot porni parec: {e}"))?;
        let mut recording = Self {
            child,
            reader: None,
            started: Instant::now(),
        };
        let stdout = recording.child.stdout.take().unwrap();
        recording.reader = Some(
            thread::Builder::new()
                .spawn(move || {
                    // Close the pipe at one minute even if the UI stops polling.
                    let mut audio = Vec::new();
                    stdout.take(60 * 16_000 * 2).read_to_end(&mut audio)?;
                    Ok(audio)
                })
                .map_err(|e| e.to_string())?,
        );
        Ok(recording)
    }

    pub fn elapsed(&self) -> Duration {
        self.started.elapsed()
    }

    pub fn finish(mut self) -> Result<String, String> {
        let reader = self.reader.take().unwrap();
        drop(self); // Stop and reap parec before waiting for EOF.
        let audio = reader
            .join()
            .map_err(|_| "Înregistrare întreruptă.")?
            .map_err(|e| e.to_string())?;
        if audio.is_empty() {
            return Err("Nu am primit semnal de la microfon.".into());
        }
        let reply = invoke(json!({"op":"voice"}), &audio)?;
        reply["text"]
            .as_str()
            .filter(|text| !text.trim().is_empty())
            .map(str::to_owned)
            .ok_or_else(|| "Voce nedetectată.".into())
    }
}

impl Drop for Recording {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
