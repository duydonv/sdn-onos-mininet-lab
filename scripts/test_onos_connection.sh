#!/usr/bin/env bash
# test_onos_connection.sh - Kiểm chứng kết nối cơ bản: ONOS GUI/REST + Mininet nối ONOS + phát hiện topology + pingall
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

ONOS_URL="${ONOS_URL:-http://127.0.0.1:8181}"
ONOS_USER="${ONOS_USER:-onos}"
ONOS_PASS="${ONOS_PASS:-rocks}"

echo "== 1. Trạng thái container"
docker compose ps

echo
echo "== 2. Kiểm tra ONOS Web GUI & REST API"
./scripts/wait_onos.sh 120
gui_code=$(curl -sL -o /dev/null -w '%{http_code}' -u "${ONOS_USER}:${ONOS_PASS}" "${ONOS_URL}/onos/ui/")
echo "  HTTP /onos/ui/      : $gui_code"
docs_code=$(curl -sL -o /dev/null -w '%{http_code}' -u "${ONOS_USER}:${ONOS_PASS}" "${ONOS_URL}/onos/v1/docs/")
echo "  HTTP /onos/v1/docs/ : $docs_code"
if [[ "$gui_code" != "200" ]]; then
  echo "[FAIL] ONOS Web GUI không phản hồi bình thường (HTTP $gui_code)" >&2
  exit 1
fi

echo
echo "== 3. Kiểm tra Mininet (tree,depth=2,fanout=2) nối ONOS (OpenFlow 1.3)"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

docker compose exec -T mininet python3 - <<'PY'
import sys
import time
import requests
from mininet.net import Mininet
from mininet.node import RemoteController, OVSSwitch
from mininet.topolib import TreeTopo
from mininet.log import setLogLevel

setLogLevel("info")
auth = ("onos", "rocks")
base = "http://127.0.0.1:8181/onos/v1"

net = Mininet(
    topo=TreeTopo(depth=2, fanout=2),
    controller=lambda name: RemoteController(name, ip="127.0.0.1", port=6653),
    switch=lambda name, **kw: OVSSwitch(name, protocols="OpenFlow13", **kw),
)
try:
    net.start()
    # Chờ switch bắt tay OpenFlow 1.3 và ONOS phát hiện link qua LLDP
    time.sleep(5)
    loss = net.pingAll()
    time.sleep(2)

    devices = [d for d in requests.get(f"{base}/devices", auth=auth, timeout=5).json().get("devices", []) if d.get("available")]
    links = [l for l in requests.get(f"{base}/links", auth=auth, timeout=5).json().get("links", []) if l.get("state") == "ACTIVE"]
    hosts = requests.get(f"{base}/hosts", auth=auth, timeout=5).json().get("hosts", [])

    print(f"\n[ONOS API] switches online : {len(devices)} ({', '.join(sorted(d['id'] for d in devices))})")
    print(f"[ONOS API] active links    : {len(links)} (mỗi liên kết song công = 2 hướng)")
    print(f"[ONOS API] discovered hosts: {len(hosts)} ({', '.join(sorted(h['ipAddresses'][0] for h in hosts if h.get('ipAddresses')))})")
    print(f"[Mininet ] pingAll loss    : {loss}%")

    if loss != 0.0 or len(devices) < 3 or len(links) < 4 or len(hosts) < 4:
        print("[FAIL] Chưa đạt điều kiện kết nối cơ bản ONOS - Mininet!", file=sys.stderr)
        sys.exit(1)
    print("\n=> KIỂM CHỨNG KẾT NỐI ONOS & PHÁT HIỆN TOPOLOGY: ĐẠT!")
finally:
    net.stop()
PY

docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
