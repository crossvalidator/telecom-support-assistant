# Where each line of the policy went

The provider's policy is `data/main_policy.md`, kept unchanged. The agent's
instructions are a new document, `src/telco/agent/instructions.md`, written
from it. This file accounts for every line of the policy and for every rule
we added. A business rule is never changed here; only where it is enforced
changes.

`tests/agent/test_policy_mapping.py` reads the two tables below and fails if:

- a line of the policy appears in no row,
- a row marked `instructions` is cited by no rule of the instructions,
- a rule of the instructions cites a policy line that is not marked
  `instructions`, or cites nothing,
- an addition is used but not listed here, or listed but not used,
- the policy file no longer matches the hash below.

Policy hash (SHA-256): `95943844a0cf11fdf0e2842b483b81d9f9338aa53235712ed131db075d086ed7`

## What the words in the "Carried by" column mean

| Word | Meaning |
|---|---|
| `instructions` | The rule is in the agent's instructions, with the same meaning. The last column says if code enforces it as well |
| `code` | Code carries the rule, so the instructions need not state it |
| `replaced` | The policy names a tool of the benchmark; a step of our payment flow does its job |
| `not in v1` | An action v1 does not offer. The agent transfers the customer to a person |
| `dropped` | Not a business rule. Left out, with the reason |
| `context` | A heading, or a description of data that the tools return |

## Policy lines

| Lines | The policy says | Carried by | How |
|---|---|---|---|
| 1 | Title | context | |
| 3 | The current time | instructions | Filled in by code from the scenario clock, which business rules also use |
| 5 | What the agent helps with | instructions | |
| 7 | No information beyond the tools and the user; no subjective advice | instructions | Also code: a reply may only cite manual sections a search returned |
| 9 | One tool call at a time | code | The agent runs tool calls one after another |
| 9 | No reply to the user alongside a tool call | dropped | A rule of the benchmark's turn-taking harness, not of the business. Here text and tool calls are separate events on a stream |
| 11 | Deny requests against the policy | instructions | |
| 13 | Transfer if and only if out of scope, by calling the transfer tool | instructions | |
| 13 | Then send the fixed transfer message | code | `transfer_to_human` ends the turn with exactly that message; the model writes nothing after it |
| 15 | Try to resolve before transferring | instructions | |
| 17-90 | Domain basics: what a customer, payment method, line, plan, device and bill contain, and their statuses | context | The tools return these fields; database constraints hold the status lists |
| 92 | Heading | context | |
| 94-99 | Look a customer up by phone number, customer ID, or full name with date of birth | instructions | Also code: `identify_customer` accepts exactly these, and a name without a date of birth matches nobody |
| 102 | Heading | context | |
| 103-104 | The agent can help pay an overdue bill, by these steps | instructions | |
| 105-106 | Check the bill is overdue; check the amount due | instructions | Also code: the request workflow checks the status and reads the amount itself |
| 107-108 | Send a payment request; the bill becomes Awaiting Payment | instructions | Also code: `start_bill_payment` starts the request workflow, which sets the status |
| 109 | Tell the user a request has been sent | instructions | The client also shows the request from an event made by code |
| 110 | The user checks requests with `check_payment_request` | replaced | The client shows the request; the customer approves or declines through the API |
| 111 | If the user accepts, call `make_payment` | replaced | The stored approval starts the settle workflow, which charges once. The model cannot charge |
| 112 | After payment the bill becomes Paid | code | The settle workflow sets it in the same transaction as the request's state |
| 113 | Check the bill is Paid before telling the user | instructions | Also code: the settle workflow reads the bill back, and the agent learns the outcome only from `get_payment_request` |
| 115 | "Important:" | context | |
| 116 | One bill Awaiting Payment per user | instructions | Also code: checked in the request workflow and held by a unique index |
| 117 | Check the bill is overdue before sending a request | instructions | Also code: unlike the benchmark's tool, ours refuses a bill that is not Overdue |
| 119 | Heading | context | |
| 120 | A suspended line has no service | instructions | |
| 121-123 | Why a line can be suspended | instructions | |
| 125-126 | When a suspension may and may not be lifted | not in v1 | Lifting a suspension is transferred to a person |
| 128 | After resuming, the user reboots the device | not in v1 | |
| 130 | Heading | context | |
| 131-132 | Plans have a data limit; over it, data is lost | instructions | |
| 133-138 | Refuelling data: limit of 2 GB, ask, confirm the price, apply | not in v1 | Transferred to a person |
| 141 | Heading | context | |
| 142-144 | Changing plan: know the line | not in v1 | Transferred to a person |
| 145 | Gather available plans | instructions | Reading the plans is offered; changing is not |
| 146-149 | Select, price, confirm, apply | not in v1 | Transferred to a person |
| 152 | Heading | context | |
| 153-154 | What roaming is, and that it is offered | instructions | |
| 155 | If travelling, check whether the line is roaming enabled | instructions | |
| 155 | If it is not, enable it at no cost | not in v1 | Transferred to a person |
| 157 | Heading | context | |
| 159 | Identify the customer first | instructions | Also code: `search_manual` and every account tool refuse until the conversation is identified |

## Additions

Rules in the instructions that the policy does not contain. Each exists
because our system differs from the benchmark the policy was written for.

| Addition | Rule | Why it is needed |
|---|---|---|
| A1 | Messages starting "[System notice" come from the system; facts are still read with a tool | Code tells the agent when a payment has ended or a turn was interrupted. Requiring a tool read means a customer typing the same words gains nothing |
| A2 | The line saying whether the customer is identified | Identity lives on the conversation row. Telling the model what the row says spares it from inferring identity from the chat |
| A3 | Identify before reading or acting on any account, not only before technical support | The policy says it for technical support (line 159). The account tools refuse without it, so the model is told |
| A4 | A conversation keeps its customer; after too many failed attempts, transfer | Our limits on identification, which the policy leaves open |
| A5 | The customer approves the request themselves; the agent cannot approve, charge or change the amount | Our replacement for lines 110-111 |
| A6 | On a notice that a payment has ended, read the outcome with `get_payment_request` | How the agent learns the outcome now that the charge is made by a workflow |
| A7 | Lifting a suspension, adding data, changing plan and enabling roaming are transferred | The "not in v1" rows above. It follows line 13: these are outside the agent's actions |
| A8 | Search the manual; check account data where the manual points at it | The manual is searched, not pasted into the instructions as in the benchmark |
| A9 | Device steps are done by the customer, one at a time | In the benchmark the customer runs these on a simulated phone. Here the agent guides a person |
| A10 | Cite with the section's marker; never write a link | How references are produced and checked |
