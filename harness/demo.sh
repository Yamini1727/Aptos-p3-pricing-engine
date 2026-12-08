#!/usr/bin/env bash
# 2-minute demo of the spec worked examples against BOTH replicas (stack must be up:
# docker compose up -d --build). Uses curl + jq only.
#   a   best combination beats greedy (with the explanation trace)
#   d/e order discount spread 333/333/334 and the return refund 666
#   f   replay after a new version is published
#   g   once per 30 days: same customer at two branches in the same second
set -euo pipefail
cd "$(dirname "$0")/.."
command -v jq >/dev/null && command -v curl >/dev/null || { echo "needs curl and jq"; exit 1; }
A=http://localhost:8001 B=http://localhost:8002
WORKED=tests/golden/worked
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

money() { printf "%d.%02d" $(( $1 / 100 )) $(( $1 % 100 )); }
post()  { curl -sf -XPOST "$1" -H 'content-type: application/json' -d "${2:-{\}}"; }
title() { printf "\n\033[1m== %s\033[0m\n" "$1"; }
publish() {  # $1 = JSON {"rules": [...]}; waits until every worker of both replicas serves it; prints the version
  local v; v=$(post "$A/rulesets" "$1" | jq .version)
  post "$A/rulesets/$v/publish" >/dev/null
  until [ "$(curl -sf "$B/health" | jq .active_version)" = "$v" ]; do sleep 0.1; done
  sleep 1.1  # each replica has 2 workers polling every 1 s on their own; let all of them switch
  echo "$v"
}
M='def m: "\(. / 100 | floor).\(. % 100 | tostring | if length == 1 then "0" + . else . end)";'
show() {  # one-line summary of a quote/order response
  jq -r "$M"'"   \(.replica // "-")  total \(.total|m)  applied \([.trace.applied[] | "\(.rule) on \(.units|join(",")) saves \(.saving|m)"] | join("; ") | if . == "" then "-" else . end)  rejected \([.trace.rejected[] | "\(.rule): \(.reason)"] | join("; ") | if . == "" then "-" else . end)"'
}

curl -sf "$A/health" >/dev/null && curl -sf "$B/health" >/dev/null || { echo "stack not up: docker compose up -d --build"; exit 1; }
echo "api1: $(curl -sf $A/health)"; echo "api2: $(curl -sf $B/health)"

title "a) 2 shirts at 20.00 + cap at 10.00. X: buy 2 shirts get the cap free. Y: 40% off shirts."
v=$(publish "$(jq -c '{rules: .ruleset.rules}' $WORKED/a_bxgy_vs_percent.json)")
CART_A=$(jq -c '.cart' $WORKED/a_bxgy_vs_percent.json)
post "$A/quotes" "{\"cart\": $CART_A}" > "$TMP/qa.json"
show < "$TMP/qa.json"
echo "   greedy (X first) would charge 40.00; trace:"
jq -c '.trace' "$TMP/qa.json" | sed 's/^/   /'

title "d/e) 10.00 order discount over three 10.00 lines, then return the third line"
publish "$(jq -c '{rules: .ruleset.rules}' $WORKED/d_order_spread.json)" >/dev/null
q=$(post "$B/quotes" "{\"cart\": $(jq -c '.cart' $WORKED/d_order_spread.json)}" | jq -r .quote_id)
order=$(post "$B/orders" "{\"quote_id\": \"$q\"}")
echo "   line discounts: $(echo "$order" | jq -c '[.lines[].discount]')   paid: $(echo "$order" | jq -c '[.lines[].paid]')"
oid=$(echo "$order" | jq -r .order_id)
post "$B/orders/$oid/confirm" >/dev/null
refund=$(post "$A/orders/$oid/returns" '{"sku":"c","qty":1}' | jq .refund)
echo "   return line c (carried 3.34 of the discount) on api1 -> refund $(money "$refund")"

title "f) quote under version N, publish N+1, replay the old quote on the other replica"
old=$(publish "$(jq -c '{rules: .ruleset.rules}' $WORKED/a_bxgy_vs_percent.json)")
post "$A/quotes" "{\"cart\": $CART_A}" > "$TMP/qf.json"
echo "   api1 quote under v$old: total $(money "$(jq .total "$TMP/qf.json")")"
new=$(publish '{"rules":[{"id":"Y","benefit":{"type":"percent_off","bp":1000,"match":{"skus":["shirt"]}}}]}')
echo "   published v$new (10% off shirts); api2 new quote: total $(money "$(post "$B/quotes" "{\"cart\": $CART_A}" | jq .total)")"
curl -sf "$B/quotes/$(jq -r .quote_id "$TMP/qf.json")/replay" \
  | jq -r "$M"'"   api2 replay: version v\(.version), total \(.replayed.total|m), matches original: \(.matches)"'

title "g) once per 30 days: same customer orders at both branches in the same second"
publish '{"rules":[{"id":"L","benefit":{"type":"percent_off","bp":3000,"match":{"skus":["shirt"]}},"conditions":{"once_per_30_days":true}}]}' >/dev/null
cust="demo-$RANDOM$RANDOM"
CART_G='{"lines":[{"sku":"shirt","category":"apparel","unit_price":2000,"qty":1}]}'
q1=$(post "$A/quotes" "{\"cart\": $CART_G, \"customer_id\": \"$cust\"}" | jq -r .quote_id)
q2=$(post "$B/quotes" "{\"cart\": $CART_G, \"customer_id\": \"$cust\"}" | jq -r .quote_id)
echo "   both branches quoted 14.00 (30% off). Now both orders at once:"
post "$A/orders" "{\"quote_id\": \"$q1\"}" > "$TMP/o1.json" &
post "$B/orders" "{\"quote_id\": \"$q2\"}" > "$TMP/o2.json" &
wait
show < "$TMP/o1.json"; show < "$TMP/o2.json"
echo "   exactly one got the offer; the other was repriced and the trace says why."
echo
