"""One external agent conversation per task. Freefall owns all desktop I/O."""

import asyncio
from io import BytesIO

from PIL import Image, ImageChops

from ..brain.loop import REFUSED_TURNS_LIMIT, RunResult
from ..clock import ActionTiming
from ..commands import GRID, Command, grid_to_frame, parse_line, quote
from ..providers.openai_compatible import OpenAICompatibleProvider
from ..redact import redact
from ..tasks.execution import Execution
from .command_log import log_command
from .conditional import ConditionalInput, reverse_action
from .dispatch import SessionExecutor, stale
from .observation import opened_editor, opened_region
from .hermes_transport import CODEX_MODEL, HERMES_MODELS, PIXEL_MODELS, CodexAuthRequired, ToolBlocked, observation

_TARGET_TIMEOUT = 15


class _Stopped(Exception):
    """Abort the conversation without replaying a possibly posted action."""


class _RepeatedAction(Exception):
    """Abort the active exchange while the worker is waiting for a tool reply."""


class _ScreenChanging(Exception):
    """The target kept changing while the model was deciding."""


class AgentSessionBrain(SessionExecutor):
    def __init__(self, *args, agent, **kwargs):
        super().__init__(*args, **kwargs)
        self.agent = agent
        self._agent_model = HERMES_MODELS[self.executor.s.cfg.provider]
        self.executor.focus_current = self._focus_current
        self._after_input = None
        self._previous_click = None
        self._click_point = None
        self._duplicate_blocks = 0
        self._stale_turns = 0
        self._selected_all = False
        # Area opened by the last key press, until it is checked once.
        self._opened = None
        self._dialog_focus = False
        self._already_set = False
        self._display_plan = None
        self._display_goal = None
        self._blocked = False
        self._turns = 0

    def _check(self, frame):
        s = self.executor.s
        if (
            self._stopping()
            or s.stopping
            or not s.visual_session
            or s.guard_tripped()
            or frame is None
            or s.frame_hold(frame) is not None
            or (frame.width, frame.height, frame.meta.get("display")) != self._screen
        ):
            raise _Stopped

    def _focus_current(self, frame):
        # A refresh after a blocked retry or 'observe' must not establish
        # a new focus baseline for the last acknowledged gesture.
        if self._after_input is not None:
            frame = self._after_input
            self._check(frame)
        latest = self.ring.newest()
        self._check(latest)
        if focus := self.client_focus():
            if focus["role"].casefold() not in {
                "entry",
                "text",
                "text field",
                "textbox",
                "axtextfield",
                "axtextarea",
                "combo box",
            }:
                return False
        if latest.jpeg == frame.jpeg:
            return True
        # Allow a blinking caret. A changed field or dialog needs another
        # observation by the agent, even after the user approved the gate.
        with Image.open(BytesIO(frame.jpeg)) as before, Image.open(BytesIO(latest.jpeg)) as after:
            if self.last_visual[0] == "click":
                point = self.last_visual[1]
                x, y = point["x"], point["y"]
                box = (x - 160, y - 50, x + 160, y + 50)
                before, after = before.crop(box), after.crop(box)
            delta = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).convert("L")
            return sum(delta.histogram()[32:]) <= 64

    def _has_focus_action(self):
        # Selecting the text of a field that was just focused keeps its focus.
        return super()._has_focus_action() or self._selected_all or self._dialog_focus

    async def _check_opened(self):
        """Accept a dialog opened by the last key press only if a separate reading sees its field focused."""
        box, self._opened = self._opened, None
        reader = self._target_reader()
        # The first capture can precede the end of the dialog's animation. Read the
        # newest one, unless something as large as another dialog changed since.
        latest = self.ring.newest()
        if reader is None or opened_region(self._after_input, latest):
            return
        try:
            async with asyncio.timeout(_TARGET_TIMEOUT):
                self._dialog_focus = await opened_editor(reader, latest, box)
            self._after_input = latest
        except Exception as exc:
            self.visual_log(f"Hermes Agent · dialog not read · {type(exc).__name__}")
        self.visual_log(f"Hermes Agent · dialog field focused={self._dialog_focus}")

    async def _verify_focus(self, frame):
        # The tool also requires Hermes to confirm visible focus on the new image.
        # Independently require an acknowledged focus gesture and its observation.
        return (
            self._has_focus_action()
            and frame.seq > self._seq_at_mutation
            and not self._stopping()
            and self._focus_current(frame)
        )

    def _result(self, status, message, **extra):
        self._check(self._frame)
        self._request_t = self.clock.now()
        return dict(
            type="result",
            status=status,
            message=message,
            remaining=self.execution.remaining,
            **observation(self._frame),
            **extra,
        )

    def _block(self, message):
        self._blocked = True
        # A refusal has no post-input observation. The desktop may have
        # changed while the model was deciding, so use the latest safe view.
        self._frame = self.ring.newest()
        return self._result("blocked", message)

    async def _changed(self, cmd, timing, frame):
        """Show the new screen when the target changed while the model was deciding. Nothing was sent."""
        if not stale(cmd, frame, self.ring.newest(), self.clock.now()):
            return None
        await self._trace(cmd, timing, frame, reason="stale")
        self._stale_turns += 1
        if self._stale_turns >= REFUSED_TURNS_LIMIT:
            raise _ScreenChanging
        self._frame = self.ring.newest()
        return self._result(
            "changed",
            f"{cmd.verb} NOT sent. The target changed after your screenshot, possibly because the previous input "
            "already caused the wanted result. Read its state on the new screen. If all requested steps are met, "
            "finish now. Otherwise perform only the next missing step.",
        )

    def _trace_descriptions(self):
        fields = {}
        if self._display_plan:
            fields["plan"] = self._display_plan
        if self._display_goal:
            fields["goal"] = self._display_goal
        return fields

    def _valid_typing(self, line, text):
        # The general parser permits unquoted prose. Here only a single
        # canonical string is safe, with no trailing or leading arguments.
        if line != "type " + quote(text):
            return False
        if self._click_point is None or text in self.task:
            return True
        # Also catch a model copying its last pointer location *inside* the
        # value. Do not silently remove numbers from the user's literal.
        tokens = text.split()
        return tuple(tokens[:2]) != self._click_point and tuple(tokens[-2:]) != self._click_point

    def _target_reader(self):
        # Codex would spend the user's subscription on every click.
        if self._agent_model == CODEX_MODEL:
            return None
        return OpenAICompatibleProvider(
            self._agent_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True
        ).target_reader()

    async def _reverse_action(self, frame, cmd, effect):
        """Read the control without revealing the request. An unavailable reading never blocks."""
        reader = self._target_reader() if effect and cmd.verb == "click" else None
        if reader is None:
            return None
        try:
            async with asyncio.timeout(_TARGET_TIMEOUT):
                offered = await reverse_action(reader, frame, (cmd.args["x"], cmd.args["y"]), effect)
        except Exception as exc:
            self.visual_log(f"Hermes Agent · control not read · {type(exc).__name__}")
            offered = None
        self._check(frame)
        self._check(self.ring.newest())
        return offered

    async def _action(self, line, *, plan=None, goal=None, effect=None):
        self._turns += 1
        frame = self._frame
        self._check(frame)
        self._check(self.ring.newest())
        # A first call can be read-only. Keep its proposed steps until the
        # first visible action. The executor never runs this list.
        if self._trace_enabled():
            if plan and not self._display_plan:
                self._display_plan = [redact(item)[:160] for item in plan]
            self._display_goal = redact(goal)[:160] if goal else None
        if line == "observe":
            self._frame = self.ring.newest()
            return self._result("ok", "Latest available screenshot.")
        pixels = self._agent_model in PIXEL_MODELS
        width, height = (frame.width, frame.height) if pixels else (GRID + 1, GRID + 1)
        parsed = parse_line(line, width=width, height=height)
        if not isinstance(parsed, Command) or parsed.verb not in {
            "click",
            "double",
            "move",
            "press",
            "type",
            "scroll",
            "drag",
            "inspect",
        }:
            return self._block("Invalid tool input. Use one supported command.")
        cmd = parsed if pixels else grid_to_frame(parsed, frame.width, frame.height)
        if cmd.verb == "inspect":
            self._inspect(cmd, frame)
            self.visual_log(f"Hermes Agent · {cmd.raw} · frame #{frame.seq}")
            if not self.extra_images:
                return self._block("Cannot zoom into this region.")
            return self._result("ok", "Zoom from the same screen.", zoom=self.extra_images.pop().b64())

        self._discard_tail = False
        self._visual_skip = None
        self._client_stale = False
        self._planned_held = set(self.gate.held)
        self._plan_app = await self.front_bundle()
        now = self.clock.now()
        timing = ActionTiming(self._turns, 1, cmd.raw, frame.t, self._request_t, None, now, now)
        if cmd.verb == "type" and not self._valid_typing(line, cmd.args["text"]):
            self._typing_pending = True
            await self._trace(cmd, timing, frame, reason="invalid_text")
            return self._block(
                "Nothing was typed. Use line=type and put only the intended value in text, without coordinates. "
                "Check the field is still focused before retrying."
            )
        if not self.execution.remaining:
            await self._trace(cmd, timing, frame, reason="limit")
            return self._block("No actions remaining.")
        if changed := await self._changed(cmd, timing, frame):
            return changed
        if cmd.verb == "type" and self._opened and not self._has_focus_action():
            # _focus_current still requires the screen to match the one read here.
            await self._check_opened()
            self._check(frame)
            self._check(self.ring.newest())
            # A moving screen gets the usual request to click first, not the end of the task.
            self._dialog_focus = self._dialog_focus and self._focus_current(frame)
        if offered := await self._reverse_action(frame, cmd, effect):
            await self._trace(cmd, timing, frame, reason="opposite")
            self._duplicate_blocks += 1
            if self._duplicate_blocks >= REFUSED_TURNS_LIMIT:
                raise _RepeatedAction
            # Evidence that this step needs no input, so finishing now is valid.
            self._blocked = False
            self._already_set = True
            self._frame = self.ring.newest()
            return self._result(
                "satisfied",
                f"Click NOT sent. A separate reading of this control says it would {offered}, the reverse of the "
                "intended change. So that change is ALREADY in effect. Skip this step and do not click this control "
                "for it. Continue with the next outstanding step, or finish if none remains.",
            )
        # Reading the control takes a moment. Dispatch repeats this check and stops the task.
        if changed := await self._changed(cmd, timing, frame):
            return changed
        await self._dispatch(cmd, timing, frame)
        self._check(frame)
        if timing.extra.get("error") or timing.extra.get("verdict") == "deny":
            raise _Stopped
        if timing.extra.get("skipped") or timing.extra.get("repeat_skipped"):
            if self._visual_skip == "duplicate action blocked":
                # Dispatch already matched the last acknowledged input and traced the block.
                self._duplicate_blocks += 1
                if self._duplicate_blocks >= REFUSED_TURNS_LIMIT:
                    raise _RepeatedAction
                return self._block(
                    "The preceding input already ran once. This duplicate was NOT sent. "
                    "Do not repeat it or try nearby points. Check the current state and "
                    "continue only with a different outstanding step."
                )
            return self._block(self._visual_skip or "Input skipped. Check the latest screen.")
        if self._last_mutating_cmd is not cmd or self.executor.s.sent_cmd_id != timing.extra.get("cmd_id"):
            raise _Stopped
        self.execution.record_action(self._seq_at_mutation)
        select_all = cmd.verb == "press" and tuple(cmd.args["keys"]) in {("ctrl", "a"), ("control", "a")}
        self._selected_all = select_all and self._has_focus_action()
        self.last_visual = cmd.verb, cmd.args
        self._frame = await self._observe_action(require_capture_time=True)
        self._check(self._frame)
        self._after_input = self._frame
        self._dialog_focus = False
        self._opened = opened_region(frame, self._frame) if cmd.verb == "press" else None
        restored = self._previous_click is not None and self._previous_click.restored(self._frame)
        self._previous_click = None
        self._click_point = None
        if cmd.verb == "click":
            self._click_point = (str(parsed.args["x"]), str(parsed.args["y"]))
            self._previous_click = ConditionalInput.planned(frame, cmd)
            self._previous_click.observe(self._frame)
        self._duplicate_blocks = 0
        self._stale_turns = 0
        self._blocked = False
        if cmd.verb == "type":
            self._typing_pending = False
        self.visual_log(
            f"Hermes Agent · {self.visual_count}/{self.cfg.visual_limit} {cmd.verb} · frame #{self._frame.seq}"
        )
        return self._result("ok", "Input acknowledged. Check its effect on the new screenshot.", restored=restored)

    async def _run(self, task):
        self.task = task
        self.execution = Execution(task, self.cfg.visual_limit)
        result = await self._conversation(task)
        result.turns = self._turns
        result.commands = self.visual_count
        await self._finish_run(result)
        if result.status == "done":
            self.execution.complete_step("accessibility" if self.visual_verify else "model")
            await self.executor.s.emit("say", text=result.summary)
        await self.report_updates()
        return result

    async def _conversation(self, task):
        if self.ring.newest() is None:
            await self.ring.wait_first(timeout=5.0)
        self._frame = self.ring.newest()
        if self._frame is None:
            return RunResult("stopped", error="Nu există o captură pentru Hermes Agent.")
        self._screen = self._frame.width, self._frame.height, self._frame.meta.get("display")
        try:
            self._check(self._frame)
            self._request_t = self.clock.now()
            summary = await self.agent.run(
                task=task,
                model=self._agent_model,
                limit=self.cfg.visual_limit,
                frame=self._frame,
                action=self._action,
            )
            self._check(self._frame)
            self._check(self.ring.newest())
        except _Stopped:
            return RunResult("stopped", error="Acțiunea a fost întreruptă sau nu a putut fi confirmată.")
        except _RepeatedAction:
            return RunResult("unverified", error="Hermes a cerut repetat aceeași acțiune. Am blocat repetările.")
        except _ScreenChanging:
            return RunResult("unverified", error="Zona vizată se schimbă continuu. Nu am mai trimis acțiunea.")
        except ToolBlocked as exc:
            reason = exc.args[0] if exc.args else None
            if reason:
                s = self.executor.s
                self.visual_log(f"Hermes Agent · call refused · {reason}")
                log_command(session_id=s.id, provider=s.cfg.provider, text=task, task_id=s.current, refusal=reason)
                return RunResult(
                    "unverified", error=f"Ultimul apel al agentului era incomplet ({reason}) și nu a fost trimis."
                )
            return RunResult("unverified", error="Ultima acțiune cerută de Hermes a fost blocată.")
        except CodexAuthRequired:
            return RunResult("error", error="Pentru autentificarea în ChatGPT, rulează scripts/login-hermes-codex.sh.")
        except FileNotFoundError:
            return RunResult("error", error="Verifică instalarea Hermes și FREEFALL_HERMES_PYTHON.")
        except TimeoutError:
            return RunResult("timeout")
        except Exception as exc:
            self.visual_log(f"Hermes Agent · {type(exc).__name__}")
            backend = "Codex" if self._agent_model == CODEX_MODEL else "Ollama"
            return RunResult("error", error=f"Conversația cu Hermes Agent s-a întrerupt. Verifică Hermes și {backend}.")
        if self._blocked or self._typing_pending:
            return RunResult("unverified", error="Ultima acțiune cerută de Hermes a fost blocată.")
        printable = "".join(c if c.isprintable() else " " for c in summary)
        summary = " ".join(printable.split())[:1024]
        if self._already_set and not self.visual_count:
            summary = f"Nu am trimis nicio acțiune, starea cerută pare deja atinsă. {summary}"
        return RunResult("done", summary=summary)
