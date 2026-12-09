import uuid

from telco import ids


def test_derived_ids_are_stable_and_distinct():
    parent = ids.new_id()
    assert ids.step_key(parent, "charge") == ids.step_key(parent, "charge")
    assert ids.step_key(parent, "charge") != ids.step_key(parent, "lookup")
    assert ids.step_key(parent, "charge") != ids.child_id(parent, "charge")
    assert ids.step_key(parent, "charge") != ids.step_key(ids.new_id(), "charge")


def test_derived_ids_are_version_5_uuids():
    parent = ids.new_id()
    assert uuid.UUID(parent).version == 4
    assert uuid.UUID(ids.step_key(parent, "charge")).version == 5
    assert uuid.UUID(ids.child_id(parent, "charge")).version == 5
