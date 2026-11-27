#!/usr/bin/env bash
# capture_openflow.sh - Bắt gói OpenFlow 1.3 trên cổng 6653 (loopback lo) cho Wireshark
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

OUT_FILE="${1:-docs/evidence/openflow_demo.pcap}"

echo "== 1. Chờ ONOS sẵn sàng"
./scripts/wait_onos.sh 120

if ! docker compose exec -T mininet test -d /workspace/tests; then
  docker compose up -d --wait mininet
fi

echo
echo "== 2. Bắt gói OpenFlow 1.3 (lo, tcp port 6653) trong khi chạy chuỗi kịch bản mẫu"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
docker compose exec -T \
  -e ONOS_URL="${ONOS_URL:-http://127.0.0.1:8181}" \
  -e ONOS_USER="${ONOS_USER:-onos}" \
  -e ONOS_PASS="${ONOS_PASS:-rocks}" \
  mininet python3 /workspace/tests/capture_openflow.py

mkdir -p "$(dirname "$OUT_FILE")"
docker compose exec -T mininet cat /tmp/openflow_demo.pcap > "$OUT_FILE"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

size_bytes=$(wc -c < "$OUT_FILE")
echo
echo "== Hoàn tất! File capture đã lưu tại: $OUT_FILE (${size_bytes} bytes)"
if command -v wireshark >/dev/null 2>&1; then
  echo "   Mở ngay bằng: wireshark $OUT_FILE &"
else
  echo "   (Chưa cài Wireshark trên host; cài bằng: sudo ./scripts/install_host.sh --with-wireshark)"
fi
echo "   Xem bộ lọc gợi ý cho từng loại bản tin trong: docs/evidence/wireshark_guide.md"
