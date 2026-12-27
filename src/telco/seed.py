"""Import ``data/db.toml`` into the telecom tables.

    python -m telco.seed            add any seed row that is missing
    python -m telco.seed --reset    put every telecom row back to its seed value, and empty our own tables

The plain form never overwrites a row that exists, so a restart keeps a bill
that has been paid as Paid. ``--reset`` is for starting a demo again.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import tomllib
from pathlib import Path
from typing import Any

from . import db
from .config import settings
from .observability import logs

log = logging.getLogger("telco.seed")

# Table name -> its columns, in the order they are inserted.
TABLES: dict[str, list[str]] = {
    "plans": ["plan_id", "name", "data_limit_gb", "price_per_month", "data_refueling_price_per_gb"],
    "devices": [
        "device_id", "device_type", "model", "imei", "is_esim_capable", "activated", "activation_date",
        "last_esim_transfer_date",
    ],
    "customers": [
        "customer_id", "full_name", "date_of_birth", "email", "phone_number", "account_status", "created_at",
        "last_extension_date", "goodwill_credit_used_this_year", "street", "city", "state", "zip_code",
    ],
    "payment_methods": ["payment_method_id", "customer_id", "method_type", "account_number_last_4", "expiration_date"],
    "lines": [
        "line_id", "customer_id", "phone_number", "status", "plan_id", "device_id", "data_used_gb",
        "data_refueling_gb", "roaming_enabled", "contract_end_date", "last_plan_change_date",
        "last_sim_replacement_date", "suspension_start_date",
    ],
    "bills": ["bill_id", "customer_id", "period_start", "period_end", "issue_date", "total_due", "due_date", "status"],
    "bill_items": ["bill_id", "position", "description", "amount", "date", "item_type"],
}  # fmt: skip


def read_seed(path: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Turn the nested TOML into flat rows, one list per table."""
    path = path or Path(settings.data_dir) / "db.toml"
    source = tomllib.loads(path.read_text())
    rows: dict[str, list[dict[str, Any]]] = {table: [] for table in TABLES}

    rows["plans"] = source["plans"]
    rows["devices"] = source["devices"]

    line_owner: dict[str, str] = {}
    for customer in source["customers"]:
        rows["customers"].append({**customer, **customer.get("address", {})})
        # The source gives a payment method no ID. Its place in the customer's list is stable, so it becomes one.
        for n, method in enumerate(customer.get("payment_methods", []), start=1):
            rows["payment_methods"].append(
                {**method, "customer_id": customer["customer_id"], "payment_method_id": f"{customer['customer_id']}-PM{n}"}
            )
        for line_id in customer.get("line_ids", []):
            line_owner[line_id] = customer["customer_id"]

    # A line does not name its customer in the source; the customer lists its lines.
    rows["lines"] = [{**line, "customer_id": line_owner[line["line_id"]]} for line in source["lines"]]

    for bill in source["bills"]:
        rows["bills"].append(bill)
        for position, item in enumerate(bill.get("line_items", []), start=1):
            rows["bill_items"].append({**item, "bill_id": bill["bill_id"], "position": position})
    return rows


async def seed(*, reset: bool = False) -> dict[str, int]:
    """Insert the seed rows. Returns how many rows each table gained."""
    rows = read_seed()
    added: dict[str, int] = {}
    async with db.transaction() as conn:
        if reset:
            await conn.execute(
                "TRUNCATE support.payment_request_events, support.payment_requests, support.handoffs, "
                "support.context_replacements, support.context_decisions, support.messages, support.turns, support.conversations"
            )
            await conn.execute("TRUNCATE " + ", ".join(f"telecom.{table}" for table in TABLES) + " CASCADE")
        for table, columns in TABLES.items():
            sql = (
                f"INSERT INTO telecom.{table} ({', '.join(columns)}) "
                f"VALUES ({', '.join(f'%({c})s' for c in columns)}) ON CONFLICT DO NOTHING"
            )
            added[table] = 0
            for row in rows[table]:
                added[table] += (await conn.execute(sql, {column: row.get(column) for column in columns})).rowcount
    return added


async def main() -> None:
    logs.configure("seed")
    await db.apply_schema()
    added = await seed(reset="--reset" in sys.argv[1:])
    log.info("seed done", extra={"rows_added": added})
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
