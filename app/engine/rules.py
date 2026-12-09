"""Rule-set compilation: validate the JSON document once (at publish) and index the rules."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

PER_UNIT = ("percent_off", "fixed_off")
MULTI_UNIT = ("buy_x_get_y", "bundle_price")
ORDER = ("order_percent_off", "order_fixed_off")
CONDITIONS = ("min_subtotal", "nth_visit_in_month", "once_per_30_days", "active_from", "active_to")
NO_RULE_KEY = (1, 0, "")  # sorts after every rule key

# Input limits: keep every value storable (Postgres bigint/text) and the search bounded.
MAX_MONEY = 10**9  # minor units, per amount / price
MAX_TEXT = 200  # characters in an id, sku, category or group
MAX_RULES = 5000
MAX_SLOT_QTY = 5
MAX_BUNDLE_ITEMS = 4
MAX_PRIORITY = 10**6


class RuleSetError(ValueError):
    pass


@dataclass(frozen=True)
class Match:
    skus: frozenset[str]
    categories: frozenset[str]

    def hits(self, sku: str, category: str) -> bool:
        return sku in self.skus or category in self.categories


@dataclass(frozen=True)
class Slot:
    match: Match
    qty: int


@dataclass(frozen=True)
class Rule:
    id: str
    priority: int
    group: str | None
    kind: str
    match: Match | None = None  # per-unit rules
    slots: tuple[Slot, ...] = ()  # buy_x_get_y: (buy, get); bundle_price: its items
    bp: int = 0  # percent rules, basis points
    amount: int = 0  # fixed amount off, or the bundle price
    min_subtotal: int = 0
    nth_visit: int | None = None
    once_per_30_days: bool = False
    active_from: datetime | None = None
    active_to: datetime | None = None
    stackable: bool = False  # % / fixed applied on top of the unit's other rule

    @property
    def key(self) -> tuple:
        """Tie-break order: higher priority first, then lower id."""
        return (0, -self.priority, self.id)

    def matches(self) -> tuple[Match, ...]:
        return (self.match,) if self.match else tuple(slot.match for slot in self.slots)


@dataclass(frozen=True)
class CompiledRuleSet:
    version: int
    rules: tuple[Rule, ...]
    by_sku: dict[str, tuple[Rule, ...]]
    by_category: dict[str, tuple[Rule, ...]]
    order_rules: tuple[Rule, ...]

    def candidates(self, items: list[tuple[str, str]]) -> list[Rule]:
        """Rules that can touch this cart: index hits on (sku, category) plus order rules."""
        found = {rule.id: rule for rule in self.order_rules}
        for sku, category in items:
            for rule in self.by_sku.get(sku, ()) + self.by_category.get(category, ()):
                found[rule.id] = rule
        return sorted(found.values(), key=lambda rule: rule.key)


def _int(value, name: str, minimum: int | None = 0, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise RuleSetError(f"{name} must be an integer")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise RuleSetError(f"{name} out of range: {value}")
    return value


def is_text(value) -> bool:
    """A non-empty string of at most MAX_TEXT characters, without NUL (Postgres can't store it)."""
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT and "\x00" not in value


def _str_list(value, name: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(is_text(v) for v in value):
        raise RuleSetError(f"{name} must be a list of non-empty strings (at most {MAX_TEXT} characters)")
    return frozenset(value)


def _match(doc, where: str) -> Match:
    if not isinstance(doc, dict):
        raise RuleSetError(f"{where}.match must be an object")
    match = Match(
        _str_list(doc.get("skus", []), f"{where}.skus"),
        _str_list(doc.get("categories", []), f"{where}.categories"),
    )
    if not match.skus and not match.categories:
        raise RuleSetError(f"{where}.match needs skus or categories")
    return match


def _slot(doc, where: str) -> Slot:
    if not isinstance(doc, dict):
        raise RuleSetError(f"{where} must be an object")
    return Slot(_match(doc.get("match"), where), _int(doc.get("qty"), f"{where}.qty", 1, MAX_SLOT_QTY))


def _time(value, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise RuleSetError(f"{name} must be an ISO-8601 time") from None
    if parsed.tzinfo is None:
        raise RuleSetError(f"{name} needs a time zone")
    return parsed


def _benefit(doc, where: str) -> dict:
    if not isinstance(doc, dict):
        raise RuleSetError(f"{where}.benefit must be an object")
    kind = doc.get("type")
    if kind == "percent_off":
        return {"match": _match(doc.get("match"), where), "bp": _int(doc.get("bp"), "bp", 1, 10000)}
    if kind == "fixed_off":
        return {
            "match": _match(doc.get("match"), where),
            "amount": _int(doc.get("amount"), "amount", 1, MAX_MONEY),
        }
    if kind == "buy_x_get_y":
        return {"slots": (_slot(doc.get("buy"), f"{where}.buy"), _slot(doc.get("get"), f"{where}.get"))}
    if kind == "bundle_price":
        items = doc.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BUNDLE_ITEMS:
            raise RuleSetError(f"{where}.items must be a list of 1 to {MAX_BUNDLE_ITEMS} items")
        slots = tuple(_slot(item, f"{where}.items[{i}]") for i, item in enumerate(items))
        return {"slots": slots, "amount": _int(doc.get("price"), "price", 0, MAX_MONEY)}
    if kind == "order_percent_off":
        return {"bp": _int(doc.get("bp"), "bp", 1, 10000)}
    if kind == "order_fixed_off":
        return {"amount": _int(doc.get("amount"), "amount", 1, MAX_MONEY)}
    raise RuleSetError(f"{where}: unknown benefit type {kind!r}")


def _rule(doc) -> Rule:
    if not isinstance(doc, dict) or not is_text(doc.get("id")):
        raise RuleSetError(f"every rule needs an id: a non-empty string of at most {MAX_TEXT} characters")
    where = f"rule {doc['id']}"
    group = doc.get("exclusivity_group")
    if group is not None and not is_text(group):
        raise RuleSetError(f"{where}: exclusivity_group must be a non-empty string")
    cond = doc.get("conditions", {})
    if not isinstance(cond, dict) or set(cond) - set(CONDITIONS):
        raise RuleSetError(f"{where}: conditions may only use {CONDITIONS}")
    once = cond.get("once_per_30_days", False)
    if not isinstance(once, bool):
        raise RuleSetError(f"{where}: once_per_30_days must be true or false")
    nth = cond.get("nth_visit_in_month")
    benefit = _benefit(doc.get("benefit"), where)
    stackable = doc.get("stackable", False)
    if not isinstance(stackable, bool):
        raise RuleSetError(f"{where}: stackable must be true or false")
    if stackable and doc["benefit"]["type"] not in PER_UNIT:
        raise RuleSetError(f"{where}: only percent_off and fixed_off can be stackable")
    if stackable and group is not None:
        raise RuleSetError(f"{where}: a stackable rule can't be in an exclusivity group")
    return Rule(
        id=doc["id"],
        priority=_int(doc.get("priority", 0), f"{where}.priority", -MAX_PRIORITY, MAX_PRIORITY),
        group=group,
        kind=doc["benefit"]["type"],
        **benefit,
        min_subtotal=_int(cond.get("min_subtotal", 0), f"{where}.min_subtotal", 0, MAX_MONEY * 1000),
        nth_visit=None if nth is None else _int(nth, f"{where}.nth_visit_in_month", 1, 1000),
        once_per_30_days=once,
        active_from=_time(cond["active_from"], "active_from") if "active_from" in cond else None,
        active_to=_time(cond["active_to"], "active_to") if "active_to" in cond else None,
        stackable=stackable,
    )


def compile_ruleset(doc: dict) -> CompiledRuleSet:
    """Validate a rule-set document and index rules by SKU and category."""
    if not isinstance(doc, dict) or not isinstance(doc.get("rules"), list):
        raise RuleSetError("rule set must be an object with a 'rules' list")
    version = _int(doc.get("version"), "version", 1)
    if len(doc["rules"]) > MAX_RULES:
        raise RuleSetError(f"at most {MAX_RULES} rules")
    rules = sorted((_rule(r) for r in doc["rules"]), key=lambda rule: rule.key)
    ids = [rule.id for rule in rules]
    if len(ids) != len(set(ids)):
        raise RuleSetError("rule ids must be unique")
    by_sku, by_category = defaultdict(dict), defaultdict(dict)
    for rule in rules:
        for match in rule.matches():
            for sku in match.skus:
                by_sku[sku][rule.id] = rule
            for category in match.categories:
                by_category[category][rule.id] = rule
    return CompiledRuleSet(
        version=version,
        rules=tuple(rules),
        by_sku={k: tuple(v.values()) for k, v in by_sku.items()},
        by_category={k: tuple(v.values()) for k, v in by_category.items()},
        order_rules=tuple(rule for rule in rules if rule.kind in ORDER),
    )
