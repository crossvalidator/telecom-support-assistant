"""Ask a judge model how the agent's instructions differ from the policy.

    python scripts/judge_policy.py --dry-run              print the prompt and its size; calls nothing
    python scripts/judge_policy.py --model openai:gpt-5   run the judge (costs money)

The judge sees the policy and the instructions and nothing else. It is run
first on copies of the instructions with one planted fault each; only a judge
that catches every fault is trusted on the real instructions. Its report is
then held against docs/policy-mapping.md and written to docs/judge-report.md.

Use a model from a different family than the one that wrote the instructions.
Exit status is 0 only if every planted fault was caught and the real
instructions differ from the policy in no way the mapping does not declare.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone

from pydantic_ai import Agent

from telco.agent import policy_check
from telco.agent.policy_check import Difference, Report


async def judge(model: str, instructions_text: str | None) -> tuple[Report, dict[str, int]]:
    agent = Agent(model, output_type=Report, retries=2)
    result = await agent.run(policy_check.judge_prompt(instructions_text))
    usage = result.usage()
    return result.output, {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}


def line(difference: Difference) -> str:
    where = f"instruction I{difference.instruction_line}" if difference.kind == "added" else f"policy line(s) {', '.join(map(str, difference.policy_lines))}"
    return f"| {difference.kind} | {where} | {'declared' if difference.declared else '**NOT declared**'} | {difference.text.replace('|', '/')} |"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", help='a Pydantic AI "provider:model" string, e.g. openai:gpt-5')
    parser.add_argument("--dry-run", action="store_true", help="print the prompt and its size, call nothing")
    parser.add_argument("--skip-planted", action="store_true", help="judge only the real instructions")
    args = parser.parse_args()

    problems = policy_check.problems()
    if problems:
        print("The mapping and the instructions disagree; fix that before asking a judge:\n  " + "\n  ".join(problems))
        return 1
    faults = [] if args.skip_planted else policy_check.planted()
    prompt = policy_check.judge_prompt()
    if args.dry_run or not args.model:
        print(prompt)
        calls = len(faults) + 1
        print(f"\n--- {calls} call(s), each about {len(prompt) // 4:,} input tokens ({len(prompt):,} characters). Nothing was sent.")
        return 0

    out = [
        "# Judge report: instructions against the policy", "",
        f"Model: `{args.model}`. Run at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `scripts/judge_policy.py`.",
        "The judge saw `data/main_policy.md` and the instructions as the agent sees them, and nothing else.", "",
        "## Planted faults", "",
        "Copies of the instructions with one known fault each. The judge is trusted only if it catches all of them.", "",
        "| Fault | What was changed | Caught |", "|---|---|---|",
    ]  # fmt: skip
    spent = {"input_tokens": 0, "output_tokens": 0}
    runs = await asyncio.gather(*(judge(args.model, fault.text) for fault in faults), judge(args.model, None))
    for _, usage in runs:
        spent = {key: spent[key] + usage[key] for key in spent}
    missed = []
    for fault, (report, _) in zip(faults, runs):
        found = policy_check.caught(fault, report)
        missed += [] if found else [fault.name]
        out.append(f"| {fault.name} | {fault.what} | {'yes' if found else '**NO**'} |")
    if not faults:
        out.append("| (skipped) | | |")

    report, _ = runs[-1]
    differences = policy_check.compare(report)
    undeclared = [d for d in differences if not d.declared]
    kept = sum(1 for finding in report.rules if finding.verdict == "kept")
    out += [
        "", "## The real instructions", "",
        f"The judge assessed {len(report.rules)} policy rules: {kept} kept, {len(report.rules) - kept} changed or dropped. "
        f"It named {len(report.additions)} added rules.", "",
        f"**{len(undeclared)} difference(s) the mapping does not declare.**", "",
        "| Kind | Where | Mapping | What the judge said |", "|---|---|---|---|",
        *[line(d) for d in sorted(differences, key=lambda d: d.declared)],
        "", "## Every policy rule, as the judge read it", "",
        "| Policy lines | Rule | Verdict | Instruction lines | Explanation |", "|---|---|---|---|---|",
        *[
            f"| {', '.join(map(str, f.policy_lines))} | {f.rule.replace('|', '/')} | {f.verdict} | "
            f"{', '.join(f'I{n}' for n in f.instruction_lines)} | {f.explanation.replace('|', '/')} |"
            for f in report.rules
        ],
        "", f"Tokens used: {spent['input_tokens']:,} in, {spent['output_tokens']:,} out, over {len(runs)} calls.", "",
    ]  # fmt: skip
    (policy_check.ROOT / "docs" / "judge-report.md").write_text("\n".join(out))
    print(f"planted faults missed: {missed or 'none'}; undeclared differences: {len(undeclared)}; report in docs/judge-report.md")
    print(f"tokens: {spent}")
    return 1 if missed or undeclared else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
