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
    local_model = {"8b": "qwen3-vl:8b-instruct", "30b": "qwen3-vl:30b-a3b-instruct", "3.8": "qwen3.8:27b"}[
        os.getenv("FREEFALL_TEST_QWEN_SIZE", "8b")
    ]
    loaded = httpx.get("http://127.0.0.1:11434/api/ps", trust_env=False).raise_for_status().json()["models"]
    if any(entry["name"] != local_model for entry in loaded):
        pytest.skip("another model is resident in Ollama, leaving it undisturbed")
    return local_model


@pytest.mark.parametrize("order", [(5, 6, 7), (7, 4, 2), (3, 2, 6), (4, 7, 5), (2, 5, 3)])
@pytest.mark.parametrize("mode", ["text", "tools"])
def test_tab_order(monkeypatch, mode, order, local_model):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "0" if mode == "text" else "1")

    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"
            seq = 18
            seen = []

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
            )
            task = asyncio.create_task(refresh())
            try:
                async with asyncio.timeout(90):
                    while True:
                        obj = json.loads(await ws.recv())
                        kind, data = obj["type"], obj["data"]
                        assert kind not in ("error", "confirm.request"), data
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
                            return
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_hermes_agent_switches_tabs_across_requests(monkeypatch, local_model):
    """Two commands in one authorized session, using synthetic screenshots only."""
    requests = []
    for tab in (5, 2):
        left = 30 + (tab - 1) * 130
        requests.append(
            (f"Dă un singur clic pe Tab {tab} și verifică dacă este selectat.", [(left, 70, left + 119, 119)])
        )
    _agent_clicks(monkeypatch, local_model, [screen(i) for i in (0, 4, 1)], requests)


def test_hermes_agent_follows_new_button_in_one_task(monkeypatch, local_model):
    """The location of the second button is revealed only after the first click."""
    buttons = [(140, 110, 380, 190), (550, 290, 830, 370)]
    font = ImageFont.truetype("DejaVuSans.ttf", 32)
    screens = []
    for stage, label in enumerate(("Start", "Confirmă", "Finalizat")):
        image = Image.new("RGB", (960, 480), "white")
        draw = ImageDraw.Draw(image)
        if stage < len(buttons):
            left, top, right, bottom = buttons[stage]
            draw.rounded_rectangle(buttons[stage], 12, fill="#235cce")
            draw.text(((left + right) // 2, (top + bottom) // 2), label, font=font, fill="white", anchor="mm")
        else:
            draw.text((480, 240), label, font=font, fill="green", anchor="mm")
        buf = io.BytesIO()
        image.save(buf, "JPEG")
        screens.append(buf.getvalue())
    prompt = "Apasă pe Start, apoi pe butonul Confirmă care apare și verifică mesajul Finalizat."
    _agent_clicks(monkeypatch, local_model, screens, [(prompt, buttons)])


@pytest.mark.parametrize("auto_resume", [True, False])
def test_hermes_agent_checks_next_item_state(monkeypatch, local_model, auto_resume):
    """Same request, but only one of the two transitions needs a third click."""
    toggle = (160, 280, 440, 370)
    advance = (520, 280, 800, 370)
    font = ImageFont.truetype("DejaVuSans.ttf", 32)
    screens = []
    stages = [(1, True), (1, False), (2, auto_resume)]
    targets = [toggle, advance]
    if not auto_resume:
        stages.append((2, True))
        targets.append(toggle)
    for item, running in stages:
        image = Image.new("RGB", (960, 480), "white")
        draw = ImageDraw.Draw(image)
        draw.text((480, 100), f"Element curent: {item}", font=font, fill="black", anchor="mm")
        status = "În execuție" if running else "În pauză"
        draw.text((480, 180), f"Stare: {status}", font=font, fill="black", anchor="mm")
        for box, label in [(toggle, "Pauză" if running else "Reia"), (advance, "Următorul")]:
            draw.rounded_rectangle(box, 12, fill="#235cce")
            left, top, right, bottom = box
            draw.text(((left + right) // 2, (top + bottom) // 2), label, font=font, fill="white", anchor="mm")
        buf = io.BytesIO()
        image.save(buf, "JPEG")
        screens.append(buf.getvalue())
    prompt = (
        "Dacă elementul curent este în execuție, pune-l pe pauză. Apoi treci la următorul element și reia execuția."
    )
    _agent_clicks(monkeypatch, local_model, screens, [(prompt, targets)], limit=6)


@pytest.mark.parametrize("playing", [True, False])
@pytest.mark.parametrize("auto_resume", [True, False])
def test_hermes_agent_reads_icon_only_controls(monkeypatch, local_model, auto_resume, playing):
    """No labels or status text on the controls. Both variants use the same request."""
    font = ImageFont.truetype("DejaVuSans.ttf", 30)
    screens = []
    stages = [(1, True)] * playing + [(1, False), (2, auto_resume)] + [(2, True)] * (not auto_resume)
    for item, running in stages:
        image = Image.new("RGB", (960, 540), "#202022")
        draw = ImageDraw.Draw(image)
        draw.text((480, 200), f"Piesa {item}", font=font, fill="white", anchor="mm")
        draw.rectangle((0, 430, 959, 539), fill="#101011")
        draw.ellipse((455, 445, 505, 495), fill="white")
        if running:
            for x in (470, 484):
                draw.rectangle((x, 459, x + 6, 481), fill="black")
        else:
            draw.polygon([(473, 458), (473, 482), (492, 470)], fill="black")
        for s in (-1, 1):
            x = 480 + s * 70
            draw.polygon([(x - 9 * s, 460), (x - 9 * s, 480), (x + 6 * s, 470)], fill="white")
            draw.rectangle((x + 9 * s - 2, 460, x + 9 * s + 2, 480), fill="white")
        buf = io.BytesIO()
        image.save(buf, "JPEG")
        screens.append(buf.getvalue())
    task = "Dacă se redă muzică, pune-o pe pauză, pe urma schimba piesa la urmatoarea si porneste redarea."
    toggle = (455, 445, 505, 495)
    advance = (532, 452, 568, 488)
    targets = [toggle] * playing + [advance] + [toggle] * (not auto_resume)
    _agent_clicks(monkeypatch, local_model, screens, [(task, targets)], limit=6)


def _agent_clicks(monkeypatch, local_model, screens, requests, *, limit=2):
    from test_server import Config, until

    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "agent")
    # Configure the owner before session.create so the worker can start with the session.
    provider = local_model if local_model == "chatgpt:" else f"ollama:{local_model}"
    config = Config(provider=provider, decider="local", stt="off", stt_language="ro")
    monkeypatch.setattr("test_server.Config", lambda **_: config)
    workers = []

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            seq = 18
            stage = 0

            async def show():
                nonlocal seq
                seq += 1
                await ws.send(HEADER.pack(1, float(seq), seq) + screens[stage])
                await send(ws, "media.frame.meta", seq=seq, display=7, captured=float(seq))

            async def refresh():
                while True:
                    await asyncio.sleep(0.35)
                    await show()

            refresh_task = asyncio.create_task(refresh())
            try:
                for prompt, targets in requests:
                    remaining = iter(targets)
                    await show()
                    first_frame = seq
                    assert await session.ring.wait_for(lambda frame, start=first_frame: frame.seq >= start, timeout=3)
                    await send(
                        ws,
                        "input.text.append",
                        text=prompt,
                        visual_action_limit=limit,
                    )
                    async with asyncio.timeout(90):
                        while True:
                            event = json.loads(await ws.recv())
                            kind, data = event["type"], event["data"]
                            assert kind not in ("visual.plan", "confirm.request", "error"), data
                            if kind == "computer.commands":
                                (cmd,) = data["cmds"]
                                if not cmd["line"].startswith("done "):
                                    assert first_frame <= cmd["seq"] <= seq, cmd
                                    verb, x, y, *args = cmd["line"].split()
                                    assert verb == "click" and args in ([], ["left"]), cmd
                                    target = next(remaining, None)
                                    assert target is not None, cmd
                                    left, top, right, bottom = target
                                    assert left <= int(x) <= right and top <= int(y) <= bottom, cmd
                                    stage += 1
                                    first_frame = seq + 1
                                await ack(ws, cmd)
                                await show()
                            if kind == "task.updated" and data["state"] in ("done", "stopped"):
                                assert data["state"] == "done" and next(remaining, None) is None, data
                                break
                    await until(ws, "computer.label.updated", label="Listening")
                    workers.append(session.hermes_agent._process)
                assert all(worker is workers[0] for worker in workers) and workers[0].returncode is None
            finally:
                refresh_task.cancel()
                await asyncio.gather(refresh_task, return_exceptions=True)
        assert workers[0].returncode is not None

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


def transport_screen(playing, *, delayed=None):
    """Large and small controls, optionally with one showing stale state."""
    image = Image.new("RGB", (960, 540), "#171717")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 445, 960, 540), "#080808")
    draw.text((96, 110), "Mix", font=ImageFont.truetype("DejaVuSans.ttf", 52), fill="white")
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


def test_hermes_double_plus_named_field_then_minus(monkeypatch, local_model):
    from test_server import Config

    if local_model != "qwen3-vl:8b-instruct":
        pytest.skip("Hermes Agent smoke test uses the local 8B profile")
    monkeypatch.setenv("FREEFALL_HERMES", "agent")
    config = Config(provider=f"ollama:{local_model}", decider="local", stt="off", stt_language="ro")
    monkeypatch.setattr("test_server.Config", lambda **_: config)
    prompt = (
        "da clic de doua ori pe butonul Plus, pe urma scrie Luca in campul Nume "
        "si pe urma da clic o data pe butonul Minus"
    )
    _check_named_field(monkeypatch, prompt, hermes=True)


def test_direct_named_field_german(monkeypatch, local_model):
    monkeypatch.setenv("FREEFALL_HERMES", "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "1")
    model = OpenAICompatibleProvider(local_model, None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    _check_named_field(monkeypatch, "Trage Luca in das Feld Nume ein.", hermes=False, model=model)


def _check_named_field(monkeypatch, prompt, *, hermes, model=None):
    as_brain_host(monkeypatch, "linux")
    plus = (300, 150, 450, 210)
    minus = (510, 150, 660, 210)
    field = (300, 290, 660, 350)
    targets = (plus, plus, field, None, minus) if hermes else (field, None)
    # A double click skips the intermediate frame with value 1.
    values = (0, 1, 2, 2, 2, 1) if hermes else (0, 0, 0)
    typing_stage = targets.index(None)
    font = ImageFont.truetype("DejaVuSans.ttf", 24)

    def form(stage):
        image = Image.new("RGB", (960, 480), "white")
        draw = ImageDraw.Draw(image)
        draw.text((480, 95), f"Valoare {values[stage]}", font=font, fill="black", anchor="mm")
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
        async with client(**VISUAL, confirmations=False) as (ws, session):
            if model is not None:
                session.cfg.provider = model.name
                session.cfg.decider = "local"
                session.cfg.stt_language = "de"
            timeline = []
            stage = 0
            seq = 18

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
            assert await session.ring.wait_for(lambda frame: frame.seq >= seq, timeout=3)
            await send(
                ws,
                "input.text.append",
                text=prompt,
                visual_action_limit=6,
                visual_browser=not hermes,
            )
            task = asyncio.create_task(refresh())
            try:
                async with asyncio.timeout(90):
                    while True:
                        obj = json.loads(await ws.recv())
                        kind, data = obj["type"], obj["data"]
                        if kind in ("task.updated", "computer.commands", "error", "confirm.request"):
                            timeline.append((stage, values[stage], kind, data))
                        assert kind not in ("error", "confirm.request"), data
                        if kind == "computer.commands":
                            (command,) = data["cmds"]
                            line = command["line"]
                            if not line.startswith("done "):
                                assert stage < len(targets), line
                                target = targets[stage]
                                if target is None:
                                    assert line == 'type "Luca"', line
                                else:
                                    verb, x, y, *args = line.split()
                                    double = (verb, args) in (("double", []), ("click", ["left", "x2"]))
                                    if double:
                                        assert stage == 0 and target == plus, line
                                        stage += 1
                                    else:
                                        assert verb == "click" and (args == ["left"] or (hermes and not args)), line
                                    left, top, right, bottom = target
                                    assert left <= int(x) <= right and top <= int(y) <= bottom, line
                                stage += 1
                            await ack(ws, command)
                            await show()
                        if kind == "task.updated" and data["state"] in ("stopped", "done"):
                            assert data["state"] == "done" and stage == len(targets), data
                            return
            except Exception as exc:
                exc.add_note(f"Mock stage {stage}, counter {values[stage]}, timeline {timeline}")
                raise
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
