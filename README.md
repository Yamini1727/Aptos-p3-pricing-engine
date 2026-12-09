# Aptos P3: promotion pricing engine

Prices a cart against a set of promotion rules and returns the **cheapest valid combination** with an explanation
trace. Six rule types: percent off, fixed off, buy-X-get-Y (cheapest free), bundle price, spend-threshold order
discount, and customer-gated offers (Nth visit in the month, once per 30 days). Each unit gets at most one main rule;
stackable rules add on top. Exclusivity groups and priorities apply. Rule sets are versioned and published atomically, quotes can be replayed
exactly, and once-per-30-days offers stay safe when two replicas race.

- Design: [docs/design.md](docs/design.md) · component diagram: [docs/diagram.md](docs/diagram.md)
- Latest evidence run: [docs/results.md](docs/results.md) (every Definition-of-Done line PASS)

## Quick start
Needs Docker (Compose v2). Python 3.12+ only for tests and harness (tests run on 3.12 and 3.14).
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
| `tests/golden` | 45 hand-computed carts (5 spec worked examples + 40 more: 8 greedy-wrong, 5 stackable). Each file has a one-line "why" |
| `tests/property` | engine == brute-force oracle (`tests/oracle.py`, written separately), including conditions, customer state, time windows and stackables; spread properties; money invariants on spec-size carts |
| `tests/integration` | worked examples f and g end to end, 200 concurrent claims × 5 runs, order lifecycle, returns, simulation, bad input (4xx battery + fuzzing: never a 5xx) |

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
### Errors
Every bad request gets a 4xx with a `detail` that says what is wrong; none gets a 5xx (fuzz-tested).
| Status | When |
|---|---|
| 422 | invalid body or path: wrong types, out of range, unknown rule type, NUL in text, NaN/Infinity, over a limit |
| 404 | unknown rule-set version, quote or order |
| 409 | wrong state: order already confirmed/cancelled, return more than bought, second order for one quote |
| 503 | no rule set published yet, or the database is unavailable (retry) |

Limits: 200 lines and 500 units per cart; money up to 10⁹ minor units per value; ids, SKUs, categories and groups up to
200 characters; 5,000 rules per set; buy/get/bundle quantities up to 5; up to 4 bundle items.

## Rule examples
All money is in minor units (`2000` = 20.00); percentages are basis points (`4000` = 40%). A `match` takes `skus`,
`categories` or both. Optional on every rule: `priority` (default 0, higher wins ties), `exclusivity_group` (at most
one rule of a group applies), `conditions` (below). Every block here is compiled by `tests/unit/test_readme.py`.

Percent off (a SKU or a whole category):
```json
{"id": "SHIRTS40", "benefit": {"type": "percent_off", "bp": 4000, "match": {"skus": ["shirt"]}}}
```
Fixed amount off each matching unit (never below 0):
```json
{"id": "MUG1", "benefit": {"type": "fixed_off", "amount": 100, "match": {"categories": ["home"]}}}
```
Buy X get Y, cheapest free (here: buy 2 shirts, get a cap free; repeats as often as the cart allows):
```json
{"id": "B2G1", "benefit": {"type": "buy_x_get_y", "buy": {"match": {"skus": ["shirt"]}, "qty": 2},
                           "get": {"match": {"skus": ["cap"]}, "qty": 1}}}
```
Bundle price (shirt + jeans together for 35.00):
```json
{"id": "OUTFIT", "benefit": {"type": "bundle_price", "price": 3500,
                             "items": [{"match": {"skus": ["shirt"]}, "qty": 1}, {"match": {"skus": ["jeans"]}, "qty": 1}]}}
```
Spend threshold: order-level discount when the subtotal (before item discounts) is at least 50.00:
```json
{"id": "SPEND50", "benefit": {"type": "order_fixed_off", "amount": 700}, "conditions": {"min_subtotal": 5000}}
```
```json
{"id": "ORDER10", "benefit": {"type": "order_percent_off", "bp": 1000}, "conditions": {"min_subtotal": 10000}}
```
Nth visit in the month (this order is the customer's 3rd confirmed order this calendar month, IST):
```json
{"id": "VISIT3", "benefit": {"type": "percent_off", "bp": 2000, "match": {"categories": ["apparel"]}},
 "conditions": {"nth_visit_in_month": 3}}
```
Once per 30 days per customer (safe across replicas):
```json
{"id": "WELCOME", "benefit": {"type": "percent_off", "bp": 3000, "match": {"skus": ["shirt"]}},
 "conditions": {"once_per_30_days": true}}
```
Stackable: applies on top of a unit's main rule, on the price left (only `percent_off` / `fixed_off`, no group):
```json
{"id": "LOYALTY5", "stackable": true, "benefit": {"type": "percent_off", "bp": 500, "match": {"categories": ["apparel"]}}}
```
Time window and exclusivity (only one rule of group `WEEKEND` applies; active Sat 00:00 to Mon 00:00 IST):
```json
{"id": "WKND15", "priority": 2, "exclusivity_group": "WEEKEND",
 "benefit": {"type": "percent_off", "bp": 1500, "match": {"categories": ["shoes"]}},
 "conditions": {"active_from": "2026-12-12T00:00:00+05:30", "active_to": "2026-12-14T00:00:00+05:30"}}
```

## Mock services
P3 has no external services to mock. Customer state (confirmed visits this month, offers held or used) lives in this
service's own Postgres, and rule sets are published through its own API. The harness instead provides the data
generator (`harness/catalog.py`), the load and chaos driver, the invariant checker and the greedy baseline.

## Design summary
- **Engine** (`app/engine/`, pure: no I/O, no clock, integers only). A rule set is validated and indexed by SKU and
  category once, at publish time. Pricing uses branch-and-bound:
  1. units of a SKU are interchangeable, so the search works on counts per SKU;
  2. buy-X-get-Y and bundles become "patterns" (one application = units taken per SKU + saving);
  3. a depth-first search adds pattern applications; at every node, each remaining unit takes its best % / fixed
     rule, then the best order discount is added;
  4. a branch is cut when even the most each remaining unit could still save can't beat the best total so far;
  5. exclusivity is branched lazily: solve ignoring it; only if the answer uses two rules of one group, split on
     that group;
  6. stackable rules then apply to each unit's remaining price. Leaves compute this exactly, and the bound allows for
     the most stackables could save, so the result is still the true cheapest.

  Two budgets are the safety valve: 200k search nodes, and 50k ways to fill one multi-unit rule. If either is hit,
  the result is a valid price flagged `search_truncated`. Neither is hit on the benchmark or in any stored quote.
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
| L1 correct on the 40-cart golden pack (+5 stackable) | `pytest tests/golden` (the oracle agrees on all 45) | 45/45 |
| L1 explanation trace | `test_h_trace_exact_shape` (spec example h, exact JSON); reason code in every golden | PASS |
| L1 deterministic: same total → same combination | `test_c_same_result_1000_runs_any_input_order` (1000 runs, rule order shuffled) | 1 hash |
| L2 versioned rule sets, atomic publish + replay | `test_f_replay_…`; `run_all.sh` steady run: publish mid-load + 200 replays | 200/200 |
| L2 customer limits safe across replicas | `test_g_…`; `test_200_concurrent_claims_exactly_one_winner` ×5 | 1 winner each run |
| L2 p95 < 50 ms at target load (200 req/s, 30 lines, 500 rules) | `run_all.sh` → [docs/results.md](docs/results.md) | p95 ≈ 7 ms |
| L3 property tests for the exact-sum spread | `tests/property/test_spread.py` | PASS |
| L3 rule simulation | `POST /simulations`; `test_simulation_compares_a_draft_with_the_live_rules` | PASS |
| Invariants under concurrency and chaos | `run_all.sh`: invariants after steady + kill-api1 runs | 13/13 |
| Tests that try to break the design | Hypothesis vs oracle (20k); mutation checks; greedy foil; chaos kill | PASS |
| Bad input never causes a 5xx | `tests/integration/test_bad_input.py`: 47-case battery + 450 fuzzed bodies | PASS |

## Assumptions
- **Money**: integer minor units; percentages in basis points; percent savings round half up, per unit.
- **Cart**: one line per SKU. Repeated lines with the same price and category are merged; a different price → 422.
- **One main rule per unit**, plus stackable rules: every matching stackable rule applies to the price left after
  the unit's main rule, one after another in priority order (then id). Stackable rules can only be percent or fixed
  off and can't be in an exclusivity group. Order-level discounts come after them.
- **Buy X get Y**: "cheapest free". A free unit may not cost more than any bought unit in that application. It
  applies as many times as the cart allows.
- **Bundle**: its saving is split over its units by price (largest remainder), so returns refund correctly.
- **Spend thresholds** are checked on the subtotal **before** item discounts. This keeps the search exact (the order
  discount never changes which item combination is best).
- **Order discounts**: at most one per order (the best one). A percent applies to the total after item discounts. A
  rule is only "applied" if it saves more than 0.
- **Exclusivity group**: at most one of its rules is applied anywhere in the cart (item- and order-level).
- **Ties** (same total): more item-level discount wins, then more discount from main (non-stackable) rules, then for
  each unit in cart order the higher-priority rule (then lower id), then the order rule.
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
- **Golden pack**: none was attached to the brief, so the 45 carts are ours. Another pack can be run by dropping JSON
  files in the same format into `tests/golden/pack/` (`ruleset`, `cart`, `customer`, `now`, `expected`).

## Known limits
- **No load balancer, so a failover tail.** The load client plays the balancer: it fails over to the other replica on
  a connection error, and for quotes (safe to repeat) also on a 2 s timeout. When api1 is killed, quotes already
  sent to it over kept-alive connections get no answer and no reset, so they wait for that 2 s timeout before
  failing over: 5–8 of 12,000 quotes in the chaos run take ~2 s (all answered, none lost). A real load balancer with
  health checks would take api1 out at once.
- **A small latency tail under steady load: 1 to 16 of 12,000 quotes (up to 0.13%) over 50 ms across runs, max
  ~105 ms; p99 ~11 ms.**
  About half of it exists without any publish (a 20 s A/B run: 3 of 4,000 without a publish, 6 of 4,000 with one).
  The load generator, 4 API workers and Postgres share one laptop, and I haven't proven whether CPU scheduling or
  Python garbage collection causes those pauses. A publish adds a few more: every worker compiles the new 500-rule
  version in its poll thread, which shares Python's interpreter lock with requests. Next step: compile in a
  separate process, and measure on separate machines.
- **Every quote writes a row** (that's what makes replay possible), so if Postgres is down, quotes fail.
- **"Nth visit"** is checked at quote time, not re-checked when the order is placed: two concurrent orders could both
  count as the 3rd visit.
- **Once-per-30-days is keyed by rule id**, so a rule must keep its id across versions.
- **Publish lag**: a replica may serve the previous version for up to ~1 s after a publish (poll interval; measured
  0.6 s under load).
- **The trace omits rules that don't touch the cart** (they would swamp it with 500 rules).
- **Exponential worst case**: the search can blow up on adversarial rule sets (many overlapping multi-unit rules in
  big groups, or buy 5 get 5 on a big category). The budgets bound the time, but the answer is then best-found, not
  proven best (flagged `search_truncated`).

## What I'd do with another week
- Put nginx/HAProxy with health checks in front of the replicas (removes the ~2 s failover tail) and add a
  `/ready` endpoint.
- Re-check "Nth visit" at order time under a per-customer lock.
- Split the cart into independent parts (rules/SKUs that share nothing) before searching, for adversarial rule sets.
- Metrics: truncation counter, claim conflicts, publish lag, engine time histogram; structured logs with quote ids.
- Rule-set workflow: diff between versions, approval before publish, simulation over a chosen date range.
- Stateful property tests against the API (Hypothesis state machine: quote/order/confirm/cancel/return in any
  order, with invariants after each step).
- Keep quoting when Postgres is down (write quotes to a local queue, replay later), with the trade-offs written up.
