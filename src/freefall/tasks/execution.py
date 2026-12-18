"""In-memory progress for one authorized request, independent of OS and planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

EvidenceSource = Literal["model", "accessibility", "visual", "acknowledgement"]


@dataclass(frozen=True)
class StepResult:
    actions: int
    # A model's report is useful progress but cannot establish a test verdict.
    source: EvidenceSource


@dataclass
class Execution:
    objective: str
    limit: int
    milestones: tuple[str, ...] = ()
    _results: list[StepResult] = field(default_factory=list, init=False)
    _actions: int = field(default=0, init=False)
    _step_start: int = field(default=0, init=False)
    _pending_seq: int | None = field(default=None, init=False)

    def __post_init__(self):
        if not self.objective.strip() or any(not step.strip() for step in self.milestones):
            raise ValueError("empty objective")
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("invalid action limit")

    @property
    def steps(self) -> tuple[str, ...]:
        return self.milestones or (self.objective,)

    @property
    def completed(self) -> int:
        return len(self._results)

    @property
    def results(self) -> tuple[StepResult, ...]:
        return tuple(self._results)

    @property
    def current(self) -> str | None:
        return self.steps[self.completed] if self.completed < len(self.steps) else None

    @property
    def last(self) -> bool:
        return self.completed + 1 == len(self.steps)

    @property
    def actions(self) -> int:
        return self._actions

    @property
    def remaining(self) -> int:
        return self.limit - self._actions

    def record_action(self, frame_seq: int) -> None:
        """Charge once, even if the following observation never arrives."""
        if self.current is None or self.remaining == 0 or self._pending_seq is not None:
            raise RuntimeError("action outside active step or budget")
        self._actions += 1
        self._pending_seq = frame_seq

    def observed(self, frame_seq: int) -> None:
        """The caller also checks capture time, target identity and held frames."""
        if self._pending_seq is None or frame_seq <= self._pending_seq:
            raise ValueError("expected a fresh observation after input")
        self._pending_seq = None

    def complete_step(self, source: EvidenceSource) -> None:
        if self.current is None or self._pending_seq is not None:
            raise RuntimeError("step already complete or awaiting observation")
        self._results.append(StepResult(self.actions - self._step_start, source))
        self._step_start = self.actions
