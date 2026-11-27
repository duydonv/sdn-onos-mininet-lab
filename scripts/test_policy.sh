#!/usr/bin/env bash
# test_policy.sh - Kiểm chứng tự động Định tuyến theo chính sách (Policy Routing)
set -euo pipefail

SAVE_EVIDENCE="${SAVE_EVIDENCE:-0}"
for arg in "$@"; do
  case "$arg" in
    --save) SAVE_EVIDENCE=1 ;;
    -h|--help)
      echo "Cách dùng: $0 [--save]  (hoặc đặt SAVE_EVIDENCE=1 để ghi đè docs/evidence/policy_measurements.md)"
      exit 0
      ;;
    *) echo "Tham số không hợp lệ: $arg (chỉ hỗ trợ --save)" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

echo "== 1. Chờ ONOS sẵn sàng"
./scripts/wait_onos.sh 120

if ! docker compose exec -T mininet test -d /workspace/tests; then
  docker compose up -d --wait mininet
fi

echo
echo "== 2. Dựng topology hình thoi 4S-4H & kiểm chứng Policy Routing"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
docker compose exec -T \
  -e ONOS_URL="${ONOS_URL:-http://127.0.0.1:8181}" \
  -e ONOS_USER="${ONOS_USER:-onos}" \
  -e ONOS_PASS="${ONOS_PASS:-rocks}" \
  mininet python3 /workspace/tests/test_policy.py

if [[ "$SAVE_EVIDENCE" == "1" ]]; then
  mkdir -p docs/evidence
  docker compose exec -T mininet cat /tmp/policy_measurements.md > docs/evidence/policy_measurements.md
  echo "== Đã cập nhật bảng số liệu tại: docs/evidence/policy_measurements.md"
else
  echo "== Giữ nguyên docs/evidence/policy_measurements.md (chạy kèm SAVE_EVIDENCE=1 hoặc --save nếu muốn ghi đè)"
fi
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
