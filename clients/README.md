# Freefall clients for Windows and Linux

Rust workspace: `core` (shared, OS-neutral), `windows`, `linux`. The macOS
client is the Swift package in `app/` (moving to `clients/macos/`). Layout,
technology choice and first tasks: `MONOREPO.md`.

```
make test-clients       # every Rust test, plus end-to-end runs against the real brain with the fake model
make test-windows       # Windows crate only
make check-windows      # type-check the real Windows backends from any OS (needs the msvc target in rustup)
make test-linux         # Linux crate only
make check-linux        # type-check the Linux backends for x86_64 Linux from any OS (rustup target)
make e2e-linux          # Linux only: real backends against Xvfb, at-spi2-core and GTK windows
make appimage-linux     # Linux x86_64 only: AppImage with the bundled brain (never published)
make build-clients      # release binaries
```

The Windows client's real backends, its fixture app, end-to-end test and MSI
packaging: `windows/README.md`.

Every test runs on any OS: the OS seams (`core/src/backend.rs`: capture,
accessibility, input, process identity) have fakes (`core/src/fakes.rs`) that
never capture the real screen or touch the real pointer or keyboard. The
end-to-end tests start the brain with the scripted fake model
(`scripts/fake_brain.py`, loopback only, no key) when `FREEFALL_PYTHON` points
at a Python with the brain installed; `make test-clients` sets it.

Try a client against a local brain, with the fakes:

```
cargo run --manifest-path clients/Cargo.toml -p freefall-linux -- --fake --text "show me a dry run"
```

Modes: dry-run (the default), background (needs `--private`: it acts only on
the bound app), guide (explain, point and draw; the client refuses every
acting command itself) and drive (needs the app's consent flow, so the
headless binaries refuse it).

## Linux client

```
freefall-linux [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME|pid:N]
               [--max-width N]
```

Screenshots are scaled down by a whole factor to at most 1920 px wide.
`--max-width N` (320 to 7680) sets another cap. A vision model on this
computer (Ollama, LM Studio, vLLM) can take over a minute to read a 1920 px
screenshot on a small GPU or the CPU; `--max-width 1280` sends 960 px on a
1920-wide screen and answers much sooner (public #1225). The brain gives a
model server on this computer up to 300 s per read, and a timeout with one
names this flag.

| Part | X11 | Wayland |
|---|---|---|
| Full screen (default) | root window, RandR monitors | ScreenCast portal, monitor source, PipeWire (`pipewire` feature) |
| Private mode (fail closed) | the target's own window pixmaps (Composite) on a black frame; windows by `_NET_WM_PID` plus /proc start time; a window shows only after Damage reports the app redrew all of it since its pixmap was made (first redirect, map, resize) | ScreenCast portal, window source (the compositor streams that one window) |
| Accessibility (Private mode and optional desktop checks) | AT-SPI over zbus, only connections whose pid (and start time) is the target, checked again for every bus name met while walking; password text never read. Visual control defaults to screen pixels alone | same |
| Background mode | AT-SPI Action (a press-like action only, never "action 0"), EditableText, Component.GrabFocus; pointer and keyboard untouched; coordinate input refused | same |
| Drive mode | XTest (refused while the user holds a modifier) | RemoteDesktop portal |
| Esc twice | XInput2 raw events; XTest input is tagged as the agent's | GlobalShortcuts portal stop shortcut (default Super+Shift+Esc), stops everything at once. Requires the compositor to report the bound keys. |

Background mode needs a working stop monitor: without one (no XInput2, or a
stop shortcut the compositor did not bind) only dry-run and guide run.
Portal calls time out (10 s for a call, 120 s for a dialog answer).
After the Wayland portal opens the stream, Freefall waits up to 5 seconds
for the first usable PipeWire frame. If the portal omits the stream size
or reports an empty size, Freefall uses the frame dimensions.
The capture links only to the portal's own stream: by its `pipewire-serial`
(ScreenCast v6), or, from an older portal, by the node id that session
returned, and only when the portal's PipeWire remote lists that node. If it
does not, capture is refused; it never falls back to another node, such as
a camera.
Frames come as 32-bit RGB in shared memory or, for compositors that share
only DMA-BUFs and require a modifier (niri), as linear DMA-BUFs, which the
CPU reads directly. Tiled DMA-BUF layouts are not offered. If the compositor
and Freefall find no format in common, PipeWire's error ("no more input
formats") stops capture at once instead of after the 5 seconds.

`--private NAME` matches /proc comm, the executable name, X11 WM_CLASS or the
AT-SPI application name; two running instances are refused (use `pid:N`).
The client sends `platform: "linux"` in session.create (the core derives it
from the client name).

### Freefall Desktop on KDE Plasma 6

Run `clients/linux/scripts/desktop.sh` from the checkout. The launcher
builds the Rust GUI with PipeWire support on first use and after Rust
source changes. It uses the same Linux backends and Python environment
as the console below. The GUI uses eframe for Wayland and X11 and
jpeg-decoder to display the frames already sent to the brain.

1. Choose a local Qwen model or Codex via ChatGPT. Freefall nativ defaults to
   Qwen3-VL 8B. Hermes Agent defaults to Qwen3.8 27B, which it alone supports.
   The local options require the Ollama tag `qwen3-vl:8b-instruct` or `qwen3.8:27b`.
   **Codex sends screenshots and task content to OpenAI.** [Hermes Agent](#hermes-agent)
   signs in separately. Freefall nativ uses a trusted Codex CLI signed in with
   `codex login`. Set `FREEFALL_CODEX_BIN` to an absolute path for a
   custom installation. The launcher also recognizes a private local
   installation at `.scratch/desktop-codex/codex`.
   Visual requests with Ollama Qwen3-VL use the single-command
   `freefall_command` tool by default. Launch with
   `FREEFALL_QWEN_TOOLS=0 clients/linux/scripts/desktop.sh` for text comparison.
2. Under **Zona partajată**, choose one monitor by name and resolution
   (default) or **Toate monitoarele** for the combined desktop.
   **Acțiuni per cerere** sets the maximum number of physical actions
   for each request (1 to 12, default 6). Choose it before authorization.
   Click **Activează controlul** to start without pinning a window,
   or choose a window from the list. Enter `CONTROL` and review the
   recipients when asked. On Wayland, approve remote control and the
   emergency shortcut in KDE. KDE can grant access to all outputs in
   one dialog. For a single monitor, Freefall requests separate streams
   and reads only the one matching the selected logical position and
   size. It refuses a combined or ambiguous source before opening
   PipeWire. **Toate monitoarele** requests a combined desktop. X11 captures
   the selected area directly. **Everything in the shared area can be
   seen, including notifications. Mouse and keyboard input is global.**
   Keep the target window visible and centred in that area. You can
   switch windows during the session. Use **Stop** before changing the
   shared area, command log setting or action limit.
3. Type a request or press **Voce**, speak and stop recording. Review
   the local Whisper transcript before pressing **Trimite**. Voice
   uses `parec` and the console's local Whisper installation. Each
   recording is capped at 60 seconds. Audio stays on the computer.
4. **Auto** is the default. **Debug** shows the JPEG associated with each proposed action,
   including its pixel coordinates, source and outcome. In **Urmărește**,
   the last row **După acțiune** shows a clean frame after the last input
   of a successful request. For fast shortcuts the client may send one
   extra frame to Brain before restoring its own window. This snapshot can
   show an intermediate state while the application is still loading.
   Select an action row to inspect the original image with its overlays.
   Use **Urmărește** to return to the newest frame.
   **Pas cu pas** asks before each input. Switching to **Auto** clears
   the on-screen history and stops retaining preview images. All three keep the safety checks and the
   chosen action limit. **Auto** types text without asking, unless it contains
   Enter or Tab. **Debug** and **Pas cu pas** ask before any text. Other approvals, such
   as Enter or closing a window, apply in every mode and can display the actual text.
   **Arată textul scris** also shows future typed text in history.
   Screenshots can contain sensitive text regardless of that setting.
5. Freefall minimizes during a request to avoid capturing its own
   window. To watch live on a second monitor, move it there and enable
   **Ține interfața vizibilă**. **Pauză** requests confirmation at the
   next input. Manual input on X11 can interrupt the request first.
   Use **Stop** to end sharing and clear the in-memory history before
   changing models. For an emergency stop, use the registered Wayland
   shortcut or press Esc twice on X11.

With **Prim-plan activ**, Freefall chooses the top visible application
in the shared area for each request, excluding its own window. Each task
keeps that window for the duration of its inputs. To pin one, click its
row. **Folosește prim-planul** returns to automatic selection.

Try `Deschide browserul`, `Treci la Kate` or `Schimbă fereastra` as
separate commands. The local brain receives application identifiers in
stacking order and the selected index. It resolves a browser request
using the selected browser first, then an open window of the default
browser, then another open browser. Minimized windows are eligible.
If none is open, it asks the client to launch the system HTTPS handler.
The client checks the window identity and shared area before switching.
The list of identifiers stays local. A visual request can still send
the shared screen to the chosen provider.

To keep a local log, enable **Jurnal comenzi** under **Istoric** before
authorizing. This option is off by default. It applies to all three modes
until **Stop**, which leaves existing files on disk. Two owner-only JSONL
files live under `$XDG_STATE_HOME/freefall` (normally `~/.local/state/freefall`).
Each rotates with one backup.

- `commands.jsonl` (1 MiB) stores the request text and routing decision.
  Visual requests also include the task ID, model and action limit.
  Sensitive text filtering is best effort. Keep logging off for private tasks.
- `debug.jsonl` (2 MiB) records the mode, engine, capture geometry, frame
  numbers and timing, proposals, blocked actions and reasons, pointer
  measurements, approvals, client results and task outcome. It excludes
  images, audio, key names, titles, prompts and typed text. A full queue
  or a write error raises a warning and can leave an incomplete trace.

Run `python3 scripts/inspect-desktop-log.py` from the repository root for
the latest visual request. Add `--task-id N` to select an earlier one.
Join the files by `session_id` and `task_id`. The client uses `request`
within a session to group events before Brain assigns a task ID.
Use `cmd_id` to follow an action from proposal to result. `seq` identifies
the screenshot used for the decision. `latest_sent_seq` is the latest
frame sent by the client when it received the trace. `after_seq` identifies
the observation Brain accepted after input. A newer frame can still show
the same content. Pointer targets and cursor readings use global desktop
coordinates. Trace coordinates are pixels within the captured JPEG.

For a sequence of tabs in a web app, choose a limit that covers the
requested clicks, including any navigation. In **Freefall nativ**, Brain plans one action
at a time and waits for a new screenshot after each. A model reply
without a usable command uses a planning turn but no physical action.
The default visual turn budget allows up to three turns per action and
three for the final review, with a minimum budget of ten turns.
If the first reply fails parsing before dispatch, the brain allows
one format correction within that budget. Three consecutive turns
without progress then stop the request and leave the session ready.
An explicit `max_turns` setting and the task time limit still apply.

For a pointer-only test, try `Mută cursorul pe butonul Play fără click`.
The desktop checks the selected window and pointer target before motion
and again before pressing a button or scrolling. Where KWin exposes the
cursor position, a landing error above 1.5 logical pixels on either axis
cancels the input. If the cursor starts on a different monitor, visible
motion begins at the edge of the shared area. Without a cursor reading
the pointer moves directly to the target. During a drag, interruption requests
a return to the start and a button release.

Select a mouse action in **Istoric** to replay the trajectory in the
preview. The green line shows the positions sent to the input backend,
green points are observations from KDE, and red marks the final target.
Replaying the preview posts no input. Cursor measurements can be absent
when the desktop does not report the position.
After repeated duplicate proposals the final retry only checks the visual
outcome. It cannot issue another click.

For state changes, the visual model checks the current state and the
effect on the next screenshot. Its description is a model assessment.
The client posts the approved coordinates without application-specific
corrections. Choose step mode to review inputs on unfamiliar interfaces.

In **Freefall nativ**, for a simple conditional request such as “If notifications are on,
disable them”, Brain allows at most one left click or key command across
all visible controls. Qwen first compares the action offered by the
visible control with the requested action in a separate read-only turn.
Ambiguous comparisons stop the request without input. Command-only
providers evaluate the condition in the planner. Local Ollama also reads
a magnified crop of the proposed click target without seeing the request.
An ambiguous target or a keyboard shortcut without a visible target stops
the request. After input the model
can only report the result or ask for help. The next request receives
the normal action budget. Repeating the same condition in this session
requires evidence that the original control changed and returned to its
initial appearance. Moving the window can prevent this comparison.

`Minimizează fereastra Kate` and `Minimizează fereastra` use KWin to
minimize a named or selected window and check its state. This works
without locating a title bar button. A subsequent command inside that
window restores it to the foreground.

The GUI retains at most 48 steps and 32 JPEGs (48 MiB) in memory.
An evicted frame appears as unavailable. A successful input report
means the client posted the event. Check the subsequent frame to verify
its effect. KWin handles window management. Application interaction
uses the visual planner and ordinary keyboard and pointer events.

#### Optional local text verification

Select a specific window and authorize the session. For one command, check
**Verifică text nou prin AT-SPI** and enter the exact text you expect to
appear, up to 160 characters. For example, enter `Saved` and ask the agent to
click Save. This requires an accessible window with matching title, process
identity and screen geometry. It is unavailable in automatic foreground
selection. If the text already exists or the initial check is inconclusive,
the client stops before sending application input.

After input, the desktop takes a fresh frame, checks the same window and
reports whether the text appeared. Brain waits for that result before
marking the final step complete. The verification reply contains a
one-time ID, a frame number and a boolean. A mismatch, stale frame or
timeout ends the request without a second click.
Only the local helper reads the accessibility tree. It leaves the desktop
accessibility setting unchanged. The ordinary screen capture still includes
visible text. Wayland apps that omit global coordinates may be unverifiable.
The usual visual workflow remains available with the option off.

#### Hermes Agent

Choose the engine before authorizing desktop control. **Freefall nativ**
is the default and needs no Hermes installation. **Hermes Agent** runs a
visual conversation with the selected Qwen3-VL or Codex model. Stop sharing
to switch engines or providers. The desktop
sets `FREEFALL_HERMES=0` or `FREEFALL_HERMES=agent` for Brain.

From the repository root, install Hermes with `uv`, `unzip`, `sha256sum` and `curl`.

```bash
scripts/install-hermes.sh
```

The installer verifies the Hermes 1.0.7 archive and uses its lockfile
in a separate Python 3.14 environment at `.scratch/hermes-venv`.

**Local Qwen** requires Ollama on `127.0.0.1:11434`. Run
`ollama pull qwen3.8:27b`, the default for Hermes Agent. It did best in our
local tests with multi-step requests and uses about 18 GB of GPU memory.
On smaller GPUs, choose `qwen3-vl:8b-instruct`.
Start Ollama with `OLLAMA_CONTEXT_LENGTH=16384`. Two full HD screenshots and
the instructions exceed 8192 tokens, and Ollama then rejects the request.
The local worker has no automatic fallback to Codex.

**Codex · ChatGPT** uses Hermes' `openai-codex` provider. Stop screen sharing
and run `scripts/login-hermes-codex.sh` once to sign in through the browser.
Hermes keeps its own OAuth profile in `~/.local/share/freefall/hermes-codex`.
The login flow leaves the Codex CLI credential file alone. The worker uses
the first model in Hermes' built-in Codex list, which may differ from the
native CLI default. Requests use your ChatGPT allowance.

With Freefall installed in `.venv`, test the 8B profile on synthetic
screenshots before authorizing real input. This test simulates the client
and skips if a different model is already loaded in Ollama.

```bash
FREEFALL_TEST_OLLAMA=1 FREEFALL_TEST_QWEN_SIZE=8b .venv/bin/python -m pytest -o addopts="" -q tests/test_ollama_visual_live.py -k hermes_agent
```

To test the Codex path offline with a simulated login and responses, run
`FREEFALL_HERMES_OFFLINE_TEST=1 .venv/bin/python -m pytest -o addopts="" -q tests/test_hermes_codex_offline.py`.

To measure how often short tasks succeed in real applications, build
`freefall-linux`, start Ollama with Qwen3.8 27B and run:

```bash
.venv/bin/python scripts/reliability.py --runs 5
```

It repeats seven tasks in Kate, Dolphin and Firefox on a private X11 display
with its own KWin and home folder. It needs `xvfb-run`, `dbus-run-session`,
`kwin_x11` and the three applications, and does not touch your desktop. Use
`--only kate-scrie` for a single task. Results are judged from files and window
titles, never from the model's answer. The report, logs and screenshots of
failed runs are saved in `.scratch/reliability/`. Close and Enter approvals are
granted automatically on this test data and counted in the report. This uses
the console client, so it does not cover the desktop window or Wayland.

Start `clients/linux/scripts/desktop.sh`, choose the desired model
and **Hermes Agent**, then authorize the intended monitor and window.
Brain starts a private worker on the first request. Each request gets
a fresh conversation with the task, action limit and current screenshot.
Hermes can call only the `freefall` tool. Brain checks each proposed action
and returns the result, remaining budget and updated screenshot. The model
can misread the screen or report success incorrectly. Check the effect in
the application or use the separate AT-SPI verification option.

**Stop** closes the worker. An interrupted request is never replayed
automatically. See the [KDE desktop checks](../docs/test-desktop-kde.md)
and [architecture](../docs/architecture/planning.md).

### Visual control from the KDE Plasma 6 console

Start from the repository root with Freefall installed in `.venv`, the system
packages for AT-SPI, D-Bus, Python GI and PipeWire available, and Ollama
serving the selected local model. The console uses system Python
(`python3-dbus` and `python3-gi`) to talk to the desktop.

```bash
cargo build --manifest-path clients/Cargo.toml -p freefall-linux --features pipewire
clients/linux/scripts/console.sh
```

The console shows windows on the current KDE virtual desktop and activity.
Enter a number or type `Deschide KCalc`. For an installed application
Freefall uses the desktop launcher or activates its existing window. If
multiple windows match, use `/ferestre` and `/alege 2` to choose one.
The desktop helper uses temporary KWin scripts for window management.
The visual agent works from screenshots and sends mouse and keyboard events
independently of the application's accessibility support.

**Visual mode shares the entire chosen monitor and uses global input.**
Keep the target visible on that monitor, close sensitive content and use
test data. Selecting a window brings it to the foreground before a request.
It does not confine input to that window. Keyboard input can reach any
focused window, including on another monitor.

Selecting the first window starts a local brain with an owner proof. Enter
`CONTROL` at the terminal prompt to enable Drive. On Wayland, approve
the system's screen and remote input dialogs and bind the stop shortcut.
Wait for `Partajare activă` and the selected app's prompt before entering
an action. Cancelling leaves the console at the window picker.
On X11 the client uses display 1 and Esc twice stops it. The stream stays
open between requests and application switches. Capture for the planner
runs during requests. A separate safety prompt may ask you to type `DA`
for a specific action. Enter or timeout declines it.

On Wayland, the console and voice scripts install a hidden desktop entry at
`$XDG_DATA_HOME/applications/ai.freefall.app.desktop` (by default under
`~/.local/share`) before launching Drive or Background from a checkout.
This identifies Freefall to the portal. Existing entries and a custom
`FREEFALL_APP_ID` take precedence. In Plasma, Meta+Esc opens System Monitor.
Freefall proposes **Meta+Shift+Esc**. If the dialog flags a conflict, choose
a free combination before accepting. If Plasma saved an empty binding,
assign **Stop Freefall** under System Settings → Keyboard → Shortcuts →
Freefall and retry. The client prints the combination reported by the portal.

For example, enter each line separately.

```text
Deschide KCalc
Dă click pe butonul 7 din calculator.
Apasă tasta 8.
Deschide Kate
Apasă Ctrl+N
Scrie „test freefall”
Folosește KCalc
Închide KCalc
```

Only explicit protocol chords such as `press ctrl+t` take the instant
keyboard path. Browser requests such as `Deschide un tab nou` stay in
the user's words. The visual provider classifies the request and checks
focus on a fresh image before typing, including quoted text. These checks
can add model calls, including when using the Codex profile.
For a literal HTTP(S) destination, such as `Navighează la
google.com și pe urmă caută comparație între Tesla și BYD`, the client
reports a browser for that request only. Freefall uses Ctrl+L, types the
address, and presses Enter. Each input goes through the safety gate and
requires an acknowledgement and a fresh frame. A simple search continuation
allows the exact query and Enter, with no clicks or tab shortcuts. The
planner can ask for help if a dialog blocks the search field. Navigation
needs three actions and a search needs five in total.

The visual planner sees a new
frame after each input and can send one action per turn. The console logs
the action count and frame number. Three consecutive turns without progress
stop the request and leave the session open. A successful input report only
indicates the desktop accepted the event. The model can misidentify a control
or its effect.

| Console input | Effect |
|---|---|
| `/voce`, `/text` | Switch input modes while keeping the session. In voice mode press Enter to record, Enter to finish, then review the transcript. |
| `/aplicatii`, `/ferestre` | List launchable applications or refresh the numbered window list. |
| `/alege 2`, `Folosește Kate` | Choose an existing window. |
| `Închide fereastra` | Request a normal close. The application can still ask you to save. |
| `/stop`, `/workspace` | End sharing, or reset sharing and select the currently active virtual desktop. |
| `/iesire` | Exit the console and stop its local brain. |

The default model is `qwen3-vl:8b-instruct`. Use `--model` to choose
another local Ollama model. `--input voice` starts in voice mode.
`--max-actions` accepts 1 through 12, default 6 in visual mode.

Use `clients/linux/scripts/console.sh --private` to control a single
accessible window via AT-SPI in the background. It defaults to one action
per request. On Wayland pick the same window in the system dialog. The
portal does not report its owning process. A change of target in private
mode requires a new stream.

### Type or speak to Freefall in a Linux session

The following lower-level wrapper also supports an isolated Firefox demo
and exact text checks in private mode.

Run these commands from the repository root with the Python package installed
in `.venv` and Ollama serving the local model. Rebuild the client and start
the matching brain. Older brains cannot enforce the requested checks.

```bash
cargo build --manifest-path clients/Cargo.toml -p freefall-linux --features pipewire
.venv/bin/freefall serve --host 127.0.0.1 --port 28769 \
  --provider ollama:qwen3-vl:8b-instruct --decider local --stt-language ro --only-named-hosted
```

In another terminal, try a real interaction with the bundled local page.
The demo needs Firefox, X11 or XWayland, D-Bus and AT-SPI. It creates a
temporary Firefox profile and closes that instance when you exit.

```bash
clients/linux/scripts/voice.sh --demo --port 28769 --max-actions 3
```

Accept sharing in the terminal. Type a request, or press Enter to start
recording and Enter again to stop. Review the Romanian transcript before
sending it. Enter accepts it, a replacement line corrects it, and `-`
discards it. The selected app remains shared between requests. Ctrl+C
ends the session. Use the stop shortcut shown by the client during an action.

Try this on a fresh demo, starting at zero.

> Apasă pe butonul Plus și verifică «Valoare 1», apoi apasă pe butonul Minus și verifică «Valoare 0», apoi scrie Maria în câmpul Nume și verifică «Maria».

For a single request or a batch, supply `--text` or `--audio` once per
request. Each line gets its own action budget. A stopped request halts the
batch. Use `--expect` with a single request to specify a literal check.

```bash
clients/linux/scripts/voice.sh --demo --port 28769 --text 'Apasă Plus' --expect 'Valoare 1'
```

For an existing test application replace `--demo` with `--app pid:1234`
using its actual PID. This permits **real actions** within the shared app.
Use a test profile and test data. Without either option the wrapper uses
dry-run. The agent can press accessible controls and insert text into
editable fields. It cannot launch another application or send global keys
in this mode. Accessibility support varies by app and page.

The default limit is one action per request. Set `--max-actions` from 1 to 12.
A plain action acknowledgement does not verify a test outcome. For checks,
Freefall compares exact, case-sensitive text against the target's updated
accessibility data after an action. Say “verifică dacă apare Valoare 1” or
write `verifică «Valoare 1»`. Quote punctuation. End the test with the final
check. At most one check passes per action. For strict step-by-step tests
set the action limit to the number of checks. A larger limit allows
intermediate actions before a match. Matching proves presence within the
shared app, without identifying a particular DOM node or proving causality.

Typed requests need only Python 3 and the compiled client. For local speech,
the wrapper looks for Python in `.scratch/voice` with `numpy` and
`faster-whisper`, and the cached Whisper `small` model in `.scratch/hf`.
Recording uses `parec` and audio files use `ffmpeg`.

### Linux test coverage

What has run where:

- macOS: every pure part (pixels and JPEG, window ownership, paint tracking,
  the AT-SPI walk over a scripted bus, key maps, XInput2 mapping, portal
  parsing, target resolution, the stop-monitor rule) is unit-tested;
  `make check-linux` type-checks and clippy-checks all Linux code except the
  `pipewire` module.
- Real Linux (Ubuntu 24.04, Xvfb, throwaway machine): `scripts/e2e.sh`
  passes, and `pw.rs` type-checks against libpipewire. The Wayland portals
  at runtime have not run; the AppImage script has run there (see the PR).
- Wayland Private mode: the portal does not say which process owns the
  window the user picked, so the binding is the user's pick in the dialog.

The AppImage script remaps build paths in the binary (`--remap-path-prefix`),
drops pip's `direct_url.json`, and fails if the home or repo path appears in
the client, the brain or its metadata.

Hosted services (public #1250): the brain the AppImage or the Windows client
starts by itself keeps the shell's keys but runs with `serve
--only-named-hosted`, so the safety check and speech-to-text use a hosted
model only when you named one (`decider` / `stt` in the config file,
`FREEFALL_DECIDER` / `FREEFALL_STT`, `--decider` / `--stt`). Both
clients print at the start of every run which hosted services the brain sends
the screen, text or audio to, from its `session.created`; a job an older brain
does not report is printed as "an unknown service". `Freefall.AppImage brain`
and `freefall-brain.cmd` run by hand do not add the flag.

Consent before the first frame: a run without `--text` connects, prints
"connected, no screen sent" and exits. It sends no frame, and the client
builds no screen or input backend for it (on Wayland no screen-share dialog).
A real run with `--text` names those hosted services, and the brain itself
when `--brain` is on another machine, then waits for Enter before its first
frame (`--yes` accepts without asking; no terminal and no `--yes` sends no
frame). What is shared and how to stop is printed after the yes. The yes is
kept per recipient in `~/.freefall/client-consent.json`
(`%USERPROFILE%\.freefall` on Windows), and a run that names a service not
accepted yet asks again, as the Mac app's disclosure does. `--fake` runs send
the fixture frame and do not ask.

Owner proof: a launcher that starts the brain (AppRun, `freefall.cmd`, the
Windows client's own start) gives it a fresh 32-byte token in
`FREEFALL_OWNER_TOKEN`, and the client the same token with
`FREEFALL_OWNER_BRAIN` naming that brain's URL. The client proves the token
with HMAC-SHA256 over a fresh nonce in `session.create` and stops with "brain
not verified" before any frame unless the brain proves it back in
`session.created` (the Mac app's handshake, `core/src/owner.rs`). A brain the
launch did not start is used but named: "brain not verified: this launch did
not start the brain". The Windows client starts its brain on the next free
port when another program (not a Freefall brain) holds the asked one.
`FREEFALL_OWNER_BRAIN` names the brain the token is for, so a token in the
environment is never offered to a brain at another address. Until the proof
matches, the client acts on nothing the brain sends. A brain started with a
token serves only the Freefall that started it, so a second launch while it
runs (a second AppImage, Start menu entry or terminal run) is refused: the
client says another Freefall is running and to close it first, and exits 3.

Dependencies are pinned exactly in `Cargo.toml` and fixed with checksums in
`Cargo.lock`; build with `--locked`. Add one only pinned, with a reason.
Linux: `x11rb` 0.13.2, `zbus` 5.13.2 (pure Rust), `jpeg-encoder` 0.6.1 (pure
Rust, all OSes), `pipewire` 0.9.2 (optional, needs libpipewire-0.3 and clang).
