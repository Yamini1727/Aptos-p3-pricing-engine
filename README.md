# Aptos P3: promotion pricing engine

Prices a cart against a set of promotion rules and returns the **cheapest valid combination** with an explanation
trace. Six rule types: percent off, fixed off, buy-X-get-Y (cheapest free), bundle price, spend-threshold order
discount, and customer-gated offers (Nth visit in the month, once per 30 days). Each unit is used by at most one rule.
Exclusivity groups and priorities apply. Rule sets are versioned and published atomically, quotes can be replayed
exactly, and once-per-30-days offers stay safe when two replicas race.

- Design: [docs/design.md](docs/design.md) · component diagram: [docs/diagram.md](docs/diagram.md)
- Latest evidence run: [docs/results.md](docs/results.md) (every Definition-of-Done line PASS)

## Quick start
Needs Docker (Compose v2). Python (tested with 3.14) only for tests and harness.
```bash
docker compose up --build          # postgres:16 + api1 (:8001) + api2 (:8002)
curl localhost:8001/health         # {"status":"ok","replica":"api1","active_version":null}
harness/demo.sh                    # second terminal: worked examples a, d/e, f, g on both replicas (~5 s, needs jq)
```

## Run the tests
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                                              # ~20 s; integration tests skip if the stack is down
HYPOTHESIS_PROFILE=thorough .venv/bin/pytest tests/property   # 20,000 random carts: engine vs brute-force oracle
```
| Folder | What it proves |
|---|---|
| `tests/unit` | each rule type, condition, reject reason, validation error, the node-budget safety valve |
| `tests/golden` | 40 hand-computed carts (5 spec worked examples + 35 more, 8 of them greedy-wrong). Each file has a one-line "why" |
| `tests/property` | engine == brute-force oracle (`tests/oracle.py`, written separately); spread properties; money invariants on spec-size carts |
| `tests/integration` | worked examples f and g end to end, 200 concurrent claims × 5 runs, order lifecycle, returns, simulation |

## Run the harness (load, chaos, invariants, scorecard)
```bash
harness/run_all.sh        # ~3 min: fresh stack, all tests, regret, steady + chaos load, invariants -> docs/results.md
```
- `harness/load.py`: **open-loop** load. Request *i* is sent at `start + i/rate` whatever the server does, and
  its latency is measured from that scheduled time, so a slow server can't hide its delay. Optional events:
  publish a new version mid-load, kill and restart api1. Afterwards it replays 200 random quotes.
- `harness/invariants.py`: reads Postgres and checks every quote (money adds up, units used once, exclusivity, trace
  hash, offline replay, no truncated search), every order and return, and the once-per-30-days limit.
- `harness/regret.py`: how much a greedy pricer would overcharge on 2,000 realistic carts.
- `harness/bench_engine.py`: engine-only timing (no HTTP, no DB).
- `harness/catalog.py`: the data generator (5,000 SKUs, 50 categories, 500 rules, 30-line carts; assumptions are
  in its docstring).

## API
| Method | Path | Does |
|---|---|---|
| POST | `/rulesets` | validate + store a rule set (new immutable version) |
| POST | `/rulesets/{v}/publish` | make `v` live (one UPDATE; other replica follows within ~1 s) |
| GET | `/rulesets/active` | live version + rules |
| POST | `/simulations` | reprice recent real quotes under a **draft** rule set vs the live one (nothing stored) |
| POST | `/quotes` | price a cart (optional `customer_id`); stored for replay |
| GET | `/quotes/{id}` · `/quotes/{id}/replay` | stored quote · reprice with its own version, customer snapshot and time |
| POST | `/orders` | order a quote: reserves once-per-30-days offers; reprices without any offer another order won |
| POST | `/orders/{id}/confirm` · `/cancel` | redeem offers for 30 days · release them |
| POST | `/orders/{id}/returns` | refund what was actually paid for the returned units |
| GET | `/orders/{id}` · `/health` | order with lines · replica name and live version |

```bash
curl -s -XPOST localhost:8001/rulesets -H 'content-type: application/json' -d '{"rules":[
  {"id":"Y","benefit":{"type":"percent_off","bp":4000,"match":{"skus":["shirt"]}}}]}'      # -> {"version":1,...}
curl -s -XPOST localhost:8001/rulesets/1/publish
curl -s -XPOST localhost:8002/quotes -H 'content-type: application/json' -d '{"customer_id":"c1",
  "cart":{"lines":[{"sku":"shirt","category":"apparel","unit_price":2000,"qty":2}]}}'
curl -s localhost:8001/quotes/<quote_id>/replay
curl -s -XPOST localhost:8001/orders -H 'content-type: application/json' -d '{"quote_id":"<quote_id>"}'
curl -s -XPOST localhost:8001/orders/<order_id>/confirm
curl -s -XPOST localhost:8001/orders/<order_id>/returns -H 'content-type: application/json' -d '{"sku":"shirt","qty":1}'
```
Rule format (all money in minor units, percentages in basis points: `4000` = 40%):
```json
{"id": "X", "priority": 0, "exclusivity_group": "G",
 "benefit": {"type": "buy_x_get_y", "buy": {"match": {"skus": ["shirt"]}, "qty": 2},
             "get": {"match": {"categories": ["caps"]}, "qty": 1}},
 "conditions": {"min_subtotal": 5000, "once_per_30_days": true, "nth_visit_in_month": 3,
                "active_from": "2026-12-01T00:00:00+05:30", "active_to": "2027-01-01T00:00:00+05:30"}}
```
Benefit types: `percent_off {bp, match}`, `fixed_off {amount, match}`, `buy_x_get_y {buy, get}`,
`bundle_price {items: [{match, qty}], price}`, `order_percent_off {bp}`, `order_fixed_off {amount}`.

## Design summary
- **Engine** (`app/engine/`, pure: no I/O, no clock, integers only). A rule set is validated and indexed by SKU and
  category once, at publish time. Pricing uses branch-and-bound:
  1. units of a SKU are interchangeable, so the search works on counts per SKU;
  2. buy-X-get-Y and bundles become "patterns" (one application = units taken per SKU + saving);
  3. a depth-first search adds pattern applications; at every node, each remaining unit takes its best % / fixed
     rule, then the best order discount is added;
  4. a branch is cut when even the most each remaining unit could still save can't beat the best total so far;
  5. exclusivity is branched lazily: solve ignoring it; only if the answer uses two rules of one group, split on
     that group.

  A node budget (200k) is the safety valve. If it is ever hit, the result is flagged `search_truncated`. It is never
  hit on the benchmark or in any stored quote.
- **Versions**: immutable `rule_sets` and a one-row `active_version` that a publish flips with one UPDATE. Each
  replica polls every 1 s, compiles the new version off the request path, then swaps one reference. A quote reads
  it once, so it can never mix versions.
- **Once per 30 days across replicas**: one statement, `INSERT … ON CONFLICT (customer, rule) DO UPDATE … WHERE
  the old claim expired RETURNING`. Postgres locks that one row, so two replicas can't both win.
- **Replay**: a quote stores its cart, customer snapshot, `now` and version, so replay reprices exactly the same
  (checked by `trace_hash`).

## Definition of Done → evidence
| DoD item | Evidence (test or command) | Result |
|---|---|---|
| L1 all rule types, item-level use, exclusivity | `tests/unit/test_engine.py`; goldens p01–p21, g01–g06 | PASS |
| L1 correct on the 40-cart golden pack | `pytest tests/golden` (and oracle agrees on all 34 without customer/time conditions) | 40/40 |
| L1 explanation trace | `test_h_trace_exact_shape` (spec example h, exact JSON); reason code in every golden | PASS |
| L1 deterministic: same total → same combination | `test_c_same_result_1000_runs_any_input_order` (1000 runs, rule order shuffled) | 1 hash |
| L2 versioned rule sets, atomic publish + replay | `test_f_replay_…`; `run_all.sh` steady run: publish mid-load + 200 replays | 200/200 |
| L2 customer limits safe across replicas | `test_g_…`; `test_200_concurrent_claims_exactly_one_winner` ×5 | 1 winner each run |
| L2 p95 < 50 ms at target load (200 req/s, 30 lines, 500 rules) | `run_all.sh` → [docs/results.md](docs/results.md) | p95 ≈ 7 ms |
| L3 property tests for the exact-sum spread | `tests/property/test_spread.py` | PASS |
| L3 rule simulation | `POST /simulations`; `test_simulation_compares_a_draft_with_the_live_rules` | PASS |
| Invariants under concurrency and chaos | `run_all.sh`: invariants after steady + kill-api1 runs | 13/13 |
| Tests that try to break the design | Hypothesis vs oracle (20k); mutation checks; greedy foil; chaos kill | PASS |

## Assumptions
- **Money**: integer minor units; percentages in basis points; percent savings round half up, per unit.
- **Cart**: one line per SKU. Repeated lines with the same price and category are merged; a different price → 422.
- **One rule per unit.** Stackable discounts are not supported.
- **Buy X get Y**: "cheapest free". A free unit may not cost more than any bought unit in that application. It
  applies as many times as the cart allows.
- **Bundle**: its saving is split over its units by price (largest remainder), so returns refund correctly.
- **Spend thresholds** are checked on the subtotal **before** item discounts. This keeps the search exact (the order
  discount never changes which item combination is best).
- **Order discounts**: at most one per order (the best one). A percent applies to the total after item discounts. A
  rule is only "applied" if it saves more than 0.
- **Exclusivity group**: at most one of its rules is applied anywhere in the cart (item- and order-level).
- **Ties** (same total): more item-level discount wins, then for each unit in cart order the higher-priority rule
  (then lower id), then the order rule.
- **Trace**: lists the rules that touch the cart (index hits + order rules), with one reason each: `worse_total`,
  `exclusive_with:<id>`, `no_matching_units`, `threshold_not_met`, `visit_condition_not_met`, `limit_already_used`,
  `customer_state_unavailable`, `not_active`.
- **Nth visit** = this order would be the customer's Nth confirmed order in the calendar month (IST).
  **Once per 30 days** = rolling 30 × 24 h from confirmation. The offer is held for 15 min while the order is
  RESERVED; an abandoned hold simply expires.
- **Customer state** is read with a 20 ms timeout. If it is slow, down or the customer is anonymous, customer-gated
  rules are skipped (`customer_state_unavailable`) and the quote still returns.
- **Returns** refund what was paid for the units (`amount − discount` of the line, item + order share). Partial returns
  use cumulative rounding, so a line returned in any number of steps refunds exactly its paid amount.
- **Golden pack**: none was attached to the brief, so the 40 carts are ours. Another pack can be run by dropping JSON
  files in the same format into `tests/golden/pack/` (`ruleset`, `cart`, `customer`, `now`, `expected`).

## Known limits
- **No load balancer.** The load client plays one: it fails over to the other replica on a connection error, and
  for quotes (safe to repeat) also on a 2 s timeout. While api1 restarts, a handful of quotes take ~2 s (see
  results).
- **Every quote writes a row** (that's what makes replay possible), so if Postgres is down, quotes fail.
- **"Nth visit"** is checked at quote time, not re-checked when the order is placed: two concurrent orders could both
  count as the 3rd visit.
- **Once-per-30-days is keyed by rule id**, so a rule must keep its id across versions.
- **Publish lag**: a replica may serve the previous version for up to ~1 s after a publish (poll interval; measured
  0.6 s under load).
- **Stackable rules are not supported**, and the trace omits rules that don't touch the cart.
- **Exponential worst case**: the search can blow up on adversarial rule sets (many overlapping multi-unit rules in
  big groups). The node budget bounds the time, but the answer is then best-found, not proven best (flagged).

## What I'd do with another week
- Put nginx/HAProxy with health checks in front of the replicas (removes the ~2 s failover tail) and add a
  `/ready` endpoint.
- Re-check "Nth visit" at order time under a per-customer lock; add stackable rules as a second pass.
- Split the cart into independent parts (rules/SKUs that share nothing) before searching, for adversarial rule sets.
- Metrics: truncation counter, claim conflicts, publish lag, engine time histogram; structured logs with quote ids.
- Rule-set workflow: diff between versions, approval before publish, simulation over a chosen date range.
- Stateful property tests against the API (Hypothesis state machine: quote/order/confirm/cancel/return in any
  order, with invariants after each step).
- Keep quoting when Postgres is down (write quotes to a local queue, replay later), with the trade-offs written up.
