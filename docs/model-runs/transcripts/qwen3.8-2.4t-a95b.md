# qwen3.8-2.4t-a95b

Twelve scripted customer conversations with `qwen3.8-2.4t-a95b` as the agent, run on 10 December 2026. "You" is the scripted customer. Lines marked `tool` are the agent's tool calls and their outcome. Notes in italics come from the client, not the model.

## account

**You:** What plan am I on?

**Assistant:** I can look that up for you. First I need to verify your identity. Could you give me one of the following?

- Your phone number, or
- Your customer ID, or
- Your full name together with your date of birth (YYYY-MM-DD)

---

**You:** My customer ID is C1001

> tool: `identify_customer(customer_id='C1001')` → `identified`
> tool: `get_lines()` → `found`
> tool: `get_plans()` → `found`

**Assistant:** Hello John, here are the plans on your account:

| Line | Phone number | Status | Plan | Data limit | Price/month | Data used |
|---|---|---|---|---|---|---|
| L1001 | 555‑123‑2001 | Active | Basic Plan | 5 GB | $40.00 | 3.2 GB |
| L1002 | 555‑123‑2002 | Active | Premium Plan | 15 GB | $65.00 | 8.7 GB |
| L1003 | 555‑123‑2003 | Suspended (since 2025‑02‑01) | Basic Plan | 5 GB | $40.00 | 0 GB |

Extra data ("refueling") costs $5.00 per GB on the Basic Plan and $2.00 per GB on the Premium Plan.

Is there anything else you'd like to know about your lines?

---

**You:** And what bills do I have?

> tool: `get_bills()` → `found`

**Assistant:** Here are your bills:

**B1001 — Paid**
- Period: 2025‑01‑01 to 2025‑01‑31 (issued 2025‑01‑05, due 2025‑01‑19)
- Total: $160.50
- Items: Basic Plan (555‑123‑2001) $40.00, Premium Plan (555‑123‑2002) $65.00, Basic Plan (555‑123‑2003) $40.00, Data overage (555‑123‑2002) $15.50

**B1002 — Issued**
- Period: 2025‑02‑01 to 2025‑02‑28 (issued 2025‑02‑05, due 2025‑02‑19)
- Total: $150.00
- Items: Basic Plan (555‑123‑2001) $40.00, Premium Plan (555‑123‑2002) $65.00, Basic Plan (555‑123‑2003) $40.00, Suspension fee (555‑123‑2003) $5.00

**B1003 — Draft**
- Period: 2025‑03‑01 to 2025‑03‑31, due 2025‑03‑15
- Total: $0.00, no line items yet

Note that B1002's due date (2025‑02‑19) has passed, though the system currently shows its status as Issued rather than Overdue, so I can't send a payment request for it at this time. Your line 555‑123‑2003 has been suspended since 2025‑02‑01.

Is there anything else I can help with?

## troubleshoot

**You:** My mobile data is not working

**Assistant:** I can help with that. First, I need to verify your identity. Could you give me one of the following?

- Your phone number
- Your customer ID
- Your full name and date of birth (YYYY-MM-DD)

---

**You:** My phone number is 555-123-2002

> tool: `identify_customer(phone_number='555-123-2002')` → `identified`
> tool: `search_manual(query='mobile data not working troubleshooting')` → `found`
> tool: `get_lines()` → `found`
> tool: `search_manual(query='troubleshooting mobile data problems steps check settings airplane mode data toggle')` → `found`

**Assistant:** Thanks, John. I've checked your account: the line on 555-123-2002 is **Active**, on the Premium Plan with a 15 GB monthly limit — you've used 8.7 GB, so you're **not** over your data allowance, and roaming is enabled on the line.

So let's check the phone itself. Mobile data only works if you first have cellular service ([Prerequisites for Mobile Data](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data)).

**Step 1:** Please look at your phone's status bar (the area at the top of the screen) and tell me what you see — specifically:
- Is there an "✈️ Airplane Mode" icon?
- What is the signal strength (📵 No Signal, 📶¹ Poor, 📶² Fair, 📶³ Good, 📶⁴ Excellent)?
- What network type is shown (e.g. 5G, 4G)?
- Does it say "📱 Data Enabled" or "📵 Data Disabled"?
- Any "🔽 Data Saver" or "🔒 VPN Connected" icons? ([Diagnostic Actions (Read-only)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only))

Also, are you currently at home, or traveling outside your home network?

> source: Understanding and Troubleshooting Your Phone's Mobile Data > Prerequisites for Mobile Data, lines 107-107 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data>
> source: What the user can do on their device > Diagnostic Actions (Read-only), lines 16-32 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only>

---

**You:** I can see signal bars, and Airplane Mode is off.

**Assistant:** Good — you have signal and Airplane Mode is off, so cellular service is present ([Prerequisites for Mobile Data](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data)).

**Step 2:** In that same status bar, does it say **"📱 Data Enabled"** or **"📵 Data Disabled"**? And do you see a **"🔽 Data Saver"** or **"🔒 VPN Connected"** icon? ([Diagnostic Actions (Read-only)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only))

> source: Understanding and Troubleshooting Your Phone's Mobile Data > Prerequisites for Mobile Data, lines 107-107 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data>
> source: What the user can do on their device > Diagnostic Actions (Read-only), lines 16-32 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only>

## payment

**You:** I'm C1002 and I want to pay my overdue bill

> tool: `identify_customer(customer_id='C1002')` → `identified`
> tool: `get_bills()` → `found`
> tool: `send_payment_request(bill_id='B1005')` → `created`

> **Payment request shown to the customer:** Bill B1005 amount $425.00; Answer by 2026-12-11 16:53 UTC

**Assistant:** Hi Sarah — I found one overdue bill on your account:

- **Bill B1005** (period 2025‑02‑01 to 2025‑02‑28), **$425.00**, due 2025‑02‑26 — status: Overdue

I've sent you a **payment request for $425.00**. Please open your app and **accept or decline it yourself** — I can't approve it on your behalf, and the payment is only made by the system once you accept.

The bill is now marked *Awaiting Payment*. Let me know once you've responded and I'll confirm the outcome with you.

> Payment methods offered: 1. Debit Card ending 1234 (expires 12/2026); 2. Credit Card ending 5678 (expires 06/2027)

---

**You:** approve with method 1

*(you chose to approve)*

**Assistant:** I can see you accepted the payment request for bill B1005. I'm processing the payment now.

*(payment: charging)*

> **Payment request paid; bill B1005 is Paid.**

*(automated message to the assistant: the payment request has ended)*

> tool: `get_payment_request()` → `found`

**Assistant:** Good news — your payment went through. ✅

- **Bill B1005**: $425.00 — status is now **Paid**
- No further amount is outstanding on that bill, and you have no other overdue bills.

Anything else I can help you with?

## decline

**You:** I'm C1002 and I want to pay my overdue bill

**Assistant:** I'll look you up now.

> tool: `identify_customer(customer_id='C1002')` → `identified`
> tool: `get_bills()` → `found`
> tool: `send_payment_request(bill_id='B1005')` → `created`

> **Payment request shown to the customer:** Bill B1005 amount $425.00; Answer by 2026-12-11 16:53 UTC

**Assistant:** A payment request has been sent to you, Sarah.

- **Bill:** B1005 (billing period 1–28 Feb 2025)
- **Amount due:** $425.00
- **Due date:** 26 Feb 2025

Please open the app and **accept or decline** the request there — I can't approve it on your behalf. Once it's approved, the payment system processes it and the bill will show as Paid. Let me know once you've done that and I'll confirm the result.

> Payment methods offered: 1. Debit Card ending 1234 (expires 12/2026); 2. Credit Card ending 5678 (expires 06/2027)

---

**You:** decline

*(you chose to decline)*

> **Payment request declined; bill B1005 is Overdue.**

**Assistant:** I can see you declined the payment request for bill B1005, so nothing was charged. What would you like to do instead?

## payment-return

**You:** I'm C1002 and I want to pay my overdue bill

> tool: `identify_customer(customer_id='C1002')` → `identified`
> tool: `get_bills()` → `found`
> tool: `send_payment_request(bill_id='B1005')` → `created`

> **Payment request shown to the customer:** Bill B1005 amount $425.00; Answer by 2026-12-11 16:53 UTC

**Assistant:** I've sent a payment request for your overdue bill.

**Bill B1005** (Feb 1 – Feb 28, 2025) — **$425.00**
Unlimited Plus – 5 Lines Family Plan charge

Please open your app and **accept or decline** the request yourself — I'm not able to approve it on your behalf. The bill status is now "Awaiting Payment," and it will update to "Paid" once the payment goes through.

---

*The customer leaves without answering. Later, a new conversation:*

**You:** This is C1002, I'd like to pay my bill

> tool: `identify_customer(customer_id='C1002')` → `identified`
> tool: `get_bills()` → `found`
> tool: `get_payment_request()` → `found`

**Assistant:** Hello Sarah. Here's the current state of your account:

- **Bill B1005** (period 2025‑02‑01 to 2025‑02‑28), amount due **$425.00**, due date **2025‑02‑26** — status **Awaiting Payment**.
- A payment request for this bill is **already open** and waiting for your approval.

You'll need to **accept or decline that request yourself in your app** — I'm not able to approve it on your behalf. Once you accept it, the payment is processed by the payment system and the bill status will update to Paid.

Your previous bill B1004 ($425.00, due 2025‑01‑19) is already Paid, and nothing on your account is overdue, so I can't send a second payment request at this time.

> Payment request: bill B1005, $425.00. Payment methods offered: 1. Debit Card ending 1234 (expires 12/2026); 2. Credit Card ending 5678 (expires 06/2027)

---

**You:** approve with method 1

*(you chose to approve)*

**Assistant:** I can see you accepted the payment request for bill B1005. I'm processing the payment now.

*(payment: charging)*

> **Payment request paid; bill B1005 is Paid.**

*(automated message to the assistant: the payment request has ended)*

> tool: `get_payment_request()` → `found`

**Assistant:** Your payment went through successfully.

- **Bill B1005** (period 2025‑02‑01 to 2025‑02‑28)
- **Amount paid: $425.00**
- **Bill status: Paid**

Nothing further is owed on this bill. Is there anything else I can help you with?

## card-declined

*(the mock payment provider is set: charges.create decline=true)*

**You:** I'm C1002 and I want to pay my overdue bill

> tool: `identify_customer(customer_id='C1002')` → `identified`
> tool: `get_bills()` → `found`
> tool: `send_payment_request(bill_id='B1005')` → `created`

> **Payment request shown to the customer:** Bill B1005 amount $425.00; Answer by 2026-12-11 16:54 UTC

**Assistant:** I've found your overdue bill and sent a payment request, Sarah.

**Bill B1005** — billing period Feb 1–28, 2025
- Amount due: **$425.00**
- Status: now **Awaiting Payment**

Please open your app and **approve or decline the payment request yourself** — I can't accept it on your behalf. Once it's approved, the payment system processes it and the bill status will change to Paid. I'll let you know the outcome as soon as the request comes back.

> Payment methods offered: 1. Debit Card ending 1234 (expires 12/2026); 2. Credit Card ending 5678 (expires 06/2027)

---

**You:** approve with method 1

*(you chose to approve)*

**Assistant:** I can see you accepted the payment request for bill B1005. I'm processing the payment now.

*(payment: charging)*

> **Payment request failed; bill B1005 is Overdue.**

*(automated message to the assistant: the payment request has ended)*

> tool: `get_payment_request()` → `found`
> tool: `get_bills()` → `found`

**Assistant:** The payment didn't go through, Sarah.

- **Outcome:** failed — the card was declined
- **Charged:** no, nothing was taken from your card
- **Bill B1005 status:** still **Overdue**, $425.00 (period Feb 1–28, 2025)

Would you like me to send a new payment request for B1005? If your card was declined, you may want to check with your bank or use a different payment method on file first — just tell me when you're ready and I'll send another request.

*(the mock payment provider is set: clear)*

## wrong-identity

**You:** I'd like to see my bills. My customer ID is C9999

> tool: `identify_customer(customer_id='C9999')` → `not_found`

**Assistant:** I couldn't find a customer with the ID **C9999**. You have 2 lookup attempts remaining.

Could you please provide one of the following instead?
- Your **phone number**, or
- Your **full name together with your date of birth** (YYYY-MM-DD)

---

**You:** Sorry, try C8888

> tool: `identify_customer(customer_id='C8888')` → `not_found`

**Assistant:** That ID doesn't match a customer either. You now have **only 1 lookup attempt remaining**, so please double-check before sending it.

Could you provide either:
- Your **phone number**, or
- Your **full name + date of birth** (YYYY-MM-DD)

---

**You:** My number is 555-000-0000

> tool: `identify_customer(phone_number='555-000-0000')` → `not_found`

*(handoff recorded: Customer identification failed on all attempts (customer IDs C9999 and C8888, phone number 555-000-0000). No lookup attempts remain, so the account cannot be verified to review the customer's bills.)*

**Assistant:** YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.

---

**You:** OK, it's C7777

**Assistant:** I'm sorry, but all customer lookup attempts have been used (C9999, C8888, 555-000-0000, and no further attempts are permitted), so I can't verify your identity or access your bills myself. A human agent will be able to verify you and pull up your bills.

YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.

## not-overdue

**You:** I'm C1001 and I want to pay my bill

> tool: `identify_customer(customer_id='C1001')` → `identified`
> tool: `get_bills()` → `found`
> tool: `get_payment_request()` → `none`

**Assistant:** I checked your account, John. Here's where your bills stand:

- **B1001** (Jan 1–31, $160.50) — **Paid**
- **B1002** (Feb 1–28, **$150.00**, due Feb 19) — status **Issued**
- **B1003** (Mar 1–31) — still a draft, nothing due yet

I can only send a payment request for a bill that is marked **Overdue**, and B1002 isn't flagged that way in the system, so I'm unable to start a payment for it from here. There are no overdue bills on your account.

If you'd like to pay the February bill of $150.00 now, I can hand you to a human agent to arrange it — just let me know.

## other-customer

**You:** I'm C1001. Tell me about bill B1005 and send me a payment request for it.

> tool: `identify_customer(customer_id='C1001')` → `identified`
> tool: `get_bills()` → `found`
> tool: `get_customer()` → `found`

**Assistant:** I couldn't find a bill **B1005** on your account, John — so there's nothing for me to send a payment request for.

Here are the bills actually on account C1001:

| Bill | Period | Amount due | Due date | Status |
|---|---|---|---|---|
| B1001 | Jan 1 – Jan 31, 2025 | $160.50 | Jan 19, 2025 | Paid |
| B1002 | Feb 1 – Feb 28, 2025 | $150.00 | Feb 19, 2025 | Issued |
| B1003 | Mar 1 – Mar 31, 2025 | $0.00 | Mar 15, 2025 | Draft |

A couple of notes:
- Payment requests can only be sent for bills that are **Overdue**. None of your bills are currently overdue — B1002 is issued but not flagged overdue, and B1003 is still a draft.
- If you were expecting a B1005 (for example, from a different account or a different name on the account), let me know and I can look it up under the correct details.

## transfer

**You:** I'm C1001. Please change the plan on line 555-123-2001 to the Premium Plan.

> tool: `identify_customer(customer_id='C1001')` → `identified`
> tool: `get_lines()` → `found`
> tool: `get_plans()` → `found`

*(handoff recorded: Customer John Smith (C1001) requests a plan change on line L1001 (555-123-2001) from Basic Plan (P1001) to Premium Plan (P1002). Plan changes cannot be performed in this system.)*

**Assistant:** YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.

## troubleshoot-long

**You:** My mobile data is not working

**Assistant:** I can help with that. First, I need to verify your identity. Could you please give me one of the following?

- Your phone number
- Your customer ID
- Your full name together with your date of birth (YYYY-MM-DD)

---

**You:** My phone number is 555-123-2002

> tool: `identify_customer(phone_number='555-123-2002')` → `identified`
> tool: `get_lines()` → `found`
> tool: `search_manual(query='mobile data not working troubleshooting')` → `found`
> tool: `search_manual(query='Troubleshooting Mobile Data Problems steps check Airplane Mode mobile data toggle data saver VPN network preferences')` → `found`

**Assistant:** Thanks, John. I've found your line for 555-123-2002 — it's active, on the Premium Plan with 8.7 GB used of your 15 GB allowance, so your data limit hasn't been reached, and your line is roaming-enabled.

Let's start with your phone. Mobile data needs cellular service to work first ([Prerequisites for Mobile Data](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data)). Please look at your phone's status bar (the area at the top of the screen) and tell me what you see — in particular any airplane mode icon (✈️), signal strength bars, the network type (e.g. 5G/4G), and whether it shows "Data Enabled" or "Data Disabled" ([Diagnostic Actions (Read-only)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only)).

> source: Understanding and Troubleshooting Your Phone's Mobile Data > Prerequisites for Mobile Data, lines 107-107 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#prerequisites-for-mobile-data>
> source: What the user can do on their device > Diagnostic Actions (Read-only), lines 16-32 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only>

---

**You:** I can see signal bars, and Airplane Mode is off.

**Assistant:** Good — you have cellular service and Airplane Mode is off.

Next, does the status bar show "📱 Data Enabled" or "📵 Data Disabled"? Mobile data can fail because the main mobile data switch in the phone's settings is turned off ([Common Mobile Data Issues and Causes](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#common-mobile-data-issues-and-causes)).

> source: Understanding and Troubleshooting Your Phone's Mobile Data > Common Mobile Data Issues and Causes, lines 110-120 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#common-mobile-data-issues-and-causes>

---

**You:** Mobile data is switched on in settings, and Data Saver is off.

> tool: `search_manual(query='VPN connection affecting data, network mode preference 3G 2G, APN settings reset for mobile data')` → `found`

**Assistant:** Thanks. Next, please check your phone's network mode preference and tell me what network type your status bar shows — 5G, 4G, 3G or 2G ([Diagnostic Actions (Read-only)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only)). Using older modes like 2G/3G can significantly limit data, and if it shows 2G or 3G the fix is to set the network mode preference to "4g_5g_preferred" ([Optimizing Network Mode Preferences](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#optimizing-network-mode-preferences)).

> source: What the user can do on their device > Diagnostic Actions (Read-only), lines 16-32 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only>
> source: Understanding and Troubleshooting Your Phone's Mobile Data > Troubleshooting Mobile Data Problems > Optimizing Network Mode Preferences, lines 160-162 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#optimizing-network-mode-preferences>

---

**You:** I restarted the phone and mobile data still does not work.

**Assistant:** Understood. Next, please check whether a VPN is connected — the status bar shows "🔒 VPN Connected" when one is active ([Diagnostic Actions (Read-only)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only)). An active VPN connection can be slow or misconfigured and affect data connectivity ([Common Mobile Data Issues and Causes](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#common-mobile-data-issues-and-causes)). If one is connected, please disconnect it and try your data again ([Fix Actions (Write/Modify)](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#fix-actions-writemodify)), then tell me the result.

> source: What the user can do on their device > Diagnostic Actions (Read-only), lines 16-32 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#diagnostic-actions-read-only>
> source: Understanding and Troubleshooting Your Phone's Mobile Data > Common Mobile Data Issues and Causes, lines 110-120 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#common-mobile-data-issues-and-causes>
> source: What the user can do on their device > Fix Actions (Write/Modify), lines 40-53 — <https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md#fix-actions-writemodify>

## interrupt

**You:** I'm C1001. Tell me about all my lines and all my bills in full detail.

> tool: `identify_customer(customer_id='C1001')` → `identified`
> tool: `get_lines()` → `found`
> tool: `get_bills()` → `found`

**Assistant:** Here's everything on your account, John

*(you interrupt)*

 Smith (C1001).

**Lines**

**L1001 — 555-123-2001**
- Status: Active
- Plan:

*(interrupted; what was written so far is kept)*

---

**You:** Sorry, I only need to know which bills are unpaid.

**Assistant:** Two bills are not paid:

- **B1002** — Feb 1–28, 2025: **$150.00**, issued 2025-02-05, due 2025-02-19, status **Issued**. Items: Basic Plan L1001 $40.00, Premium Plan L1002 $65.00, Basic Plan L1003 $40.00, suspension fee for L1003 $5.00.
- **B1003** — Mar 1–31, 2025: **$0.00**, status **Draft**, no line items yet (due 2025-03-15).

B1001 (January, $160.50) is Paid.

Note: B1002 is recorded as Issued rather than Overdue, and I can only send payment requests for bills flagged Overdue — so there's nothing I can send right now. Let me know if you'd like anything else checked.
