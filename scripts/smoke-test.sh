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

# A fresh installation: the admin must replace the .env password first. With
# NEW_ADMIN_PASSWORD the smoke test does it (and checks the old token stops working).
MUST=$(curl -fsS "$API/auth/me" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["must_change_password"])')
if [ "$MUST" = True ]; then
  if [ -z "${NEW_ADMIN_PASSWORD:-}" ]; then
    echo "  the admin must change the password first: log in to the web UI, or set NEW_ADMIN_PASSWORD" >&2
    exit 1
  fi
  echo "Forced password change of $ADMIN_USER:"
  OLD=$TOKEN
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$API/devices" -H "Authorization: Bearer $OLD")" = 403 ]
  TOKEN=$(ADMIN_PASSWORD="$ADMIN_PASSWORD" NEW_ADMIN_PASSWORD="$NEW_ADMIN_PASSWORD" python3 -c '
import json, os
print(json.dumps({"current_password": os.environ["ADMIN_PASSWORD"], "new_password": os.environ["NEW_ADMIN_PASSWORD"]}))' |
    curl -sS -X POST "$API/auth/password" -H "Authorization: Bearer $OLD" -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; r=json.load(sys.stdin); "access_token" in r or sys.exit("  NEW_ADMIN_PASSWORD refused: %s" % r.get("detail")); print(r["access_token"])')
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$API/auth/me" -H "Authorization: Bearer $OLD")" = 401 ]
  ADMIN_PASSWORD=$NEW_ADMIN_PASSWORD
  echo "  OK (the old session ended)"
fi

HOST="smoke-$(date +%s)"
echo "Create device $HOST:"
ID=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"hostname\":\"$HOST\",\"management_ip\":\"192.0.2.10\",\"vendor\":\"Test\",\"device_type\":\"switch\"}" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "  id=$ID"

echo "Alerts:"
curl -fsS "$API/alerts/summary" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; s=json.load(sys.stdin); print("  active:", s); assert {"critical","warning","info","open"} <= set(s)'
curl -fsS -X POST "$API/alerts/evaluate" -H "Authorization: Bearer $TOKEN" >/dev/null
echo "  OK"

echo "List and delete the test device:"
curl -fsS "$API/devices?search=$HOST" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; assert json.load(sys.stdin)["total"] == 1'
curl -fsS -X DELETE "$API/devices/$ID" -H "Authorization: Bearer $TOKEN"
echo "  OK"

# Optional: real SNMP discovery through the worker. Set SNMP_HOST (and SNMP_PORT,
# SNMP_COMMUNITY) to a device or simulator the worker container can reach.
if [ -n "${SNMP_HOST:-}" ]; then
  echo "SNMP discovery of $SNMP_HOST:${SNMP_PORT:-161}:"
  CRED=$(curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"smoke-$HOST\",\"kind\":\"snmp-v2c\",\"community\":\"${SNMP_COMMUNITY:-public}\"}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"hostname\":\"snmp-$HOST\",\"management_ip\":\"$SNMP_HOST\",\"snmp_port\":${SNMP_PORT:-161},\"vendor\":\"?\",\"device_type\":\"switch\",\"credential_id\":$CRED}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  STATUS=pending
  for _ in $(seq 1 30); do
    STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
    [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
    sleep 2
  done
  echo "  run: $STATUS"
  [ "$STATUS" = success ]
  curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("  ", d["vendor"], d["model"], d["firmware_version"]); assert d["status"] == "online"'
  curl -fsS "$API/devices/$DEV/inventory" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; i=json.load(sys.stdin); print("   inventory:", len(i), "components"); assert i'
  curl -fsS "$API/devices/$DEV/health" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; h=json.load(sys.stdin); print("   health:", h["status"], len(h["sensors"]), "readings")'
  curl -fsS "$API/topology" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; t=json.load(sys.stdin); print("   topology:", len(t["nodes"]), "nodes,", len(t["edges"]), "edges"); assert t["edges"]'
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

# Optional: SSH (CLI) discovery through the worker. Set SSH_HOST, SSH_USER and
# SSH_PASSWORD (and SSH_PORT, SSH_PLATFORM, SSH_ENABLE_SECRET).
if [ -n "${SSH_HOST:-}" ]; then
  echo "SSH discovery of $SSH_HOST:${SSH_PORT:-22}:"
  CRED=$(SSH_CRED_NAME="ssh-$HOST" python3 -c '
import json, os
body = {"name": os.environ["SSH_CRED_NAME"], "kind": "ssh",
        "username": os.environ["SSH_USER"], "password": os.environ["SSH_PASSWORD"]}
if os.environ.get("SSH_ENABLE_SECRET"):
    body["enable_secret"] = os.environ["SSH_ENABLE_SECRET"]
print(json.dumps(body))' |
    curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  PLATFORM=${SSH_PLATFORM:+\"$SSH_PLATFORM\"}
  DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"hostname\":\"ssh-$HOST\",\"management_ip\":\"$SSH_HOST\",\"ssh_port\":${SSH_PORT:-22},\"ssh_platform\":${PLATFORM:-null},\"vendor\":\"?\",\"device_type\":\"switch\",\"ssh_credential_id\":$CRED}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  # "Test connection" (through the API container, as the button does): TCP, handshake, login.
  curl -fsS -X POST "$API/devices/$DEV/test-connection" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; [print("   test", s["name"], "ok" if s["ok"] else "FAILED", s["detail"]) for s in r["steps"]]; assert r["method"] == "ssh" and r["ok"]'
  curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  STATUS=pending
  for _ in $(seq 1 45); do
    STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
    [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
    sleep 2
  done
  echo "  run: $STATUS"
  [ "$STATUS" = success ]
  curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("  ", d["discovery_plugin"], d["vendor"], d["model"], d["firmware_version"]); assert d["status"] == "online" and d["firmware_version"]'
  # The host key was learned (policy tofu) - unless the policy is off.
  curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("   host key:", d["ssh_host_key_fingerprint"])'
  # Firmware pre-check (dry run): no approval, read-only commands through the worker.
  PLAT=$(curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["ssh_platform"] or "cisco_ios")')
  VENDOR=$(curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["vendor"])')
  IMAGE=$(curl -fsS -X POST "$API/firmware/images" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"vendor\":\"$VENDOR\",\"platform\":\"$PLAT\",\"version\":\"99.1.1\",\"filename\":\"smoke-test.bin\",\"source_url\":\"http://files.example.invalid/smoke-test.bin\"}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  JOB=$(curl -fsS -X POST "$API/jobs/firmware-upgrade" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"image_id\":$IMAGE,\"device_ids\":[$DEV],\"dry_run\":true}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  for _ in $(seq 1 45); do
    JSTATUS=$(curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    case "$JSTATUS" in succeeded|failed|cancelled) break ;; esac
    sleep 2
  done
  curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; j=json.load(sys.stdin); t=j["targets"][0]; print("   pre-check job:", j["status"], "-", t["message"]); assert j["status"] == "succeeded"'
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/firmware/images/$IMAGE" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

# Optional: Fibre Channel switches over SSH, one per fabric. Set SAN_PORTS ("2203 2204":
# tests/sshsim.py serves a Brocade on 2203 and a Cisco MDS on 2204) with SSH_HOST,
# SSH_USER and SSH_PASSWORD. The platform is detected.
if [ -n "${SAN_PORTS:-}" ] && [ -n "${SSH_HOST:-}" ]; then
  echo "SAN discovery of $SSH_HOST ports $SAN_PORTS:"
  CRED=$(python3 -c '
import json, os
print(json.dumps({"name": "ssh-san-smoke", "kind": "ssh",
                  "username": os.environ["SSH_USER"], "password": os.environ["SSH_PASSWORD"]}))' |
    curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  SAN_DEVS=""
  for PORT in $SAN_PORTS; do
    DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' \
      -d "{\"hostname\":\"san-$PORT\",\"management_ip\":\"$SSH_HOST\",\"ssh_port\":$PORT,\"vendor\":\"?\",\"device_type\":\"other\",\"ssh_credential_id\":$CRED}" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
    SAN_DEVS="$SAN_DEVS $DEV"
    curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  done
  for DEV in $SAN_DEVS; do
    STATUS=pending
    for _ in $(seq 1 60); do
      STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
        python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
      [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
      sleep 2
    done
    [ "$STATUS" = success ]
    curl -fsS "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; d=json.load(sys.stdin); print("  ", d["hostname"], d["discovery_plugin"], d["model"], d["firmware_version"]); assert d["device_type"] == "san-switch"'
  done
  curl -fsS "$API/san/fabrics" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; f=json.load(sys.stdin); [print("   fabric", x["name"], x["initiators"], "initiators,", x["targets"], "targets") for x in f]; assert len(f) >= 2'
  curl -fsS "$API/san/redundancy" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; r=json.load(sys.stdin); print("   redundancy:", ", ".join(g["name"] + " " + g["status"] for g in r["groups"])); assert r["groups"]'
  for DEV in $SAN_DEVS; do
    curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  done
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

# Optional: storage array over its REST API (NetApp ONTAP or tests/ontapsim.py).
# Set ONTAP_HOST, ONTAP_USER and ONTAP_PASSWORD (and ONTAP_PORT, ONTAP_VERIFY_TLS=false for a
# self-signed certificate). Discovers the array and runs a provisioning dry run and an ONTAP
# update pre-check (no change).
if [ -n "${ONTAP_HOST:-}" ]; then
  echo "Storage API discovery of $ONTAP_HOST:${ONTAP_PORT:-443}:"
  CRED=$(ONTAP_CRED_NAME="api-$HOST" python3 -c '
import json, os
print(json.dumps({"name": os.environ["ONTAP_CRED_NAME"], "kind": "api",
                  "username": os.environ["ONTAP_USER"], "password": os.environ["ONTAP_PASSWORD"]}))' |
    curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"hostname\":\"api-$HOST\",\"management_ip\":\"$ONTAP_HOST\",\"vendor\":\"NetApp\",\"device_type\":\"storage\",\"api_credential_id\":$CRED,\"api_port\":${ONTAP_PORT:-443},\"api_verify_tls\":${ONTAP_VERIFY_TLS:-true}}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  STATUS=pending
  for _ in $(seq 1 45); do
    STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
    [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
    sleep 2
  done
  echo "  run: $STATUS"
  [ "$STATUS" = success ]
  # Pick a running SVM and the aggregate with the most free space for the dry run.
  PLAN=$(curl -fsS "$API/storage/systems/$DEV" -H "Authorization: Bearer $TOKEN" | python3 -c '
import json, sys
s = json.load(sys.stdin)
print("  ", s["hostname"], s["model"], s["firmware_version"], "-", s["pool_count"], "aggregates,",
      s["svm_count"], "SVMs,", s["volume_count"], "volumes", file=sys.stderr)
svm = next(v["name"] for v in s["svms"] if v["state"] == "running")
pool = max(s["pools"], key=lambda p: p["available_bytes"] or 0)["name"]
print(json.dumps({"device_id": s["device_id"], "operation": "create-volume", "svm": svm,
                  "name": "dcm_smoke_test", "pool": pool, "size_gib": 1, "protocol": "none",
                  "dry_run": True}))')
  JOB=$(echo "$PLAN" | curl -fsS -X POST "$API/jobs/storage" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  for _ in $(seq 1 45); do
    JSTATUS=$(curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    case "$JSTATUS" in succeeded|failed|cancelled) break ;; esac
    sleep 2
  done
  curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; j=json.load(sys.stdin); t=j["targets"][0]; print("   storage dry run:", j["status"], "-", t["message"]); assert j["status"] == "succeeded"'
  # Update readiness: HA, aggregates, LIFs, SAN paths... read-only.
  curl -fsS -X POST "$API/storage/systems/$DEV/readiness" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; r=json.load(sys.stdin); print("   readiness:", "ready" if r["ready"] else "NOT ready", "-", r["summary"]); assert r["checks"]'
  # ONTAP update pre-check (dry run): reads the cluster version, nodes and packages only.
  IMAGE=$(curl -fsS -X POST "$API/firmware/images" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"vendor":"NetApp","platform":"netapp_ontap","version":"99.1.1","filename":"smoke_q_image.tgz","source_url":"http://files.example.invalid/smoke_q_image.tgz"}' |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  JOB=$(curl -fsS -X POST "$API/jobs/firmware-upgrade" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"image_id\":$IMAGE,\"device_ids\":[$DEV],\"dry_run\":true}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  for _ in $(seq 1 45); do
    JSTATUS=$(curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
    case "$JSTATUS" in succeeded|failed|cancelled) break ;; esac
    sleep 2
  done
  curl -fsS "$API/jobs/$JOB" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; j=json.load(sys.stdin); t=j["targets"][0]; print("   ONTAP update pre-check:", j["status"], "-", t["message"]); assert j["status"] == "succeeded"'
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/firmware/images/$IMAGE" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

# Adds a device of type hypervisor with an API credential and discovers it; sets CRED and DEV.
# Arguments: name, address, port, user, password, verify TLS, API platform, vendor.
api_discover() {
  local name=$1 address=$2 port=$3 user=$4 password=$5 verify=$6 platform=$7 vendor=$8
  CRED=$(CRED_NAME="$name" CRED_USER="$user" CRED_PASSWORD="$password" python3 -c '
import json, os
print(json.dumps({"name": os.environ["CRED_NAME"], "kind": "api",
                  "username": os.environ["CRED_USER"], "password": os.environ["CRED_PASSWORD"]}))' |
    curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d @- |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d "{\"hostname\":\"$name\",\"management_ip\":\"$address\",\"vendor\":\"$vendor\",\"device_type\":\"hypervisor\",\"api_platform\":\"$platform\",\"api_credential_id\":$CRED,\"api_port\":$port,\"api_verify_tls\":$verify}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  STATUS=pending
  for _ in $(seq 1 60); do
    STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
    [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
    sleep 2
  done
  echo "  run: $STATUS"
  [ "$STATUS" = success ]
}

# Discovers a virtualisation manager through its API and prints its inventory, read only.
# Arguments: as api_discover.
compute_check() {
  echo "Compute inventory from $2:$3 ($7):"
  api_discover "$@"
  curl -fsS "$API/compute/summary" -H "Authorization: Bearer $TOKEN" | DEV=$DEV python3 -c '
import json, os, sys
s = json.load(sys.stdin)
m = next(m for m in s["managers"] if m["device_id"] == int(os.environ["DEV"]))
print("  ", m["hostname"], m["model"], m["version"], "-", m["clusters"], "cluster(s),", m["hosts"],
      "host(s),", m["vms"], "VM(s)")
assert m["hosts"] > 0'
  curl -fsS "$API/compute/vms?device_id=$DEV&limit=1" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; v=json.load(sys.stdin); print("   first VM:", v["items"][0]["name"] if v["items"] else "-", "of", v["total"])'
  curl -fsS "$API/compute/connections?device_id=$DEV" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; c=json.load(sys.stdin); print("   connections:", len(c), "(" + str(sum(x["status"] == "matched" for x in c)), "matched)")'
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
}

# Optional: VMware vCenter / ESXi (or govmomi's vcsim: python -m tests.vcsim). Set
# VCENTER_HOST, VCENTER_USER and VCENTER_PASSWORD (and VCENTER_PORT, VCENTER_VERIFY_TLS=false
# for a self-signed certificate).
if [ -n "${VCENTER_HOST:-}" ]; then
  compute_check "vcenter-$HOST" "$VCENTER_HOST" "${VCENTER_PORT:-443}" "$VCENTER_USER" \
    "$VCENTER_PASSWORD" "${VCENTER_VERIFY_TLS:-true}" vmware_vcenter VMware
fi

# Optional: a Microsoft Hyper-V host or failover cluster node over WinRM (or the simulator:
# python -m tests.winrmsim). Set HYPERV_HOST, HYPERV_USER (DOMAIN\user) and HYPERV_PASSWORD
# (and HYPERV_PORT, default 5986, HYPERV_VERIFY_TLS=false for a self-signed certificate).
if [ -n "${HYPERV_HOST:-}" ]; then
  compute_check "hyperv-$HOST" "$HYPERV_HOST" "${HYPERV_PORT:-5986}" "$HYPERV_USER" \
    "$HYPERV_PASSWORD" "${HYPERV_VERIFY_TLS:-true}" microsoft_hyperv Microsoft
fi

# Optional: HPE Morpheus VM Essentials (or Morpheus Enterprise) over its REST API (or the
# simulator: python -m tests.morpheussim). Set MORPHEUS_HOST, MORPHEUS_USER and
# MORPHEUS_PASSWORD (and MORPHEUS_PORT, MORPHEUS_VERIFY_TLS=false for a self-signed certificate).
if [ -n "${MORPHEUS_HOST:-}" ]; then
  compute_check "morpheus-$HOST" "$MORPHEUS_HOST" "${MORPHEUS_PORT:-443}" "$MORPHEUS_USER" \
    "$MORPHEUS_PASSWORD" "${MORPHEUS_VERIFY_TLS:-true}" hpe_morpheus HPE
fi

# Optional: an HPE SimpliVity federation through the REST API of any of its OmniStack Virtual
# Controllers (or the simulator: python -m tests.simplivitysim). Set SIMPLIVITY_HOST,
# SIMPLIVITY_USER and SIMPLIVITY_PASSWORD (and SIMPLIVITY_PORT, SIMPLIVITY_VERIFY_TLS=false for a
# self-signed certificate). Prints the checks: versions, Arbiter, controllers, federation, storage.
if [ -n "${SIMPLIVITY_HOST:-}" ]; then
  echo "SimpliVity federation from $SIMPLIVITY_HOST:${SIMPLIVITY_PORT:-443}:"
  api_discover "simplivity-$HOST" "$SIMPLIVITY_HOST" "${SIMPLIVITY_PORT:-443}" "$SIMPLIVITY_USER" \
    "$SIMPLIVITY_PASSWORD" "${SIMPLIVITY_VERIFY_TLS:-true}" hpe_simplivity HPE
  curl -fsS "$API/compute/hci?device_id=$DEV" -H "Authorization: Bearer $TOKEN" | python3 -c '
import json, sys
o = json.load(sys.stdin)
f = o["federations"][0]
print("  ", f["hostname"], "OmniStack", ", ".join(f["versions"]), "-", f["clusters"], "cluster(s),",
      f["hosts"], "node(s),", len(o["datastores"]), "datastore(s)")
for c in o["clusters"]:
    print("   cluster", c["name"], c["version"], "Arbiter", c["arbiter_address"] or "-",
          "connected" if c["arbiter_connected"] else "not connected")
for x in f["checks"]:
    if x["severity"] != "ok":
        print("  ", x["severity"], x["area"], x["target"] + ":", x["message"])
print("  ", f["errors"], "error(s),", f["warnings"], "warning(s)")
assert f["hosts"] > 0 and {x["area"] for x in f["checks"]} >= {"version", "arbiter", "storage"}'
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

# Optional: an SSH credential whose secret is in Vault (the app must have VAULT_ADDR...).
# Set VAULT_SSH_PATH to a KV secret with username/password for SSH_HOST:SSH_PORT.
if [ -n "${VAULT_SSH_PATH:-}" ] && [ -n "${SSH_HOST:-}" ]; then
  echo "SSH discovery with the secret in Vault ($VAULT_SSH_PATH):"
  curl -fsS "$API/vault/status" -H "Authorization: Bearer $TOKEN" |
    python3 -c 'import json,sys; s=json.load(sys.stdin); print("   vault:", s["address"], s["version"], s["auth_method"], s["error"] or "ok"); assert s["authenticated"]'
  CRED=$(curl -fsS -X POST "$API/credentials" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -d "{\"name\":\"vault-$HOST\",\"kind\":\"ssh\",\"vault_path\":\"$VAULT_SSH_PATH\"}" |
    python3 -c 'import json,sys; c=json.load(sys.stdin); assert c["secret_source"] == "vault"; print(c["id"])')
  PLATFORM=${SSH_PLATFORM:+\"$SSH_PLATFORM\"}
  DEV=$(curl -fsS -X POST "$API/devices" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    -d "{\"hostname\":\"vault-$HOST\",\"management_ip\":\"$SSH_HOST\",\"ssh_port\":${SSH_PORT:-22},\"ssh_platform\":${PLATFORM:-null},\"vendor\":\"?\",\"device_type\":\"switch\",\"ssh_credential_id\":$CRED}" |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  curl -fsS -X POST "$API/devices/$DEV/discover" -H "Authorization: Bearer $TOKEN" >/dev/null
  for _ in $(seq 1 45); do
    STATUS=$(curl -fsS "$API/devices/$DEV/discovery-runs" -H "Authorization: Bearer $TOKEN" |
      python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print(r["status"]); r["error"] and print(r["error"], file=sys.stderr)')
    [ "$STATUS" = success ] || [ "$STATUS" = failed ] && break
    sleep 2
  done
  echo "  run: $STATUS"
  [ "$STATUS" = success ]
  curl -fsS -X DELETE "$API/devices/$DEV" -H "Authorization: Bearer $TOKEN"
  curl -fsS -X DELETE "$API/credentials/$CRED" -H "Authorization: Bearer $TOKEN"
  echo "  OK"
fi

echo "Data center diagram:"
curl -fsS "$API/topology/datacenter" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); c=d["counts"]; print("  ", ", ".join(f"{k} {v}" for k, v in sorted(c.items())), "-", len(d["groups"]), "group(s)"); assert {"nodes", "groups", "edges", "counts"} <= set(d)'

echo "Audit trail:"
curl -fsS "$API/audit?target_type=devices&action=create_device&limit=5" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import json,sys; a=json.load(sys.stdin); print("  device creations recorded:", a["total"]); assert a["total"] >= 1 and a["items"][0]["username"]'
curl -fsS "$API/audit/export.csv?action=login" -H "Authorization: Bearer $TOKEN" |
  python3 -c 'import sys; rows=sys.stdin.read().splitlines(); assert rows[0].startswith("at,username") and len(rows) > 1; print("  CSV export:", len(rows) - 1, "login(s)")'

echo "Smoke test passed."
