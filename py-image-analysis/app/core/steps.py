"""What a pipeline step reports to the queue worker.

Two very different things can leave a step short of a full answer:

  * the work could not be done (a store or Gemini was down) -- `StepFailure`,
    which the worker retries;
  * the work was done and the evidence was thin (no visits nearby, a photo the
    judge declined) -- a `StepResult`, which is finished and never retried.

Ordinary conditions must never be raised as failures: each retry can be paid.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


class StepFailure(Exception):
    """The work could not be done. The worker retries it."""


class RateLimited(StepFailure):
    """Gemini said slow down. The worker waits `wait_s` and uses no attempt."""

    def __init__(self, message: str = "rate limited", wait_s: float = 60.0):
        super().__init__(message)
        self.wait_s = float(wait_s)


@dataclass
class StepResult:
    """A finished step: what comes next, and what it cost."""

    next_step: Optional[str]
    pipeline_state: str
    image_id: str = ""
    cost_usd: float = 0.0
    note: str = ""
