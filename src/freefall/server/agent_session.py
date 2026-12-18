"""One external agent conversation per task. Freefall owns all desktop I/O."""

from io import BytesIO

from PIL import Image, ImageChops

from ..brain.loop import REFUSED_TURNS_LIMIT, RunResult
from ..clock import ActionTiming
from ..commands import GRID, Command, grid_to_frame, parse_line, quote
from ..redact import redact
from ..tasks.execution import Execution
from .conditional import ConditionalInput
from .dispatch import SessionExecutor
from .hermes_transport import CODEX_MODEL, HERMES_MODELS, CodexAuthRequired, ToolBlocked, observation


class _Stopped(Exception):
    """Abort the conversation without replaying a possibly posted action."""


class _RepeatedAction(Exception):
    """Abort the active exchange while the worker is waiting for a tool reply."""


class AgentSessionBrain(SessionExecutor):
    def __init__(self, *args, agent, **kwargs):
        super().__init__(*args, **kwargs)
        self.agent = agent
        self._agent_model = HERMES_MODELS[self.executor.s.cfg.provider]
        self.executor.focus_current = self._focus_current
        self._after_input = None
        self._previous_click = None
        self._click_grid = None
        self._duplicate_blocks = 0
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
        if self._click_grid is None or text in self.task:
            return True
        # Also catch a model copying its last pointer location *inside* the
        # value. Do not silently remove numbers from the user's literal.
        tokens = text.split()
        return tuple(tokens[:2]) != self._click_grid and tuple(tokens[-2:]) != self._click_grid

    async def _action(self, line, *, plan=None, goal=None):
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
        parsed = parse_line(line, width=GRID + 1, height=GRID + 1)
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
        cmd = grid_to_frame(parsed, frame.width, frame.height)
        if cmd.verb == "inspect":
            self._inspect(cmd, frame)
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
        self.last_visual = cmd.verb, cmd.args
        self._frame = await self._observe_action(require_capture_time=True)
        self._check(self._frame)
        self._after_input = self._frame
        restored = self._previous_click is not None and self._previous_click.restored(self._frame)
        self._previous_click = None
        self._click_grid = None
        if cmd.verb == "click":
            self._click_grid = (str(parsed.args["x"]), str(parsed.args["y"]))
            self._previous_click = ConditionalInput.planned(frame, cmd)
            self._previous_click.observe(self._frame)
        self._duplicate_blocks = 0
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
        except ToolBlocked:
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
        return RunResult("done", summary=" ".join(printable.split())[:1024])
