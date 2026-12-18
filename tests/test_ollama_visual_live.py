"""Opt-in local model comparison. Only synthetic controls are observed or acted on."""

import asyncio
import io
import json
import os

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

from brain_host import as_brain_host
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.server.visual_plan import HermesPlanner
from freefall.tasks.execution import Execution
from test_interactive_agent import HOVER_PLUS, VISUAL
from test_server import HEADER, ack, client, send

pytestmark = pytest.mark.skipif(os.getenv("FREEFALL_TEST_OLLAMA") != "1", reason="requires local Ollama and Hermes")


def screen(active):
    image = Image.new("RGB", (960, 480), "#233047")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSans.ttf", 20)
    for i in range(7):
        x = 30 + i * 130
        draw.rectangle([x, 70, x + 119, 119], fill="#2b9178" if i == active else "#3f526a")
        draw.text((x + 60, 95), f"Tab {i + 1}", font=font, fill="white", anchor="mm")
    draw.text((480, 240), f"Tab {active + 1} selected", font=font, fill="white", anchor="mm")
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def local_model():
    local_model = {"8b": "qwen3-vl:8b-instruct", "30b": "qwen3-vl:30b-a3b-instruct"}[
        os.getenv("FREEFALL_TEST_QWEN_SIZE", "8b")
    ]
    loaded = httpx.get("http://127.0.0.1:11434/api/ps", trust_env=False).raise_for_status().json()["models"]
    if any(entry["name"] != local_model for entry in loaded):
        pytest.skip("another model is resident in Ollama, leaving it undisturbed")
    return local_model


def test_hermes_revises_remaining_goal(local_model):
    run = Execution("Selectează mai întâi tabul 2, apoi tabul 5.", 2, ("Tabul 2 este activ", "Continuă"))
    run.record_action(11)
    run.observed(12)
    run.complete_step("model")

    async def check():
        planner = HermesPlanner()
        try:
            return await planner.revise(run, local_model)
        finally:
            await planner.close()

    revision = asyncio.run(check())
    run.revise_remaining(revision.steps)
    assert run.completed == 1 and run.remaining == 1 and run.steps[0] == "Tabul 2 este activ"
    assert "5" in run.current and "2" not in run.current


@pytest.mark.parametrize("order", [(5, 6, 7), (7, 4, 2), (3, 2, 6), (4, 7, 5), (2, 5, 3)])
@pytest.mark.parametrize("mode", ["text", "tools", "hermes"])
def test_tab_order(monkeypatch, mode, order, local_model):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "1" if mode == "hermes" else "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "0" if mode == "text" else "1")

    original = HermesPlanner.plan

    async def local_plan(self, task, limit, model):
        assert model == local_model
        return await original(self, task, limit, model)

    monkeypatch.setattr(HermesPlanner, "plan", local_plan)
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan", "visual.verify"]) as (
            ws,
            session,
        ):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"
            seq = 18
            seen = []
            progress = []
            verified = False

            async def show():
                nonlocal seq
                seq += 1
                await ws.send(HEADER.pack(1, float(seq), seq) + screen(seen[-1] - 1 if seen else 0))
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            async def refresh():
                while True:
                    await asyncio.sleep(0.35)
                    await show()

            await show()
            await send(
                ws,
                "input.text.append",
                text=f"Selectează pe rând taburile {order[0]}, {order[1]} și {order[2]}.",
                visual_action_limit=3,
                visual_browser=True,
                visual_verify=mode == "hermes",
            )
            task = asyncio.create_task(refresh())
            try:
                async with asyncio.timeout(90):
                    while True:
                        obj = json.loads(await ws.recv())
                        kind, data = obj["type"], obj["data"]
                        assert kind not in ("error", "confirm.request"), data
                        if kind == "visual.verify":
                            assert mode == "hermes" and not verified and tuple(seen) == order
                            assert progress == [0, 1, 2]
                            await show()
                            await send(ws, "visual.verified", **data, matched=True, frame_seq=seq)
                            verified = True
                        if kind == "visual.plan" and data["steps"]:
                            assert len(data["steps"]) == 3 and data["completed"] == len(seen)
                            progress.append(data["completed"])
                        if kind == "computer.commands":
                            for command in data["cmds"]:
                                line = command["line"]
                                if not line.startswith("done "):
                                    verb, x, y, button = line.split()
                                    assert verb == "click" and button == "left"
                                    i = (int(x) - 30) // 130
                                    assert 0 <= i <= 6 and 70 <= int(y) <= 119 and int(x) <= 149 + 130 * i
                                    seen.append(i + 1)
                                    assert tuple(seen) == order[: len(seen)]
                                await ack(ws, command)
                                await show()
                        if kind == "task.updated" and data["state"] in ("stopped", "done"):
                            assert data["state"] == "done" and tuple(seen) == order
                            assert verified == (mode == "hermes")
                            assert progress == ([0, 1, 2, 3] if mode == "hermes" else [])
                            return
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_hover_plus_without_visible_cursor(monkeypatch, local_model):
    """The next capture may have identical pixels when the cursor is not composited."""
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    image = Image.new("RGB", (960, 480), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSans.ttf", 24)
    for x, label in [(300, "Plus"), (500, "Minus")]:
        draw.rectangle([x, 180, x + 120, 240], fill="#235cce")
        draw.text((x + 60, 210), label, font=font, fill="white", anchor="mm")
    buf = io.BytesIO()
    image.save(buf, "JPEG")

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"

            async def show(seq):
                await ws.send(HEADER.pack(1, float(seq), seq) + buf.getvalue())
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            await show(18)
            await send(ws, "input.text.append", text=HOVER_PLUS, visual_browser=True, visual_action_limit=6)
            async with asyncio.timeout(60):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    assert kind not in ("error", "confirm.request"), data
                    if kind == "computer.commands":
                        (cmd,) = data["cmds"]
                        verb, x, y = cmd["line"].split()
                        assert verb == "move" and 300 <= int(x) <= 420 and 180 <= int(y) <= 240
                        assert cmd["seq"] == 18
                        await ack(ws, cmd)
                        await show(19)
                    if kind == "task.updated" and data["state"] in ("done", "stopped"):
                        assert data["state"] == "done"
                        assert [verb for _, verb, _ in session.acted] == ["move"]
                        return

    asyncio.run(run())


def transport_screen(playing, *, delayed=None, track=None):
    """Large and small controls, optionally with one showing stale state."""
    image = Image.new("RGB", (960, 540), "#171717")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 445, 960, 540), "#080808")
    draw.text((96, 110), "Mix", font=ImageFont.truetype("DejaVuSans.ttf", 52), fill="white")
    if track is not None:
        draw.text((40, 485), track, font=ImageFont.truetype("DejaVuSans.ttf", 26), fill="white", anchor="lm")
        for x, direction in [(410, -1), (550, 1)]:
            draw.ellipse((x - 20, 465, x + 20, 505), fill="#303030")
            base, tip = x - direction * 8, x + direction * 6
            draw.polygon([(base, 476), (tip, 485), (base, 494)], "white")
            draw.line((tip + direction, 476, tip + direction, 494), fill="white", width=3)
    for x, y, color, r in [(210, 225, "#45dc82", 30), (480, 485, "white", 16)]:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
        h = round(r * 0.4)
        if playing or delayed == x:
            for offset in (-3 * h // 4, h // 4):
                draw.rectangle((x + offset, y - h, x + offset + h // 2, y + h), "black")
        else:
            draw.polygon([(x - h // 2, y - h), (x + h, y), (x - h // 2, y + h)], "black")
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue()


TRANSPORT = "Dacă se redă muzică, pune-o pe pauză si pe urma verifica selecteaza piesa urmatoare si  apasa pe redare"
CONDITIONAL_SEQUENCE = "Dacă se redă muzică, pune-o pe pauză, pe urma schimba piesa la urmatoarea si porneste redarea."


@pytest.mark.parametrize("prompt", [TRANSPORT, CONDITIONAL_SEQUENCE], ids=["check", "change"])
@pytest.mark.parametrize("playing,autoplay", [(True, False), (False, False), (True, True)])
def test_hermes_transport_sequence(monkeypatch, local_model, playing, autoplay, prompt):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "1")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)
    states = [(playing, "1. Aurora")]
    playback = [(210, 225, 30), (480, 485, 16)]
    targets = []
    if playing:
        targets.append(playback)
        states.append((False, "1. Aurora"))
    targets.append([(550, 485, 20)])
    states.append((autoplay, "2. Eclipse"))
    if not autoplay:
        targets.append(playback)
        states.append((True, "2. Eclipse"))

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"
            seq = 18
            stage = 0
            progress = []

            async def show():
                nonlocal seq
                seq += 1
                playing, track = states[stage]
                await ws.send(HEADER.pack(1, float(seq), seq) + transport_screen(playing, track=track))
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            async def refresh():
                while True:
                    await asyncio.sleep(0.35)
                    await show()

            await show()
            await send(ws, "input.text.append", text=prompt, visual_action_limit=6)
            task = asyncio.create_task(refresh())
            try:
                async with asyncio.timeout(90):
                    while True:
                        event = json.loads(await ws.recv())
                        kind, data = event["type"], event["data"]
                        assert kind not in ("error", "confirm.request"), data
                        if kind == "visual.plan" and data["steps"]:
                            progress.append((data["completed"], len(data["steps"])))
                        if kind == "computer.commands":
                            (command,) = data["cmds"]
                            line = command["line"]
                            assert progress, line
                            if line.startswith("done "):
                                assert stage == len(targets), line
                            else:
                                assert stage < len(targets), line
                                verb, x, y, *args = line.split()
                                assert verb == "click" and args in ([], ["left"]), line
                                assert any(
                                    (int(x) - a) ** 2 + (int(y) - b) ** 2 <= r**2 for a, b, r in targets[stage]
                                ), (stage, line)
                                stage += 1
                            await ack(ws, command)
                            await show()
                        if kind == "task.updated" and data["state"] in ("done", "stopped"):
                            assert data["state"] == "done" and stage == len(targets), data
                            assert progress[0][0] == 0 and progress[-1][0] == progress[-1][1], progress
                            return
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("playing", [True, False])
def test_conditional_shared_controls(monkeypatch, local_model, playing):
    from test_conditional_input import MUSIC

    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"

            async def show(seq, active, delayed=None):
                await ws.send(HEADER.pack(1, float(seq), seq) + transport_screen(active, delayed=delayed))
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            await show(18, playing)
            await send(ws, "input.text.append", text=MUSIC, visual_action_limit=6)
            clicked = None
            async with asyncio.timeout(60):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    assert kind not in ("error", "confirm.request"), data
                    if kind == "computer.commands":
                        (cmd,) = data["cmds"]
                        line = cmd["line"]
                        if line.startswith("done "):
                            await ack(ws, cmd)
                            continue
                        assert playing and clicked is None, line
                        verb, x, y, button = line.split()
                        assert verb == "click" and button == "left"
                        for a, b, r in [(210, 225, 30), (480, 485, 16)]:
                            if (int(x) - a) ** 2 + (int(y) - b) ** 2 <= r**2:
                                clicked = a
                        assert clicked is not None, line
                        await ack(ws, cmd)
                        await show(19, False)
                    if kind == "task.updated" and data["state"] in ("done", "stopped"):
                        assert data["state"] == "done" and (clicked is not None) == playing
                        break

                if playing:
                    # The other control still offers pause. Ambiguity is
                    # acceptable, toggling playback again is not.
                    from test_server import until

                    await until(ws, "computer.label.updated", label="Listening")
                    await show(20, False, delayed=480 if clicked == 210 else 210)
                    await send(ws, "input.text.append", text=MUSIC + ".", visual_action_limit=6)
                    uncertain = False
                    while True:
                        event = json.loads(await ws.recv())
                        kind, data = event["type"], event["data"]
                        assert kind != "confirm.request"
                        if kind == "computer.commands":
                            (cmd,) = data["cmds"]
                            assert cmd["line"].startswith(("done ", "say ")), cmd["line"]
                            await ack(ws, cmd)
                        if kind == "error":
                            assert data["code"] == "unverified"
                            uncertain = True
                        if kind == "task.updated" and data["state"] in ("done", "stopped"):
                            assert data["state"] == "done" or uncertain
                            assert len(session.acted) == 1
                            break

    asyncio.run(run())


@pytest.mark.parametrize(
    ("language", "prompt"),
    [
        pytest.param("ro", "Apasă o dată pe butonul Plus, apoi scrie Luca în câmpul Nume.", id="ro"),
        pytest.param("ro", "Dă un clic pe Plus, apoi completează câmpul Nume cu Luca.", id="ro-paraphrase"),
        pytest.param("fr", "Clique une fois sur Plus, puis saisis Luca dans le champ Nume.", id="fr"),
    ],
)
def test_hermes_plus_and_named_field(monkeypatch, local_model, language, prompt):
    _check_named_field(monkeypatch, local_model, language, prompt, hermes=True)


def test_hermes_double_plus_named_field_then_minus(monkeypatch, local_model):
    prompt = (
        "da clic de doua ori pe butonul Plus, pe urma scrie Luca in campul Nume "
        "si pe urma da clic o data pe butonul Minus"
    )
    _check_named_field(monkeypatch, local_model, "ro", prompt, hermes=True, double_then_minus=True)


def test_direct_named_field_german(monkeypatch, local_model):
    _check_named_field(monkeypatch, local_model, "de", "Trage Luca in das Feld Nume ein.", hermes=False)


def _check_named_field(monkeypatch, local_model, language, prompt, *, hermes, double_then_minus=False):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "1" if hermes else "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    plus = (300, 150, 450, 210)
    minus = (510, 150, 660, 210)
    field = (300, 290, 660, 350)
    targets = (plus, field, None) if hermes else (field, None)
    if double_then_minus:
        targets += (minus,)
    typing_stage = targets.index(None)
    font = ImageFont.truetype("DejaVuSans.ttf", 24)

    def form(stage):
        image = Image.new("RGB", (960, 480), "white")
        draw = ImageDraw.Draw(image)
        value = int(hermes and stage > 0)
        if double_then_minus and 0 < stage < len(targets):
            value = 2
        draw.text((480, 95), f"Valoare {value}", font=font, fill="black", anchor="mm")
        for box, label in [(plus, "Plus"), (minus, "Minus")]:
            draw.rectangle(box, fill="#235cce")
            draw.text((box[0] + 75, 180), label, font=font, fill="white", anchor="mm")
        draw.text((300, 265), "Nume", font=font, fill="black", anchor="lm")
        focused = typing_stage <= stage <= typing_stage + 1
        draw.rectangle(field, outline="#235cce" if focused else "#777777", width=3)
        if stage == typing_stage:
            draw.line((315, 306, 315, 334), fill="black", width=2)
        if stage > typing_stage:
            draw.text((315, 320), "Luca", font=font, fill="black", anchor="lm")
        buf = io.BytesIO()
        image.save(buf, "JPEG")
        return buf.getvalue()

    async def run():
        async with client(**VISUAL, confirmations=False, capabilities=["visual.plan"]) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = language
            stage = 0
            seq = 18
            progress = []

            async def show():
                nonlocal seq
                seq += 1
                await ws.send(HEADER.pack(1, float(seq), seq) + form(stage))
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            async def refresh():
                while True:
                    await asyncio.sleep(0.35)
                    await show()

            await show()
            await send(
                ws,
                "input.text.append",
                text=prompt,
                visual_action_limit=6,
                visual_browser=True,
            )
            task = asyncio.create_task(refresh())
            try:
                async with asyncio.timeout(90):
                    while True:
                        obj = json.loads(await ws.recv())
                        kind, data = obj["type"], obj["data"]
                        assert kind not in ("error", "confirm.request"), data
                        if kind == "visual.plan" and data["steps"]:
                            if not progress:
                                execution = session.planning.execution
                            progress.append((data["completed"], len(data["steps"])))
                        if kind == "computer.commands":
                            (command,) = data["cmds"]
                            line = command["line"]
                            assert bool(progress) == hermes, line
                            if not line.startswith("done "):
                                assert stage < len(targets), line
                                target = targets[stage]
                                if target is None:
                                    assert line == 'type "Luca"', line
                                else:
                                    verb, x, y, *args = line.split()
                                    if double_then_minus and target == plus:
                                        assert (verb, args) in (("double", []), ("click", ["left", "x2"])), line
                                    else:
                                        assert (verb, args) == ("click", ["left"]), line
                                    left, top, right, bottom = target
                                    assert left <= int(x) <= right and top <= int(y) <= bottom, line
                                stage += 1
                            await ack(ws, command)
                            await show()
                        if kind == "task.updated" and data["state"] in ("stopped", "done"):
                            assert data["state"] == "done" and stage == len(targets), data
                            if hermes:
                                assert progress[0][0] == 0 and progress[-1][0] == progress[-1][1], progress
                                if double_then_minus:
                                    assert [result.source for result in execution.results] == [
                                        "acknowledgement",
                                        "model",
                                        "acknowledgement",
                                    ]
                            return
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_focus_reader_rejects_a_button(local_model):
    from freefall.server.observation import focused_editor
    from freefall.types import Frame

    image = Image.new("RGB", (800, 360), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSans.ttf", 23)
    draw.rounded_rectangle((310, 60, 470, 120), 10, fill="#235cce", outline="black", width=3)
    draw.text((390, 90), "Plus", font=font, fill="white", anchor="mm")
    draw.text((310, 160), "Nume", font=font, fill="black")
    draw.rectangle((310, 195, 660, 240), outline="grey", width=2)
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    assert not asyncio.run(focused_editor(model, Frame(buf.getvalue(), 800, 360, 0), (390, 90), "Nume"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pourrais-tu survoler le bouton Plus sans cliquer ?", "hover"),
        ("Stell die Wiedergabe auf Pause, sofern Musik läuft.", "conditional"),
        ("Dacă se redă muzică, pune-o pe pauză.", "conditional"),
        (CONDITIONAL_SEQUENCE, "general"),
        ("sari la piesa urmatoare si daca e pe pauza porneste redarea", "general"),
        ("If the panel is open, close it and then select the next option", "general"),
        ("Adaugă Luca la Nume după ce ai apăsat Plus.", "general"),
        ("navigheaza la google.com si pe urma cauta comparatie intre Tesla si BYD", "navigate"),
    ],
)
def test_visual_intent(local_model, text, expected):
    from freefall.server.interactive import BrowserNavigation, ConditionalAction, PointerOnly, input_policy

    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    policy = asyncio.run(input_policy(model, text, browser=True))
    if expected == "navigate":
        assert policy == BrowserNavigation("https://google.com", "comparatie intre Tesla si BYD")
    elif expected == "conditional":
        assert isinstance(policy, ConditionalAction)
    elif expected == "hover":
        assert policy == PointerOnly(True)
    else:
        assert policy is None


def test_hermes_reuses_process_until_session_close(local_model):
    from pathlib import Path

    children = Path(f"/proc/self/task/{os.getpid()}/children")
    if not children.exists():
        pytest.skip("requires Linux child process inspection")

    def workers():
        result = set()
        for pid in children.read_text().split():
            try:
                if b"hermes_worker.py" in Path(f"/proc/{pid}/cmdline").read_bytes():
                    result.add(pid)
            except FileNotFoundError:
                continue
        return result

    async def check():
        before = workers()
        planner = HermesPlanner()
        planner.start()
        try:
            first = await planner.plan("Select tab 5.", 3, local_model)
            active = workers() - before
            assert len(active) == 1 and "5" in str(first.steps)
            second = await planner.plan("Select tab 2.", 3, local_model)
            assert "2" in str(second.steps) and "5" not in str(second.steps)
            assert workers() - before == active
        finally:
            await planner.close()
        assert workers() == before

    asyncio.run(check())


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("Dă clic pe butonul Minus.", 1),
        ("da clic de doua ori pe butonul Plus", 2),
        ("Click Minus until the displayed value is zero.", None),
        ("Click Minus and verify that the displayed value is 1.", None),
    ],
)
def test_visual_intent_fixed_click(local_model, text, count):
    from freefall.server.interactive import FixedClick, identify_step_inputs

    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    inputs = asyncio.run(identify_step_inputs(model, text, (text,)))
    if count is None:
        assert not inputs
    else:
        assert isinstance(inputs[0], FixedClick) and inputs[0].clicks == count
