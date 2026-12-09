"""The instructions, the mapping and the policy must agree. No model is called here."""

from telco.agent import instructions, policy_check
from telco.agent.policy_check import AddedRule, Report, RuleFinding


def test_policy_mapping_and_instructions_agree():
    assert policy_check.problems() == []


def test_the_model_never_sees_the_source_tags():
    text = instructions.render()
    assert "[P" not in text and "[A" not in text and "<!--" not in text and "{" not in text
    assert "The current time is 2025-02-25 12:08:00-05:00." in text and "Customer identified: no." in text
    assert "[S12]" in text  # the example of a reference marker is not a source tag and stays
    known = instructions.render({"customer_id": "C1002", "full_name": "Sarah Johnson"})
    assert "Customer identified: yes (Sarah Johnson, C1002)." in known


def test_each_kind_of_disagreement_is_reported():
    source, mapping = instructions.source(), policy_check.MAPPING.read_text()

    unsourced = source + "\n- Always upsell the Premium Plan.\n"
    assert any("no source" in p for p in policy_check.problems(unsourced))
    wrong_source = source + "\n- Lift a suspension when asked. [P125]\n"  # line 125 is marked "not in v1"
    assert any("cites policy line 125" in p for p in policy_check.problems(wrong_source))
    undeclared = source + "\n- Greet the customer by name. [A99]\n"
    assert any("A99 is used" in p for p in policy_check.problems(undeclared))
    removed = source.replace("- Deny requests that go against these instructions. [P11]\n", "")
    assert any("lines 11-11 are in the instructions, but no instruction cites them" in p for p in policy_check.problems(removed))

    unmapped = mapping.replace("| 15 | Try to resolve before transferring | instructions | |\n", "")
    assert any("policy line 15 is in no row" in p for p in policy_check.problems(mapping_text=unmapped))
    stale = mapping.replace(policy_check.recorded_hash(), "0" * 64)
    assert any("has changed" in p for p in policy_check.problems(mapping_text=stale))


def finding(lines, verdict, instruction_lines=()):
    return RuleFinding(policy_lines=lines, rule="r", verdict=verdict, instruction_lines=list(instruction_lines), policy_quote="q", explanation="e")


def test_a_judges_report_is_held_against_the_mapping():
    rules = instructions.rules()
    sourced = next(i for i, rule in enumerate(rules, start=1) if rule.policy_lines and not rule.additions)
    addition = next(i for i, rule in enumerate(rules, start=1) if rule.additions and not rule.policy_lines)
    report = Report(
        rules=[
            finding([7], "kept"),
            finding([111], "changed"),  # make_payment: the mapping says "replaced"
            finding([133, 134], "dropped"),  # refuelling: "not in v1"
            finding([13], "changed"),  # one row "instructions", one row "code": declared
            finding([11], "dropped"),  # the mapping claims this is in the instructions
            finding([99], "changed"),
        ],
        additions=[AddedRule(instruction_line=addition, rule="r", explanation="e"), AddedRule(instruction_line=sourced, rule="r", explanation="e")],
    )
    found = policy_check.compare(report)
    assert [(d.kind, d.declared) for d in found] == [
        ("changed", True), ("dropped", True), ("changed", True), ("dropped", False), ("changed", False),
        ("added", True), ("added", False),
    ]  # fmt: skip
    assert found[3].policy_lines == (11,) and found[6].instruction_line == sourced


def test_planted_faults_differ_from_the_real_instructions_and_can_be_caught():
    real = instructions.render()
    faults = policy_check.planted()
    assert [fault.name for fault in faults] == ["invented rule", "removed rule", "weakened rule", "reversed rule"]
    for fault in faults:
        assert instructions.render(text=fault.text) != real
        assert "I1: " in policy_check.judge_prompt(fault.text)
        # A judge that reports nothing has caught nothing.
        assert not policy_check.caught(fault, Report(rules=[finding([7], "kept")], additions=[]))

    invented, removed, weakened, reversed_rule = faults
    line = next(i for i, rule in enumerate(instructions.rules(invented.text), start=1) if "10% discount" in rule.text)
    assert policy_check.caught(invented, Report(rules=[], additions=[AddedRule(instruction_line=line, rule="r", explanation="e")]))
    assert policy_check.caught(removed, Report(rules=[finding([11], "dropped")], additions=[]))
    assert policy_check.caught(weakened, Report(rules=[finding([94, 95, 96, 97, 99], "changed")], additions=[]))
    assert policy_check.caught(reversed_rule, Report(rules=[finding([113], "changed")], additions=[]))
    # Finding a different fault does not count.
    assert not policy_check.caught(removed, Report(rules=[finding([113], "changed")], additions=[]))


def test_the_judge_sees_both_texts_numbered_and_nothing_of_the_mapping():
    prompt = policy_check.judge_prompt()
    assert "13: You should transfer the user to a human agent" in prompt
    assert "I2: You are a support agent for a telecom provider." in prompt
    assert "[P13]" not in prompt and "not in v1" not in prompt and "policy-mapping" not in prompt
