# Design – P3 pricing engine

> Outline only. Each section is written by the author; the questions are prompts to answer.

## 1. Problem and the hard core
- What is the hard core of this problem, in one or two sentences?
- Which invariants must never break? (money adds up, each unit used at most once, at most one rule per exclusivity group, deterministic result for same input + version, customer limit claimed at most once)

## 2. Assumptions
- Money and percentages: units and rounding rule.
- Spend thresholds: checked before or after item discounts, and why.
- "Nth visit in month" and "once per 30 days": exact definitions (time zone, rolling vs calendar).
- Tie-break when two combinations give the same total.

## 3. Component diagram
- api1, api2, postgres, harness; which talks to which. (diagram file in docs/)

## 4. Data model
- rule_sets, active_version, quotes, orders, offer_claims: key columns and why.

## 5. Optimiser
- How the best combination is found (5 steps), why it is optimal, the bound, the node budget.

## 6. Consistency model
- Rule-set publish and how replicas switch versions; how long a replica may serve the old version.
- Customer limits across replicas: how two concurrent claims are serialised.
- Replay: what is stored so a quote reprices identically.

## 7. Failure modes and handling
- At least three: e.g. DB slow/unavailable during quote, replica dies mid-load, publish while quotes are in flight, abandoned reservations.

## 8. What was left out, and why
