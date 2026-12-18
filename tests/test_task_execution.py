"""Contract tests for the portable request state, without a desktop or model."""

import pytest

from freefall.tasks.execution import Execution, StepResult


def test_single_goal_requires_fresh_observation_after_input():
    run = Execution("Open settings", 2)
    assert run.current == run.objective and run.last
    run.record_action(17)
    assert run.actions == run.remaining == 1
    for stale in (16, 17):
        with pytest.raises(ValueError):
            run.observed(stale)
    with pytest.raises(RuntimeError):
        run.complete_step("model")
    with pytest.raises(RuntimeError):
        run.record_action(18)
    run.observed(18)
    run.complete_step("accessibility")
    assert run.current is None and run.completed == 1
    assert run.results == (StepResult(1, "accessibility"),)
    with pytest.raises(RuntimeError):
        run.record_action(19)
    with pytest.raises(RuntimeError):
        run.complete_step("model")


def test_steps_share_budget_and_preserve_the_original_request():
    run = Execution("Review the order", 2, ("Open cart", "Check total", "Read shipping"))
    for seq in (10, 12):
        run.record_action(seq)
        run.observed(seq + 1)
    run.complete_step("model")
    assert run.current == "Check total" and run.remaining == 0
    with pytest.raises(RuntimeError):
        run.record_action(15)
    run.complete_step("accessibility")
    assert run.last and run.objective == "Review the order"
    run.complete_step("model")
    assert run.results == (StepResult(2, "model"), StepResult(0, "accessibility"), StepResult(0, "model"))
    assert run.completed == 3 and run.remaining == 0


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_bad_limit(limit):
    with pytest.raises(ValueError):
        Execution("Open", limit)


def test_separate_requests_and_no_observations_without_actions():
    a, b = Execution("Read", 1), Execution("Read", 1)
    a.record_action(1)
    with pytest.raises(ValueError):
        b.observed(2)
    assert b.remaining == 1 and not b.results
    with pytest.raises(ValueError):
        Execution("Open", 2, ("First", "  "))


def test_revision_preserves_completed_work_and_charges():
    run = Execution("Review order", 3, ("Open cart", "Check order"))
    assert run.can_revise
    run.record_action(1)
    assert not run.can_revise
    with pytest.raises(ValueError):
        run.revise_remaining(("New goal",))
    run.observed(2)
    assert not run.can_revise
    with pytest.raises(ValueError):
        run.revise_remaining(("New goal",))
    run.complete_step("visual")
    assert run.can_revise
    run.revise_remaining((" Check total ", "Check shipping"))
    assert run.steps == ("Open cart", "Check total", "Check shipping")
    assert run.objective == "Review order" and run.current == "Check total"
    assert run.results == (StepResult(1, "visual"),)
    assert run.actions == 1 and run.remaining == 2
    run.complete_step("model")
    assert not run.can_revise
    with pytest.raises(ValueError):
        run.revise_remaining(("Shipping",))


@pytest.mark.parametrize(
    "steps",
    [
        (),
        ("A", "B", "C"),
        (" ",),
        ("Bad\nstep",),
        ("x" * 201,),
        (None,),
        ("A", " a "),
        (" OPEN CART ",),
        ("Check order",),
        (" check ORDER ",),
    ],
)
def test_refused_revision_leaves_plan_intact(steps):
    run = Execution("Review order", 2, ("Open cart", "Check order"))
    run.complete_step("model")
    with pytest.raises(ValueError):
        run.revise_remaining(steps)
    assert run.steps == ("Open cart", "Check order") and run.can_revise
    run.revise_remaining(("x" * 200,))


def test_revision_requires_open_explicit_plan_with_budget():
    assert not Execution("Read", 1).can_revise
    run = Execution("Read", 1, ("First", "Second"))
    run.record_action(1)
    run.observed(2)
    run.complete_step("model")
    assert not run.can_revise
    run = Execution("Read", 10, tuple(str(i) for i in range(8)))
    for _ in range(7):
        run.complete_step("visual")
    with pytest.raises(ValueError):
        run.revise_remaining(("A", "B"))
    run.complete_step("visual")
    assert not run.can_revise
