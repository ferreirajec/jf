#!/usr/bin/env bash
# Smoke test against a running stack (docker compose up). Goes through the frontend's
# nginx, so it checks the proxy, the backend, the migrations and the database together.
#   BASE_URL=http://localhost:8080 ADMIN_PASSWORD=... scripts/smoke-test.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8080}"
ADMIN_USER="${ADMIN_USER:-admin}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:?set ADMIN_PASSWORD to FIRST_ADMIN_PASSWORD from .env}"
API="$BASE_URL/api/v1"

echo "Waiting for $API/health/ready ..."
for _ in $(seq 1 60); do
  curl -fsS "$API/health/ready" >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS "$API/health/ready" && echo

echo "Frontend:"
curl -fsS "$BASE_URL/" | grep -q '<div id="root">' && echo "  index.html OK"

echo "Login:"
TOKEN=$(curl -fsS -X POST "$API/auth/login" \
  --data-urlencode "username=$ADMIN_USER" --data-urlencode "password=$ADMIN_PASSWORD" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
echo "  OK"

HOST="smoke-$(date +%s)"
echo "Create device $HOST:"
ID=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"hostname\":\"$HOST\",\"management_ip\":\"192.0.2.10\",\"vendor\":\"Test\",\"device_type\":\"switch\"}" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "  id=$ID"

echo "List and delete the test device:"
curl -fsS "$API/devices?search=$HOST" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; assert json.load(sys.stdin)["total"] == 1'
curl -fsS -X DELETE "$API/devices/$ID" -H "Authorization: Bearer $TOKEN"
echo "  OK"

echo "Smoke test passed."
