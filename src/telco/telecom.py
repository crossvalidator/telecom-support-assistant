"""The provider's own records: customers, lines, plans and bills.

Everything here reads the ``telecom`` tables directly. In production these
would be calls to the customer and billing systems, and this is the one
module that would change.

A bill's status is written in one other place only: ``payments/states.py``,
inside the transaction that moves a payment request.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from . import db
from .clock import scenario_today


def to_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value())


def method_is_usable(method: dict[str, Any], today: date | None = None) -> bool:
    """A payment method is good through the last day of its expiry month (``MM/YYYY``)."""
    today = today or scenario_today()
    month, year = method["expiration_date"].split("/")
    return (int(year), int(month)) >= (today.year, today.month)


def payment_methods(customer_id: str) -> list[dict[str, Any]]:
    """The customer's payment methods, each marked usable or expired by the scenario clock."""
    rows = db.query(
        "SELECT payment_method_id, method_type, account_number_last_4, expiration_date "
        "FROM telecom.payment_methods WHERE customer_id = %s ORDER BY payment_method_id",
        (customer_id,),
    )
    return [{**row, "usable": method_is_usable(row)} for row in rows]


def bill(bill_id: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM telecom.bills WHERE bill_id = %s", (bill_id,))
