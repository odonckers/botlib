#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

TMP_BASE="/tmp"
if [ -d /private/tmp ]; then
    TMP_BASE="/private/tmp"
fi
TMP_DIR="$(mktemp -d "${TMP_BASE}/botlib-v.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "==> Checking generated server envelope tags"
python3 testing/blood/schema.py --check

echo "==> Fetching locked Blood dependencies"
blood pkg fetch

echo "==> blood check"
blood check

echo "==> blood test --engine vm"
blood test --engine vm

echo "==> blood test --engine native"
blood test --engine native

echo "==> blood lint"
blood lint

echo "==> Building probe.main (--dev)"
blood build probe.main --dev -o "${TMP_DIR}/wire-probe"

echo "==> Running offline local socket probe"
python3 testing/blood/local.py "${TMP_DIR}/wire-probe"

echo "==> Running offline direct socket probe"
python3 testing/blood/direct.py "${TMP_DIR}/wire-probe"

echo "==> Running offline two-process Wire v1 corpus replay"
python3 testing/blood/replay.py "${TMP_DIR}/wire-probe"

echo "==> Running offline TCP loopback and stdio bridge probe"
python3 testing/blood/remote.py "${TMP_DIR}/wire-probe"

echo "==> Building botroute.main (--dev)"
blood build botroute.main --dev -o "${TMP_DIR}/botlib-route"

echo "==> Verifying botroute refuses missing host without protocol bytes"
mkdir -p "${TMP_DIR}/empty-config"
code=0
XDG_CONFIG_HOME="${TMP_DIR}/empty-config" "${TMP_DIR}/botlib-route" --host missing > "${TMP_DIR}/route-wire" || code=$?
test "$code" -eq 2
test ! -s "${TMP_DIR}/route-wire"
echo "PASS botroute missing host refused (exit 2, empty wire)"

if [ -n "${BOTD_BIN:-}" ]; then
    echo "==> Running live test against pure-Blood botd (${BOTD_BIN})"
    python3 testing/blood/live.py "${TMP_DIR}/wire-probe"
    echo "==> All offline and live checks passed"
else
    echo "==> All offline checks passed (set BOTD_BIN to run live test)"
fi
