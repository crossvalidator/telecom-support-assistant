# Bugs found and fixed

Faults we ran into while building this, how each was caught, what caused it
and what changed. Only bugs that were seen going wrong are listed here, not
design choices that were later reversed.

Neither of these was found by the automated tests. Both appeared the first
time real models were run, which is the main thing we took from them.

## 1. The event stream dropped whenever a conversation was quiet for five seconds

**What we saw.** In 14 of 72 conversations run on real models, the terminal
client printed "connection lost; reconnecting", sometimes several times in a
row. No reply was lost or repeated.

**How we caught it.** By reading the transcripts of the real-model runs. The
automated tests had never shown it. Every drop sat in the same place: after a
tool result, just before the model's reply.

**The cause.** The API waits on Redis for the next event, up to five seconds
at a time, then sends a keep-alive and waits again. The Redis client library
has a read timeout of its own, and its default is also five seconds. When a
conversation was quiet for five seconds the two raced. If Redis answered
"nothing new" first, all was well. If the client's timeout fired first, the
read raised an error, the API's stream ended, and the client saw its
connection drop.

Two things had hidden it:

- **The scripted model answers in milliseconds,** so no test or demo ever had
  a five-second gap. Real models think for several seconds after a tool
  result.
- **The client resumes from the last event it saw.** That was built for
  network drops, and it worked so well that our own bug cost nothing but a
  confusing message.

The error itself was also hard to find. It was printed to the container's
raw output and never reached our JSON logs, so the first search of the logs
found nothing. Holding a stream open on an idle conversation and reading the
container's output showed it: `Timeout reading from redis`.

**The fix.**

- The Redis read timeout is now a setting, fifteen seconds, and the code
  refuses to start if it is not longer than the wait.
- A failed read no longer ends the stream. The API logs it, sends a
  keep-alive and reads again from the same position.
- The web server's own error messages now go through our JSON logs.
- Two tests: a stream held open through a quiet gap longer than the wait,
  and a stream whose Redis connection is cut while it waits. The second one
  must still deliver the next turn in full.

**What we took from it.**

- A wait and the timeout around it must be set together. A blocking call
  that may last N seconds needs a timeout clearly above N.
- A recovery path can hide the fault it recovers from. A reconnect that
  happens with no network problem is a bug to look for.
- A test suite built on an instant fake cannot find timing faults. Something
  in it has to be slow.

One limit of the tests: the first one would have caught the old bug only
some of the time, because the race went either way. The second is the
reliable one.

## 2. One model called the identify tool over and over until its turn was stopped

**What we saw.** On its first run, `gpt-6.2-sol` failed eleven of twelve
conversations. In the turn where it identified the customer it called
`identify_customer` again and again, twelve times, until the turn reached
its limit of model calls and was stopped. In the following turn it worked
normally. The other five models had no such problem.

**How we caught it.** By running a second provider's model. Claude Haiku 5.5
and Claude Sonnet 5.5 had already passed the same conversations.

**The cause.** The instructions ended with a line saying whether the
customer had been identified. Code filled it in when a turn started. So in
the turn where identification happened, the instructions went on saying "the
user has not been identified yet" after the tool had answered "identified".
The instructions also said to identify the user before using any other tool.

Five models went by the tool result. This one obeyed the instruction, which
from where it stood was still unmet, so it tried again.

The fault was ours, not the model's: we had given it two statements that
disagreed and left it to choose.

**The fix.** The line was removed, with nothing put in its place. The
instructions now say nothing about the conversation. The agent knows who the
customer is from the tool's result, which stays in the conversation, and
`get_customer` returns who the conversation is bound to at any time.

Re-run on the same twelve conversations, the model completed all of them,
with 68 model calls where the first run had needed 173. Both runs'
transcripts are in [model-runs/](model-runs/README.md).

**What we took from it.**

- State that can change during a turn must not be written into text that is
  fixed for the turn. Let the model read it from a tool result, which is
  current when it arrives.
- Passing on one provider's models says little about another's. Models
  differ in how literally they take instructions that conflict with what
  they have just seen.
- The limit on model calls per turn did its job. A looping model cost a few
  cents and a "could not finish" message, and changed nothing in the data.
- The fix also made the instructions identical for every request, which is
  what prompt caching needs.

The other five models were not re-run after the fix. Their results are
expected to hold, since they had ignored the line, but that has not been
checked.
