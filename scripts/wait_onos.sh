#!/usr/bin/env bash
# wait_onos.sh - Chờ ONOS REST API sẵn sàng và xác nhận các app cốt lõi đã ACTIVE
# Cách dùng: ./scripts/wait_onos.sh [timeout_seconds]
set -euo pipefail

ONOS_URL="${ONOS_URL:-http://127.0.0.1:8181}"
ONOS_USER="${ONOS_USER:-onos}"
ONOS_PASS="${ONOS_PASS:-rocks}"
TIMEOUT="${1:-180}"
REQUIRED_APPS=(
  org.onosproject.drivers
  org.onosproject.openflow
  org.onosproject.gui2
  org.onosproject.fwd
  org.onosproject.proxyarp
)

echo "Đang chờ ONOS tại $ONOS_URL (tối đa ${TIMEOUT}s)..."
START_TS=$(date +%s)

while true; do
  NOW_TS=$(date +%s)
  ELAPSED=$((NOW_TS - START_TS))
  if (( ELAPSED >= TIMEOUT )); then
    echo "[LỖI] Quá ${TIMEOUT}s nhưng ONOS vẫn chưa sẵn sàng." >&2
    echo "      Xem log: docker compose logs --tail=80 onos" >&2
    exit 1
  fi

  if resp=$(curl -sf -u "${ONOS_USER}:${ONOS_PASS}" "${ONOS_URL}/onos/v1/applications" 2>/dev/null); then
    # Kiểm tra toàn bộ app yêu cầu đã ở trạng thái ACTIVE
    missing=$(python3 -c '
import json, sys
data = json.loads(sys.stdin.read())
active = {a["name"] for a in data.get("applications", []) if a.get("state") == "ACTIVE"}
req = sys.argv[1:]
print(" ".join([r for r in req if r not in active]))
' "${REQUIRED_APPS[@]}" <<<"$resp" 2>/dev/null || echo "PARSE_ERR")

    if [[ -z "$missing" ]]; then
      echo "[OK] ONOS đã sẵn sàng sau ${ELAPSED}s. Các app đã ACTIVE:"
      for app in "${REQUIRED_APPS[@]}"; do
        echo "     - $app"
      done
      exit 0
    fi
    printf '  [%3ds] API đã phản hồi, chờ app ACTIVE: %s\n' "$ELAPSED" "$missing"
  else
    printf '  [%3ds] Đang khởi động Karaf / REST API...\n' "$ELAPSED"
  fi
  sleep 5
done
