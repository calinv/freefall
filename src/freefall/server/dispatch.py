"""Per-run bridge from the streaming planner to an acknowledging client."""

import base64
import math
import os
import uuid
from contextlib import suppress
from io import BytesIO

from PIL import Image
from .. import draw
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import REFUSED_TURNS_LIMIT, STOPPED_BEFORE_SEND, Brain, RunResult
from ..clock import ActionTiming
from ..commands import COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, MUTATING, Command, describe_command, parse_line
from ..elements import _clean_text
from ..platforms import resolve_platform
from ..act.keys import normalize_key
from ..safety.gate import MODIFIER_KEYS, SafetyGate, _unside
from ..tasks.execution import EvidenceSource, Execution
from ..tasks.routines import Recording
from ..capture.ring import shows_after
from .conditional import ConditionalInput, check_target, read_target, request_key
from .interactive import (
    BrowserNavigation,
    ConditionalAction,
    ElementRequest,
    FieldEntry,
    FixedClick,
    InputPolicy,
    PointerOnly,
    StepInput,
    ToggleGoal,
    identify_step_inputs,
    input_policy,
    paired_toggles,
)
from .observation import focused_editor
from .visual_plan import accepts_evidence, milestone_hint, planner_model


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."

# Windows Drive types one character per SendInput call with a 15 ms pause
# (keys.rs TYPE_GAP_MS, public #939, #1129): 1,000 characters take about 15 s,
# inside the 30 s the brain waits for a command. A longer line is refused here
# before it gets a command id, and the model is told to split it.
WINDOWS_DRIVE_TYPE_CHARS = 1_000


def type_too_long(cmd: Command, mode: str, platform: str | None) -> str | None:
    """The refusal for a Windows Drive `type` line over
    WINDOWS_DRIVE_TYPE_CHARS characters, else None."""
    if cmd.verb != "type" or mode != "drive" or resolve_platform(platform) != "windows":
        return None
    n = len(cmd.args.get("text", ""))
    if n <= WINDOWS_DRIVE_TYPE_CHARS:
        return None
    return (
        f"type of {n} characters refused: Windows Drive types at most {WINDOWS_DRIVE_TYPE_CHARS} "
        f"characters in one type line. Nothing was typed. Split the text into type lines of at most "
        f"{WINDOWS_DRIVE_TYPE_CHARS} characters each."
    )


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


# Coordinate lines that post no input and read the turn's own frame (the
# brain crops inspect's zoom from it before the client runs the line): a
# screen that changed since cannot make them act on the wrong thing.
READS_ITS_FRAME = frozenset({"inspect"})


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    if cmd.verb in READS_ITS_FRAME:
        return False  # posts no input; its zoom comes from the turn's own frame (public #938)
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


def _reported_name(name: str) -> str:
    """A client's held-key name as the gate names it: mouse_left -> mouse,
    ctrl -> control, alt -> option, win -> cmd, rightctrl -> control. A name
    normalize_key does not know stays as sent, lowercased."""
    k = name.strip().lower()
    if k.startswith("mouse"):
        return "mouse"
    return _unside(normalize_key(k) or k)


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
            platform=getattr(session, "platform", None),
            fast_path=cfg.risk_fast_path,
        )

        self.held = session.held
        self.line = session.typed_line

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). The Windows and Linux
        clients send ctrl, alt and win, the gate's rules say control, option
        and cmd, so each name goes through normalize_key and loses its side
        (rightctrl is control). A report the gate cannot read counts as every
        modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {_reported_name(k) for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    async def ask(self, cmd, verdict):
        s = self.s
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=what + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        return approved is True

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


# How the apps name each keyed vendor (Settings > Models).
VENDOR_NAMES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "vercel": "Vercel AI Gateway",
    "typesafe": "Typesafe",
}


class MissingKey(ValueError):
    """The chosen model needs an API key that is not set (code `missing_key`).

    The message leads with "No key for <provider>." so it survives the Mac
    overlay's 40 characters."""

    def __init__(self, vendor: str, env: str, platform: str | None = None):
        """`platform`: the client's, from session.create (the Mac app sends none)."""
        self.vendor, self.env = vendor, env
        name = VENDOR_NAMES.get(vendor, vendor)
        if os.environ.get("FREEFALL_APP_KEYS") is not None:
            # Freefall.app started this brain (cli.APP_KEYS_ENV) and strips
            # inherited keys from it: a variable would never reach it.
            super().__init__(f"No key for {name}. Paste it in Settings > Models.")
        elif platform == "windows":
            # The Windows client has no settings screen. The brain keeps the
            # user's environment, and setx keeps the key for every later start.
            super().__init__(f"No key for {name}. Run setx {env} <your key> in a terminal, then start Freefall again.")
        elif platform == "linux":
            super().__init__(f"No key for {name}. Run export {env}=<your key>, then start Freefall from that terminal.")
        else:
            super().__init__(f"No key for {name}. Add it in Settings > Models, or export {env}=<your key>.")


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.clipboard_said = False
        self.counts_as_action = lambda cmd: cmd.verb in MUTATING
        # The brain's stop check (SessionBrain sets it): asked again after the
        # last await before a line is posted.
        self.stopping = lambda: False
        self.releasing = lambda: False

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb == "task":
            await s.publish_tasks()
        if s.local:
            s.sent_cmd_id = s.cmd_id  # runs here, in the brain: not withdrawn
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
            if cmd.args.get("ax_only"):
                # The line took the gate's fast path: no click or keys at the
                # element's centre if AX focus fails (ax_focus_failed).
                item["ax_only"] = True
        decided = s.clock.now()
        await s.label("Working")
        if self.stopping():
            # A stop or interrupt landed while the label went out: post nothing.
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        if cmd.verb != "release" and not self.releasing() and s.frame_hold(frame) is not None:
            # A hold can arrive during the gate, confirmation or label. Even
            # after recovery this line still belongs to its pre-hold frame.
            return ExecResult(cmd, error=s.held_message())
        s.sent_cmd_id = s.cmd_id
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(cmd, error=(reply or {}).get("error") or "no acknowledgement")
        if self.counts_as_action(cmd):
            acked = s.clock.now()
            s.acted.append((acked, cmd.verb, cmd.raw))
            s.action_times.append(
                dict(
                    line=cmd.raw,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        at = reply.get("at")
        client_t = (
            float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) else None
        )
        result = ExecResult(cmd, posted_t=s.clock.now(), posted_client_t=client_t)
        observed = reply.get("observed")
        if cmd.verb == "open" and isinstance(observed, dict) and observed.get("open") in OPEN_KINDS:
            result.opened_kind = observed["open"]
        if cmd.verb == "open" and s.mode == "drive" and isinstance(observed, dict):
            display = observed.get("opened_app")
            if isinstance(display, str) and display.isprintable() and len(display) <= 256:
                result.opened_app = display
        return result


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task, and so does every refusal in Drive mode, where
# the real pointer and keyboard are in play.
# What a client's `observed.open` may say an `open` opened (docs/PROTOCOL.md).
OPEN_KINDS = frozenset({"app", "folder", "url", "draft"})

RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
    "background_focus": "focusing that element would bring its app to the front, which Background mode never "
    "does. Click it by its position, or type into it with type #N; if it really needs focus, say so with say "
    "and ask the user to switch to Drive mode.",
}
MAX_RECOVERIES = 2  # refusals in a row before the task stops
FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it


def _cmd_serial(cmd_id) -> int:
    """c_000000000012 -> 12; 0 for anything else (no command run yet)."""
    if isinstance(cmd_id, str) and cmd_id.startswith("c_") and cmd_id[2:].isdigit() and len(cmd_id) <= 24:
        return int(cmd_id[2:])
    return 0


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if not isinstance(error, str) or mode not in ("background", "dry-run"):
        return None
    return RECOVERY_HINTS.get(error.split(":")[0].strip())


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    client_ts = frame.meta.get("client_ts") if frame is not None else None
    if not isinstance(at, (int, float)) or not isinstance(client_ts, (int, float)):
        return None
    return at + (frame.t - client_ts)


class SessionBrain(Brain):
    execution: Execution | None = None
    evidence_only = False
    element_request: ElementRequest | None = None
    visual_browser = False
    visual_verify = False
    policy: InputPolicy | None = None
    visual_idle_turns = 0
    last_visual = None
    review_only = False
    recording: Recording | None = None
    _recoveries = 0
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def __init__(self, *args, visual_log, **kwargs):
        super().__init__(*args, **kwargs)
        self.visual_log = visual_log
        self._empty_proposals = 0
        self._revision_attempted = False
        self._prior_inputs = []
        self._verification_failure = None
        self._conditional_input = None
        self._milestone_before = None
        self._step_history_start = 0
        self._typing_pending = False
        self._step_inputs: dict[int, StepInput] = {}
        if isinstance(self.executor, WireSink):
            self.executor.counts_as_action = self.counts_as_action
            self.executor.stopping = self._stopping
            self.executor.releasing = lambda: self._releasing

    @property
    def visual_count(self):
        return self.execution.actions if self.execution else 0

    @property
    def _policy_count(self):
        return self.execution.step_actions if self.execution else 0

    def _has_focus_action(self):
        if not self._policy_count or not self.last_visual:
            return False
        verb, args = self.last_visual
        if verb == "click":
            return args["button"] == "left" and args["count"] == 1
        if verb == "press":
            return tuple(args["keys"]) in {
                ("tab",),
                ("shift", "tab"),
                ("ctrl", "l"),
                ("ctrl", "f"),
                ("control", "l"),
                ("control", "f"),
            }
        return False

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        return self.executor.s.target_app or self.frontmost_app()

    def clicks_keep_app(self):
        """Keys go to the target's process whatever a click hits: Background
        mode with a target app, or Private capture (Drive posts keys to the
        target's pid there). In Drive with Screen capture, or without a
        target, keys follow the app in front or the app last pointed at, and a
        click on a covered part of a window moves them."""
        s = self.executor.s
        return bool(s.target_app) and (s.mode == "background" or bool(s.private_capture))

    async def front_bundle(self):
        """The bundle id the client reports for the app input goes to
        (client.state `frontmost_bundle`: in Private mode the target's, only
        while it is in front). Trusted only from a report whose focus was read
        after the last command this session sent finished (`after_cmd` is that
        command): an older one may name Notes while a scroll since sent keys
        to Slack (a move or scroll does not mark focus as moved). No report
        that fresh: None, and Return asks."""
        s = self.executor.s
        bundle = s.state.get("frontmost_bundle")
        if not isinstance(bundle, str) or len(bundle) > 255 or self.client_focus() is None:
            return None
        focus = s.state.get("ax_focus")
        if not isinstance(focus, dict) or _cmd_serial(focus.get("after_cmd")) != s.serial:
            return None
        return bundle

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self):
        """The focused element of the target app (the frontmost app without
        one) from the client's last client.state `ax_focus`: {role, title,
        context?}, where context is the title and text of the dialog around
        it. Untrusted app text, read only by the safety gate.

        None when the report may predate the last line that moved focus.
        `after_cmd` names the last command the client had run when it started
        reading focus; a focus-moving line with a later id makes the report
        stale however recently it arrived (a slow read reports old focus).
        A report without `after_cmd` counts only before any line moved focus.
        Also, a report counts only once it arrived FOCUS_REPORT_LAG_S after
        that line ran."""
        s = self.executor.s
        if getattr(s, "state_t", 0.0) < getattr(s, "focus_moved_t", 0.0) + FOCUS_REPORT_LAG_S:
            return None
        f = s.state.get("ax_focus")
        if not isinstance(f, dict):
            return None
        after = _cmd_serial(f.get("after_cmd"))
        if after < getattr(s, "focus_moved_serial", 0) or after > s.serial:
            # Older than the last focus move, or naming a command this
            # session never sent (c_999999999999): not a report to trust.
            return None
        role, title, context = (_clean_text(f.get(k)) for k in ("role", "title", "context"))
        if not role:
            return None
        el = {"role": role[:64]}
        if title:
            el["title"] = title
        if context:
            el["dialog"] = context
        return el

    trace_source = "model"

    async def _trace(self, cmd, timing, frame, *, cmd_id=None, reason=None):
        """Show only structured facts. Raw lines and gate messages can contain private text."""
        s = self.executor.s
        if self._releasing or os.environ.get("FREEFALL_DESKTOP_TRACE") != "1" or not s.visual_session:
            return
        fields = {}
        if point := target(cmd, frame):
            fields.update(x=point["x"], y=point["y"])
        if cmd.verb == "press":
            fields["keys"] = "+".join(cmd.args["keys"])
        if cmd.verb in {"type", "el_type"}:
            fields["chars"] = len(cmd.args["text"])
        if reason:
            fields["reason"] = reason
        run = self.execution
        if run and run.milestones:
            before = self._milestone_before
            phase = "review" if self.review_only or not run.remaining else "plan"
            self.visual_log(
                f"visual decision · turn {timing.turn} · step {run.completed + 1}/{len(run.steps)} · {phase} · "
                f"before={before.seq if before else '-'} current={frame.seq} · "
                f"step actions={run.step_actions} · {cmd.verb} · {reason or 'proposed'}"
            )
        elapsed = 0
        if timing.line_done_t is not None and timing.request_t is not None:
            elapsed = max(0, round((timing.line_done_t - timing.request_t) * 1000))
        await s.emit(
            "visual.trace",
            phase="blocked" if reason else "proposed",
            seq=frame.seq,
            cmd_id=cmd_id or "skip_" + uuid.uuid4().hex,
            verb=cmd.verb,
            source=self.trace_source,
            ms=elapsed,
            **fields,
        )

    async def _dispatch(self, cmd, timing, frame, assessment=None, plan=None):
        request = self.element_request
        if (request is not None or self.cfg.visual_limit is not None) and not self._releasing:
            allowed = (
                {"el_press", "el_type", "done", "say"}
                if request
                else {"move", "click", "double", "drag", "scroll", "type", "press", "inspect", "say", "done"}
            )
            if self.review_only:
                allowed = {"say", "done"}
            # Never run the tail of a plan against the pre-action table. Even
            # "done" in that tail assumes the discarded actions took place.
            outside_policy = self.policy and not self.policy.permits(cmd, self._policy_count)
            needs_focus = (
                not self.review_only and self.policy is None and cmd.verb == "type" and not self._has_focus_action()
            )
            premature_done = self._typing_pending and cmd.verb == "done"
            if (
                self._discard_tail
                or premature_done
                or cmd.verb not in allowed
                or outside_policy
                or needs_focus
                or (self._turn_mutated and cmd.verb != "done")
            ):
                if assessment:
                    assessment.cancel()
                self._not_run(cmd)
                timing.extra["skipped"] = True
                reason = "tail" if self._discard_tail else self.policy.reason if outside_policy else "unsupported"
                if not self._discard_tail and isinstance(self.policy, ConditionalAction) and self.visual_count:
                    reason = "limit"
                await self._trace(cmd, timing, frame, reason=reason)
                if not self._discard_tail:
                    if self.review_only:
                        self._visual_skip = "input blocked during verification"
                        self.feedback.append("Verification only. Describe the result using done or ask with say.")
                    elif needs_focus or premature_done:
                        self._typing_pending = True
                        self._visual_skip = "typing blocked before focus"
                        self.feedback.append(
                            "Nothing was typed. Return click X Y inside the intended editable field first. "
                            "Do not type or finish until focus is verified."
                        )
                    elif outside_policy:
                        self._visual_skip = f"blocked by request constraint ({cmd.verb})"
                        self.feedback.append("Nothing was sent. " + self.policy.hint(self._policy_count))
                    else:
                        self._visual_skip = "unsupported command"
                        self.feedback.append(
                            "Remaining lines skipped. Replan from the current screenshot using one action."
                        )
                self._discard_tail = True
                return
            if (
                self.cfg.visual_limit is not None
                and self.counts_as_action(cmd)
                and (
                    (cmd.verb, cmd.args) == self.last_visual
                    or (self._revision_attempted and (cmd.verb, cmd.args) in self._prior_inputs)
                )
            ):
                if assessment:
                    assessment.cancel()
                self._not_run(cmd)
                timing.extra["skipped"] = True
                self._discard_tail = True
                await self._trace(cmd, timing, frame, reason="duplicate")
                if self.execution.milestones and not self.execution.step_actions:
                    # The prior goal ran. This one has nothing to verify yet.
                    self._visual_skip = "previous step action blocked"
                    if cmd.verb in {"click", "double"}:
                        # Keep adjacent controls visible together. The full image
                        # remains the coordinate reference for the next turn.
                        x, y = cmd.args["x"], cmd.args["y"]
                        self._inspect(Command("inspect", dict(x=x - 150, y=y - 90, w=300, h=180), ""), frame)
                    self.feedback.append(
                        "Nothing ran for the current goal. That input belongs to an earlier step. "
                        "Compare the neighboring icons as a group. Find the current target by its label or icon. "
                        "Do not retry the same control at another point. If unsure, ask with say."
                    )
                    return
                self._visual_skip = "duplicate action blocked"
                if (
                    self.execution.milestones
                    and self.execution.step_actions
                    and (cmd.verb, cmd.args) == self.last_visual
                ):
                    self.evidence_only = True
                    self.feedback.append(
                        "This input already ran in this step. Only verify the outcome or ask for help."
                    )
                    return
                self.feedback.append(
                    "That action already ran. Check the result. If finished reply done, if blocked ask with say. "
                    "Use a different action only for a remaining user request."
                )
                return
            if self.cfg.visual_limit is not None:
                # Even a trailing done must wait for the next screenshot.
                self._discard_tail = True
            run = self.execution
            if cmd.verb == "done" and run and run.milestones:
                # Intermediate acknowledgements never reach the client as task completion.
                accepted = accepts_evidence(run, cmd.args["text"]) and not self._stopping()
                if not accepted or not run.last:
                    if assessment:
                        assessment.cancel()
                    self._not_run(cmd)
                    timing.extra["skipped"] = True
                    if accepted:
                        await self._advance_step("model")
                    else:
                        self.evidence_only = True
                        self._visual_skip = "missing milestone evidence"
                        self.feedback.append("No input ran. Include the current number and visible evidence in done.")
                    return
            exhausted = self.counts_as_action(cmd) and (run is None or run.remaining == 0)
            # A "done" after this turn's action still has a pending observation.
            # A "done" alone cannot establish a missing result.
            premature = (
                request is not None
                and cmd.verb == "done"
                and not self._turn_mutated
                and request.passed < len(request.checks)
            )
            if exhausted or premature:
                if assessment:
                    assessment.cancel()
                self._not_run(cmd)
                await self._trace(cmd, timing, frame, reason="limit" if exhausted else "premature")
                self.killswitch.trigger(
                    "interactive action limit reached"
                    if exhausted
                    else f"verified {request.passed}/{len(request.checks)} requested checks"
                )
                return
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            if cmd.verb != "point":
                await self._trace(cmd, timing, frame, reason="unsupported")
            return await Brain._dispatch(self, cmd, timing, frame, assessment, plan)
        s = self.executor.s
        if (self.interrupted.is_set() or self.killswitch.stopped) and not self._releasing:
            self._not_run(cmd)
            if assessment:
                assessment.cancel()
            await self._trace(cmd, timing, frame, reason="stopped")
            return
        if self.refuses_draw(cmd, timing, assessment):
            await self._trace(cmd, timing, frame, reason="limit")
            return  # over a limit or not drawable on this client: no command id, the run goes on
        if self.skips_past_stroke_limit(cmd, timing, assessment):
            await self._trace(cmd, timing, frame, reason="limit")
            return  # past this turn's mouse-drawing limit: no command id, the run goes on next turn
        if self.refuses_long_type(cmd, timing, assessment):
            await self._trace(cmd, timing, frame, reason="limit")
            return  # too long for Windows Drive: no command id, the model splits it next turn
        if cmd.verb == "type" and self.cfg.visual_limit is not None and not await self._verify_focus(frame):
            if assessment:
                assessment.cancel()
            self._not_run(cmd)
            timing.extra["skipped"] = True
            self._verification_failure = "Nu pot confirma focusul în câmpul cerut. Nu am trimis textul."
            self.killswitch.trigger(self._verification_failure)
            await self._trace(cmd, timing, frame, reason="withdrawn")
            return
        conditional = None
        if isinstance(self.policy, ToggleGoal) and cmd.verb == "click" and not self._releasing:
            offered = await self._toggle_action(frame, cmd)
            if offered != self.policy.action:
                if assessment:
                    assessment.cancel()
                self._not_run(cmd)
                timing.extra["skipped"] = True
                await self._trace(cmd, timing, frame, reason="withdrawn")
                if not self._stopping():
                    await self._finish_toggle(offered)
                return
        if isinstance(self.policy, ConditionalAction) and self.counts_as_action(cmd) and not self._releasing:
            conditional = ConditionalInput.planned(frame, cmd)
            failure = await self._check_conditional_input(conditional, frame)
            if failure:
                if assessment:
                    assessment.cancel()
                self._not_run(cmd)
                timing.extra["skipped"] = True
                self._verification_failure = failure
                self.killswitch.trigger(failure)
                await self._trace(cmd, timing, frame, reason="withdrawn")
                return
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        # Where the line will act, so the overlay can fly there while the gate
        # decides (feedback only: nothing is posted before the gate allows it,
        # and a denied or stopped line never reaches the client).
        preview = (
            target(cmd, frame) if self.counts_as_action(cmd) and cmd.verb != "copy" and s.mode != "guide" else None
        )
        cmd_id = s.cmd_id
        await self._trace(cmd, timing, frame, cmd_id=cmd_id)
        if preview:
            await s.emit("computer.safety.started", cmd_id=cmd_id, target=preview, frame_seq=frame.seq)
        else:
            await s.emit("computer.safety.started", cmd_id=cmd_id)
        try:
            await super()._dispatch(cmd, timing, frame, assessment, plan)
        finally:
            declined = timing.extra.get("error") == "visual action declined by the user"
            if conditional and s.sent_cmd_id == cmd_id and not declined:
                # Even an interrupted acknowledgement can hide a posted click.
                self._conditional_input = conditional
                history = s.conditional_inputs
                key = request_key(self.task)
                history.pop(key, None)
                history[key] = conditional
                if len(history) > 32:
                    del history[next(iter(history))]
            if preview and s.sent_cmd_id != cmd_id:
                # It showed where it would act but never went out (blocked,
                # declined, stale target, repeat guard, stopped): the client
                # takes the overlay back instead of leaving it on that target.
                with suppress(Exception):
                    await s.emit("computer.safety.finished", cmd_id=cmd_id, withdrawn=True)
            if s.sent_cmd_id != cmd_id:
                reason = "stopped"
                if timing.extra.get("repeat_skipped"):
                    reason = "duplicate"
                elif timing.extra.get("verdict") == "deny":
                    reason = "denied"
                elif timing.extra.get("error"):
                    reason = "stale" if timing.extra["error"] == "stale_target" else "withdrawn"
                with suppress(Exception):
                    await self._trace(cmd, timing, frame, cmd_id=cmd_id, reason=reason)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        if timing.extra.get("repeat_skipped") or timing.extra.get("skipped"):
            # The repeat guard skipped it, or a stop landed while it was gated
            # and it was never sent: the stop or interrupt already in force
            # decides what happens next.
            return
        error = timing.extra.get("error")
        if error and (cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb in READS_ITS_FRAME):
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused), or an inspect the client failed:
            # the model gets the feedback line, nothing was acted on, the run
            # goes on. Interrupting here dropped the turn's `done` (public #938).
            return
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            # A previous click may have succeeded. Its screen cannot verify the refused step.
            self._refused_turn = True
            self.interrupt("command rejected")
            if self.policy:
                self.killswitch.trigger("constrained input failed or was declined")
            elif error == "stale_target":
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (hint := recoverable(error, s.mode)) and self._recoveries < MAX_RECOVERIES:
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger("command failed or denied")
        elif cmd.verb == "note":
            await s.publish_tasks()
        elif self.counts_as_action(cmd):
            self._recoveries = 0
            if self.execution and self.execution.milestones:
                # Keep at most one frame, scoped to the current step. A click
                # to focus a field has its own independent focus check.
                self._milestone_before = frame if self.policy is None and cmd.verb in {"click", "double"} else None
            if self.recording is not None and timing.extra.get("verdict") in ("allow", "confirm"):
                hit = None
                if cmd.verb in COORD_VERBS:
                    x, y = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
                    hit = self._hit(cmd.args[x], cmd.args[y])
                self.recording.acknowledge(cmd, hit)

    def refuses_long_type(self, cmd, timing, assessment) -> bool:
        """A Windows Drive `type` line over WINDOWS_DRIVE_TYPE_CHARS is refused
        before it gets a command id or reaches the gate. The rest of the turn
        is skipped (a Return after it must not submit half a text) and the
        model is told to split the line; refused too often in a row, the task
        stops, as for a client refusal."""
        s = self.executor.s
        why = type_too_long(cmd, s.mode, s.platform)
        if why is None:
            return False
        self._not_run(cmd)
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        timing.extra["type_too_long"] = True
        self.confirmed.append(f"type ({len(cmd.args['text'])} characters) (refused: too long for Windows Drive)")
        self.print(f"  REFUSED type of {len(cmd.args['text'])} characters: over {WINDOWS_DRIVE_TYPE_CHARS}")
        self._log("type_too_long", chars=len(cmd.args["text"]))
        self._finish_timing(timing)
        self._done_summary = None
        self._refused_turn = True
        self.interrupt("command rejected")
        if self._recoveries < MAX_RECOVERIES:
            self._recoveries += 1
            self.feedback.append(why)
        else:
            self.killswitch.trigger("command failed or denied")
        return True

    async def report(self, timing):
        cmd_id = timing.extra.get("cmd_id")
        if cmd_id is None:
            # Refused in the brain before it got a command id (a system
            # shortcut in Background mode, guide mode, a drawing past its
            # limit): the client never ran it, so there is nothing to time.
            # Outside dry-run such a line still gets an app-response watcher,
            # and report_updates used to crash the task here (public #1226).
            return
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=cmd_id,
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _verify_focus(self, frame):
        # A newly loaded page may autofocus its search box. Require the same
        # independent visual confirmation as for an explicit focus action.
        search = isinstance(self.policy, BrowserNavigation) and self._policy_count == 3 and self.policy.query
        if self._stopping() or not (self._has_focus_action() or search):
            return False
        reader_factory = getattr(self.provider, "focus_reader", None)
        if reader_factory is None:
            return False
        verb, args = self.last_visual
        point = (args["x"], args["y"]) if verb == "click" else None
        goal = self.policy.label if isinstance(self.policy, FieldEntry) else self.execution.current
        if isinstance(self.policy, BrowserNavigation):
            goal = "Page search input" if search else "Browser address bar"
        latest = self.ring.newest()
        if latest is None or latest.seq < frame.seq or self.executor.s.frame_hold(frame) is not None:
            return False
        try:
            matched = await focused_editor(reader_factory(), latest, point, goal)
        except Exception:
            matched = False
        self.visual_log(f"visual focus · confirmed={matched} · frame #{latest.seq}")
        return matched and not self._stopping() and self.executor.s.frame_hold(latest) is None

    async def _toggle_action(self, frame, cmd):
        # Inspect without telling the reader either the requested or the expected action.
        try:
            reader = self.provider.target_reader()
            candidate = ConditionalInput.planned(frame, cmd)
            offered = await read_target(reader, frame, candidate.point)
            latest = self.ring.newest()
            if self._stopping() or latest is None or self.executor.s.frame_hold(frame) is not None:
                return None
            if latest is not frame and not candidate.unchanged(latest):
                return None
        except Exception:
            return None
        relation = (
            "requested" if offered == self.policy.action else "reverse" if offered == self.policy.reverse else "unknown"
        )
        self.visual_log(f"visual toggle · step {self.execution.completed + 1} · frame #{frame.seq} · {relation}")
        return offered

    async def _finish_toggle(self, offered):
        if offered != self.policy.reverse:
            self._verification_failure = (
                f"Nu pot confirma starea controlului de la pasul {self.execution.completed + 1}."
            )
            self.killswitch.trigger(self._verification_failure)
            return
        self._last_mutating_cmd = None
        if self.execution.last:
            self._done_summary = "The control offers the reverse action."
        else:
            await self._advance_step("visual")

    async def _check_conditional_input(self, candidate, frame):
        session = self.executor.s
        previous = session.conditional_inputs.get(request_key(self.task))
        if previous and not previous.restored(frame):
            self.visual_log(f"conditional input withheld · previous control not restored · frame #{frame.seq}")
            return "Butonul anterior nu a revenit clar la starea inițială. Nu am repetat acțiunea."
        make_reader = getattr(self.provider, "target_reader", None)
        reader = make_reader() if make_reader else None
        if reader is not None:
            if candidate.point is None:
                return "Nu pot verifica vizual ținta scurtăturii. Nu am apăsat nicio tastă."
            matched = await check_target(reader, frame, candidate.point, self.policy.expected)
            self.visual_log(f"conditional target · match={matched} · frame #{frame.seq}")
            if not matched:
                return "Pictograma mărită nu confirmă acțiunea cerută. Nu am apăsat nimic."
        latest = self.ring.newest()
        if self._stopping() or session.frame_hold(frame) is not None or latest is None:
            return "Verificarea butonului a fost întreruptă."
        if latest is not frame and (not candidate.unchanged(latest) or (previous and not previous.restored(latest))):
            return "Imaginea butonului s-a schimbat în timpul verificării. Nu am apăsat nimic."
        return None

    @property
    def _needs_inspection(self):
        return isinstance(self.policy, ConditionalAction) and not getattr(self.provider, "commands_only", False)

    async def _inspect_condition(self):
        # A separate, budgeted turn under the acting lock. Its output never
        # enters the command parser. Command-only providers check in the
        # planner itself, with the same hard limit on physical actions.
        frame = self.ring.newest()
        if frame is None or self.executor.s.frame_hold(frame) is not None or self._stopping():
            self.killswitch.trigger("no current screenshot for condition")
            return 0, True
        try:
            relation = await self.policy.inspect(self.provider, self.task, frame, self.cfg.max_tokens)
        except Exception:
            self._model_failed = True
            raise
        self.visual_log(f"visual turn 1 · condition review {relation} · frame #{frame.seq}")
        if self._stopping() or self.executor.s.frame_hold(frame) is not None:
            self.killswitch.trigger("condition review interrupted")
        elif relation == "opposite":
            self._done_summary = "No input sent. The visible control offers the opposite action."
            self.evidence_only = True
            await self.executor.s.emit("say", text="Butonul pare să ofere acțiunea inversă. Nu am apăsat nimic.")
        elif relation != "same":
            self._verification_failure = (
                "Am identificat o singură acțiune condiționată. Nu pot confirma din imagine dacă trebuie "
                "executată. Nu am trimis nicio comandă."
            )
            self.killswitch.trigger(self._verification_failure)
        return 0, self.killswitch.stopped

    async def _turn(self, turn):
        self._discard_tail = False
        if turn == 1 and self._needs_inspection:
            return await self._inspect_condition()
        # Spend the final retry checking the outcome without allowing a
        # different click on the same toggle. No extra model turn or input.
        if self._retry_unreadable and self.cfg.visual_limit is not None:
            self.visual_log(
                f"visual turn {turn} · unreadable reply · retry with {self.visual_count} actions already sent"
            )
        self.review_only = (
            self.evidence_only
            or (self._retry_unreadable and self.review_only)
            or (
                self.cfg.visual_limit is not None
                and self.visual_idle_turns == REFUSED_TURNS_LIMIT - 1
                and self._visual_skip == "duplicate action blocked"
            )
        )
        self._visual_skip = None
        run = self.execution
        if run and run.milestones:
            self.policy = self._step_inputs.get(run.completed)
            if self.policy and run.remaining + run.step_actions < self.policy.minimum_actions:
                self.killswitch.trigger("interactive action limit reached before input")
                return 0, True
        prepared = self.policy.prepared(self._policy_count) if self.policy else None
        self.trace_source = "keyboard" if prepared else "model"
        if self.policy and not prepared:
            self.feedback.append(self.policy.hint(self._policy_count))
        exhausted = self.cfg.visual_limit is not None and run is not None and run.remaining == 0
        if self.cfg.visual_limit is not None and run:
            self.feedback.append(
                f"Remaining physical actions: {run.remaining}. "
                "Use done or say for the final response. Neither consumes an action."
            )
        previous = run.completed if run else 0
        before = self._milestone_before
        if run and run.milestones:
            current = self.ring.newest()
            if before is not None and (
                self.executor.s.frame_hold(before) is not None
                or current is None
                or current.seq <= before.seq
                or (current.width, current.height) != (before.width, before.height)
                or current.meta.get("display") != before.meta.get("display")
            ):
                self._verification_failure = "Partajarea s-a schimbat înainte de verificarea rezultatului."
                self.killswitch.trigger(self._verification_failure)
                return 0, True
            if not isinstance(self.policy, FixedClick):
                self.feedback.append(milestone_hint(run, self.review_only or exhausted))
        result = await super()._turn(
            turn,
            prepared=prepared,
            review=self.review_only or exhausted,
            milestone=run.current if run and run.milestones else None,
            confirmed_from=self._step_history_start,
            fixed_input=isinstance(self.policy, FixedClick),
            before=before,
        )
        await self.report_updates()
        # A refusal, uncertain input or request for evidence is not a reason
        # to try a different plan. Only consecutive unusable model replies
        # on a still untouched goal qualify.
        if (
            run
            and run.can_revise
            and not self._revision_attempted
            and not self.review_only
            and not self._stopping()
            and not self._refused_turn
            and result[0] == 0
            and not result[1]
            and self._visual_skip in {"non-command reply", "truncated reply", "rejected command"}
        ):
            self._empty_proposals += 1
            if self._empty_proposals >= 2 and turn < self.cfg.max_turns:
                await self._revise(run)
                return result
        else:
            self._empty_proposals = 0
        if run and run.completed > previous:
            self.visual_idle_turns = 0
            return result
        if prepared and (self._stopping() or not self._turn_mutated or not self._last_mutating_cmd):
            self.killswitch.trigger("prepared input was interrupted")
            return result
        request = self.element_request
        if self.cfg.visual_limit is not None and not self._stopping():
            if self._turn_mutated or self._done_summary is not None or self._asked():
                self.visual_idle_turns = 0
            else:
                # Skips happen before the normal repeat guard. Don't spend
                # the whole task budget replaying the same blocked proposal.
                reason = self._visual_skip
                reason = reason or ("inspection" if self._inspected else "no usable command")
                if turn == 1 and reason == "rejected command" and result[0] == 0:
                    # The first reply failed parsing before dispatch. Allow one
                    # formatting correction within the original time/turn budget.
                    self.feedback.append(
                        "Correct the command format. No input ran. Check the coordinate range and keyboard "
                        "key names. If the task requires a different application, ask the user to switch "
                        "windows using say. Never attempt a system shortcut to escape the current window."
                    )
                    self.visual_log(f"visual turn {turn} · rejected command · requesting format correction")
                    return result
                self.visual_idle_turns += 1
                self.visual_log(f"visual turn {turn} · {reason} · {self.visual_count}/{self.cfg.visual_limit} actions")
                if isinstance(self.policy, ConditionalAction) and self.visual_count and self.visual_idle_turns >= 2:
                    # Permit one correction of a malformed review, never a second input.
                    self._verification_failure = (
                        "Acțiunea a fost trimisă o singură dată. Nu am putut confirma rezultatul."
                    )
                    self.killswitch.trigger(self._verification_failure)
                elif self.visual_idle_turns >= REFUSED_TURNS_LIMIT:
                    if reason == "previous step action blocked":
                        self._verification_failure = (
                            f"Nu am identificat ținta de la pasul {run.completed + 1}. "
                            "Am blocat repetarea acțiunii de la un pas anterior."
                        )
                        self.killswitch.trigger(self._verification_failure)
                    elif self.evidence_only and run and run.milestones and run.step_actions:
                        self._verification_failure = (
                            f"Am trimis acțiunea de la pasul {run.completed + 1}, dar nu am putut confirma rezultatul. "
                            "Nu am repetat acțiunea."
                        )
                        self.killswitch.trigger(self._verification_failure)
                    else:
                        self.killswitch.trigger(f"no progress for {self.visual_idle_turns} visual turns ({reason})")
        if not self._turn_mutated or not self._last_mutating_cmd or self._stopping():
            return result
        if run is None:
            return result
        run.record_action(self._seq_at_mutation)
        if self.cfg.visual_limit is not None:
            if self._last_mutating_cmd.verb == "type":
                self._typing_pending = False
            self.last_visual = self._last_mutating_cmd.verb, self._last_mutating_cmd.args
            if run.milestones and not self._revision_attempted:
                self._prior_inputs.append(self.last_visual)
            frame = await self.ring.wait_for(
                lambda f: (
                    f.seq > self._seq_at_mutation and shows_after(f, self._last_dispatch_t, self._last_posted_client_t)
                ),
                4.0,
            )
            if frame is None or self.executor.s.frame_hold(frame) is not None:
                self.killswitch.trigger("no fresh screenshot after input")
            else:
                run.observed(frame.seq)
                self.visual_log(
                    f"visual turn {turn} · {self.visual_count}/{self.cfg.visual_limit} "
                    f"{self._last_mutating_cmd.verb} · frame #{frame.seq}"
                )
                if isinstance(self.policy, ToggleGoal):
                    offered = await self._toggle_action(frame, self._last_mutating_cmd)
                    await self._finish_toggle(offered)
                    return result
                if isinstance(self.policy, FixedClick):
                    # An acknowledged gesture and a subsequent frame satisfy an
                    # input request even if nothing visible changed. The optional
                    # client assertion still runs in _verify_result.
                    self._last_mutating_cmd = None
                    if run.last:
                        self._acknowledged_input = "Requested click gesture acknowledged."
                    else:
                        self.feedback.append("The requested click gesture was delivered. Proceed to the next goal.")
                        await self._advance_step("acknowledgement")
                    return result
                if isinstance(self.policy, PointerOnly) and self.policy.finish_on_move:
                    # The client acknowledged the sole permitted action. A
                    # fresh frame can omit the cursor entirely. Replanning
                    # cannot establish whether the chosen point was correct.
                    self._done_summary = "Pointer move acknowledged. Target identity not verified."
                    return result
                if isinstance(self.policy, ConditionalAction):
                    if self._conditional_input:
                        self._conditional_input.observe(frame)
                    if not self.visual_verify and await self.screen_moved() is not True:
                        self._verification_failure = "Nu am observat o schimbare vizibilă. Nu am repetat acțiunea."
                        self.killswitch.trigger(self._verification_failure)
                    return result
                if isinstance(self.policy, FieldEntry):
                    # The normal settle check covers clicks, but a successful
                    # keyboard post to a non-editable control can be a no-op.
                    if self._last_mutating_cmd.verb == "type" and not self.visual_verify:
                        if await self.screen_moved() is not True:
                            self.killswitch.trigger(
                                "După tastare nu s-a observat nicio schimbare. Verifică valoarea din câmp."
                            )
                    return result
                if run.milestones:
                    self.feedback.append(
                        "One action ran. Inspect the new screenshot for evidence of the current milestone."
                    )
                    return result
                self.feedback.append(
                    f"Dispatched {self.visual_count}/{self.cfg.visual_limit} actions. Only the first command ran. "
                    "First check if the task is already complete in this screenshot. "
                    'If complete, respond with done "summary" now. Otherwise choose the next missing step.'
                )
        if request is not None:
            error = await request.observe(self, run)
            if error:
                self.killswitch.trigger(error)
            else:
                self.feedback.append(
                    f"Actions completed: {run.actions}/{request.limit}. "
                    f"Observed checks in order: {request.passed}/{len(request.checks)}. "
                    "Continue with the next requested action only, or write done if finished."
                )
                remaining = request.remaining_task(self.task)
                if request.passed and remaining:
                    self.feedback.append(
                        f"Already verified the earlier steps. ONLY remaining user request: {remaining}"
                    )
                if request.passed < len(request.checks):
                    self._done_summary = None
                elif request.checks and not remaining:
                    # The final literal result was observed. Finish through
                    # the normal settle and verification gates.
                    self._done_summary = f"Observed {request.passed}/{len(request.checks)} requested checks."
                elif request.limit == 1 and not request.checks:
                    self._done_summary = "One application action acknowledged."
                elif run.actions == request.limit:
                    self.feedback.append("No actions left. Only reply done if complete, otherwise say what is missing.")
        return result

    async def _advance_step(self, source: EvidenceSource) -> None:
        # Scope the planner's examples to this step. Safety checks and the
        # duplicate guard still see the entire request, including prior clicks.
        self.execution.complete_step(source)
        self._step_history_start = len(self.confirmed)
        self._milestone_before = None
        self.evidence_only = False
        await self._publish_plan()

    async def _identify_inputs(self, run: Execution) -> None:
        # Use the selected provider only. Read-only metadata cannot execute commands.
        make_reader = getattr(self.provider, "target_reader", None)
        if getattr(self.provider, "commands_only", False):
            make_reader = getattr(self.provider, "intent_reader", None)
        reader = make_reader() if make_reader else None
        if reader is not None:
            pending = run.steps[run.completed :]
            inputs = await identify_step_inputs(reader, run.objective, pending)
            if (
                run.milestones
                and not run.completed
                and not self._revision_attempted
                and len(pending) - len(inputs) >= 2
                and getattr(reader, "vendor", None) == "ollama"
            ):
                pairs = await paired_toggles(reader, run.objective, len(pending))
                if not pairs.keys() & inputs.keys():
                    inputs.update(pairs)
            self._step_inputs = {run.completed + i: entry for i, entry in inputs.items()}

    async def _revise(self, run: Execution) -> None:
        self._revision_attempted = True
        try:
            revision = await self.executor.s.hermes.revise(run, planner_model(self.provider.name))
            if self._stopping():
                return
            run.revise_remaining(revision.steps)
            await self._identify_inputs(run)
        except Exception:
            self.killswitch.trigger("Hermes nu a putut revizui pașii rămași în limitele cererii.")
            return
        self.visual_idle_turns = 0
        self.feedback.append("The remaining goals were revised. Recheck the screen and never redo earlier inputs.")
        self.visual_log(f"Hermes revised remaining plan · {run.completed} completed · {run.remaining} actions left")
        await self._publish_plan()

    async def _publish_plan(self):
        if "visual.plan" not in self.executor.s.capabilities:
            return
        run = self.execution
        await self.executor.s.emit(
            "visual.plan", steps=list(run.steps) if run else [], completed=run.completed if run else 0
        )

    async def _verify_result(self, result: RunResult) -> None:
        # Keep the acting lock through the final client check. No planner
        # retry, even if an action was accepted but its effect is uncertain.
        if self._verification_failure and result.status == "stopped":
            result.status = "unverified"
            result.error = self._verification_failure
            result.summary = ""
            return
        if self.visual_verify and result.status in {"done", "asked"}:
            if result.status != "done" or not self.visual_count or not await self.executor.s.verify_visual(self):
                result.status = "unverified"
                result.error = "AT-SPI nu a confirmat rezultatul comenzii."
        request = self.element_request
        if request and request.checks and result.status in {"done", "asked"}:
            if request.passed != len(request.checks) or result.status == "asked":
                result.status = "unverified"
                result.error = f"verified {request.passed}/{len(request.checks)} requested checks"
            else:
                await self.executor.s.emit(
                    "say", text=f"Verificări confirmate în aplicație: {request.passed}/{len(request.checks)}."
                )

    async def run(self, task):
        if self.cfg.visual_limit is not None:
            try:
                # A repeated request cannot escape its original single-input
                # constraint through a different model classification.
                if request_key(task) in self.executor.s.conditional_inputs:
                    self.policy = ConditionalAction()
                else:
                    self.policy = await input_policy(self.provider, task, browser=self.visual_browser)
            except Exception:
                return RunResult("stopped", summary="Nu am putut stabili acțiunile permise pentru această cerere.")
            if self._stopping():
                return RunResult("stopped", summary="interrupted while reading request")
            route = type(self.policy).__name__ if self.policy else "Hermes" if self.executor.s.hermes else "direct"
            self.visual_log(f"visual request · route={route}")
            if self.policy:
                needed = self.policy.minimum_actions
                turns = needed + 1 + int(self._needs_inspection)
                if self.cfg.visual_limit < needed or self.cfg.max_turns < turns:
                    return RunResult("stopped", summary=f"request needs {needed} actions and {turns} turns")
            if isinstance(self.policy, ConditionalAction):
                # This Brain belongs to one request. The next task keeps the
                # session's configured budget. Exhaustion selects read-only review.
                self.cfg.visual_limit = 1
            self.hints.append(f"Limit: {self.cfg.visual_limit} actions. Only the next command runs this turn.")
        milestones = ()
        # Leave narrowly constrained, deterministic paths intact. Hermes has
        # no command channel and cannot grant another action budget.
        if self.cfg.visual_limit is not None and self.executor.s.hermes is not None and self.policy is None:
            await self._publish_plan()
            try:
                plan = await self.executor.s.hermes.plan(task, self.cfg.visual_limit, planner_model(self.provider.name))
                milestones = plan.steps
                self.visual_log(f"visual plan · steps={len(milestones)}")
            except Exception:
                return RunResult(
                    "error",
                    error="Hermes nu a produs un plan valid. Verifică instalarea și modelul Qwen local în Ollama.",
                )
            if self._stopping():
                return RunResult("stopped", summary="interrupted while planning")
        limit = self.element_request.limit if self.element_request else self.cfg.visual_limit
        if limit is not None:
            self.execution = Execution(task, limit, milestones)
            if self.cfg.visual_limit is not None and self.policy is None:
                try:
                    await self._identify_inputs(self.execution)
                except Exception:
                    return RunResult(
                        "unverified", error="Nu am putut valida instrucțiunile pentru clicuri sau câmpuri."
                    )
                if self._stopping():
                    return RunResult("stopped", summary="interrupted while reading field assignments")
                if not milestones:
                    self.policy = self._step_inputs.get(0)
                    if isinstance(self.policy, FieldEntry) and (
                        limit < self.policy.minimum_actions or self.cfg.max_turns < 3
                    ):
                        return RunResult("stopped", summary="request needs 2 actions and 3 turns")
            if milestones:
                await self._publish_plan()
        result = await super().run(task)
        await self.report_updates()
        request = self.element_request
        if self.execution and result.status == "done":
            source: EvidenceSource = "model"
            if self.visual_verify or (request and request.checks):
                source = "accessibility"
            elif isinstance(self.policy, ToggleGoal):
                source = "visual"
            elif (
                isinstance(self.policy, FixedClick)
                or self.execution.actions == 1
                and (
                    (request and request.limit == 1)
                    or (isinstance(self.policy, PointerOnly) and self.policy.finish_on_move)
                )
            ):
                source = "acknowledgement"
            self.execution.complete_step(source)
            if milestones:
                await self._publish_plan()
        return result

    async def raw(self, lines):
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        # The table read for this frame, as a planner turn waits for it
        # (BrainLoop._turn): the client sends it just after the frame.
        table = await self.elements.wait_for(frame.seq, frame.width, frame.height) if self.elements else None
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=table) for line in lines]
        if any(not isinstance(c, Command) or "\n" in line or "\r" in line for c, line in zip(commands, lines)):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        # Keys an earlier act holds down turn these lines into chords, as in a turn.
        self._planned_held = set(self.gate.held)
        with self.acting():
            try:
                for i, cmd in enumerate(commands, 1):
                    if self.elements:
                        # The gate names what a pixel click lands on from this
                        # table (`_plan`, then the name and dialog floors). A
                        # direct command has no task words for the offline
                        # decider to score, so without it a click on Send ran
                        # as an ordinary click (public #1573). Each line reads
                        # the table for the newest frame: an earlier line of
                        # the batch may have opened a dialog.
                        newest = self.ring.newest() or frame
                        self.table = await self.elements.wait_for(newest.seq, frame.width, frame.height)
                    t = self.clock.now()
                    await self._dispatch(cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame)
                    last = self.timings[-1].extra
                    if self.interrupted.is_set() or last["verdict"] == "deny" and not last.get("soft"):
                        break
            finally:
                # MCP act, Live act and Insert end here, and the caller then goes
                # back to Listening: never leave the mouse button down.
                await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        item = dict(cmd_id=s.cmd_id, line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        await s.emit("computer.commands", cmds=[item])
