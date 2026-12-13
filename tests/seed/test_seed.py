"""The telecom tables hold exactly what data/db.toml says."""

import tomllib
from decimal import Decimal
from pathlib import Path

from telco import db, seed
from telco.config import settings

SOURCE = tomllib.loads((Path(settings.data_dir) / "db.toml").read_text())


async def count(table: str) -> int:
    return (await db.query_one(f"SELECT count(*) AS n FROM telecom.{table}"))["n"]


async def test_every_source_record_is_imported(seeded):
    assert await count("plans") == len(SOURCE["plans"]) == 5
    assert await count("devices") == len(SOURCE["devices"]) == 9
    assert await count("lines") == len(SOURCE["lines"]) == 9
    assert await count("customers") == len(SOURCE["customers"]) == 4
    assert await count("bills") == len(SOURCE["bills"]) == 6
    assert await count("payment_methods") == sum(len(c.get("payment_methods", [])) for c in SOURCE["customers"]) == 4
    assert await count("bill_items") == sum(len(b.get("line_items", [])) for b in SOURCE["bills"]) == 12


async def test_the_starting_payment_case(seeded):
    bill = await db.query_one("SELECT * FROM telecom.bills WHERE bill_id = 'B1005'")
    assert (bill["customer_id"], bill["status"], bill["total_due"]) == ("C1002", "Overdue", Decimal("425.00"))
    methods = await db.query("SELECT payment_method_id FROM telecom.payment_methods WHERE customer_id = 'C1002' ORDER BY 1")
    assert [m["payment_method_id"] for m in methods] == ["C1002-PM1", "C1002-PM2"]


async def test_each_line_belongs_to_the_customer_that_lists_it(seeded):
    for customer in SOURCE["customers"]:
        rows = await db.query("SELECT line_id FROM telecom.lines WHERE customer_id = %s ORDER BY 1", (customer["customer_id"],))
        assert [r["line_id"] for r in rows] == sorted(customer["line_ids"])


async def test_bill_items_add_up_to_the_bill_total(seeded):
    rows = await db.query(
        "SELECT b.bill_id, b.total_due, coalesce(sum(i.amount), 0) AS items "
        "FROM telecom.bills b LEFT JOIN telecom.bill_items i USING (bill_id) GROUP BY 1, 2"
    )
    assert all(r["total_due"] == r["items"] for r in rows)


async def test_seeding_again_adds_nothing_and_keeps_changes(seeded):
    await db.execute("UPDATE telecom.bills SET status = 'Paid' WHERE bill_id = 'B1005'")
    added = await seed.seed()
    assert set(added.values()) == {0}
    assert (await db.query_one("SELECT status FROM telecom.bills WHERE bill_id = 'B1005'"))["status"] == "Paid"


async def test_reset_restores_the_seed_values(seeded):
    await db.execute("UPDATE telecom.bills SET status = 'Paid' WHERE bill_id = 'B1005'")
    await seed.seed(reset=True)
    assert (await db.query_one("SELECT status FROM telecom.bills WHERE bill_id = 'B1005'"))["status"] == "Overdue"
