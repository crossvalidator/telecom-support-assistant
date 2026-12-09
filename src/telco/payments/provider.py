"""HTTP client for the payment provider, and the rule that decides retry or not.

Every answer falls into exactly one of three groups:

* an answer the business understands (201 charged, 402 card_declined, 404 on a
  lookup): returned as a value. Retrying would not change it.
* an infrastructure failure (timeout, connection refused, 5xx, 429): raised as
  ``InfraError``. The engine retries the step, with the same key.
* anything else (a 4xx we did not expect): raised as ``ContractError``. That is
  a bug in how we call the provider, and retrying a bug does not fix it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

import httpx

from ..config import settings


class InfraError(Exception):
    """The call may or may not have happened. Safe to retry with the same key."""


class ContractError(Exception):
    """The provider refused the request in a way we did not plan for. Not retried."""


@dataclass
class Reply:
    status: int
    body: dict[str, Any]

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def error(self) -> str | None:
        return None if self.ok else self.body.get("error")


def classify(status: int, error: str | None, expected: Iterable[str] = ()) -> str:
    """Return ``"ok"``, ``"business"``, ``"infra"`` or ``"contract"`` for a response."""
    if 200 <= status < 300:
        return "ok"
    if status >= 500 or status in (408, 429):
        return "infra"
    if error is not None and error in set(expected):
        return "business"
    return "contract"


async def call(method: str, path: str, *, key: str | None = None, json: Any = None, expected: Iterable[str] = ()) -> Reply:
    """Call a provider endpoint. ``expected`` lists the business errors this caller handles."""
    headers = {"Idempotency-Key": key} if key else {}
    try:
        async with httpx.AsyncClient(
            base_url=settings.provider_base_url, timeout=settings.provider_http_timeout_seconds
        ) as http:
            response = await http.request(method, path, json=json, headers=headers)
    except httpx.TransportError as error:  # timeouts, refused connections, resets
        raise InfraError(f"{method} {path}: {type(error).__name__}") from error
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {"value": body}
    kind = classify(response.status_code, body.get("error"), expected)
    if kind == "infra":
        raise InfraError(f"{method} {path}: HTTP {response.status_code}")
    if kind == "contract":
        raise ContractError(f"{method} {path}: HTTP {response.status_code} {body}")
    return Reply(response.status_code, body)


async def charge(*, key: str, customer_ref: str, payment_method: str, amount_cents: int, reference: str) -> Reply:
    """Charge once per ``key``. Returns the charge, or a ``card_declined`` reply."""
    return await call(
        "POST", "/charges", key=key, expected={"card_declined"},
        json={"customer_ref": customer_ref, "payment_method": payment_method, "amount_cents": amount_cents, "reference": reference},
    )  # fmt: skip


async def find_charge(key: str) -> Reply:
    """Did the charge with this key land? ``ok`` with a status, or a ``not_found`` reply."""
    return await call("GET", f"/charges/by-key/{key}", expected={"not_found"})
