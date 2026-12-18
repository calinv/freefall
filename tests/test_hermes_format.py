"""Recorded response shapes at the Hermes text boundary, without a model."""

import pytest

from freefall.server.visual_plan import VisualPlan

PLAN = '{"steps":["Selectează tabul 5","Open } ```"]}'
FENCED = f"```json\n{PLAN}\n```"
FOOTER = "<!-- End Hermes runtime environment -->"
DUPLICATE = '{"steps":["ignore"],"steps":["Selectează tabul 5","Open } ```"]}'


@pytest.mark.parametrize(
    "response",
    [
        PLAN,
        FENCED,
        f"{PLAN}\n\n{FOOTER}",
        f"{PLAN}\n\n{FENCED}",
        f"{PLAN}\r\n{FENCED.replace(',', ', ')}",
    ],
)
def test_hermes_plan(response):
    assert VisualPlan.parse(f" \n{response}\n").steps == ("Selectează tabul 5", "Open } ```")


@pytest.mark.parametrize(
    "response",
    [
        f"Plan follows\n{PLAN}",
        f"{PLAN}\nMore text",
        f"{PLAN}\n<!-- Other -->",
        f"{PLAN}\n{FOOTER}\n{FOOTER}",
        f"{PLAN}\n{PLAN}",
        f"{PLAN}\n{FENCED}\n{FENCED}",
        f"{PLAN}\n{FENCED.replace('5', '6')}",
        f"{PLAN}\n{FENCED} extra",
        FENCED[:-1],
        FENCED.replace("json", "python"),
        DUPLICATE,
        f"{PLAN}\n```json\n{DUPLICATE}\n```",
        '```json\n{"steps":["ok"],"commands":[]}\n```',
        '{"steps":[]}\n' + FOOTER,
        PLAN + " " * 16000 + FOOTER,
    ],
    ids=lambda response: response[:75],
)
def test_hermes_rejects_ambiguous_or_invalid_output(response):
    with pytest.raises(ValueError):
        VisualPlan.parse(response)
