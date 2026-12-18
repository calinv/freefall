"""The planner cannot post input, grant more actions or finish a task by itself."""

import asyncio
import json

import pytest

from brain_host import as_brain_host
from freefall.providers.fake import FakeProvider
from freefall.server.visual_plan import VisualPlan
from freefall.tasks.execution import StepResult
from test_interactive_agent import VISUAL, browser_step
from test_server import ack, client, send, until

TASK = "Selectează taburile 5 și 6 în ordine"
STEPS = ["Selectează tabul 5", "Selectează tabul 6"]


@pytest.mark.parametrize("steps", [[], "text", [2], [" "], ["a\nb"], ["x" * 201], ["x"] * 9])
def test_bad_plan(steps):
    with pytest.raises(ValueError):
        VisualPlan.parse(json.dumps({"steps": steps}))


def test_unexpected_plan_fields():
    with pytest.raises(ValueError):
        VisualPlan.parse('{"steps":["ok"],"commands":["press return"]}')


@pytest.fixture
def visual(monkeypatch):
    as_brain_host(monkeypatch, "linux")
    model = FakeProvider()
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    monkeypatch.setenv("FREEFALL_HERMES", "1")

    async def plan(self, task, limit, model):
        assert task == TASK and limit == 2
        return VisualPlan.parse(json.dumps({"steps": STEPS}))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)
    return model


def test_progress_is_per_milestone_and_final_requires_ack(visual):
    visual.scripts = [
        'click 24 24\ndone "1: premature"',
        'done "2: wrong step"',
        'done "1: active tab 5"',
        "click 55 24",
        'done "2: visible evidence"',
        'done "2: active tab 6"',
    ]

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            assert (await until(ws, "visual.plan")) == {"steps": [], "completed": 0}
            assert (await until(ws, "visual.plan")) == {"steps": STEPS, "completed": 0}
            execution = session.planning.execution
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "visual.plan", completed=1)
            assert execution.remaining == 1
            assert execution.current == STEPS[1]
            await browser_step(ws, "click 55 24", 1)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: active tab 6"'
            await ack(ws, done)
            await until(ws, "visual.plan", completed=2)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(1, "model"), StepResult(1, "model"))
            assert execution.objective == TASK and execution.remaining == 0
            assert len(visual.calls) == 6
            for index, call in enumerate(visual.calls):
                system, context = call["messages"]
                first_line = context.content.splitlines()[0]
                assert first_line.startswith("Task: ") and first_line.endswith(STEPS[int(index >= 3)])
                assert call["images"] == (1 if index in (0, 3) else 2)
                assert TASK in context.content
                assert system.single_command
            assert "Read-only visual verification" in system.content

    asyncio.run(run())


def test_no_budget_reset(visual):
    visual.scripts = ["click 24 24", 'done "1: tab 5"', "click 55 24", "click 85 24"]

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "visual.plan", completed=1)
            await browser_step(ws, "click 55 24", 1)
            assert "action limit" in (await until(ws, "error"))["message"]
            assert len(session.acted) == 2

    asyncio.run(run())


def test_planning_failure_does_not_fall_through(visual, monkeypatch):
    async def fail(*args):
        raise ValueError("private data")

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", fail)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            error = (await until(ws, "error"))["message"]
            assert "Hermes" in error and "private data" not in error
            await until(ws, "computer.label.updated", label="Listening")
            assert not visual.calls
            await send(ws, "input.text.append", text="press ctrl+t", visual_action_limit=2)
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            assert cmd["line"] == "press control+t"
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_cancel_during_planning(visual, monkeypatch):
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def plan(*args):
        waiting.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await asyncio.wait_for(waiting.wait(), 2)
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "task.updated", state="stopped")
            assert cancelled.is_set() and not visual.calls and not session.acted

    asyncio.run(run())


def test_unreadable_final_call_retries_without_reposting(visual, monkeypatch):
    from freefall.providers.base import ProviderError
    from test_unreadable_reply_retry import Planner, turn_of

    model = Planner(
        "click 24 24",
        'done "1: Tab 5 selected"',
        "click 55 24",
        ProviderError("Qwen tool call parsing failed"),
        'done "2: Tab 6 selected"',
    )
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await browser_step(ws, "click 24 24", 0)
            await browser_step(ws, "click 55 24", 1)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Tab 6 selected"'
            await ack(ws, done)
            await until(ws, "visual.plan", completed=2)
            assert len(session.acted) == 2
            assert turn_of(model.calls[-1]) == turn_of(model.calls[-2])
            assert "No command ran this turn" in model.calls[-1]["messages"][1].content

    asyncio.run(run())


def test_local_qwen_profiles_share_one_model():
    from freefall.server.visual_plan import planner_model

    for tag in ("qwen3-vl:8b-instruct", "qwen3-vl:30b-a3b-instruct"):
        assert planner_model(f"ollama:{tag}") == tag
    with pytest.raises(ValueError):
        planner_model("ollama:other")


def test_legacy_client_runs_without_plan_events(visual, monkeypatch):
    visual.scripts = ['done "1: Tab 5 active"', 'done "2: Tab 6 active"']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            emitted = []
            original = session.emit

            async def collect(kind, **data):
                emitted.append(kind)
                await original(kind, **data)

            monkeypatch.setattr(session, "emit", collect)
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Tab 6 active"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert "visual.plan" not in emitted

    asyncio.run(run())


def test_revise_only_untouched_suffix_then_verify_without_repeating_prefix(visual, monkeypatch):
    from test_settle_race import frame

    visual.scripts = [
        "click 24 24",
        "click 32 24",
        'done "1: Tab 5 active"',
        "I am looking.",
        "I cannot find a control.",
        "click 24 24",
        "click 55 24",
        'done "2: Tab 6 active"',
    ]
    revisions = []

    async def plan(*args):
        return VisualPlan(tuple(STEPS))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)

    async def revise(self, run, model):
        revisions.append((run.completed, run.remaining))
        assert run.current == STEPS[1] and run.objective == TASK
        return VisualPlan(("Tabul 6 este activ",))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.revise", revise)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan", "visual.verify"]) as (
            ws,
            session,
        ):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=3, visual_verify=True)
            await browser_step(ws, "click 24 24", 0)
            await browser_step(ws, "click 32 24", 1)
            await until(ws, "visual.plan", completed=1, steps=STEPS)
            await until(ws, "visual.plan", completed=1, steps=[STEPS[0], "Tabul 6 este activ"])
            execution = session.planning.execution
            assert execution.remaining == 1
            await browser_step(ws, "click 55 24", 2)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, done)
            req = await until(ws, "visual.verify")
            assert execution.completed == 1 and execution.remaining == 0
            await frame(ws, 21, 4.0, "blue", captured=4.0)
            await send(ws, "visual.verified", **req, matched=True, frame_seq=21)
            await until(ws, "visual.plan", completed=2)
            await until(ws, "task.updated", state="done")
            assert execution.results == (StepResult(2, "model"), StepResult(1, "accessibility"))
            assert len(session.acted) == 3 and revisions == [(1, 1)]

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["input", "invalid", "no_second_revision", "evidence"])
def test_revision_stops_on_uncertainty_or_exhaustion(visual, monkeypatch, reason):
    visual.scripts = {
        "input": ["click 24 24", "I am looking."],
        "evidence": ['done "missing number"', "I am looking."],
        "invalid": ["I am looking."],
        "no_second_revision": ["I am looking."],
    }[reason]
    revisions = []

    async def revise(self, run, model):
        revisions.append(run.completed)
        if reason == "invalid":
            raise ValueError("private message")
        return VisualPlan(("First goal", "Second goal"))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.revise", revise)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            if reason == "input":
                await browser_step(ws, "click 24 24", 0)
            error = await until(ws, "error")
            assert "private message" not in error["message"]
            await until(ws, "task.updated", state="stopped")
            assert len(session.acted) == int(reason == "input")
            assert revisions == ([] if reason in ("input", "evidence") else [0])

    asyncio.run(run())


def test_cancel_during_revision(visual, monkeypatch):
    visual.scripts = ["I am looking."]
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def revise(*args):
        waiting.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.revise", revise)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await asyncio.wait_for(waiting.wait(), 2)
            execution = session.planning.execution
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "task.updated", state="stopped")
            assert cancelled.is_set() and not session.acted and not session.pending
            assert execution.steps == tuple(STEPS) and execution.remaining == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    "assignment",
    ["scrie Luca în câmpul Nume", "trece numele Luca in campul Nume", "să treacă numele Luca în câmpul Nume"],
)
def test_hermes_field_focus_after_malformed_plus_verification(monkeypatch, assignment):
    from freefall.providers import openai_compatible as compat
    from test_qwen_tools import MODEL, URL, call

    as_brain_host(monkeypatch, "linux")
    model = compat.OpenAICompatibleProvider(MODEL, None, URL, vendor="ollama", think_off=True)
    monkeypatch.setattr(model, "intent_reader", lambda: FakeProvider(script='{"kind":"general"}'))
    monkeypatch.setattr(model, "focus_reader", lambda: FakeProvider(script="focused"))
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    monkeypatch.setenv("FREEFALL_HERMES", "1")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    task = "Apasă pe butonul Plus și " + assignment
    steps = ["Apasă Plus", "Câmpul Nume conține Luca"]

    async def plan(*args):
        return VisualPlan(tuple(steps))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)
    replies = iter(
        [
            call('{"command":"click 24 24"}'),
            # The first click ran. Discard a malformed answer that tries to click again.
            call('{"command":"click 25 24","command":"click 55 24"}'),
            {"content": 'done "1: Valoare 1"'},
            {"content": 'type "Luca"'},  # too early
            {"content": "click 55 24"},
            {"content": 'type "Other"'},  # not the user's literal
            {"content": 'type "Luca"'},
            {"content": 'done "2: Luca in Nume"'},
        ]
    )
    requests = []

    async def events(*args, payload, **kwargs):
        if not isinstance(payload["messages"][-1]["content"], list):
            fields = {"fields": [{"step": 2, "label": "Nume", "value": "Luca"}]}
            yield {"choices": [{"delta": {"content": json.dumps(fields)}, "finish_reason": "stop"}]}
            return
        requests.append(payload)
        yield {"choices": [{"delta": next(replies)}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    monkeypatch.setattr(compat, "sse_json", events)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            await send(ws, "input.text.append", text=task, visual_action_limit=6, visual_browser=True)
            await until(ws, "visual.plan", steps=steps)
            run = session.planning.execution
            await browser_step(ws, "click 3 2 left", 0)
            await until(ws, "visual.plan", completed=1)
            await browser_step(ws, "click 7 2 left", 1)
            await browser_step(ws, 'type "Luca"', 2)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Luca in Nume"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert run.results == (StepResult(1, "model"), StepResult(2, "model")) and run.remaining == 3
            assert ["tools" in request for request in requests] == [True, True, False, True, True, True, True, True]

    asyncio.run(run())


def test_hermes_typing_needs_fresh_focus_in_same_step_without_field_metadata(visual, monkeypatch):
    async def plan(*args):
        return VisualPlan.parse(json.dumps({"steps": ["Click Plus", "Fill Nume with Luca"]}))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)

    # No field assignment was extracted. Earlier clicks cannot grant focus,
    # even if the model insists on typing before clicking the field.
    visual.scripts = [
        "click 24 24",
        'done "1: Counter 1"',
        'type "Luca"',
        "click 55 24",
        'type "Luca"',
        'done "2: Field contains Luca"',
    ]
    reader = FakeProvider(script="focused")
    visual.focus_reader = lambda: reader

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text="Click Plus, then fill Nume with Luca", visual_action_limit=3)
            await browser_step(ws, "click 24 24", 0)
            await until(ws, "visual.plan", completed=1)
            await browser_step(ws, "click 55 24", 1)
            await browser_step(ws, 'type "Luca"', 2)
            (done,) = (await until(ws, "computer.commands"))["cmds"]
            assert done["line"] == 'done "2: Field contains Luca"'
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert len(reader.calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("third_proposal", ["click 55 24", "click 24 24"], ids=["new-target", "still-duplicate"])
def test_previous_milestone_duplicates_leave_untouched_step_actionable(visual, third_proposal):
    first = "click 24 24"
    visual.scripts = [first, 'done "1: Tab 5 selected"', first, first, third_proposal]
    if third_proposal != first:
        visual.scripts.append('done "2: Tab 6 selected"')

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            await browser_step(ws, first, 0)
            await until(ws, "visual.plan", completed=1)
            if third_proposal == first:
                await until(ws, "error", code="unverified")
                await until(ws, "task.updated", state="stopped")
                assert [verb for _, verb, _ in session.acted] == ["click"]
            else:
                await browser_step(ws, third_proposal, 1)
                (done,) = (await until(ws, "computer.commands"))["cmds"]
                assert done["line"] == visual.scripts[-1]
                await ack(ws, done)
                await until(ws, "visual.plan", completed=2)
                await until(ws, "task.updated", state="done")
                assert [verb for _, verb, _ in session.acted] == ["click", "click"]

            assert len(visual.calls) == len(visual.scripts)
            assert [call["images"] for call in visual.calls[2:5]] == [1, 2, 2]
            for call in visual.calls[2:5]:
                system, context = call["messages"]
                assert "Read-only visual verification" not in system.content
                assert TASK in context.content and STEPS[1] in context.content
                assert first not in context.content

    asyncio.run(run())


@pytest.mark.parametrize("verified", [True, False])
def test_duplicate_in_a_step_switches_to_comparison_without_more_input(visual, monkeypatch, verified):
    monkeypatch.setenv("FREEFALL_DESKTOP_TRACE", "1")
    logs = []
    monkeypatch.setattr("freefall.server.session.log", logs.append)
    visual.scripts = [
        "click 24 24",
        'done "1: Tab 5 selected"',
        "click 55 24",
        "click 55 24",  # repeat the successful action
        "click 57 24",  # slightly different coordinates must also be blocked during review
        'done "2: Selection changed from 5 to 6"' if verified else "click 59 24",
    ]

    async def plan(self, task, limit, model):
        assert task == TASK and limit == 6
        return VisualPlan(tuple(STEPS))

    monkeypatch.setattr("freefall.server.visual_plan.HermesPlanner.plan", plan)
    snapshots = []
    stream = visual.stream

    async def record(messages, *, images, **kwargs):
        snapshots.append([frame.seq for frame in images])
        async for part in stream(messages, images=images, **kwargs):
            yield part

    monkeypatch.setattr(visual, "stream", record)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=6)
            await browser_step(ws, "click 24 24", 0)
            await browser_step(ws, "click 55 24", 1)
            if verified:
                (done,) = (await until(ws, "computer.commands"))["cmds"]
                assert done["line"] == visual.scripts[-1]
                await ack(ws, done)
                await until(ws, "visual.plan", completed=2)
                await until(ws, "task.updated", state="done")
            else:
                error = await until(ws, "error", code="unverified")
                assert "pasul 2" in error["message"]
                await until(ws, "task.updated", state="stopped")
            assert [v for _, v, _ in session.acted] == ["click", "click"]
            assert snapshots == [[17], [17, 18], [18], [18, 19], [18, 19], [18, 19]]
            for call in visual.calls[-2:]:
                system, context = call["messages"]
                assert "Read-only visual verification" in system.content
                assert "click X Y" not in system.content
                assert "1 is BEFORE" in system.content and "2 is AFTER" in system.content
                assert "Check the result" in context.content
            assert any("step 2/2" in line and "click · duplicate" in line for line in logs)
            assert any("review · before=18 current=19" in line and "click · unsupported" in line for line in logs)
            assert all(TASK not in line for line in logs)

    asyncio.run(run())


def test_milestone_cannot_compare_across_monitors(visual):
    from test_server import HEADER
    from test_settle_race import jpeg

    visual.scripts = ["click 24 24", 'done "1: Tab 5 selected"']

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = "ollama:fixture"
            await send(ws, "input.text.append", text=TASK, visual_action_limit=2)
            (click,) = (await until(ws, "computer.commands"))["cmds"]
            await ack(ws, click)
            await ws.send(HEADER.pack(1, 1.5, 18) + jpeg("red"))
            await send(ws, "media.frame.meta", seq=18, display=9, captured=1.5)
            await until(ws, "error", code="unverified")
            assert len(visual.calls) == 1

    asyncio.run(run())
