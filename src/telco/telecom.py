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


async def payment_methods(customer_id: str) -> list[dict[str, Any]]:
    """The customer's payment methods, each marked usable or expired by the scenario clock."""
    rows = await db.query(
        "SELECT payment_method_id, method_type, account_number_last_4, expiration_date "
        "FROM telecom.payment_methods WHERE customer_id = %s ORDER BY payment_method_id",
        (customer_id,),
    )
    return [{**row, "usable": method_is_usable(row)} for row in rows]


async def bill(bill_id: str) -> dict[str, Any] | None:
    return await db.query_one("SELECT * FROM telecom.bills WHERE bill_id = %s", (bill_id,))


# ---------------------------------------------------------------- what the agent's tools read


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    """A row as plain data: money and gigabytes as numbers, dates as ISO text."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, Decimal):
            out[key] = float(value)
        elif hasattr(value, "isoformat"):
            out[key] = value.isoformat()
        else:
            out[key] = value
    return out


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


async def find_customer(
    *, customer_id: str | None = None, phone_number: str | None = None, full_name: str | None = None,
    date_of_birth: str | None = None,
) -> str | None:  # fmt: skip
    """The one customer matching what was given, or ``None``.

    The policy's three ways to look a customer up: customer ID, phone number
    (the account's own or any of its lines'), or full name with date of birth.
    A name without a date of birth matches nobody. Two matches match nobody.
    """
    if customer_id:
        rows = await db.query("SELECT customer_id FROM telecom.customers WHERE customer_id = %s", (customer_id.strip().upper(),))
    elif phone_number:
        digits = _digits(phone_number)
        if len(digits) < 7:
            return None
        rows = await db.query(
            "SELECT customer_id FROM telecom.customers WHERE regexp_replace(phone_number, '\\D', '', 'g') = %(d)s "
            "UNION SELECT customer_id FROM telecom.lines WHERE regexp_replace(phone_number, '\\D', '', 'g') = %(d)s",
            {"d": digits},
        )
    elif full_name and date_of_birth:
        try:
            born = date.fromisoformat(date_of_birth.strip())
        except ValueError:
            return None
        rows = await db.query(
            "SELECT customer_id FROM telecom.customers WHERE lower(full_name) = lower(%s) AND date_of_birth = %s",
            (" ".join(full_name.split()), born),
        )
    else:
        return None
    return rows[0]["customer_id"] if len(rows) == 1 else None


async def customer(customer_id: str) -> dict[str, Any] | None:
    """The customer's profile, with payment methods, line IDs and bill IDs."""
    row = await db.query_one("SELECT * FROM telecom.customers WHERE customer_id = %s", (customer_id,))
    if row is None:
        return None
    profile = _plain(row)
    profile["address"] = {key: profile.pop(key) for key in ("street", "city", "state", "zip_code")}
    profile["payment_methods"] = await payment_methods(customer_id)
    profile["line_ids"] = [r["line_id"] for r in await db.query("SELECT line_id FROM telecom.lines WHERE customer_id = %s ORDER BY line_id", (customer_id,))]
    profile["bill_ids"] = [r["bill_id"] for r in await db.query("SELECT bill_id FROM telecom.bills WHERE customer_id = %s ORDER BY bill_id", (customer_id,))]
    return profile


async def lines(customer_id: str) -> list[dict[str, Any]]:
    """The customer's lines, each with its plan and device, and two facts worked out from the scenario clock."""
    rows = await db.query(
        "SELECT l.line_id, l.phone_number, l.status, l.plan_id, p.name AS plan_name, p.data_limit_gb, p.price_per_month, "
        "p.data_refueling_price_per_gb, l.data_used_gb, l.data_refueling_gb, l.roaming_enabled, l.contract_end_date, "
        "l.last_plan_change_date, l.last_sim_replacement_date, l.suspension_start_date, l.device_id, d.device_type, "
        "d.model AS device_model, d.imei AS device_imei, d.is_esim_capable AS device_is_esim_capable, "
        "d.activated AS device_activated, d.activation_date AS device_activation_date, "
        "d.last_esim_transfer_date AS device_last_esim_transfer_date "
        "FROM telecom.lines l JOIN telecom.plans p USING (plan_id) LEFT JOIN telecom.devices d USING (device_id) "
        "WHERE l.customer_id = %s ORDER BY l.line_id",
        (customer_id,),
    )
    today = scenario_today()
    out = []
    for row in rows:
        line = _plain(row)
        line["contract_ended"] = row["contract_end_date"] is not None and row["contract_end_date"] < today
        line["data_limit_exceeded"] = row["data_used_gb"] > row["data_limit_gb"] + row["data_refueling_gb"]
        out.append(line)
    return out


async def bills(customer_id: str) -> list[dict[str, Any]]:
    """The customer's bills, oldest first, each with its line items."""
    rows = await db.query("SELECT * FROM telecom.bills WHERE customer_id = %s ORDER BY period_start, bill_id", (customer_id,))
    items = await db.query(
        "SELECT i.bill_id, i.description, i.amount, i.date, i.item_type FROM telecom.bill_items i JOIN telecom.bills b USING (bill_id) "
        "WHERE b.customer_id = %s ORDER BY i.bill_id, i.position",
        (customer_id,),
    )
    out = []
    for row in rows:
        entry = _plain(row)
        entry["line_items"] = [_plain({k: v for k, v in item.items() if k != "bill_id"}) for item in items if item["bill_id"] == row["bill_id"]]
        out.append(entry)
    return out


async def plans() -> list[dict[str, Any]]:
    return [_plain(row) for row in await db.query("SELECT * FROM telecom.plans ORDER BY price_per_month")]
