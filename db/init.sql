-- Schema, created on first Postgres start (mounted into /docker-entrypoint-initdb.d).
-- Money is integer minor units (bigint). Times are timestamptz from the DB clock.

-- Immutable rule-set versions. A version is never edited, only published.
CREATE TABLE rule_sets (
    version    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc        jsonb       NOT NULL,
    checksum   text        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Exactly one row: which version is live. Publish = one UPDATE (atomic).
CREATE TABLE active_version (
    id           boolean PRIMARY KEY DEFAULT true CHECK (id),
    version      integer REFERENCES rule_sets (version),
    published_at timestamptz
);
INSERT INTO active_version (id) VALUES (true);

-- Everything needed to reprice a quote identically (replay).
CREATE TABLE quotes (
    id           uuid PRIMARY KEY,
    customer_id  text,
    cart         jsonb       NOT NULL,
    customer_ctx jsonb       NOT NULL,  -- snapshot used for pricing
    priced_at    timestamptz NOT NULL,  -- the `now` given to the engine
    version      integer     NOT NULL REFERENCES rule_sets (version),
    result       jsonb       NOT NULL,
    total        bigint      NOT NULL,
    trace_hash   text        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id           uuid PRIMARY KEY,
    quote_id     uuid        NOT NULL UNIQUE REFERENCES quotes (id),
    customer_id  text,
    status       text        NOT NULL CHECK (status IN ('RESERVED', 'CONFIRMED', 'CANCELLED')),
    version      integer     NOT NULL REFERENCES rule_sets (version),
    total        bigint      NOT NULL,
    result       jsonb       NOT NULL,
    claimed      text[]      NOT NULL DEFAULT '{}',  -- once-per-30-days rules this order holds
    created_at   timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz
);
-- "Nth visit in month" counts confirmed orders.
CREATE INDEX orders_visits ON orders (customer_id, confirmed_at) WHERE status = 'CONFIRMED';

CREATE TABLE order_lines (
    order_id     uuid   NOT NULL REFERENCES orders (id),
    line_no      int    NOT NULL,
    sku          text   NOT NULL,
    qty          int    NOT NULL,
    unit_price   bigint NOT NULL,
    amount       bigint NOT NULL,
    discount     bigint NOT NULL,
    paid         bigint NOT NULL,
    returned_qty int    NOT NULL DEFAULT 0,
    refunded     bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (order_id, line_no),
    UNIQUE (order_id, sku),
    CHECK (paid = amount - discount),
    CHECK (returned_qty BETWEEN 0 AND qty),
    CHECK (refunded BETWEEN 0 AND paid)
);

CREATE TABLE returns (
    id         uuid PRIMARY KEY,
    order_id   uuid        NOT NULL REFERENCES orders (id),
    line_no    int         NOT NULL,
    qty        int         NOT NULL CHECK (qty > 0),
    refund     bigint      NOT NULL CHECK (refund >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Once-per-30-days offers. One row per (customer, rule); the primary key makes
-- Postgres serialise concurrent claims of the same pair (row lock), across replicas.
CREATE TABLE offer_claims (
    customer_id  text        NOT NULL,
    rule_id      text        NOT NULL,
    status       text        NOT NULL CHECK (status IN ('RESERVED', 'REDEEMED')),
    hold_until   timestamptz,  -- RESERVED: hold expires (abandoned order)
    window_until timestamptz,  -- REDEEMED: offer usable again after this
    order_id     uuid        NOT NULL,
    PRIMARY KEY (customer_id, rule_id)
);
CREATE INDEX offer_claims_order ON offer_claims (order_id);
