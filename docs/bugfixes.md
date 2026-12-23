# Bugs found and fixed

Bugs that were seen going wrong while building this, not design choices that
were later reversed. None was found by the automated tests: the first two
and the fourth appeared when real models were run, the third when the project
was set up on a clean machine.

## 1. The event stream dropped when a conversation was quiet for five seconds

- **Seen:** in 14 of 72 real-model conversations the client printed
  "connection lost; reconnecting". No reply was lost or repeated.
- **Cause:** the API waits on Redis for up to five seconds at a time. The
  Redis client's own read timeout defaulted to the same five seconds, so the
  two raced, and when the timeout won the stream ended. The scripted model
  answers in milliseconds, so no test ever had a five-second gap.
- **Fix:** the read timeout is a setting (fifteen seconds) and must be longer
  than the wait. A failed read no longer ends the stream. Two tests cover it:
  a quiet gap, and a Redis connection cut mid-wait. The first would have
  caught the old bug only some of the time; the second is the reliable one.
- **Lesson:** set a wait and the timeout around it together. A reconnect with
  no network problem is a bug, even when recovery hides it.

## 2. One model called the identify tool until its turn was stopped

- **Seen:** `gpt-6.2-sol` failed eleven of twelve conversations on its first
  run. It called `identify_customer` twelve times in one turn. The other five
  models were fine.
- **Cause:** the instructions ended with a line saying whether the customer
  was identified, filled in when the turn started. In the turn where
  identification happened, it still said "not identified" after the tool had
  said "identified". This model obeyed the line. The fault was ours: two
  statements that disagreed.
- **Fix:** the line was removed. The agent learns who the customer is from
  the tool's result and can call `get_customer`. Re-run, the model completed
  all twelve with 68 model calls, down from 173. The transcript of the
  failing run is kept
  ([gpt-6.2-sol-first-run.md](model-runs/transcripts/gpt-6.2-sol-first-run.md)).
  All six models were run again on 10 December with the line gone
  ([results](model-runs/README.md)).
- **Lesson:** state that can change during a turn must not sit in text fixed
  for the turn. Passing on one provider's models says little about another's.

## 3. A missing API key was reported as a successful start

- **Seen:** with a real model set and no key, `make up` reported success. The
  first message got a 500 from the API and the client printed a traceback.
- **Cause:** the worker exits at startup without a key, but it had no health
  check, so Docker Compose counted it as started. On a new database it had
  not yet created the DBOS tables the API writes to.
- **Fix:** the worker has a health check, so `make up` fails and prints the
  worker's error. The client prints one line when the API stops responding.
  A wrong key cannot be caught at startup; the failed turn now points to
  `.env` and the worker's log. Checked by hand, not by an automated test.
- **Lesson:** "started" is not "ready". Try the setup on a clean machine,
  with the mistakes a new user would make.

## 4. A provider that stopped answering held a turn open for minutes

- **Seen:** in the six-model runs one provider stopped answering in the
  middle of a model call, several times. The turn stayed `running` for
  minutes and the conversation's next message waited behind it. Nothing was
  charged or written wrongly.
- **Cause:** two limits that did not limit. The turn's time limit was checked
  only between model calls, so a call that never returned was never measured
  against it. The model timeout was passed to the provider's client, which
  applies it to the wait for each piece of an answer, not to the whole call,
  and then retries twice on its own before the step's retries begin.
- **Fix (23 December 2026):** both limits are now enforced on every wait for
  the model, in the
  place that already ends such a wait on an interrupt. An attempt that
  exceeds its limit fails and the step retries it; the client's own retries
  are off. When the turn's time is up the call is ended and the turn is
  `stopped`, keeping what the customer was shown. Three tests cover it: a
  model that never answers, an attempt that stalls once, and time running out
  mid-reply.
- **Lesson:** a timeout handed to a library is that library's meaning of the
  word. Check what it covers, and test the limit with something that
  actually hangs.
