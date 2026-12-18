"""Opt-in local model comparison. Only a synthetic tab bar is ever observed or clicked."""

import asyncio
import io
import json
import os

import pytest
from PIL import Image, ImageDraw, ImageFont

from brain_host import as_brain_host
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from test_interactive_agent import VISUAL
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


@pytest.mark.parametrize("order", [(5, 6, 7), (7, 4, 2), (3, 2, 6), (4, 7, 5), (2, 5, 3)])
@pytest.mark.parametrize("mode", ["text", "tools", "hermes"])
def test_tab_order(monkeypatch, mode, order):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("FREEFALL_HERMES", "1" if mode == "hermes" else "0")
    monkeypatch.setenv("FREEFALL_QWEN_TOOLS", "0" if mode == "text" else "1")
    model = OpenAICompatibleProvider(
        "qwen3-vl:30b-a3b-instruct", None, "http://127.0.0.1:11434/v1", vendor="ollama", think_off=True
    )
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: model)

    async def run():
        async with client(**VISUAL, confirmations=False) as (ws, session):
            session.cfg.provider = model.name
            session.cfg.decider = "local"
            session.cfg.stt_language = "ro"
            seq = 18
            seen = []
            progress = []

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
                            assert progress == ([0, 1, 2, 3] if mode == "hermes" else [])
                            return
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
