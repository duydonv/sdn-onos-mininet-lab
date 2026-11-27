#!/usr/bin/env bash
# test_blocking.sh - Kiểm chứng tự động Chặn & gỡ chặn luồng chọn lọc (L3 & L4) qua app/sdnctl.py
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

echo "== 1. Chờ ONOS sẵn sàng"
./scripts/wait_onos.sh 120

echo
echo "== 2. Dựng topology hình thoi 4S-4H & kiểm chứng Chặn/Gỡ chặn (L3 + L4)"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

docker compose exec -T mininet python3 - <<'PY'
import json
import re
import subprocess
import sys
import time

sys.path.insert(0, "/workspace")

from mininet.link import TCLink
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from topo.diamond_topo import (
    DiamondTopo,
    disable_ipv6_hosts,
    disable_ipv6_switch_intfs,
    start_demo_services,
    stop_demo_services,
    wait_for_onos_topology,
)

setLogLevel("warning")
SDNCTL = ["python3", "/workspace/app/sdnctl.py"]


def run_ctl(*args: str, parse_json: bool = False):
    cmd = SDNCTL + (["--json"] if parse_json else []) + list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Lệnh {' '.join(cmd)} lỗi ({proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout) if parse_json else proc.stdout.strip()


def parse_loss_pct(out: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", out)
    return float(m.group(1)) if m else None


def ping_ok(host, dst_ip: str, count: int = 3) -> bool:
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    return parse_loss_pct(out) == 0.0 and "rtt min/avg/max" in out


def ping_blocked(host, dst_ip: str, count: int = 3) -> bool:
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    return parse_loss_pct(out) == 100.0


def curl_ok(host, url: str = "http://10.0.0.3/") -> bool:
    out = host.cmd(f"curl -sf --max-time 3 {url}")
    return "SDN Lab Web Server" in out


def wait_blocks_added(expected_count: int, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rules = run_ctl("blocks", parse_json=True)
        if len(rules) == expected_count and all(r.get("state") == "ADDED" for r in rules):
            return rules
        time.sleep(0.25)
    return run_ctl("blocks", parse_json=True)


def check(cond: bool, msg: str, failures: list[str]) -> None:
    if cond:
        print(f"  [OK]   {msg}")
    else:
        print(f"  [FAIL] {msg}")
        failures.append(msg)


net = Mininet(
    topo=DiamondTopo(use_tc=True),
    controller=lambda name: RemoteController(name, ip="127.0.0.1", port=6653),
    switch=OVSSwitch,
    link=TCLink,
    autoSetMacs=False,
    build=False,
)

service_procs = []
failures: list[str] = []

try:
    net.build()
    disable_ipv6_hosts(net)
    disable_ipv6_switch_intfs(net)
    net.start()
    disable_ipv6_switch_intfs(net)

    wait_for_onos_topology("http://127.0.0.1:8181", "onos", "rocks", timeout=45)
    service_procs = start_demo_services(net)

    # Dọn sạch luật app cũ nếu còn sót và làm nóng host trên ONOS
    run_ctl("reset")
    loss = net.pingAll()
    time.sleep(1.5)

    h1, h2, s1 = net.get("h1"), net.get("h2"), net.get("s1")

    print("\n--- [0] Trạng thái nền (chưa chặn) ---")
    print(run_ctl("status"))
    check(loss == 0.0, "pingAll nền đạt 0% dropped", failures)
    check(ping_ok(h2, "10.0.0.3"), "Nền: h2 -> h3 (ICMP) thông", failures)
    check(curl_ok(h1), "Nền: h1 -> h3:80 (HTTP) thông", failures)

    print("\n--- [1] Kịch bản L3: Chặn cặp host h2 -> h3 ---")
    print(run_ctl("block", "--src", "h2", "--dst", "h3"))
    rules = wait_blocks_added(1)
    print(run_ctl("blocks"))
    check(
        len(rules) == 1
        and rules[0]["switch"] == "s1"
        and rules[0]["priority"] == 50000
        and rules[0]["action"] == "DROP"
        and rules[0]["app_id"] == "org.sdnlab.block",
        "ONOS cài đúng flow DROP trên s1 với priority=50000, appId=org.sdnlab.block",
        failures,
    )
    check(ping_blocked(h2, "10.0.0.3"), "Sau chặn L3: h2 -> h3 bị chặn 100%", failures)
    check(ping_ok(h1, "10.0.0.3"), "Sau chặn L3: h1 -> h3 vẫn thông (chọn lọc nguồn)", failures)
    check(ping_ok(h2, "10.0.0.4"), "Sau chặn L3: h2 -> h4 vẫn thông (chọn lọc đích)", failures)

    ovs_drop = s1.cmd("ovs-ofctl -O OpenFlow13 dump-flows s1 | grep 'priority=50000'").strip()
    print(f"  [OVS s1] {ovs_drop}")
    check("actions=drop" in ovs_drop and "n_packets=0," not in ovs_drop, "OVS s1 xác nhận bộ đếm gói DROP > 0", failures)

    print(run_ctl("unblock", "1"))
    time.sleep(0.5)
    check(ping_ok(h2, "10.0.0.3"), "Sau gỡ chặn L3: h2 -> h3 thông trở lại", failures)
    check(len(run_ctl("blocks", parse_json=True)) == 0, "Danh sách luật chặn trở về 0", failures)

    print("\n--- [2] Kịch bản L4: Chặn riêng HTTP (TCP 80) h1 -> h3 ---")
    print(run_ctl("block", "--src", "h1", "--dst", "h3", "--proto", "tcp", "--dport", "80"))
    rules = wait_blocks_added(1)
    print(run_ctl("blocks"))
    check(
        len(rules) == 1
        and rules[0]["switch"] == "s1"
        and rules[0]["priority"] == 50000
        and rules[0]["action"] == "DROP"
        and "dport=80" in rules[0]["match"],
        "ONOS cài đúng flow DROP L4 (TCP dport=80) trên s1",
        failures,
    )
    check(not curl_ok(h1), "Sau chặn L4: h1 -> h3:80 (HTTP curl) bị chặn/timeout", failures)
    check(ping_ok(h1, "10.0.0.3"), "Sau chặn L4: h1 -> h3 (ICMP ping) vẫn thông", failures)
    iperf_out = h1.cmd("iperf3 -c 10.0.0.3 -p 5001 -t 2 --forceflush")
    check("receiver" in iperf_out, "Sau chặn L4: h1 -> h3:5001 (TCP cổng khác) vẫn thông", failures)

    ovs_drop_l4 = s1.cmd("ovs-ofctl -O OpenFlow13 dump-flows s1 | grep 'priority=50000'").strip()
    print(f"  [OVS s1] {ovs_drop_l4}")
    check("tp_dst=80" in ovs_drop_l4 and "n_packets=0," not in ovs_drop_l4, "OVS s1 xác nhận khớp tp_dst=80 với bộ đếm DROP > 0", failures)

    print(run_ctl("unblock", "all"))
    time.sleep(0.5)
    check(curl_ok(h1), "Sau gỡ chặn L4: h1 -> h3:80 (HTTP curl) thông trở lại", failures)
    check(len(run_ctl("blocks", parse_json=True)) == 0, "Danh sách luật chặn trở về 0 sau unblock all", failures)

    print("\n==================================================")
    if failures:
        print(f"=> KIỂM CHỨNG CHẶN / GỠ CHẶN LUỒNG: CHƯA ĐẠT ({len(failures)} lỗi): {failures}", file=sys.stderr)
        sys.exit(1)
    print("=> KIỂM CHỨNG CHẶN / GỠ CHẶN LUỒNG (L3 & L4): ĐẠT 100%!")
    print("==================================================")
finally:
    try:
        run_ctl("reset")
    except Exception:
        pass
    stop_demo_services(service_procs)
    net.stop()
PY

docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
