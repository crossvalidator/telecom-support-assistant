-- Every table in the platform database. Each statement is safe to run again.

CREATE EXTENSION IF NOT EXISTS vector;

-- ------------------------------------------------------------------ telecom
-- The provider's own records, imported from data/db.toml. In production these
-- would live in the customer and billing systems, behind their own services.
CREATE SCHEMA IF NOT EXISTS telecom;

CREATE TABLE IF NOT EXISTS telecom.plans (
    plan_id                     text PRIMARY KEY,
    name                        text NOT NULL,
    data_limit_gb               numeric(8,2) NOT NULL,
    price_per_month             numeric(10,2) NOT NULL,
    data_refueling_price_per_gb numeric(10,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS telecom.devices (
    device_id               text PRIMARY KEY,
    device_type             text NOT NULL,
    model                   text NOT NULL,
    imei                    text,
    is_esim_capable         boolean NOT NULL,
    activated               boolean NOT NULL,
    activation_date         timestamp,
    last_esim_transfer_date timestamp
);

CREATE TABLE IF NOT EXISTS telecom.customers (
    customer_id                    text PRIMARY KEY,
    full_name                      text NOT NULL,
    date_of_birth                  date NOT NULL,
    email                          text NOT NULL,
    phone_number                   text NOT NULL,
    account_status                 text NOT NULL CHECK (account_status IN ('Active', 'Suspended', 'Pending Verification', 'Closed')),
    created_at                     timestamp NOT NULL,
    last_extension_date            date,
    goodwill_credit_used_this_year numeric(10,2) NOT NULL DEFAULT 0,
    street                         text,
    city                           text,
    state                          text,
    zip_code                       text
);

CREATE TABLE IF NOT EXISTS telecom.payment_methods (
    payment_method_id     text PRIMARY KEY,
    customer_id           text NOT NULL REFERENCES telecom.customers,
    method_type           text NOT NULL,
    account_number_last_4 text NOT NULL,
    expiration_date       text NOT NULL  -- MM/YYYY, as in the source data
);

CREATE TABLE IF NOT EXISTS telecom.lines (
    line_id                   text PRIMARY KEY,
    customer_id               text NOT NULL REFERENCES telecom.customers,
    phone_number              text NOT NULL UNIQUE,
    status                    text NOT NULL CHECK (status IN ('Active', 'Suspended', 'Pending Activation', 'Closed')),
    plan_id                   text NOT NULL REFERENCES telecom.plans,
    device_id                 text REFERENCES telecom.devices,
    data_used_gb              numeric(8,2) NOT NULL,
    data_refueling_gb         numeric(8,2) NOT NULL,
    roaming_enabled           boolean NOT NULL,
    contract_end_date         date,
    last_plan_change_date     date,
    last_sim_replacement_date date,
    suspension_start_date     date
);

CREATE TABLE IF NOT EXISTS telecom.bills (
    bill_id      text PRIMARY KEY,
    customer_id  text NOT NULL REFERENCES telecom.customers,
    period_start date NOT NULL,
    period_end   date NOT NULL,
    issue_date   date NOT NULL,
    total_due    numeric(10,2) NOT NULL,
    due_date     date NOT NULL,
    status       text NOT NULL CHECK (status IN ('Draft', 'Issued', 'Paid', 'Overdue', 'Awaiting Payment', 'Disputed'))
);

CREATE TABLE IF NOT EXISTS telecom.bill_items (
    bill_id     text NOT NULL REFERENCES telecom.bills,
    position    integer NOT NULL,
    description text NOT NULL,
    amount      numeric(10,2) NOT NULL,
    date        date NOT NULL,
    item_type   text NOT NULL,
    PRIMARY KEY (bill_id, position)
);

-- ------------------------------------------------------------------ support
-- What the assistant itself records.
CREATE SCHEMA IF NOT EXISTS support;

CREATE TABLE IF NOT EXISTS support.conversations (
    conversation_id   uuid PRIMARY KEY,
    -- Null until the customer has been identified. Set once, by code, never changed.
    customer_id       text REFERENCES telecom.customers,
    identify_failures integer NOT NULL DEFAULT 0,
    created_at        timestamptz NOT NULL DEFAULT now()
);

-- One row per piece of work the agent does. turn_id is also the DBOS workflow ID.
CREATE TABLE IF NOT EXISTS support.turns (
    turn_id         uuid PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES support.conversations,
    origin          text NOT NULL CHECK (origin IN ('customer', 'system')),
    idempotency_key text NOT NULL,
    request_hash    text NOT NULL,
    text            text NOT NULL,
    status          text NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'running', 'completed', 'stopped', 'cancelled', 'failed')),
    reason          text,
    reply           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    -- The same message posted twice is one turn.
    UNIQUE (conversation_id, idempotency_key)
);

-- Added after the first version of this table. This file has no migration tool, so new columns are added like this.
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS model text;
-- Model calls, tool calls and tokens the turn used. What a cost comparison between models reads.
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS usage jsonb;
-- The sections the reply links to: chunk ID, heading, URL, lines.
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS reply_references jsonb;
-- Set when the customer asks the turn to stop. The running turn reads it; it is the cancel signal.
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS cancel_requested_at timestamptz;

-- The model's view of the conversation: the messages each finished turn added.
CREATE TABLE IF NOT EXISTS support.messages (
    turn_id         uuid PRIMARY KEY REFERENCES support.turns,
    conversation_id uuid NOT NULL REFERENCES support.conversations,
    messages        jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON support.messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS support.payment_requests (
    request_id         uuid PRIMARY KEY,
    customer_id        text NOT NULL REFERENCES telecom.customers,
    bill_id            text NOT NULL REFERENCES telecom.bills,
    conversation_id    uuid REFERENCES support.conversations,
    amount_cents       integer NOT NULL CHECK (amount_cents > 0),
    status             text NOT NULL
                       CHECK (status IN ('awaiting_approval', 'approved', 'charging', 'paid',
                                         'declined', 'expired', 'failed', 'needs_attention')),
    payment_method_id  text REFERENCES telecom.payment_methods,
    provider_charge_id text,
    reason             text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    expires_at         timestamptz NOT NULL
);
-- The policy's rule, held by the database: a customer has at most one request that is still open.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_request_per_customer ON support.payment_requests (customer_id)
    WHERE status IN ('awaiting_approval', 'approved', 'charging', 'needs_attention');

-- Append-only: every change of a request's state, with who caused it.
CREATE TABLE IF NOT EXISTS support.payment_request_events (
    event_id    bigserial PRIMARY KEY,
    request_id  uuid NOT NULL REFERENCES support.payment_requests,
    from_status text,
    to_status   text NOT NULL,
    actor       text NOT NULL,
    workflow_id text,
    detail      jsonb NOT NULL DEFAULT '{}',
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS payment_request_events_by_request ON support.payment_request_events (request_id, event_id);

CREATE TABLE IF NOT EXISTS support.handoffs (
    handoff_id      uuid PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES support.conversations,
    turn_id         uuid REFERENCES support.turns,
    customer_id     text REFERENCES telecom.customers,
    reason          text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS turns_by_conversation ON support.turns (conversation_id, created_at);

-- A long conversation is not sent to the model whole. Old tool results are sent as short markers (elision), and
-- once it is very long its older turns are sent as one summary (compaction). The saved messages are never changed.
-- These two tables record what is sent differently, and both are only added to.
--
-- One row each time something was decided about a conversation's size:
--   elision:    the start of a turn found the conversation over its size limit, whatever was decided then;
--   compaction: a job that was to summarise the older turns ended, with a summary or without one.
CREATE TABLE IF NOT EXISTS support.context_decisions (
    -- Derived from the turn's ID and the kind, so a step that runs twice writes one row. A compaction's is also
    -- the ID of the job that wrote the summary.
    decision_id       uuid PRIMARY KEY,
    conversation_id   uuid NOT NULL REFERENCES support.conversations,
    -- 1 for the conversation's first decision, 2 for its second, and so on, whatever their kind.
    number            integer NOT NULL CHECK (number > 0),
    -- elision: the turn whose start made the decision; the model saw its effect from this turn on.
    -- compaction: the turn whose end asked for the summary. Which turns were sent it is on their own rows.
    turn_id           uuid NOT NULL REFERENCES support.turns,
    -- The provider's count of the conversation's size, in tokens.
    tokens_at_trigger integer NOT NULL,
    outcome           text NOT NULL,
    -- elision: an estimate, 0 when nothing was replaced. compaction: not estimated.
    tokens_freed      integer,
    -- The limits and settings the decision was taken with.
    settings          jsonb NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    kind              text NOT NULL DEFAULT 'elision' CHECK (kind IN ('elision', 'compaction')),
    -- Why a compaction failed. Null for every other outcome.
    reason            text,
    UNIQUE (conversation_id, number),
    CONSTRAINT context_decisions_outcome_known
        CHECK (outcome IN ('elided', 'not_worthwhile', 'nothing_to_remove', 'compacted', 'failed'))
);

-- One row per tool result that is sent as a marker, and one per summary.
CREATE TABLE IF NOT EXISTS support.context_replacements (
    -- Derived from the decision and the target.
    replacement_id      uuid PRIMARY KEY,
    decision_id         uuid NOT NULL REFERENCES support.context_decisions,
    conversation_id     uuid NOT NULL REFERENCES support.conversations,
    -- 'elision': a tool result sent as a marker. 'compaction': every turn up to one turn, sent as a summary.
    kind                text NOT NULL,
    -- elision: the turn of the result that is replaced. compaction: the last turn the summary covers.
    target_turn_id      uuid NOT NULL REFERENCES support.turns,
    -- The result that is replaced: a tool call ID is only known to be unique within its turn. Null for a summary.
    target_tool_call_id text,
    tool                text,
    -- elision: the exact marker the model is given. Saved, so a later change to a tool's rule does not change it.
    -- compaction: the summary, in the agent's schema.
    replaced_with       jsonb NOT NULL,
    -- The version of the tool's rule, or of the summary's schema.
    rule_version        integer NOT NULL,
    characters_before   integer NOT NULL,
    characters_after    integer NOT NULL,
    -- A result is replaced once.
    UNIQUE (conversation_id, target_turn_id, target_tool_call_id)
);

-- A database made before compaction has the tables in their first shape. This file has no migration tool, so each
-- change is written to be safe to run again.
ALTER TABLE support.context_decisions ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'elision' CHECK (kind IN ('elision', 'compaction'));
ALTER TABLE support.context_decisions ADD COLUMN IF NOT EXISTS reason text;
ALTER TABLE support.context_decisions ALTER COLUMN tokens_freed DROP NOT NULL;
-- One turn may take an elision decision at its start and ask for a summary at its end.
ALTER TABLE support.context_decisions DROP CONSTRAINT IF EXISTS context_decisions_turn_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS context_decisions_one_of_a_kind_per_turn ON support.context_decisions (turn_id, kind);
ALTER TABLE support.context_decisions DROP CONSTRAINT IF EXISTS context_decisions_outcome_check;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'context_decisions_outcome_known') THEN
        ALTER TABLE support.context_decisions ADD CONSTRAINT context_decisions_outcome_known
            CHECK (outcome IN ('elided', 'not_worthwhile', 'nothing_to_remove', 'compacted', 'failed'));
    END IF;
END $$;
ALTER TABLE support.context_replacements ALTER COLUMN target_tool_call_id DROP NOT NULL;
ALTER TABLE support.context_replacements ALTER COLUMN tool DROP NOT NULL;
-- The summary a turn was sent in place of its older turns: the decision that wrote it. Null if it was sent none.
-- Set when the turn begins. A summary becomes ready in the background, so this cannot be worked out afterwards.
ALTER TABLE support.turns ADD COLUMN IF NOT EXISTS compaction_id uuid REFERENCES support.context_decisions;

CREATE TABLE IF NOT EXISTS support.documents (
    document_id  text PRIMARY KEY,
    title        text NOT NULL,
    source_url   text NOT NULL,
    content_hash text NOT NULL,
    ingested_at  timestamptz NOT NULL DEFAULT now()
);

-- array_to_string is not marked immutable in Postgres, and a generated column needs a function that is.
CREATE OR REPLACE FUNCTION immutable_array_to_string(text[], text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$ SELECT array_to_string($1, $2) $$;

CREATE TABLE IF NOT EXISTS support.doc_chunks (
    chunk_id        text PRIMARY KEY,
    document_id     text NOT NULL REFERENCES support.documents ON DELETE CASCADE,
    position        integer NOT NULL,
    heading_path    text[] NOT NULL,
    anchor          text NOT NULL,
    line_start      integer NOT NULL,
    line_end        integer NOT NULL,
    text            text NOT NULL,
    text_hash       text NOT NULL,
    embedding       vector(384),
    embedding_model text,
    -- Headings count for more than body text in full-text ranking.
    tsv             tsvector GENERATED ALWAYS AS (
                        setweight(to_tsvector('english', immutable_array_to_string(heading_path, ' ')), 'A')
                        || setweight(to_tsvector('english', text), 'B')
                    ) STORED
);
CREATE INDEX IF NOT EXISTS doc_chunks_tsv ON support.doc_chunks USING gin (tsv);
