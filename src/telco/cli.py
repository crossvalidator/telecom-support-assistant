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
import signal
import sys
import uuid
from typing import Any, AsyncIterator, Callable

import httpx
from rich.console import Console, ConsoleOptions, RenderResult
from rich.live import Live
from rich.markdown import Heading, Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from .config import settings

console = Console(highlight=False)
RULE = "grey27"  # the line between turns: faint, so it separates without drawing the eye


class _Heading(Heading):
    """A heading in a reply: bold, at the left. The library's own are centred, which suits a page, not a chat."""

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        self.text.justify = "left"
        self.text.stylize("bold")
        yield self.text


class Reply(Markdown):
    """The assistant's words, with their markdown drawn: bold, lists, tables, links."""

    elements = {**Markdown.elements, "heading_open": _Heading}

PAY = "I'm C1002 and I want to pay my overdue bill"

# Each demo is a list of steps. say: the customer types this. decide: they answer the payment request.
# leave: they start a new conversation. fault: the mock payment provider is told to misbehave.
# interrupt: they type this, then interrupt the reply as soon as it starts.
DEMOS: dict[str, list[tuple[str, str]]] = {
    # The three journeys of the assignment.
    "account": [("say", "What plan am I on?"), ("say", "My customer ID is C1001"), ("say", "And what bills do I have?")],
    # The third line is there because a real model may spend its second reply on a question of its own.
    "troubleshoot": [
        ("say", "My mobile data is not working"),
        ("say", "My phone number is 555-123-2002"),
        ("say", "I can see signal bars, and Airplane Mode is off."),
    ],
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


class Session:
    def __init__(self, api: httpx.AsyncClient, conversation_id: str) -> None:
        self.api, self.conversation_id = api, conversation_id
        self.cursor = "0"  # the last event shown; a reconnect continues after it
        self.streamed = False  # has any reply text been printed in this turn
        self.labelled = False  # has "Assistant:" been printed for the reply being shown
        self.midline = False  # plain output only: is the cursor part-way along a line
        self.pending = ""  # reply text that has arrived but is not yet printed for good
        self.live: Live | None = None  # draws the pending text in place while more arrives
        self.calls: list[str] = []  # tool calls waiting for their result
        self.held: Panel | None = None  # a payment request to draw once the tool call that made it is shown
        self.last = ""  # the kind of thing printed last: you, assistant, tool, note
        self.turns = 0  # customer messages shown so far
        self.panelled: str | None = None  # the payment request whose panel was just drawn, so the prompt need not name it again
        self.deferred: str | None = None  # a payment request the customer left for later; not asked about again unless they type /pay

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

    # ------------------------------------------------------------ printing

    def start(self, kind: str) -> None:
        """Finish whatever was being printed, and leave a blank line when the kind of thing changes."""
        self.line()
        if kind != "tool":
            self.flush_calls()
        if self.last and (kind != self.last or kind in ("you", "assistant")):
            console.print()
        self.last = kind

    def note(self, text: str) -> None:
        self.start("note")
        dim(text)

    def you(self, text: str | None = None) -> None:
        """A customer message, after a faint rule that separates it from the turn before.

        With no text, the customer is about to type the message at the prompt.
        """
        if self.turns:
            self.start("rule")
            console.rule(style=RULE)
        self.turns += 1
        self.start("you")
        if text is not None:
            console.print(f"[bold green]You:[/bold green] {escape(text)}", soft_wrap=True)

    def breathing_room(self, rows: int = 4) -> None:
        """Keep a few empty rows under the prompt, so the customer is not typing on the last row of the window."""
        if console.is_terminal:
            console.file.write("\n" * rows + f"\x1b[{rows}A")  # scroll up if at the bottom, then come back
            console.file.flush()

    def flush_calls(self) -> None:
        """Tool calls whose result never came, for example because the turn was interrupted."""
        for call in self.calls:
            dim(f"  tool: {call}")
        self.calls = []
        self.draw_held()

    def draw_held(self) -> None:
        if self.held is not None:
            held, self.held = self.held, None
            self.start("panel")
            console.print(held)

    def line(self) -> None:
        """Finish the reply being shown, so that something else can be printed after it."""
        if self.live:
            self.live.stop()  # erases the part drawn in place; it is printed for good just below
            self.live = None
        if self.pending.strip():
            console.print(Reply(self.pending.strip()))
        self.pending = ""
        if self.midline:
            console.print()
            self.midline = False

    def speak(self, text: str) -> None:
        """Show more of the assistant's reply as it arrives.

        In a terminal the markdown is drawn: everything up to the last blank line is printed for good, and
        the unfinished part after it is redrawn in place. Where the output is not a terminal (a pipe, a
        test) the text is passed through as it comes.
        """
        if not self.labelled:
            self.start("assistant")
            console.print("[bold magenta]Assistant:[/bold magenta]")
            self.labelled = True
        self.streamed = True
        if not console.is_terminal:
            console.print(escape(text), end="", soft_wrap=True, markup=True)
            self.midline = True
            return
        self.pending += text
        cut = self.pending.rfind("\n\n")
        if cut > 0 and self.pending[:cut].count("```") % 2 == 0:  # never cut inside a code block
            done, self.pending = self.pending[:cut], self.pending[cut + 2 :]
            if self.live:
                self.live.stop()
                self.live = None
            console.print(Reply(done.strip()))
            console.print()
        if self.pending.strip():
            if self.live is None:
                self.live = Live(console=console, auto_refresh=False, transient=True)
                self.live.start()
            self.live.update(Reply(self.pending), refresh=True)

    def show(self, event: dict[str, Any]) -> None:
        kind, data = event["type"], event["data"]
        if kind == "turn_start":
            self.streamed = self.labelled = False
            if data["origin"] == "system":
                self.note("(automated message to the assistant: the payment request has ended)")
        elif kind == "model_text":
            self.speak(data["text"])
        elif kind == "step_reset":
            self.streamed = self.labelled = False
            self.note(f"(reply discarded: {data['why'].replace('_', ' ')})")
        elif kind == "tool_call":
            self.start("tool")
            self.labelled = False  # words after a tool call are a new piece of the reply
            self.calls.append(f"{data['tool']}({', '.join(f'{k}={v!r}' for k, v in data['args'].items() if v is not None)})")
        elif kind == "tool_result":
            result = data["result"] if isinstance(data["result"], dict) else {}
            outcome = result.get("outcome", "done") + (f" ({result['reason']})" if result.get("reason") else "")
            self.start("tool")
            dim(f"  tool: {self.calls.pop(0) if self.calls else '(result)'} \u2192 {outcome}")
            self.draw_held()
        elif kind == "assistant_message":  # written by code, not by the model
            self.labelled = False
            self.speak(data["text"])
            self.line()
            self.labelled = False
        elif kind == "handoff":
            self.note(f"(handoff recorded: {data['reason']})")
            self.labelled = False  # the fixed transfer message is written by code: its own piece of the reply
            self.speak(data["message"])
            self.line()
            self.labelled = False
        elif kind == "payment_request":
            request = data["request"]
            self.panelled = request["request_id"]
            self.held = Panel(
                f"Bill [bold]{request['bill_id']}[/bold]   amount [bold]${request['amount_cents'] / 100:,.2f}[/bold]\n"
                f"Answer by {request['expires_at'][:16].replace('T', ' ')} UTC",
                title="Payment request", border_style="yellow", expand=False,
            )  # fmt: skip
            if not self.calls:  # normally the tool call that made it is still waiting for its result
                self.draw_held()
        elif kind == "payment_progress":
            self.note(f"(payment: {data['status'].replace('_', ' ')})")
        elif kind == "payment_result":
            colour = "green" if data["status"] == "paid" else "yellow"
            self.start("result")
            console.print(f"[{colour}]Payment request {data['status'].replace('_', ' ')}; bill {data['bill_id']} is {data['bill_status']}.[/{colour}]")
        elif kind == "turn_end":
            if data["status"] == "completed" and not self.streamed and data.get("reply"):
                self.speak(data["reply"])
            self.line()
            self.flush_calls()
            self.labelled = False
            if data["status"] == "cancelled":
                self.note("(interrupted; what was written so far is kept)")
            elif data["status"] != "completed":
                self.start("result")
                console.print(f"[red]The assistant could not finish ({data['status']}: {data['reason']}). Please try again.[/red]")
                if data["status"] == "failed":
                    console.print("[dim]If this happens on every message, check the model and API key in .env. The cause is in the worker's log: make logs[/dim]")
            for reference in data.get("references", []):
                self.start("source")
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
        self.note("(you interrupt)" if reply.status_code == 202 else "(you interrupt, but the reply had already finished)")

    async def interruptible(self, turn_id: str, showing: Any) -> list[dict[str, Any]]:
        """Show a turn, and on Ctrl+C ask the API to stop it. The turn's own ``turn_end`` then ends the showing."""
        loop = asyncio.get_running_loop()
        pressed = asyncio.Event()
        loop.add_signal_handler(signal.SIGINT, pressed.set)
        shown, waiting = asyncio.ensure_future(showing), asyncio.ensure_future(pressed.wait())
        try:
            await asyncio.wait({shown, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if not shown.done():
                self.note("(interrupting)")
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
        self.note(f"(you chose to {decision})")
        if decision == "decline":
            await self.follow(lambda e: e["type"] == "assistant_message")
        else:
            # The payment workflow reports the outcome, then gives the assistant a turn to explain it.
            await self.follow(lambda e: e["type"] == "turn_end" and e["data"].get("origin") == "system")

    async def ask_decision(self, request: dict[str, Any], scripted: str | None = None) -> None:
        usable = [m for m in request["payment_methods"] if m["usable"]]
        self.start("methods")
        if self.panelled != request["request_id"]:  # asked again later, or found on returning: say which bill and how much
            console.print(f"  Payment request: bill [bold]{request['bill_id']}[/bold], [bold]${request['amount_cents'] / 100:,.2f}[/bold]")
        self.panelled = None
        for number, method in enumerate(usable, start=1):
            console.print(f"  {number}. {method['method_type']} ending {method['account_number_last_4']} (expires {method['expiration_date']})")
        if scripted:
            self.you(scripted + (" with method 1" if scripted == "approve" else ""))
            return await self.decide(request, scripted, usable[0]["payment_method_id"] if scripted == "approve" else None)
        answer = (await prompt(f"Approve with which method (1-{len(usable)}), \\[d]ecline, or \\[l]ater? ")).strip().lower()
        if answer in ("d", "decline"):
            await self.decide(request, "decline", None)
        elif answer.isdigit() and 1 <= int(answer) <= len(usable):
            await self.decide(request, "approve", usable[int(answer) - 1]["payment_method_id"])
        else:
            self.deferred = request["request_id"]
            self.note("(left for later; type /pay to answer it)")


async def prompt(text: str) -> str:
    return await asyncio.to_thread(console.input, text)


async def new_session(api: httpx.AsyncClient, conversation_id: str | None = None) -> Session:
    """A new conversation, or an earlier one picked up where it was left."""
    if conversation_id is None:
        conversation_id = (await api.post("/conversations")).json()["conversation_id"]
        dim(f"Conversation {conversation_id}")
        console.print()
        return Session(api, conversation_id)
    found = await api.get(f"/conversations/{conversation_id}")
    if found.status_code != 200:
        sys.exit(f"no such conversation: {conversation_id}")
    view = found.json()
    dim(f"Conversation {conversation_id}")
    console.print()
    session = Session(api, conversation_id)
    for turn in view["turns"]:  # what was said before, from the saved turns
        if turn["origin"] == "customer":
            session.you(turn["text"])
        if turn["reply"]:
            session.start("assistant")
            console.print("[bold magenta]Assistant:[/bold magenta]")
            console.print(Reply(turn["reply"]) if console.is_terminal else escape(turn["reply"]))
    session.cursor = view["last_event_id"]  # only events from now on
    return session


async def chat(api: httpx.AsyncClient, conversation_id: str | None) -> None:
    session = await new_session(api, conversation_id)
    session.note("Type a message. Ctrl+C interrupts the assistant. /pay answers a waiting payment request, /quit leaves (the conversation is kept).")
    request = await session.open_request()
    if request:
        session.note("A payment request is waiting for your answer.")
        await session.ask_decision(request)
    while True:
        try:
            session.you()
            session.breathing_room()
            text = ""
            while not text:
                text = (await prompt("[bold green]You:[/bold green] ")).strip()
                if not text and console.is_terminal:
                    # Enter on an empty line is not a message: go back up and wipe the prompt, as if it was not pressed.
                    console.file.write("\x1b[1A\x1b[2K")
                    console.file.flush()
        except (EOFError, KeyboardInterrupt):
            break
        if text in ("/quit", "/exit"):
            break
        if text != "/pay":
            await session.say(text)
        request = await session.open_request()
        if request and (text == "/pay" or request["request_id"] != session.deferred):
            await session.ask_decision(request)
        elif text == "/pay":
            session.note("(no payment request is waiting)")
    console.print(f"\n[dim]To come back: make chat c={session.conversation_id}[/dim]", soft_wrap=True)


async def demo(api: httpx.AsyncClient, name: str) -> None:
    session = await new_session(api)
    for action, value in DEMOS[name]:
        if action in ("say", "interrupt"):
            session.you(value)
            await session.say(value, interrupt=action == "interrupt")
        elif action == "fault":
            session.note(f"(the mock payment provider is set: {value})")
            await fault(value.split(), quiet=True)
        elif action == "leave":
            session.start("rule")
            console.rule(style=RULE)
            dim(f"\n{value}")
            session = await new_session(api)
        elif action == "decide":
            request = await session.open_request()
            if request is None:  # a real model may ask before sending the request; the scripted one does not
                session.you("Yes, please send the payment request.")
                await session.say("Yes, please send the payment request.")
                request = await session.open_request()
            if request is None:
                console.print("[red]No payment request is waiting. Run `make reset` to put the bill back to Overdue.[/red]")
                return
            await session.ask_decision(request, scripted=value)
    console.print(f"\n[dim]To see what was recorded: make show what=conversation id={session.conversation_id}[/dim]", soft_wrap=True)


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
        try:
            await api.get("/health")
        except httpx.TransportError:
            sys.exit("The assistant is not running. Start it with: make up")
        if args.command == "chat":
            await chat(api, args.conversation)
        elif args.command == "demo":
            await demo(api, args.name)
        else:
            await show(api, args.what, args.id)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except httpx.TransportError:
        # The API went away, or failed, in the middle of a request.
        sys.exit("The assistant stopped responding. Check that it is running: make up")
    except KeyboardInterrupt:
        # Ctrl+C at the prompt. A thread is still waiting on the keyboard, so leave without waiting for it.
        sys.stdout.flush()
        os._exit(130)
