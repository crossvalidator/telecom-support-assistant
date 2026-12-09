"""The telecom tables hold exactly what data/db.toml says."""

import tomllib
from decimal import Decimal
from pathlib import Path

from telco import db, seed
from telco.config import settings

SOURCE = tomllib.loads((Path(settings.data_dir) / "db.toml").read_text())


def count(table: str) -> int:
    return db.query_one(f"SELECT count(*) AS n FROM telecom.{table}")["n"]


def test_every_source_record_is_imported(seeded):
    assert count("plans") == len(SOURCE["plans"]) == 5
    assert count("devices") == len(SOURCE["devices"]) == 9
    assert count("lines") == len(SOURCE["lines"]) == 9
    assert count("customers") == len(SOURCE["customers"]) == 4
    assert count("bills") == len(SOURCE["bills"]) == 6
    assert count("payment_methods") == sum(len(c.get("payment_methods", [])) for c in SOURCE["customers"]) == 4
    assert count("bill_items") == sum(len(b.get("line_items", [])) for b in SOURCE["bills"]) == 12


def test_the_starting_payment_case(seeded):
    bill = db.query_one("SELECT * FROM telecom.bills WHERE bill_id = 'B1005'")
    assert (bill["customer_id"], bill["status"], bill["total_due"]) == ("C1002", "Overdue", Decimal("425.00"))
    methods = db.query("SELECT payment_method_id FROM telecom.payment_methods WHERE customer_id = 'C1002' ORDER BY 1")
    assert [m["payment_method_id"] for m in methods] == ["C1002-PM1", "C1002-PM2"]


def test_each_line_belongs_to_the_customer_that_lists_it(seeded):
    for customer in SOURCE["customers"]:
        rows = db.query("SELECT line_id FROM telecom.lines WHERE customer_id = %s ORDER BY 1", (customer["customer_id"],))
        assert [r["line_id"] for r in rows] == sorted(customer["line_ids"])


def test_bill_items_add_up_to_the_bill_total(seeded):
    rows = db.query(
        "SELECT b.bill_id, b.total_due, coalesce(sum(i.amount), 0) AS items "
        "FROM telecom.bills b LEFT JOIN telecom.bill_items i USING (bill_id) GROUP BY 1, 2"
    )
    assert all(r["total_due"] == r["items"] for r in rows)


def test_seeding_again_adds_nothing_and_keeps_changes(seeded):
    db.execute("UPDATE telecom.bills SET status = 'Paid' WHERE bill_id = 'B1005'")
    added = seed.seed()
    assert set(added.values()) == {0}
    assert db.query_one("SELECT status FROM telecom.bills WHERE bill_id = 'B1005'")["status"] == "Paid"


def test_reset_restores_the_seed_values(seeded):
    db.execute("UPDATE telecom.bills SET status = 'Paid' WHERE bill_id = 'B1005'")
    seed.seed(reset=True)
    assert db.query_one("SELECT status FROM telecom.bills WHERE bill_id = 'B1005'")["status"] == "Overdue"
