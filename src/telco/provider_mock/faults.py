"""Failure injection for the mock payment provider.

Each endpoint has a name, ``charges.create`` or ``charges.lookup``. A test (or
a person with curl) sets a ``Fault`` on it through ``PUT /admin/faults/{name}``.

There are two moments a fault can strike, and the difference is the whole
point of the exercise:

* ``before``: the call fails before anything happened. Retrying is plainly safe.
* ``after``:  the charge is made and committed, then the response never
  arrives. The caller sees a timeout and cannot know the charge happened.
"""

from __future__ import annotations

import asyncio
import random

from fastapi import HTTPException
from pydantic import BaseModel, Field

ENDPOINTS = ("charges.create", "charges.lookup")


class Fault(BaseModel):
    latency_ms: int = Field(0, ge=0, description="Delay added before the work, on every call.")
    error_rate: float = Field(0.0, ge=0.0, le=1.0, description="Chance that a call fails before doing any work.")
    error_status: int = Field(503, ge=400, le=599, description="Status returned for injected errors.")
    fail_next: int = Field(0, ge=0, description="Fail exactly the next N calls, then behave.")
    hang_after_success_ms: int = Field(
        0, ge=0, description="Succeed but time out: do the work, commit, then hang this long before answering."
    )
    hang_next: int | None = Field(None, ge=0, description="Hang only the next N calls. None means every call hangs.")
    decline: bool = Field(False, description="charges.create only: the card is declined.")


class FaultInjector:
    """Holds the current faults in memory. One instance per provider process."""

    def __init__(self, seed: int | None = None) -> None:
        self._faults: dict[str, Fault] = {}
        self._random = random.Random(seed)
        self.calls: dict[str, int] = {}

    def set(self, endpoint: str, fault: Fault) -> None:
        if endpoint not in ENDPOINTS:
            raise KeyError(endpoint)
        self._faults[endpoint] = fault.model_copy()

    def get(self, endpoint: str) -> Fault:
        return self._faults.get(endpoint, Fault())

    def all(self) -> dict[str, Fault]:
        return dict(self._faults)

    def reset(self) -> None:
        self._faults.clear()
        self.calls.clear()

    async def before(self, endpoint: str) -> Fault:
        """Run at the top of a handler: latency, then maybe an injected error."""
        self.calls[endpoint] = self.calls.get(endpoint, 0) + 1
        fault = self._faults.get(endpoint)
        if fault is None:
            return Fault()
        if fault.latency_ms:
            await asyncio.sleep(fault.latency_ms / 1000)
        if fault.fail_next > 0:
            fault.fail_next -= 1
            raise HTTPException(fault.error_status, detail={"error": "injected_failure"})
        if fault.error_rate and self._random.random() < fault.error_rate:
            raise HTTPException(fault.error_status, detail={"error": "injected_failure"})
        return fault

    async def after(self, endpoint: str) -> None:
        """Run after the work is committed: maybe hang so the caller times out."""
        fault = self._faults.get(endpoint)
        if fault is None or not fault.hang_after_success_ms:
            return
        if fault.hang_next is not None:
            if fault.hang_next == 0:
                return
            fault.hang_next -= 1
        await asyncio.sleep(fault.hang_after_success_ms / 1000)
