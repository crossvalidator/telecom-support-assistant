"""Customer lookup, as the policy lists it: phone number, customer ID, or full name with date of birth."""

from telco import telecom


async def test_lookup_by_each_allowed_key(seeded):
    assert await telecom.find_customer(customer_id="C1002") == "C1002"
    assert await telecom.find_customer(customer_id=" c1002 ") == "C1002"
    assert await telecom.find_customer(phone_number="555-123-1002") == "C1002"
    assert await telecom.find_customer(phone_number="(555) 123 1002") == "C1002"
    assert await telecom.find_customer(phone_number="555-123-2001") == "C1001"  # a line's number
    assert await telecom.find_customer(full_name="sarah  johnson", date_of_birth="1990-11-22") == "C1002"


async def test_lookup_refuses_what_the_policy_does_not_allow(seeded):
    assert await telecom.find_customer(full_name="Sarah Johnson") is None  # a name alone
    assert await telecom.find_customer(full_name="Sarah Johnson", date_of_birth="1990-11-23") is None
    assert await telecom.find_customer(full_name="Sarah Johnson", date_of_birth="not a date") is None
    assert await telecom.find_customer(phone_number="1002") is None  # too short to be a number
    assert await telecom.find_customer(customer_id="C9999") is None
    assert await telecom.find_customer() is None


async def test_lines_carry_facts_worked_out_from_the_scenario_clock(seeded):
    lines = {line["line_id"]: line for line in await telecom.lines("C1001")}
    assert lines["L1001"]["plan_name"] == "Basic Plan" and lines["L1001"]["contract_ended"] is False
    assert all(isinstance(line["data_used_gb"], float) for line in lines.values())
    # Every device field the policy lists is returned.
    device = {key for key in lines["L1001"] if key.startswith("device_")}
    assert device == {
        "device_id", "device_type", "device_model", "device_imei", "device_is_esim_capable", "device_activated",
        "device_activation_date", "device_last_esim_transfer_date",
    }  # fmt: skip
    bills = await telecom.bills("C1002")
    assert [(b["bill_id"], b["status"], b["total_due"]) for b in bills] == [("B1004", "Paid", 425.0), ("B1005", "Overdue", 425.0)]
    assert bills[0]["line_items"][0]["item_type"] == "Plan Charge"
