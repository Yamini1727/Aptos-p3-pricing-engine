"""Branch-and-bound search for the cheapest valid combination of rules.

1. Units of a SKU are interchangeable, so the search works on counts per SKU.
2. Multi-unit rules (buy-X-get-Y, bundle) become "patterns": one application =
   how many units it takes from each SKU + its saving.
3. Inner DFS: add pattern applications in a fixed order (multisets, no repeats).
   At every node, the remaining units are filled by per-unit rules (each unit
   takes its best allowed % / fixed rule) and the best order rule is added.
   Bound: saving so far + for each remaining unit the most it could still save
   using only the patterns this branch may still add; prune if it can't win.
4. Exclusivity is branched lazily: solve ignoring it; if the answer uses two
   rules of a group, branch on that group only (one child per member r: "only r
   is allowed from it") and solve again. Groups that don't conflict cost nothing.
Ties on total: lower net after item rules wins (more item discount); then more
discount from the main (non-stackable) rules; then the rule given to each unit in
cart order (higher priority, then lower id); then the order rule. The net key is
what makes dropping dominated patterns exact; the main-discount key is what makes
"each unit takes its biggest main discount" exact when stackables absorb the rest.
Stackable rules: after its one non-stackable rule, each unit also gets every
matching stackable rule, applied in turn on the price left. Leaves compute this
exactly; the bound subtracts the most stackables could save (they save less on a
lower price, so that is admissible); dominance is skipped for SKUs with stackables.
"""

from dataclasses import dataclass
from itertools import combinations_with_replacement, pairwise, takewhile

from app.engine.money import percent_of
from app.engine.rules import NO_RULE_KEY, Rule
from app.engine.spread import spread

NODE_BUDGET = 200_000
PATTERN_BUDGET = 50_000  # per multi-unit rule: ways to fill its slots that are looked at


@dataclass(frozen=True)
class Sku:
    sku: str
    category: str
    price: int
    qty: int


@dataclass(frozen=True)
class Pattern:
    rule: Rule
    consumption: tuple[int, ...]  # units taken per SKU (cart order)
    saving: int
    sku_savings: tuple[int, ...]  # saving credited to each SKU's line
    size: int
    unit_savings: tuple[tuple[int, ...], ...]  # per SKU: saving on each unit it takes


@dataclass(frozen=True)
class Solution:
    total: int
    tie: tuple
    apps: tuple[Pattern, ...]
    fill: tuple[tuple[int, Rule | None], ...]  # per SKU: (saving per unit, per-unit rule)
    left: tuple[int, ...]  # units per SKU priced by the per-unit fill
    order_rule: Rule | None
    order_discount: int


def unit_saving(rule: Rule, price: int) -> int:
    if rule.kind == "percent_off":
        return percent_of(price, rule.bp)
    return min(rule.amount, price)


def order_discount(rule: Rule | None, net: int) -> int:
    if rule is None:
        return 0
    if rule.kind == "order_percent_off":
        return percent_of(net, rule.bp)
    return min(rule.amount, net)


def stack_savings(rules: tuple[Rule, ...], price: int) -> list[int]:
    """Saving of each stackable rule, applied in turn on what is left of the price."""
    savings = []
    for rule in rules:
        saving = unit_saving(rule, price)
        savings.append(saving)
        price -= saving
    return savings


def _unit_savings(rule: Rule, picks: tuple, skus: list[Sku]) -> list[tuple[int, int]] | None:
    """(sku index, saving) for every unit one application takes; None if it can't apply."""
    if rule.kind == "buy_x_get_y":
        buy, get = picks
        if max(skus[i].price for i in get) > min(skus[i].price for i in buy):
            return None  # the free unit must be the cheapest of the application
        return [(i, 0) for i in buy] + [(i, skus[i].price) for i in get]
    units = [i for pick in picks for i in pick]  # bundle_price
    saving = sum(skus[i].price for i in units) - rule.amount
    if saving <= 0:
        return None
    return list(zip(units, spread(saving, [skus[i].price for i in units]), strict=True))


def _picks(hits: list[list[int]], qtys: list[int], k: int = 0):
    """Lazily: one multiset of SKU indexes per slot (so a huge rule can't blow up memory)."""
    if k == len(qtys):
        yield ()
        return
    for pick in combinations_with_replacement(hits[k], qtys[k]):
        for rest in _picks(hits, qtys, k + 1):
            yield (pick, *rest)


def build_patterns(rule: Rule, skus: list[Sku], stacked: frozenset[int] = frozenset()) -> tuple[list[Pattern], bool]:
    """Every distinct way one application of a multi-unit rule can use the cart, and whether
    all were seen (False = PATTERN_BUDGET hit; the result is then flagged search_truncated).
    stacked: SKUs with stackable rules; there, how the saving falls on each unit matters."""
    hits = [[i for i, s in enumerate(skus) if slot.match.hits(s.sku, s.category)] for slot in rule.slots]
    best: dict[tuple, Pattern] = {}
    for n, picks in enumerate(_picks(hits, [slot.qty for slot in rule.slots])):
        if n == PATTERN_BUDGET:
            return list(best.values()), False
        used = [0] * len(skus)
        for pick in picks:
            for i in pick:
                used[i] += 1
        if any(used[i] > s.qty for i, s in enumerate(skus)):
            continue
        units = _unit_savings(rule, picks, skus)
        if units is None:
            continue
        per_unit = tuple(tuple(sorted((s for j, s in units if j == i), reverse=True)) for i in range(len(skus)))
        per_sku = tuple(sum(u) for u in per_unit)
        consumption, saving = tuple(used), sum(per_sku)
        key = (consumption, per_unit) if stacked.intersection(i for i, n in enumerate(used) if n) else consumption
        if key not in best or saving > best[key].saving:
            best[key] = Pattern(rule, consumption, saving, per_sku, sum(used), per_unit)
    return list(best.values()), True


class Search:
    def __init__(self, skus, per_unit, patterns, order_rules, stackables=(), node_budget=NODE_BUDGET):
        self.skus = skus
        # per SKU: its stackable rules in order, and the most they can save on it (bound)
        self.stack = [tuple(r for r in stackables if r.match.hits(s.sku, s.category)) for s in skus]
        self.stack_bonus = sum(s.qty * sum(stack_savings(self.stack[i], s.price)) for i, s in enumerate(skus))
        self._after_stack: dict[tuple[int, int], int] = {}
        self.subtotal = sum(s.price * s.qty for s in skus)
        self.start = tuple(s.qty for s in skus)
        self.all_per_unit = per_unit
        self.all_patterns = patterns
        self.all_orders = order_rules
        self.node_budget = node_budget
        self.nodes = 0
        self.truncated = False
        rules = {r.id: r for r in per_unit + order_rules}
        rules.update({p.rule.id: p.rule for p in patterns})
        self.members: dict[str, list[Rule]] = {}
        for rule in sorted(rules.values(), key=lambda r: r.key):
            if rule.group is not None:
                self.members.setdefault(rule.group, []).append(rule)
        # Start from "no discount": always valid, so a truncated search still has an answer.
        no_rules = tuple((0, None) for _ in skus)
        tie = (self.subtotal, 0, (NO_RULE_KEY,) * sum(self.start), NO_RULE_KEY)
        self.best = Solution(self.subtotal, tie, (), no_rules, self.start, None, 0)

    def run(self) -> Solution:
        self._branch({})
        return self.best

    def _tick(self) -> bool:
        """Count one search node; False once the node budget is used up."""
        self.nodes += 1
        if self.nodes > self.node_budget:
            self.truncated = True
        return not self.truncated

    def _branch(self, fixed: dict[str, str]) -> None:
        """fixed: group -> the only rule id allowed from that group."""
        if not self._tick():
            return
        self._prepare(fixed)
        self.found = None
        self._dfs(0, self.start, 0, ())
        if self.found is None:
            return  # nothing in this branch beats the best so far
        group = self._violated(self.found)
        if group is None:
            self.best = self.found  # optimal for this branch and valid
            return
        # One child per member r: "only r allowed from this group". No "none" child is
        # needed: a child allows r but doesn't force it, so it covers that case too.
        for option in self.members[group]:
            self._branch({**fixed, group: option.id})
            if self.truncated:
                return

    def _violated(self, sol: Solution) -> str | None:
        """First group (by name) that the solution uses two or more rules of."""
        used = {p.rule for p in sol.apps} | {sol.order_rule}
        used |= {rule for (_, rule), n in zip(sol.fill, sol.left, strict=True) if n}
        groups = sorted(r.group for r in used if r is not None and r.group is not None)
        return next((g for g, h in pairwise(groups) if g == h), None)

    def _prepare(self, fixed: dict[str, str]) -> None:
        def allowed(rule):
            return rule.group not in fixed or fixed[rule.group] == rule.id

        orders = [r for r in self.all_orders if allowed(r)]
        self.fixed = sorted((r for r in orders if r.kind == "order_fixed_off"), key=lambda r: (-r.amount, r.key))
        self.percent = sorted((r for r in orders if r.kind == "order_percent_off"), key=lambda r: (-r.bp, r.key))
        per_unit = [r for r in self.all_per_unit if allowed(r)]
        self.fill = []
        for s in self.skus:
            matching = [r for r in per_unit if r.match.hits(s.sku, s.category)]
            options = [(unit_saving(r, s.price), r) for r in matching]
            options = [o for o in options if o[0] > 0]
            self.fill.append(min(options, key=lambda o: (-o[0], o[1].key)) if options else (0, None))
        # A pattern is only worth using if it beats the per-unit fill on the same units.
        gains = []
        for p in self.all_patterns:
            if allowed(p.rule):
                fill = sum(n * f[0] for n, f in zip(p.consumption, self.fill, strict=True))
                stacked = any(n and self.stack[i] for i, n in enumerate(p.consumption))
                if p.saving >= fill or stacked:
                    gains.append((p.saving - fill, p))
        gains.sort(key=lambda g: (-g[0], g[1].rule.key, g[1].consumption))
        self.patterns = [p for _, p in gains]
        # upper[k][i]: most a unit of SKU i can still save when only patterns k.. may be
        # added: its fill saving + the largest per-unit share of a pattern's extra gain.
        extra = [0] * len(self.skus)
        self.upper = [None] * (len(gains) + 1)
        self.upper[len(gains)] = tuple(f[0] for f in self.fill)
        for k in range(len(gains) - 1, -1, -1):
            gain, p = gains[k]
            share = -(-gain // p.size)
            extra = [max(e, share) if n else e for e, n in zip(extra, p.consumption, strict=True)]
            self.upper[k] = tuple(f[0] + e for f, e in zip(self.fill, extra, strict=True))

    def _best_order(self, net: int) -> tuple[int, Rule | None]:
        """Largest order discount on this net; ties -> preferred rule key. None if it saves 0."""
        best = 0
        if self.fixed:
            best = min(self.fixed[0].amount, net)
        if self.percent:
            best = max(best, percent_of(net, self.percent[0].bp))
        if best == 0:
            return 0, None
        winners = list(takewhile(lambda r: min(r.amount, net) == best, self.fixed))
        winners += takewhile(lambda r: percent_of(net, r.bp) == best, self.percent)
        return best, min(winners, key=lambda r: r.key)

    def _lower_bound(self, left: tuple[int, ...], saving: int, start: int) -> int:
        """Lowest total still reachable. Valid because the total never falls as net rises."""
        most = saving + sum(n * up for n, up in zip(left, self.upper[start], strict=True))
        net = max(0, self.subtotal - most - self.stack_bonus)
        return net - self._best_order(net)[0]

    def _target(self) -> Solution:
        return self.found or self.best

    def _dfs(self, start: int, left: tuple[int, ...], saving: int, apps: tuple) -> None:
        if not self._tick():
            return
        self._leaf(left, saving, apps)
        for i in range(start, len(self.patterns)):
            if self.truncated:
                return
            p = self.patterns[i]
            if any(need > have for need, have in zip(p.consumption, left, strict=True)):
                continue
            rest = tuple(have - need for need, have in zip(p.consumption, left, strict=True))
            if self._lower_bound(rest, saving + p.saving, i) > self._target().total:
                continue
            self._dfs(i, rest, saving + p.saving, (*apps, p))

    def _price_after_stack(self, i: int, price: int) -> int:
        key = (i, price)
        if key not in self._after_stack:
            self._after_stack[key] = price - sum(stack_savings(self.stack[i], price))
        return self._after_stack[key]

    def _item_net(self, left: tuple[int, ...], saving: int, apps: tuple) -> int:
        """Total of all units after their item rules (and stackables, if any)."""
        if not self.stack_bonus:
            return self.subtotal - saving - sum(n * f[0] for n, f in zip(left, self.fill, strict=True))
        net = 0
        for i, s in enumerate(self.skus):
            net += sum(self._price_after_stack(i, s.price - u) for p in apps for u in p.unit_savings[i])
            net += left[i] * self._price_after_stack(i, s.price - self.fill[i][0])
        return net

    def _leaf(self, left: tuple[int, ...], saving: int, apps: tuple) -> None:
        net = self._item_net(left, saving, apps)
        discount, rule = self._best_order(net)
        total = net - discount
        target = self._target()
        if (total, net) > (target.total, target.tie[0]):
            return
        main = saving + sum(n * f[0] for n, f in zip(left, self.fill, strict=True))
        tie = (net, -main, self._unit_keys(left, apps), rule.key if rule else NO_RULE_KEY)
        if (total, tie) < (target.total, target.tie):
            self.found = Solution(total, tie, apps, tuple(self.fill), left, rule, discount)

    def _unit_keys(self, left: tuple[int, ...], apps: tuple) -> tuple:
        keys = []
        for i in range(len(self.skus)):
            unit = [p.rule.key for p in apps for _ in range(p.consumption[i])]
            fill_rule = self.fill[i][1]
            unit += [fill_rule.key if fill_rule else NO_RULE_KEY] * left[i]
            keys.extend(sorted(unit))
        return tuple(keys)
