# Where the agent's instructions differ from the policy

The agent's instructions (`src/telco/agent/instructions.md`) are the
provider's policy (`data/main_policy.md`) word for word, with the passages
below edited, and one section added at the end. The policy file itself is
unchanged. `tests/agent/test_instructions.py` fails if any other line of the
policy is missing from the instructions.

Tool names follow the policy: `transfer_to_human_agents`, and
`send_payment_request` for the tool the policy calls "the send payment request
tool".

## Edited passages

| Policy lines | The policy says | The instructions say | Why |
|---|---|---|---|
| 3 | The current time, as fixed text | The same sentence, with the time filled in from the scenario clock | Business rules in code read the same clock, so the two cannot disagree |
| 110-111 | The user checks requests with `check_payment_request`; if they accept, the agent calls `make_payment` | The user accepts or declines in their app; the payment system then makes the payment; the agent is told when it has ended and reads the outcome | The one real change of process. See below |
| 113 | Check the bill is PAID before telling the user | Kept word for word. Added around it: how the agent learns the outcome, and what to say when a payment fails, cannot be confirmed, or was declined | The policy does not say what to do when a payment does not go through |
| 117 | The send tool does not check that the bill is overdue | Our tool refuses a bill that is not overdue; the agent should still check | Our tool enforces the rule the policy asks the agent to remember |
| 125-128 | The agent may lift a suspension once overdue bills are paid, but not if the contract has ended | The same two rules as facts; lifting a suspension is not available, so the agent explains and transfers | Not offered; see below |
| 133, 135-138 | The agent can refuel data: ask how much, confirm the price, apply | Refuelling and its 2 GB limit as facts; not available, so the agent transfers | Not offered; see below |
| 142-149 | The agent can change a plan, in six steps | The agent can list plans and prices; changing is not available, so it transfers | Not offered; see below |
| 155 | If roaming is off for a travelling user, enable it at no cost | The agent checks; enabling is not available, so it transfers | Not offered; see below |

## The payment step we changed, and why

The policy has the agent make the payment with a tool call after the user
accepts, then check that the bill has become PAID before saying so.

Here the customer's recorded acceptance starts the payment, and a workflow
makes the charge and confirms it. The agent is told when the payment has
ended and reports the confirmed result.

- **Waiting for PAID is a workflow's job.** It usually takes a moment, but
  the provider can be slow, or the outcome can be unknown until a person
  checks. That needs deadlines, retries with one idempotency key, a lookup
  when the answer is lost, and a parked state. A model asked to "check until
  it says PAID" polls, gives up or announces early.
- **The acceptance is already a clear, recorded event.** Passing it through
  a model to turn it into a tool call adds cost and a way to fail, and adds
  no safety.
- **The policy's intent is kept in full:** no payment without the customer's
  acceptance, and no "paid" before the bill is PAID. Here both are guaranteed
  by code; the policy can only ask the model for them.

The policy comes from a benchmark built to test whether an agent follows
procedures, so its tools leave the checking to the agent on purpose. A
production system puts those checks in the tools.

## The four actions not offered

The policy lets the agent lift a suspension, refuel data, change a plan and
enable roaming. This system does not have tools for those. The instructions
keep the policy's rules about them as facts, so the agent can explain what
the account shows, and tell it to transfer the user to a human agent. Each
would be a tool with its own checks in code, following the payment pattern.

## The added section

"In this system", at the end of the instructions, covers what the policy does
not mention:

- **Automated messages:** a user-role message beginning `[Automated message]`
  was written by the system, not typed by the user. It says something
  happened; facts are still read with a tool.
- **The support manual:** search it, guide the user one step at a time, and
  cite sections by their marker.
- **Who the agent is talking to:** identify before using any other tool, and
  `get_customer` says who the conversation is bound to. Nothing about the
  conversation is written into the instructions, so they are identical for
  every request.
