# Freefall protocol

`freefall-protocol.v1.json` is the client-brain wire contract as JSON Schema
(draft 2020-12). One WebSocket per session at `ws://127.0.0.1:8765/v1/session`.
Each text frame is one JSON envelope `{type, id, session, ts, data}` and
validates against the schema; binary frames carry media with a 13-byte header
(`x-media`).

## What the file holds

- `$defs/Envelope`: the envelope, the list of event types, and which `data`
  schema each type uses. Brain frames always carry `id`, `session` and `ts`.
- One `$defs` entry per payload, with `x-events` (the event names that use it),
  `x-direction` (`client-to-brain` or `brain-to-client`), `x-swift` (the
  Swift type) and `examples`.
- `x-media`, `x-modes` (`dry-run` is the default), `x-capabilities`,
  `x-client-errors` and `x-observed-via`: the enumerations clients share.
- `x-draw`: drawing on screen (shapes, ink, the answer card): the lines, options,
  limits and user controls. The macOS client implements it; Windows and Linux
  are marked TODO there and do not send the `draw` capability yet.

Unknown fields are rejected (`additionalProperties: false`), so a field added
on one side and not here fails the tests.

## Who checks it

| Implementation | Test |
|---|---|
| Python brain | `tests/test_protocol_spec.py`: the events the brain receives and emits match the spec, emitted keyword fields are known, every frame of a fake dry-run session validates, the media header and modes match |
| Swift client | `tests/test_protocol_spec.py` reads `Protocol.swift` (events, fields, JSON types, what may be null); `ProtocolSpecTests.swift` decodes every example into the Swift types |
| Rust clients | `clients/core/tests/spec.rs`: events, media header, modes, client payload keys, brain examples parse |
| Rust brain | `clients/protocol/tests/spec.rs`: every client example decodes for each of its events, every payload accepts all of its schema's properties and rejects unknown ones |

`make test-protocol` runs all four.

## Changing the protocol

1. Edit the schema first, with an example for any new payload.
2. Update the brain, the Swift client and `clients/protocol/src/` (`lib.rs`
   for the clients, `brain.rs` for what the brain receives).
3. `make test-protocol`. A new optional field keeps v1; removing or renaming a
   field, or changing what a field means, needs v2 at a new path.

## Rules every client keeps

- Dry-run is the default mode: plan every event, post nothing.
- Guide mode never acts: the client itself refuses every input-posting line
  (click, press, type, element lines) in a guide session, whatever the brain sends.
- `session.create.platform` (`macos`, `windows`, `linux`; absent: the brain
  assumes its own OS) tells the brain which keyboard to plan for: ctrl
  shortcuts on Windows and Linux, where `cmd` is the Windows or Super key.
- Full-screen capture is the default; Private mode binds to one app instance
  (pid plus start time) and fails closed (no window, no frame; a foreign frame
  or a reused pid stops capture for good).
- Accessibility reads only the bound target. Secure text fields and everything
  under them are never read or listed. In Private mode another app's name
  never goes to the brain (`client.state.frontmost_app` is the target's name
  or null).
- Esc twice stops everything (`computer.input.nack` with scope `escape`). A client
  that draws clears its drawings on one Esc and says so (`draw.event` cleared).
- Drawings never post input and are never drawn over a password field.
- A client without UI denies every `confirm.request`.
- The brain listens on loopback only unless the user opts into a remote brain.

## Interactive Linux requests

The owner-authenticated Linux client can request visual control with
explicit Drive consent and a screen source. The brain advertises
`visual_actions: true` in `session.created`. Each `input.text.append`
carries the user's text and a `visual_action_limit` of 1 through 12.
With this limit, the client may send `visual_browser: true` when the selected
window is a known browser. This hint applies only to that request, omits the
application name and grants no additional access. Absent or false means
the client supplied no browser hint.
Only one of the visual and element limits may be present. Neither works
with replay, routine-only requests or speech fallback.

Before starting a task in this mode, the client can send `visual.resolve`
to match a role such as “my browser” to a local window. It sends a
`request_id`, the user's `text` and up to 256 application IDs in window
order (`apps`), without titles. The optional `selected` is a zero-based
index into that list. The optional `default_browser` is the desktop file
ID of the GIO default HTTPS handler with the `.desktop` suffix removed.

The client matches `visual.resolved` by `request_id`. For `focus`, it
looks up `index` in the same window list. For `default_browser`, it uses
the system default. For `continue`, it keeps the current target. For
`ask`, it can show the user the reply's `message`. An optional `index`
on `ask` identifies a possible alternative window. Present the choice
before posting visual input or switching windows. This exchange starts
no task and grants no input budget.

The client arms input for one task at a time. A successful action invalidates
earlier frame mappings for input, and a failed post closes the budget.
The visual planner gets a fresh screenshot before its next action. No
accessibility tree is sent for a screen source. Safety confirmations
remain separate from granting Drive access at startup.

With `FREEFALL_DESKTOP_TRACE=1` on the brain, owner-authenticated Linux Drive
sessions sharing the full screen also receive `visual.trace`. A `proposed`
command shares its ID with the safety check and any eventual command or
`blocked` event. Lines skipped before the check have only a `blocked` event
with a unique `skip_` ID. Only `computer.commands` requests execution.
The source is `model`, `keyboard` for prepared browser input, or `instant`
for a direct shortcut. Coordinates refer to JPEG pixels in frame `seq`.
The elapsed time `ms` runs from the planner request to line completion
(zero for direct input). Traces include normalized key chords, character
counts and fixed reason codes. They omit typed text and spoken summaries.

The desktop also sets `FREEFALL_DESKTOP_DEBUG_EVENTS=1` when command
logging is enabled. Extended traces include task and turn IDs, frame size,
display ID, drag destination, scroll deltas and click button/count where
applicable. For typing, optional `literal_in_request` indicates whether
the proposed text occurs verbatim in the request. The desktop logs
`input_chars` locally for successful typing commands. This counts Unicode
code points sent and cannot establish the resulting field contents.
When the visual loop accepts a post-input frame, it emits an
`observed` trace with the original command ID and `seq`, plus `after_seq`.
This event confirms a new observation. It neither requests input nor
asserts that the intended change occurred. The client stores only selected
metadata locally and omits key names from persistent action logs.

Both native Freefall and Hermes Agent use the same visual command, trace
and verification events. The agent conversation stays on a private channel
between Brain and its worker. Agent tool calls must pass the same safety
gate before Brain sends `computer.commands`.

Hermes may include a proposed `plan` of 1–12 user-visible tasks and a
current `goal` on `visual.trace`. Each field is optional. Each task and
the goal must contain 1–160 characters and omit raw tool data. Clients
display these descriptions separately from the ordinary technical log.
Neither field authorizes an action or confirms completion.

For owner-authenticated Linux Drive sessions with screen capture, a client
advertising `visual.verify` may receive `visual_verification: true` in
`session.created`. It can then opt in for one request by including
`visual_verify: true` alongside `visual_action_limit` in `input.text.append`.
The expected text and accessibility tree stay on the client. Ordinary
screenshots may contain the visible text.

Before completing a checked request, the brain sends `visual.verify` with
a unique `request_id`. The client disarms input, sends a fresh frame and
metadata, checks the selected window and replies with `visual.verified`.
The reply echoes the ID and includes `matched` and `frame_seq`. A match
requires a nonzero sequence for the latest frame on the same display,
captured after the reference frame and the last input. A negative reply
may use zero if no frame was sent. A timeout or mismatch ends the request
without another input. A late reply cannot confirm another request.

For Linux sessions in background mode with private app capture, the brain
advertises `element_actions: true` in `session.created`. An interactive
client waits for this flag before sharing frames or submitting a task.
It sends `element_action_limit` (integer from 1 through 12) with the user's
original `input.text.append`. A reviewed local transcript uses the same
message. Replay, routine-only requests and speech fallback are incompatible
with this field. Other requests keep their existing behavior.

Both ends bound app actions per request. After a press or text insertion,
the client invalidates old element bindings. The brain waits for a new frame
with its matching element table before replanning. Only the user's [literal
checks](../clients/README.md#type-or-speak-to-freefall-in-a-linux-session)
can produce a confirmed count. A missing required check prevents success.

## Saved routines

A client that owns local routines advertises `routines` in `session.create`.
Wait for `session.created.routines == true` before sending `routines.set`.
That message replaces the named plans in this session only. An empty list
clears them. Registration never starts a task or reads another client's files.

In Private mode, the last `task.updated` for a successful, user-started
planner task can include a `routine` candidate. Offer it for review before
saving. A done status alone is insufficient. Each step names a role and
label, or explicitly returns control to the planner. A search step references
a one-based word in the original request. No element numbers, coordinates,
field values or raw typing commands belong in a routine. A single left click
can become a press on the named element under it. For other gestures the
element, when known, is only a hint for the planner.

The user can type or say `run <name>` in the same target app. An explicit Run
button sets `input.text.append.routine_only` to reject a missing routine
instead of treating the stale name as a new request. A unique,
enabled target in the current table goes through normal safety checks,
confirmation and client acknowledgment. An unresolved step passes the
original request and progress to the configured planner. A denial, a stop
or an uncertain acknowledgment ends the run. Guide never acts. Clients
without this capability keep the ordinary task flow.
