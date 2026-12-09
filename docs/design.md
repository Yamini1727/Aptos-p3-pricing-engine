# Promotion and Pricing Engine: Design (P3)

## 1. The hard core
Before writing any engine code, I listed what I thought would really make or break this problem
- **Finding the best price is a search, not a greedy pick.** Each cart unit can be used by only one non-stackable rule, so taking the biggest saving first can block a better combination. With 2 shirts at $20 and a cap at $10, greedy picks "buy 2 shirts, get the cap free" and charges $40 while "40% off shirts" gives $34. To show how often this happens, I compared both on my harness carts. Best-first greedy overcharged **72.8%** of them (1.04% on average, 7.31% at worst). The engine I built  matched a brute-force checker on every generated cart.
- **Pricing must be fast and must not wait on the database.** So I compiled all rules in memory and keep the engine as pure code.
- **Quotes must be reproducible.** The same cart has to give the same total and explanation every time and an old quote has to replay exactly under its original rule version.
- **Money must add up to the cent,** even when an order discount is spread across lines for partial returns.
- **"Once per customer per 30 days" must hold across both servers,** yes, even when two branches redeem in the same second

The hardest part for me personally was keeping the search exact while staying far inside the 50 ms budget. My first version was exact but took up to 6.6s on bad carts. Section 5 explains how I fixed it. 

## 2. Assumptions I made
1. I stored money as whole minor units (cents/paise) and percentages as basis points (4000 = 40%), so there are no floating-point errors. I round half up, per unit.
2. A cart has one line per product (SKU). I merge duplicate lines if their prices match and reject them if they don't.
3. For "buy X get Y, cheapest free", the free unit within one application never costs more than a bought one.
4. At most one order-level discount applies per order, and the best eligible one wins.
5. I check spend thresholds on the subtotal **before** item discounts. I did this because item discounts then can never change whether an order discount qualifies. Picking the best item discounts first and then the best order discount gives the true lowest total, which keeps my search simple and exact.
6. "Nth visit in a month" means exactly the Nth confirmed order in that calendar month. "30 days" means a rolling 30 × 24 hours, measured with the database clock.
7. The explanation (trace) lists only rules that could touch the cart. With 500 rules, listing every rejected one would make it unreadable.

## 3. Components
```mermaid
flowchart LR
  C[Branch tills and app] --> A1[api1 :8001]
  C --> A2[api2 :8002]
  A1 --> PG[(Postgres 16)]
  A2 --> PG
  H[harness: data generator, load, chaos, invariant checker, regret report, demo] --> A1
  H --> A2
```
I ran two identical FastAPI replicas in front of one Postgres. Each replica has three parts:
- **engine/** is pure pricing code with no database, network or clock, so I can test it on its own and it always gives the same answer. `rules.py` validates and compiles rules and indexes them by product and category. `search.py` finds the best combination. `pricing.py` builds the lines, explanation and hash. `spread.py` splits order discounts. `money.py` does rounding.
- **api/** publishes and activates rule versions, prices and replays quotes, places, confirms and cancels orders, handles returns, and simulates a draft rule set on past orders.
- **db/** stores versions, quotes, orders and claims. I kept the **harness/** folder separate from the app.

## 4. Data model
- `rule_sets`: one row per version, holding the rules as JSON. I never change a version after it's written, so old quotes can always be replayed.
- `active_version`: a single row naming the live version. Changing it is one transaction.
- `quotes`: the cart, the customer details used, the pricing time, version, total, result and trace hash. I store all of this because it's exactly what a replay needs.
- `orders` and `order_lines`: each line stores its amount and its share of the order discount, so a return refunds exactly `amount − line discount`.
- `offer_claims`: key (customer, rule), with status RESERVED or REDEEMED, hold expiry, 30-day window end and order id.

## 5. How my optimiser works, and why it is fast
1. I compile once, when a version is published. Rules are validated and indexed by product and category, so a quote only looks at rules that match its products, plus order-level rules.
2. I count units instead of listing them. Units of the same product are interchangeable, so my search works on quantities. Multi-unit rules (buy X get Y, bundles) become "patterns" that take a fixed number of units.
3. Branch-and-bound: My searches tries adding patterns in a fixed order. At each step every leftover unit gets its best single-unit discount (percent or fixed), and the best order discount is added. Before going deeper, I estimate the most this branch could still save. If that can't beat the best answer so far, I skip the branch. The estimate never undercounts, so skipping is safe and the answer stays exact.
4. I handled exclusivity groups uniquely(I call it the lazy group branching). The search first ignores groups. Only if the best answer uses two rules from the same group do I split into "only this rule from the group" or "none of them" and search again. I chose this because most groups don't clash in a given cart, and then they cost nothing.
5. I dropped dominated patterns. A multi-unit pattern that saves less than the single-unit discounts on the same units can never help.
6. Tie-break: Lower total wins. Then lower amount after item discounts. Then, unit by unit in cart order, the rule with higher priority, then lower id. Then the order rule. I first tried "sort the list of applied rules", but I found a case where it picks a different winner than my unit-by-unit fill, which already gives every unit its own best rule. Comparing unit by unit keeps both steps consistent, so the same cart always gives the same answer. 1,000 repeated runs gave identical totals and traces.
7. Safety valve:  My search starts from "no discount", which is always valid. A node limit stops a runaway search and marks the result `search_truncated`, so the customer still gets a valid price. It never triggered in any harness run.
8. Explanation (trace): It shows the applied rules with the units they used and their saving, and the rejected rules with a reason (`worse_total`, `exclusive_with:<rule>`, `limit_already_used`, and so on). It also has the rule version and a SHA-256 hash of the trace.

**How I profiled and fixed it.** My first version tried every exclusivity choice up front: p95 596 ms, worst 6.6 s. Lazy group branching, tighter estimates and dropping dominated patterns brought engine time to about 1 ms. Under load, at 200 requests per second with 30-line carts and 500 active rules across both replicas, **p95 is 7.1 ms and p99 is 11.1 ms**, with 0 errors. I measured from each request's scheduled send time, so a slow server can't hide its own delay. A small tail remains: 1 to 16 of 12,000 quotes went over 50 ms across runs. I believe this is because the load generator, 4 workers and Postgres share one laptop, and compiling a new version shares Python's interpreter lock with requests.

**Spreading an order discount.** Each line gets its proportional share, rounded down. The leftover cents go one each to the lines with the largest remainders, with ties going to the later line. So 1,000 over three equal lines gives 333, 333, 334, and the sum is always exact. Property-based tests check this on thousands of random inputs.

## 6. How I keep data consistent
- **Publishing a version.** I save the new version, then switch `active_version` in one transaction, so a version goes live completely or not at all. Each replica checks about every second, prepares the new rules in the background, and swaps them in in one step. A quote picks its version once at the start, so it can never mix two versions. In a mid-load publish, the old version was served for at most **0.54 s**. I chose this short, measured window over reading the database on every quote, because pricing must not depend on the database.
- **Replay.** A replay reprices the stored cart with the stored customer details, time and version, then compares the total and trace hash. **200 of 200** old quotes matched across two versions.
- **Once per 30 days.** Quoting changes nothing. Placing an order reserves the offer with one SQL statement that inserts the claim, or takes over an old claim only if its hold or 30-day window has expired. Postgres locks just that customer-and-offer row, so of two simultaneous orders exactly one gets the claim. The other order is repriced without the offer, and its trace says `limit_already_used`. Confirming the order makes the claim permanent for 30 days. If an order is abandoned, its 15-minute hold just expires. I chose this because it needs no cleanup job. I take the time from the database clock, so the two servers' clocks don't matter. **200 concurrent redemptions across both replicas gave exactly 1 success, in each of 5 runs.**

## 7. What can fail, and how I handle it
| Failure | Handling |
|---|---|
| Two branches redeem the same offer at once | Row lock on the claim: exactly one wins, and the other is repriced without the offer |
| Customer abandons an order | The hold expires, and the offer can be claimed again |
| Marketing publishes invalid rules | Rejected when compiled. The old version stays live |
| A server crashes mid-traffic | The other server keeps answering. On restart, the server loads the live version. Chaos run: **12,000 of 12,000** quotes answered, 1,013 failovers, 0 errors. 5 quotes took about 2 s, because requests already sent to the killed server waited for the client's 2 s timeout. A real load balancer with health checks would remove that tail |
| A tricky cart makes the search explode | Node limit plus `search_truncated`. The answer is still a valid price |
| Rounding loses a cent | Whole-number maths and largest-remainder split, checked by property tests |
| Database unavailable | Pricing runs in memory, but a quote can't be saved for replay, so the API returns an error instead of a price it can't reproduce |

I also wrote an independent invariant checker (line discounts sum exactly, totals add up, one version per quote, one claim per customer per window, replays match). It found **13 of 13** invariants holding across **25,028** quotes after the normal and chaos runs.

## 8. What I left out on purpose, and known limits
- More than one order-level discount per order: Only the best one applies. Stackable promotions are supported, but only percent or fixed off, outside exclusivity groups, applied after the unit's main rule. I kept them this simple so the search stays exact and easy to explain.
- Instant version switching: (database notifications). I chose polling because it's simpler, at the cost of a switch window under 1 s.
- Per-unit rounding can differ by one cent from a till that rounds per line.
- No login, taxes, multiple currencies or user interface, since they weren't part of the core problem.
- With another week, I would add: push-based version switching with Postgres LISTEN/NOTIFY, keeping the poll as a fallback; a separate visit-history service; and dashboards for search time and truncation.
