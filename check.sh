#!/usr/bin/env bash
# One $0 call: GET /v1/company/whoami with this folder's token. Prints a summary, never the token.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
set -a; . "$HERE/.env"; set +a
curl -fsS -H @<(printf 'Authorization: Bearer %s\n' "$SPACERACE_API_TOKEN") \
  "$SPACERACE_API_URL/v1/company/whoami" \
  | jq '{company_id, name: (.name // .company_name), cash_usd, net_economic_value, home_spaceport_id, tick}'
