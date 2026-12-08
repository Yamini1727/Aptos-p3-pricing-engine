from datetime import datetime


def compile_ruleset(doc: dict):
    """Validate a rule-set document and index its rules. Implemented in P2."""
    raise NotImplementedError("engine: compile_ruleset (P2)")


def price(cart: dict, ruleset, customer: dict, now: datetime) -> dict:
    """Return {total, lines, trace, trace_hash} for the cheapest valid combination. P2."""
    raise NotImplementedError("engine: price (P2)")
