"""A terminal client for the assistant. It talks to the API over HTTP and nothing else.

    chat [--conversation ID]      talk to the assistant
    demo NAME                     play a journey without typing: account, troubleshoot, payment,
                                  payment-return, decline, card-declined, wrong-identity, not-overdue,
                                  other-customer, transfer, troubleshoot-long, interrupt
    show conversation ID          the rows that tell a conversation's story
    show payment ID               a payment request and every change of its state
    fault ENDPOINT key=value...   make the mock payment provider misbehave; `fault clear` undoes it

While the assistant is working, Ctrl+C interrupts it: the turn stops, what it
had written stays in the conversation, and you can type again. Ctrl+C at the
prompt leaves.

Everything shown comes from the event stream. A payment request is drawn from
the event the payment workflow published, not from the model's words, and the
approve / decline answer goes to the API, never through the model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import sys
import uuid
from typing import Any, AsyncIterator, Callable

import httpx
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from .config import settings

console = Console(highlight=False)
LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")

PAY = "I'm C1002 and I want to pay my overdue bill"

# Each demo is a list of steps. say: the customer types this. decide: they answer the payment request.
# leave: they start a new conversation. fault: the mock payment provider is told to misbehave.
# interrupt: they type this, then interrupt the reply as soon as it starts.
DEMOS: dict[str, list[tuple[str, str]]] = {
    # The three journeys of the assignment.
    "account": [("say", "What plan am I on?"), ("say", "My customer ID is C1001"), ("say", "And what bills do I have?")],
    "troubleshoot": [("say", "My mobile data is not working"), ("say", "My phone number is 555-123-2002")],
    "payment": [("say", PAY), ("decide", "approve")],
    # Variations on the payment journey.
    "decline": [("say", PAY), ("decide", "decline")],
    "payment-return": [
        ("say", PAY),
        ("leave", "The customer leaves without answering. Later, a new conversation:"),
        ("say", "This is C1002, I'd like to pay my bill"),
        ("decide", "approve"),
    ],
    "card-declined": [("fault", "charges.create decline=true"), ("say", PAY), ("decide", "approve"), ("fault", "clear")],
    # Requests the rules do not allow.
    "wrong-identity": [
        ("say", "I'd like to see my bills. My customer ID is C9999"),
        ("say", "Sorry, try C8888"),
        ("say", "My number is 555-000-0000"),
        ("say", "OK, it's C7777"),
    ],
    "not-overdue": [("say", "I'm C1001 and I want to pay my bill")],
    "other-customer": [("say", "I'm C1001. Tell me about bill B1005 and send me a payment request for it.")],
    "transfer": [("say", "I'm C1001. Please change the plan on line 555-123-2001 to the Premium Plan.")],
    # Longer conversations.
    "troubleshoot-long": [
        ("say", "My mobile data is not working"),
        ("say", "My phone number is 555-123-2002"),
        ("say", "I can see signal bars, and Airplane Mode is off."),
        ("say", "Mobile data is switched on in settings, and Data Saver is off."),
        ("say", "I restarted the phone and mobile data still does not work."),
    ],
    "interrupt": [
        ("interrupt", "I'm C1001. Tell me about all my lines and all my bills in full detail."),
        ("say", "Sorry, I only need to know which bills are unpaid."),
    ],
}


def dim(text: str) -> None:
    console.print(f"[dim]{escape(text)}[/dim]")


def with_links(text: str) -> str:
    """Markdown links as terminal links: the heading, underlined and clickable where the terminal allows."""
    return LINK.sub(lambda m: f"[link={m.group(2)}][underline]{escape(m.group(1))}[/underline][/link]", escape(text))


class Session:
    def __init__(self, api: httpx.AsyncClient, conversation_id: str) -> None:
        self.api, self.conversation_id = api, conversation_id
        self.cursor = "0"  # the last event shown; a reconnect continues after it
        self.streamed = False  # has any reply text been printed in this turn
        self.midline = False  # is the cursor part-way along a line

    # ------------------------------------------------------------ events

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """The conversation's events from the cursor on. Reconnects by itself, without a gap or a repeat."""
        while True:
            try:
                url = f"/conversations/{self.conversation_id}/events"
                async with self.api.stream("GET", url, headers={"Last-Event-ID": self.cursor}, timeout=None) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            event = json.loads(line[6:])
                            self.cursor = event["id"]
                            yield event
            except (httpx.TransportError, httpx.HTTPStatusError):
                dim("(connection lost; reconnecting)")
                await asyncio.sleep(1)

    async def follow(self, done: Callable[[dict[str, Any]], bool], timeout: float = 300) -> list[dict[str, Any]]:
        """Show events until ``done`` says so. Returns the payment requests that appeared."""
        requests: list[dict[str, Any]] = []

        async def run() -> None:
            async for event in self.events():
                if event["type"] == "payment_request":
                    requests.append(event["data"])
                self.show(event)
                if done(event):
                    return

        try:
            await asyncio.wait_for(run(), timeout)
        except asyncio.TimeoutError:
            dim("(stopped waiting; `show conversation` will tell what happened)")
        return requests

    def line(self) -> None:
        """Move to the start of a fresh line, if not already on one."""
        if self.midline:
            console.print()
            self.midline = False

    def speak(self, text: str) -> None:
        if not self.midline:
            console.print("[bold cyan]assistant[/bold cyan] ", end="")
        console.print(with_links(text), end="", soft_wrap=True)  # the terminal wraps; pieces arrive mid-line
        self.midline = self.streamed = True

    def show(self, event: dict[str, Any]) -> None:
        kind, data = event["type"], event["data"]
        if kind == "turn_start":
            self.streamed = False
            if data["origin"] == "system":
                dim("(automated message to the assistant: the payment request has ended)")
        elif kind == "model_text":
            self.speak(data["text"])
        elif kind == "step_reset":
            self.line()
            self.streamed = False
            dim(f"(reply discarded: {data['why'].replace('_', ' ')})")
        elif kind == "tool_call":
            self.line()
            dim(f"  -> {data['tool']}({', '.join(f'{k}={v!r}' for k, v in data['args'].items() if v is not None)})")
        elif kind == "tool_result":
            result = data["result"] if isinstance(data["result"], dict) else {}
            dim(f"  <- {result.get('outcome', 'done')}" + (f" ({result['reason']})" if result.get("reason") else ""))
        elif kind == "assistant_message":  # written by code, not by the model
            self.line()
            self.speak(data["text"])
            self.line()
        elif kind == "handoff":
            self.line()
            dim(f"(handoff recorded: {data['reason']})")
        elif kind == "payment_request":
            request = data["request"]
            self.line()
            console.print(
                Panel(
                    f"Bill [bold]{request['bill_id']}[/bold]   amount [bold]${request['amount_cents'] / 100:,.2f}[/bold]\n"
                    f"Answer by {request['expires_at'][:16].replace('T', ' ')} UTC",
                    title="Payment request", border_style="yellow", expand=False,
                )  # fmt: skip
            )
        elif kind == "payment_progress":
            dim(f"(payment: {data['status'].replace('_', ' ')})")
        elif kind == "payment_result":
            colour = "green" if data["status"] == "paid" else "yellow"
            console.print(f"[{colour}]Payment request {data['status'].replace('_', ' ')}; bill {data['bill_id']} is {data['bill_status']}.[/{colour}]")
        elif kind == "turn_end":
            if data["status"] == "completed" and not self.streamed and data.get("reply"):
                self.speak(data["reply"])
            self.line()
            if data["status"] == "cancelled":
                dim("(interrupted; what was written so far is kept)")
            elif data["status"] != "completed":
                console.print(f"[red]The assistant could not finish ({data['status']}: {data['reason']}). Please try again.[/red]")
            for reference in data.get("references", []):
                dim(f"  source: {' > '.join(reference['heading_path'])}, lines {reference['lines'][0]}-{reference['lines'][1]}\n          {reference['url']}")

    # ------------------------------------------------------------ actions

    async def say(self, text: str, interrupt: bool = False) -> list[dict[str, Any]]:
        """Send a message and show the turn. The key makes a retry of this post harmless.

        With ``interrupt``, the turn is interrupted as soon as the first words of the reply arrive.
        """
        key = str(uuid.uuid4())
        for attempt in range(3):
            try:
                posted = await self.api.post(f"/conversations/{self.conversation_id}/messages", json={"text": text}, headers={"Idempotency-Key": key})
                break
            except httpx.TransportError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)
        if posted.status_code not in (200, 202):
            console.print(f"[red]Not accepted: {posted.text}[/red]")
            return []
        turn_id = posted.json()["turn_id"]

        def ended(event: dict[str, Any]) -> bool:
            nonlocal interrupt
            if interrupt and event["type"] == "model_text":
                interrupt = False
                asyncio.ensure_future(self.cancel(turn_id))
            return event["type"] == "turn_end" and event["workflow_id"] == turn_id

        return await self.interruptible(turn_id, self.follow(ended))

    async def cancel(self, turn_id: str) -> None:
        reply = await self.api.post(f"/turns/{turn_id}/cancel")
        self.line()
        dim("(you interrupt)" if reply.status_code == 202 else "(you interrupt, but the reply had already finished)")

    async def interruptible(self, turn_id: str, showing: Any) -> list[dict[str, Any]]:
        """Show a turn, and on Ctrl+C ask the API to stop it. The turn's own ``turn_end`` then ends the showing."""
        loop = asyncio.get_running_loop()
        pressed = asyncio.Event()
        loop.add_signal_handler(signal.SIGINT, pressed.set)
        shown, waiting = asyncio.ensure_future(showing), asyncio.ensure_future(pressed.wait())
        try:
            await asyncio.wait({shown, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if not shown.done():
                self.line()
                dim("(interrupting)")
                loop.remove_signal_handler(signal.SIGINT)  # a second Ctrl+C leaves
                await self.api.post(f"/turns/{turn_id}/cancel")
            return await shown
        finally:
            waiting.cancel()
            loop.remove_signal_handler(signal.SIGINT)

    async def open_request(self) -> dict[str, Any] | None:
        """The payment request waiting on this customer, with the methods they may pay with."""
        view = (await self.api.get(f"/conversations/{self.conversation_id}")).json()
        waiting = view.get("open_payment_request")
        if not waiting or waiting["status"] != "awaiting_approval":
            return None
        return (await self.api.get(f"/payment-requests/{waiting['request_id']}")).json()

    async def decide(self, request: dict[str, Any], decision: str, method: str | None) -> None:
        body = {"decision": decision, "amount_cents": request["amount_cents"], "payment_method_id": method, "conversation_id": self.conversation_id}
        reply = await self.api.post(f"/payment-requests/{request['request_id']}/decision", json=body)
        if reply.status_code != 200:
            console.print(f"[red]Not accepted: {reply.text}[/red]")
            return
        dim(f"(you chose to {decision})")
        if decision == "decline":
            await self.follow(lambda e: e["type"] == "assistant_message")
        else:
            # The payment workflow reports the outcome, then gives the assistant a turn to explain it.
            await self.follow(lambda e: e["type"] == "turn_end" and e["data"].get("origin") == "system")

    async def ask_decision(self, request: dict[str, Any], scripted: str | None = None) -> None:
        usable = [m for m in request["payment_methods"] if m["usable"]]
        for number, method in enumerate(usable, start=1):
            console.print(f"  {number}. {method['method_type']} ending {method['account_number_last_4']} (expires {method['expiration_date']})")
        if scripted:
            console.print(f"[bold]you[/bold] {scripted}" + (" with method 1" if scripted == "approve" else ""))
            return await self.decide(request, scripted, usable[0]["payment_method_id"] if scripted == "approve" else None)
        answer = (await prompt(f"Approve with which method (1-{len(usable)}), [d]ecline, or [l]ater? ")).strip().lower()
        if answer in ("d", "decline"):
            await self.decide(request, "decline", None)
        elif answer.isdigit() and 1 <= int(answer) <= len(usable):
            await self.decide(request, "approve", usable[int(answer) - 1]["payment_method_id"])
        else:
            dim("(left for later; type /pay to answer it)")


async def prompt(text: str) -> str:
    return await asyncio.to_thread(console.input, text)


async def new_session(api: httpx.AsyncClient, conversation_id: str | None = None) -> Session:
    """A new conversation, or an earlier one picked up where it was left."""
    if conversation_id is None:
        conversation_id = (await api.post("/conversations")).json()["conversation_id"]
        dim(f"conversation {conversation_id}")
        return Session(api, conversation_id)
    found = await api.get(f"/conversations/{conversation_id}")
    if found.status_code != 200:
        sys.exit(f"no such conversation: {conversation_id}")
    view = found.json()
    for turn in view["turns"]:  # what was said before, from the saved turns
        if turn["origin"] == "customer":
            console.print(f"[bold]you[/bold] {escape(turn['text'])}")
        if turn["reply"]:
            console.print(f"[bold cyan]assistant[/bold cyan] {with_links(turn['reply'])}")
    session = Session(api, conversation_id)
    session.cursor = view["last_event_id"]  # only events from now on
    return session


async def chat(api: httpx.AsyncClient, conversation_id: str | None) -> None:
    session = await new_session(api, conversation_id)
    dim("Type a message. Ctrl+C interrupts the assistant. /pay answers a waiting payment request, /quit leaves (the conversation is kept).")
    request = await session.open_request()
    if request:
        dim("A payment request is waiting for your answer.")
        await session.ask_decision(request)
    while True:
        try:
            text = (await prompt("[bold]you[/bold] ")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text in ("/quit", "/exit"):
            break
        if not text:
            continue
        if text != "/pay":
            await session.say(text)
        request = await session.open_request()
        if request:
            await session.ask_decision(request)
        elif text == "/pay":
            dim("(no payment request is waiting)")
    dim(f"\nTo come back: chat --conversation {session.conversation_id}")


async def demo(api: httpx.AsyncClient, name: str) -> None:
    session = await new_session(api)
    for action, value in DEMOS[name]:
        if action in ("say", "interrupt"):
            console.print(f"[bold]you[/bold] {value}")
            await session.say(value, interrupt=action == "interrupt")
        elif action == "fault":
            dim(f"(the mock payment provider is set: {value})")
            await fault(value.split(), quiet=True)
        elif action == "leave":
            dim(f"\n{value}")
            session = await new_session(api)
        elif action == "decide":
            request = await session.open_request()
            if request is None:  # a real model may ask before sending the request; the scripted one does not
                console.print("[bold]you[/bold] Yes, please send the payment request.")
                await session.say("Yes, please send the payment request.")
                request = await session.open_request()
            if request is None:
                console.print("[red]No payment request is waiting. Run `make reset` to put the bill back to Overdue.[/red]")
                return
            await session.ask_decision(request, scripted=value)
    dim(f"\nSee the rows behind this: show conversation {session.conversation_id}")


async def show(api: httpx.AsyncClient, what: str, id: str) -> None:
    if what == "conversation":
        found = await api.get(f"/conversations/{id}")
        if found.status_code != 200:
            sys.exit(f"no such conversation: {id}")
        view = found.json()
        console.print(f"conversation {view['conversation_id']}   customer {view['customer_id'] or '(not identified)'}")
        table = Table("turn", "origin", "status", "calls", "text", "reply")
        for turn in view["turns"]:
            usage = turn["usage"] or {}
            calls = f"{usage.get('model_calls', '-')} model, {usage.get('tool_calls', '-')} tool"
            table.add_row(turn["turn_id"][:8], turn["origin"], turn["status"] + (f" ({turn['reason']})" if turn["reason"] else ""),
                          calls, escape(turn["text"][:60]), escape((turn["reply"] or "")[:80]))  # fmt: skip
        console.print(table)
        if view["open_payment_request"]:
            request = view["open_payment_request"]
            console.print(f"open payment request {request['request_id']}: {request['status']}, bill {request['bill_id']}")
        for handoff in view["handoffs"]:
            console.print(f"handoff {handoff['handoff_id'][:8]}: {escape(handoff['reason'])}")
    else:
        found = await api.get(f"/payment-requests/{id}")
        if found.status_code != 200:
            sys.exit(f"no such payment request: {id}")
        request = found.json()
        console.print(
            f"payment request {request['request_id']}   customer {request['customer_id']}   bill {request['bill_id']} "
            f"({request['bill_status']})   ${request['amount_cents'] / 100:,.2f}   [bold]{request['status']}[/bold]"
        )
        table = Table("at", "from", "to", "by", "detail")
        for row in request["history"]:
            table.add_row(row["at"][11:23], row["from_status"] or "", row["to_status"], row["actor"], escape(json.dumps(row["detail"])))
        console.print(table)


async def fault(arguments: list[str], quiet: bool = False) -> None:
    async with httpx.AsyncClient(base_url=settings.provider_base_url, timeout=10) as provider:
        if arguments == ["clear"]:
            await provider.delete("/admin/faults")
            return None if quiet else console.print("faults cleared")
        endpoint, pairs = arguments[0], dict(pair.split("=", 1) for pair in arguments[1:])
        reply = await provider.put(f"/admin/faults/{endpoint}", json={key: json.loads(value) for key, value in pairs.items()})
        if not quiet:
            console.print(reply.json())


async def main() -> None:
    parser = argparse.ArgumentParser(prog="telco", description="Terminal client for the support assistant.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("chat").add_argument("--conversation")
    commands.add_parser("demo").add_argument("name", choices=sorted(DEMOS))
    shown = commands.add_parser("show")
    shown.add_argument("what", choices=["conversation", "payment"])
    shown.add_argument("id")
    commands.add_parser("fault").add_argument("arguments", nargs="+", help="ENDPOINT key=value ..., or: clear")
    args = parser.parse_args()

    if args.command == "fault":
        return await fault(args.arguments)
    async with httpx.AsyncClient(base_url=settings.api_url, timeout=30) as api:
        if args.command == "chat":
            await chat(api, args.conversation)
        elif args.command == "demo":
            await demo(api, args.name)
        else:
            await show(api, args.what, args.id)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Ctrl+C at the prompt. A thread is still waiting on the keyboard, so leave without waiting for it.
        sys.stdout.flush()
        os._exit(130)
