"""Derived IDs: the same parent and name always give the same UUID.

Conversation, turn and payment request IDs are random uuid4 values, created
once by the API. Everything under them is a uuid5, which is a hash of
(parent ID, name) laid out as a standard UUID. A retry or a restart recomputes
the same value, so the payment provider sees the same ``Idempotency-Key`` and
charges only once. A random key here would change on a retry and charge twice.
"""

from __future__ import annotations

import uuid


def new_id() -> str:
    """A fresh random ID. Only the API calls this, once per conversation, turn or request."""
    return str(uuid.uuid4())


def step_key(parent_id: str, step_name: str) -> str:
    """Idempotency key for one step under a parent, e.g. ``step_key(request_id, "charge")``."""
    return str(uuid.uuid5(uuid.UUID(parent_id), f"step:{step_name}"))


def child_id(parent_id: str, name: str) -> str:
    """Workflow ID for work started under a parent, e.g. ``child_id(request_id, "charge")``."""
    return str(uuid.uuid5(uuid.UUID(parent_id), f"child:{name}"))
