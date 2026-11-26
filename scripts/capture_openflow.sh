#!/usr/bin/env bash
# capture_openflow.sh - Tự động bắt gói OpenFlow 1.3 trên cổng 6653 (loopback lo)
# Sinh file docs/evidence/openflow_demo.pcap (gitignored) chứa đầy đủ các loại bản tin chuẩn
# để mở trực tiếp trong Wireshark chụp ảnh minh họa cho báo cáo:
#   - OFPT_HELLO / OFPT_FEATURES_REPLY (kết nối switch)
#   - OFPT_PACKET_IN / OFPT_PACKET_OUT (LLDP & ping đầu tiên)
#   - OFPT_FLOW_MOD (cài Policy Routing & luật chặn DROP)
#   - OFPT_PORT_STATUS (đánh sập & khôi phục link s1-s2)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

OUT_FILE="${1:-docs/evidence/openflow_demo.pcap}"

echo "== 1. Chờ ONOS sẵn sàng"
./scripts/wait_onos.sh 120

echo
echo "== 2. Bắt gói OpenFlow 1.3 (lo, tcp port 6653) trong khi chạy chuỗi kịch bản mẫu"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

docker compose exec -T mininet python3 - <<'PY'
import subprocess
import sys
import time

sys.path.insert(0, "/workspace")

from mininet.link import TCLink
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from app.onos_client import ONOSClient
from app.policy_engine import PolicyEngine
from topo.diamond_topo import (
    DiamondTopo,
    disable_ipv6_hosts,
    disable_ipv6_switch_intfs,
    wait_for_onos_topology,
)

setLogLevel("warning")
PCAP_TMP = "/tmp/openflow_demo.pcap"

# Khởi động tcpdump (-U ghi ngay từng gói) TRƯỚC khi switch kết nối ONOS để bắt trọn HELLO & FEATURES_REPLY
cap = subprocess.Popen(
    ["tcpdump", "-U", "-i", "lo", "-s", "0", "-w", PCAP_TMP, "tcp", "port", "6653"],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)
time.sleep(0.8)

net = Mininet(
    topo=DiamondTopo(use_tc=False),
    controller=lambda name: RemoteController(name, ip="127.0.0.1", port=6653),
    switch=OVSSwitch,
    link=TCLink,
    autoSetMacs=False,
    build=False,
)
engine = PolicyEngine(ONOSClient("http://127.0.0.1:8181", "onos", "rocks"))

try:
    print("  [1/5] Dựng topo & bắt tay OpenFlow 1.3 (HELLO / FEATURES_REPLY)...", flush=True)
    net.build()
    disable_ipv6_hosts(net)
    disable_ipv6_switch_intfs(net)
    net.start()
    disable_ipv6_switch_intfs(net)
    wait_for_onos_topology("http://127.0.0.1:8181", "onos", "rocks", timeout=45)

    print("  [2/5] Gửi ping lần đầu tạo PACKET_IN / PACKET_OUT / FLOW_MOD (fwd)...", flush=True)
    net.pingAll()
    time.sleep(1.0)

    print("  [3/5] Cài Policy Routing + luật chặn DROP tạo OFPT_FLOW_MOD...", flush=True)
    engine.apply_policy(fast_branch="s2", slow_branch="s3")
    engine.block_flow("h2", "h3")
    time.sleep(1.0)

    print("  [4/5] Đánh sập & bật lại link s1-s2 tạo OFPT_PORT_STATUS...", flush=True)
    net.configLinkStatus("s1", "s2", "down")
    time.sleep(1.5)
    net.configLinkStatus("s1", "s2", "up")
    time.sleep(1.5)

    print("  [5/5] Dọn rule & kết thúc phiên bắt gói...", flush=True)
    engine.reset_all()
    time.sleep(0.8)
finally:
    net.stop()
    cap.terminate()
    try:
        _, err = cap.communicate(timeout=5)
        for line in err.decode("utf-8", errors="replace").splitlines():
            if "packets captured" in line or "packets received" in line:
                print(f"  [tcpdump] {line}")
    except subprocess.TimeoutExpired:
        cap.kill()
PY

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
