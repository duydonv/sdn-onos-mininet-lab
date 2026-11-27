#!/usr/bin/env bash
# test_policy.sh - Kiểm chứng tự động Định tuyến theo chính sách (Policy Routing):
#   1) Chính sách định tuyến (nhóm người dùng L3 + dịch vụ L4, đối xứng 2 chiều)
#   2) Bằng chứng bộ đếm flow trên s2 vs s3 (ONOS REST + OVS dump-flows)
#   3) Chồng lấn ưu tiên (Block priority=50000 thắng Policy priority=40000)
#   4) Tuỳ chọn (--save hoặc SAVE_EVIDENCE=1): cập nhật bảng số liệu docs/evidence/policy_measurements.md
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

echo
echo "== 2. Dựng topology hình thoi 4S-4H & kiểm chứng Policy Routing"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

docker compose exec -T mininet python3 - <<'PY'
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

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


def measure_ping(host, dst_ip: str, count: int = 5) -> tuple[bool, float | None, bool]:
    """Trả về (zero_loss, avg_rtt_ms, has_dup)."""
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    zero_loss = parse_loss_pct(out) == 0.0
    has_dup = "DUP!" in out
    m = re.search(r"rtt min/avg/max/mdev = [\d.]+/([\d.]+)/", out)
    avg_rtt = float(m.group(1)) if m else None
    return zero_loss and avg_rtt is not None, avg_rtt, has_dup


def ping_blocked(host, dst_ip: str, count: int = 3) -> bool:
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    return parse_loss_pct(out) == 100.0


def measure_http(host, url: str = "http://10.0.0.3/", repeat: int = 5) -> tuple[bool, float | None]:
    times_ms: list[float] = []
    for _ in range(repeat):
        out = host.cmd(f"curl -sf --max-time 3 -w '|%{{time_total}}' {url}").strip()
        if "SDN Lab Web Server" not in out or "|" not in out:
            return False, None
        sec_str = out.rsplit("|", 1)[1].strip()
        times_ms.append(float(sec_str) * 1000.0)
    return True, round(sum(times_ms) / len(times_ms), 2)


def measure_iperf3(host, dst_ip: str, port: int = 5001, seconds: int = 4) -> tuple[bool, float | None]:
    out = host.cmd(f"iperf3 -c {dst_ip} -p {port} -t {seconds} -J")
    try:
        data = json.loads(out)
        bps = data["end"]["sum_received"]["bits_per_second"]
        return True, round(bps / 1_000_000.0, 2)
    except Exception:
        return False, None


def wait_policy_added(expected_count: int = 48, timeout: float = 8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        flows = run_ctl("policy", "list", parse_json=True)
        if len(flows) == expected_count and all(f.get("state") == "ADDED" for f in flows):
            return flows
        time.sleep(0.3)
    return run_ctl("policy", "list", parse_json=True)


def wait_onos_stats_sync(timeout: float = 10.0):
    """ONOS mặc định poll bộ đếm OVS mỗi ~5s; chờ để ONOS REST phản ánh đủ số liệu s2 & s3."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ev = run_ctl("evidence", parse_json=True)
        s2_pkts = ev["branches"]["s2"]["policy_packets"]
        s3_pkts = ev["branches"]["s3"]["policy_packets"]
        s2_has_http = any(
            "dport=80" in f["match"] and f["packets"] > 0 for f in ev["branches"]["s2"]["flows"]
        ) and any(
            "sport=80" in f["match"] and f["packets"] > 0 for f in ev["branches"]["s2"]["flows"]
        )
        s3_has_bulk = any(
            "dport=5001" in f["match"] and f["packets"] > 0 for f in ev["branches"]["s3"]["flows"]
        ) and any(
            "sport=5001" in f["match"] and f["packets"] > 0 for f in ev["branches"]["s3"]["flows"]
        )
        if s2_pkts > 0 and s3_pkts > 0 and s2_has_http and s3_has_bulk:
            return ev
        time.sleep(1.0)
    return run_ctl("evidence", parse_json=True)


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
    run_ctl("reset")

    loss_base = net.pingAll()
    time.sleep(1.5)
    h1, h2 = net.get("h1"), net.get("h2")

    # ── [0] Đo nền trước khi áp chính sách (fwd mặc định) ───────────────────
    print("\n--- [0] Đo nền trước Policy Routing (ONOS fwd mặc định) ---")
    check(loss_base == 0.0, "pingAll nền đạt 0% dropped", failures)
    _, base_rtt_h1_h3, _ = measure_ping(h1, "10.0.0.3")
    _, base_rtt_h1_h4, _ = measure_ping(h1, "10.0.0.4")
    _, base_rtt_h2_h3, _ = measure_ping(h2, "10.0.0.3")
    _, base_rtt_h2_h4, _ = measure_ping(h2, "10.0.0.4")
    _, base_http_h1_h3 = measure_http(h1, "http://10.0.0.3/", repeat=3)
    _, base_iperf_h1_h3 = measure_iperf3(h1, "10.0.0.3", 5001, seconds=4)
    print(
        f"  [Nền fwd] RTT: h1->h3={base_rtt_h1_h3}ms, h1->h4={base_rtt_h1_h4}ms, "
        f"h2->h3={base_rtt_h2_h3}ms, h2->h4={base_rtt_h2_h4}ms | "
        f"HTTP h1->h3={base_http_h1_h3}ms | iperf3 h1->h3={base_iperf_h1_h3} Mbps"
    )

    # ── [1] Áp dụng Policy Routing (priority=40000, đủ 2 chiều) ─────────────
    print("\n--- [1] Áp dụng Policy Routing (nhóm người dùng L3 + dịch vụ L4) ---")
    print(run_ctl("policy", "apply"))
    pol_flows = wait_policy_added(48)
    check(
        len(pol_flows) == 48 and all(f["state"] == "ADDED" and f["priority"] == 40000 for f in pol_flows),
        f"ONOS cài đủ 48/48 flow Policy ADDED với priority=40000 (thực tế: {len(pol_flows)})",
        failures,
    )

    loss_pol = net.pingAll()
    check(loss_pol == 0.0, "pingAll khi đang bật Policy đạt 0% dropped", failures)

    ok_13, rtt_h1_h3, dup_13 = measure_ping(h1, "10.0.0.3")
    ok_14, rtt_h1_h4, dup_14 = measure_ping(h1, "10.0.0.4")
    ok_23, rtt_h2_h3, dup_23 = measure_ping(h2, "10.0.0.3")
    ok_24, rtt_h2_h4, dup_24 = measure_ping(h2, "10.0.0.4")

    check(
        ok_13 and not dup_13 and rtt_h1_h3 is not None and rtt_h1_h3 < 45.0,
        f"Ưu tiên h1 -> h3 (ICMP) đi nhánh s2 đối xứng 2 chiều: RTT = {rtt_h1_h3} ms (< 45 ms)",
        failures,
    )
    check(
        ok_14 and not dup_14 and rtt_h1_h4 is not None and rtt_h1_h4 < 45.0,
        f"Ưu tiên h1 -> h4 (ICMP) đi nhánh s2 đối xứng 2 chiều: RTT = {rtt_h1_h4} ms (< 45 ms)",
        failures,
    )
    check(
        ok_23 and not dup_23 and rtt_h2_h3 is not None and rtt_h2_h3 > 130.0,
        f"Nhóm khách h2 -> h3 (ICMP) đi nhánh s3 đối xứng 2 chiều: RTT = {rtt_h2_h3} ms (> 130 ms)",
        failures,
    )
    check(
        ok_24 and not dup_24 and rtt_h2_h4 is not None and rtt_h2_h4 > 130.0,
        f"Nhóm khách h2 -> h4 (ICMP) đi nhánh s3 đối xứng 2 chiều: RTT = {rtt_h2_h4} ms (> 130 ms)",
        failures,
    )

    ok_http_h1, http_h1_ms = measure_http(h1, "http://10.0.0.3/", repeat=5)
    ok_http_h2, http_h2_ms = measure_http(h2, "http://10.0.0.3/", repeat=3)
    check(
        ok_http_h1 and http_h1_ms is not None and http_h1_ms < 120.0,
        f"HTTP h1 -> h3:80 đi nhánh s2 (nhanh): avg = {http_h1_ms} ms",
        failures,
    )
    check(
        ok_http_h2 and http_h2_ms is not None and http_h2_ms > 200.0,
        f"HTTP h2 -> h3:80 đi nhánh s3 (chậm hơn h1 rõ rệt): avg = {http_h2_ms} ms",
        failures,
    )

    ok_ipf_h1_h3, ipf_h1_h3 = measure_iperf3(h1, "10.0.0.3", 5001, seconds=4)
    ok_ipf_h2_h4, ipf_h2_h4 = measure_iperf3(h2, "10.0.0.4", 5001, seconds=4)
    check(
        ok_ipf_h1_h3 and ipf_h1_h3 is not None and 5.0 <= ipf_h1_h3 <= 11.5,
        f"Bulk h1 -> h3:5001 (iperf3) bị tách sang nhánh s3 (10 Mbps): {ipf_h1_h3} Mbps",
        failures,
    )
    check(
        ok_ipf_h2_h4 and ipf_h2_h4 is not None and 5.0 <= ipf_h2_h4 <= 11.5,
        f"Khách h2 -> h4:5001 (iperf3) đi nhánh s3 (10 Mbps): {ipf_h2_h4} Mbps",
        failures,
    )

    # ── [2] Bằng chứng Flow Counters từ ONOS REST API (s2 vs s3) ────────────
    print("\n--- [2] Bằng chứng Flow Counters (s2 vs s3) qua sdnctl evidence ---")
    ev = wait_onos_stats_sync(timeout=10.0)
    print(run_ctl("evidence"))

    s2_flows = ev["branches"]["s2"]["flows"]
    s3_flows = ev["branches"]["s3"]["flows"]
    s2_http_fwd = sum(f["packets"] for f in s2_flows if "dport=80" in f["match"] and "10.0.0.1/32" in f["match"])
    s2_http_rev = sum(f["packets"] for f in s2_flows if "sport=80" in f["match"] and "10.0.0.1/32" in f["match"])
    s2_icmp_pkts = sum(f["packets"] for f in s2_flows if "proto=ICMP" in f["match"])
    s3_bulk_fwd = sum(f["packets"] for f in s3_flows if "dport=5001" in f["match"] and "10.0.0.1/32" in f["match"])
    s3_bulk_rev = sum(f["packets"] for f in s3_flows if "sport=5001" in f["match"] and "10.0.0.1/32" in f["match"])
    s3_guest_pkts = sum(f["packets"] for f in s3_flows if "10.0.0.2/32" in f["match"])

    check(
        s2_http_fwd > 0 and s2_http_rev > 0,
        f"s2 khớp ĐỦ 2 chiều HTTP h1<->h3 (dport=80: {s2_http_fwd} pkts, sport=80: {s2_http_rev} pkts)",
        failures,
    )
    check(
        s2_icmp_pkts > 0 and not any("10.0.0.2/32" in f["match"] or "5001" in f["match"] for f in s2_flows),
        f"s2 chỉ nhận lưu lượng ưu tiên h1 (ICMP: {s2_icmp_pkts} pkts, không chứa h2 hay 5001)",
        failures,
    )
    check(
        s3_bulk_fwd > 0 and s3_bulk_rev > 0,
        f"s3 khớp ĐỦ 2 chiều Bulk h1<->h3:5001 (dport=5001: {s3_bulk_fwd} pkts, sport=5001: {s3_bulk_rev} pkts)",
        failures,
    )
    check(
        s3_guest_pkts > 0,
        f"s3 nhận toàn bộ lưu lượng nhóm khách h2 ({s3_guest_pkts} pkts)",
        failures,
    )

    # ── [3] Kiểm chứng chồng lấn ưu tiên (Block 50000 > Policy 40000) ───────
    print("\n--- [3] Kiểm chứng ưu tiên: Block (50000) thắng Policy (40000) ---")
    run_ctl("block", "--src", "h2", "--dst", "h3")
    run_ctl("block", "--src", "h1", "--dst", "h3", "--proto", "tcp", "--dport", "80")
    time.sleep(1.0)

    check(ping_blocked(h2, "10.0.0.3"), "Chồng lấn L3: h2 -> h3 bị chặn 100% dù Policy đang bật", failures)
    ok_h1_http_blocked, _ = measure_http(h1, "http://10.0.0.3/", repeat=1)
    check(not ok_h1_http_blocked, "Chồng lấn L4: h1 -> h3:80 (HTTP) bị chặn dù Policy đang bật", failures)
    ok_13_still, rtt_13_still, _ = measure_ping(h1, "10.0.0.3", count=3)
    check(
        ok_13_still and rtt_13_still is not None and rtt_13_still < 45.0,
        f"Chồng lấn: h1 -> h3 (ICMP) vẫn đi nhánh s2 bình thường (RTT = {rtt_13_still} ms)",
        failures,
    )
    ok_24_still, rtt_24_still, _ = measure_ping(h2, "10.0.0.4", count=3)
    check(
        ok_24_still and rtt_24_still is not None and rtt_24_still > 130.0,
        f"Chồng lấn: h2 -> h4 vẫn đi nhánh s3 bình thường (RTT = {rtt_24_still} ms)",
        failures,
    )

    run_ctl("unblock", "all")
    time.sleep(0.5)
    ok_h1_http_back, _ = measure_http(h1, "http://10.0.0.3/", repeat=1)
    ok_23_back, rtt_23_back, _ = measure_ping(h2, "10.0.0.3", count=3)
    check(ok_h1_http_back, "Sau unblock all: h1 -> h3:80 thông lại ngay (Policy vẫn nguyên)", failures)
    check(
        ok_23_back and rtt_23_back is not None and rtt_23_back > 130.0,
        f"Sau unblock all: h2 -> h3 thông lại trên đúng nhánh s3 (RTT = {rtt_23_back} ms)",
        failures,
    )

    # ── [4] Gỡ Policy & lưu bảng số liệu cho báo cáo ────────────────────────
    print("\n--- [4] Gỡ Policy (policy clear) ---")
    print(run_ctl("policy", "clear"))
    time.sleep(0.5)
    check(len(run_ctl("policy", "list", parse_json=True)) == 0, "Danh sách flow Policy về 0 sau policy clear", failures)
    check(net.pingAll() == 0.0, "Mạng vẫn thông 100% qua fwd sau khi gỡ Policy", failures)

    # Xuất bảng số liệu đo đạc thật ra /tmp trong container (host sẽ chép ra docs/evidence/ đúng quyền user)
    report_path = Path("/tmp/policy_measurements.md")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_md = f"""# Bảng số liệu đo đạc thực nghiệm — Policy Routing

- **Thời điểm đo:** {now_str}
- **Topology:** Hình thoi 4 switch (`s1..s4`), 4 host (`h1..h4`), `TCLink`:
  - Nhánh trên (`s1–s2–s4`): `50 Mbps`, `delay 5 ms` mỗi link (access `1 ms`) ⇒ RTT lý thuyết ~24 ms
  - Nhánh dưới (`s1–s3–s4`): `10 Mbps`, `delay 40 ms` mỗi link (access `1 ms`) ⇒ RTT lý thuyết ~164 ms

## 1. So sánh độ trễ & thông lượng trước và sau khi áp dụng Policy Routing

| Luồng kiểm thử | Phân loại chính sách | Trước Policy (`fwd` mặc định) | Sau Policy (`org.sdnlab.policy`, prio `40000`) | Nhánh sau Policy |
|---|---|---:|---:|---|
| `h1 → h3` (ICMP `ping`) | Nhân viên + dịch vụ nhạy trễ | {base_rtt_h1_h3} ms | **{rtt_h1_h3} ms** | Nhánh trên (`s2`) |
| `h1 → h4` (ICMP `ping`) | Nhân viên + dịch vụ nhạy trễ | {base_rtt_h1_h4} ms | **{rtt_h1_h4} ms** | Nhánh trên (`s2`) |
| `h2 → h3` (ICMP `ping`) | Nhóm máy khách (L3) | {base_rtt_h2_h3} ms | **{rtt_h2_h3} ms** | Nhánh dưới (`s3`) |
| `h2 → h4` (ICMP `ping`) | Nhóm máy khách (L3) | {base_rtt_h2_h4} ms | **{rtt_h2_h4} ms** | Nhánh dưới (`s3`) |
| `h1 → h3:80` (HTTP `curl`) | Nhân viên + Web (L4 `TCP 80`) | {base_http_h1_h3} ms | **{http_h1_ms} ms** | Nhánh trên (`s2`) |
| `h2 → h3:80` (HTTP `curl`) | Nhóm máy khách (L3) | — | **{http_h2_ms} ms** | Nhánh dưới (`s3`) |
| `h1 → h3:5001` (`iperf3`, 4s) | Tải nặng tách nhánh (L4 `TCP 5001`) | {base_iperf_h1_h3} Mbps | **{ipf_h1_h3} Mbps** | Nhánh dưới (`s3`) |
| `h2 → h4:5001` (`iperf3`, 4s) | Nhóm máy khách (L3) | — | **{ipf_h2_h4} Mbps** | Nhánh dưới (`s3`) |

## 2. Bằng chứng bộ đếm gói tin trên 2 switch lõi (`s2` vs `s3` từ ONOS REST API)

| Switch lõi | Vai trò | Số flow Policy | Tổng Packets (Policy) | Tổng Bytes (Policy) | Chi tiết nổi bật |
|---|---|---:|---:|---:|---|
| `s2` (`of:...0002`) | Nhánh trên (nhanh) | {ev['branches']['s2']['policy_flow_count']} | **{ev['branches']['s2']['policy_packets']}** | **{ev['branches']['s2']['policy_bytes']}** | `HTTP :80` chiều đi `{s2_http_fwd}` pkts / chiều về `{s2_http_rev}` pkts; `ICMP` `{s2_icmp_pkts}` pkts; `0` lưu lượng `h2`/`:5001` |
| `s3` (`of:...0003`) | Nhánh dưới (chậm) | {ev['branches']['s3']['policy_flow_count']} | **{ev['branches']['s3']['policy_packets']}** | **{ev['branches']['s3']['policy_bytes']}** | `Bulk :5001` chiều đi `{s3_bulk_fwd}` pkts / chiều về `{s3_bulk_rev}` pkts; nhóm khách `h2`: `{s3_guest_pkts}` pkts |

## 3. Kiểm chứng ưu tiên chồng lấn (`DROP 50000` > `Policy 40000` > `fwd 10`)

- Khi bật đồng thời Policy (`40000`) + chặn `h2 → h3` (`50000`) + chặn `h1 → h3:80` (`50000`):
  - `h2 → h3`: **bị chặn 100%** (luật chặn thắng Policy).
  - `h1 → h3:80` (HTTP): **bị chặn/timeout** (luật chặn thắng Policy).
  - `h1 → h3` (ICMP): vẫn thông trên nhánh trên `s2` (**{rtt_13_still} ms**).
  - `h2 → h4` (ICMP): vẫn thông trên nhánh dưới `s3` (**{rtt_24_still} ms**).
- Sau `unblock all`: cả `h1 → h3:80` và `h2 → h3` (**{rtt_23_back} ms**) lập tức hoạt động lại theo đúng nhánh Policy.
"""
    report_path.write_text(report_md, encoding="utf-8")
    print("  [OK]   Đã chuẩn bị bảng số liệu báo cáo (/tmp/policy_measurements.md)")

    print("\n==================================================")
    if failures:
        print(f"=> KIỂM CHỨNG POLICY ROUTING: CHƯA ĐẠT ({len(failures)} lỗi): {failures}", file=sys.stderr)
        sys.exit(1)
    print("=> KIỂM CHỨNG ĐỊNH TUYẾN THEO CHÍNH SÁCH & BẰNG CHỨNG: ĐẠT 100%!")
    print("==================================================")
finally:
    try:
        run_ctl("reset")
    except Exception:
        pass
    stop_demo_services(service_procs)
    net.stop()
PY

if [[ "$SAVE_EVIDENCE" == "1" ]]; then
  mkdir -p docs/evidence
  docker compose exec -T mininet cat /tmp/policy_measurements.md > docs/evidence/policy_measurements.md
  echo "== Đã cập nhật bảng số liệu tại: docs/evidence/policy_measurements.md"
else
  echo "== Giữ nguyên docs/evidence/policy_measurements.md (chạy kèm SAVE_EVIDENCE=1 hoặc --save nếu muốn ghi đè)"
fi
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
