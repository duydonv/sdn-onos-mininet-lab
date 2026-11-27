#!/usr/bin/env bash
# test_blocking.sh - Kiểm chứng tự động Chặn & gỡ chặn luồng chọn lọc (L3 & L4)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

echo "== 1. Chờ ONOS sẵn sàng"
./scripts/wait_onos.sh 120

if ! docker compose exec -T mininet test -d /workspace/tests; then
  docker compose up -d --wait mininet
fi

echo
echo "== 2. Dựng topology hình thoi 4S-4H & kiểm chứng Chặn/Gỡ chặn (L3 + L4)"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
docker compose exec -T \
  -e ONOS_URL="${ONOS_URL:-http://127.0.0.1:8181}" \
  -e ONOS_USER="${ONOS_USER:-onos}" \
  -e ONOS_PASS="${ONOS_PASS:-rocks}" \
  mininet python3 /workspace/tests/test_blocking.py
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
