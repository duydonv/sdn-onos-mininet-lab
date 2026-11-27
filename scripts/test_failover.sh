#!/usr/bin/env bash
# test_failover.sh - Kiểm chứng tự động Failover & Failback khi đang bật Policy Routing:
#   1) Bật Policy Routing + Failover Watcher (chu kỳ poll 1.0s)
#   2) Chạy ping liên tục h1 -> h3 (mỗi 0.5s): xác nhận RTT ~25ms qua s2
#   3) Đánh sập link s1-s2 -> đo thời gian hội tụ & số gói rớt khi tự chuyển sang s3 (~165ms)
#   4) Khôi phục link s1-s2 -> đo thời gian failback khi tự quay về s2 (~25ms)
#   5) Tuỳ chọn (--save hoặc SAVE_EVIDENCE=1): cập nhật bảng số liệu docs/evidence/failover_measurements.md
set -euo pipefail

SAVE_EVIDENCE="${SAVE_EVIDENCE:-0}"
for arg in "$@"; do
  case "$arg" in
    --save) SAVE_EVIDENCE=1 ;;
    -h|--help)
      echo "Cách dùng: $0 [--save]  (hoặc đặt SAVE_EVIDENCE=1 để ghi đè docs/evidence/failover_measurements.md)"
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
echo "== 2. Dựng topology hình thoi 4S-4H & kiểm chứng Failover + Failback"
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true

docker compose exec -T mininet python3 - <<'PY'
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/workspace")

from mininet.link import TCLink
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from app.onos_client import ONOSClient
from app.policy_engine import FailoverWatcher, PolicyEngine
from topo.diamond_topo import (
    DiamondTopo,
    disable_ipv6_hosts,
    disable_ipv6_switch_intfs,
    start_demo_services,
    stop_demo_services,
    wait_for_onos_topology,
)

setLogLevel("warning")


def check(cond: bool, msg: str, failures: list[str]) -> None:
    if cond:
        print(f"  [OK]   {msg}")
    else:
        print(f"  [FAIL] {msg}")
        failures.append(msg)


def parse_ping_stream(raw: str) -> list[tuple[float, int, float]]:
    """Trả về danh sách (timestamp_epoch, icmp_seq, rtt_ms) từ output `ping -D`."""
    samples: list[tuple[float, int, float]] = []
    pat = re.compile(r"\[(\d+\.\d+)\].*icmp_seq=(\d+).*time=([\d.]+)\s*ms")
    for line in raw.splitlines():
        m = pat.search(line)
        if m:
            samples.append((float(m.group(1)), int(m.group(2)), float(m.group(3))))
    return samples


net = Mininet(
    topo=DiamondTopo(use_tc=True),
    controller=lambda name: RemoteController(name, ip="127.0.0.1", port=6653),
    switch=OVSSwitch,
    link=TCLink,
    autoSetMacs=False,
    build=False,
)

engine = PolicyEngine(ONOSClient("http://127.0.0.1:8181", "onos", "rocks"))
watcher_engine = PolicyEngine(ONOSClient("http://127.0.0.1:8181", "onos", "rocks"))
watcher_events: list[dict] = []


def _on_event(ev: dict) -> None:
    watcher_events.append(ev)
    print(f"  [WATCHER {ev['time']}] [{ev['mode']}] {ev['message']}", flush=True)


watcher = FailoverWatcher(watcher_engine, interval=1.0, on_event=_on_event)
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
    engine.reset_all()
    net.pingAll()
    time.sleep(1.0)

    print("\n--- [1] Bật Policy Routing + Failover Watcher (chu kỳ 1.0s) ---")
    engine.apply_policy(fast_branch="s2", slow_branch="s3")
    time.sleep(1.0)
    watcher.start()
    time.sleep(1.5)

    h1 = net.get("h1")
    ping_log = Path("/tmp/failover_ping.log")
    with open(ping_log, "wb") as f_log:
        p_ping = h1.popen(["ping", "-D", "-i", "0.5", "10.0.0.3"], stdout=f_log, stderr=f_log)

    # Giai đoạn 1: Ổn định trên s2 (~25ms)
    time.sleep(3.5)
    t_down = time.time()
    print("\n--- [2] Đánh sập link s1-s2 (tương đương `link s1 s2 down`) ---", flush=True)
    net.configLinkStatus("s1", "s2", "down")

    # Chờ Watcher chuyển sang FAILOVER_TO_S3 và chạy ổn định thêm 4s trên s3 (~165ms)
    deadline_fo = time.time() + 12.0
    t_watcher_fo = None
    while time.time() < deadline_fo:
        if watcher.get_state()["mode"] == "FAILOVER_TO_S3":
            t_watcher_fo = time.time()
            break
        time.sleep(0.1)
    time.sleep(4.0)

    health_down = engine.get_branch_health()
    check(
        watcher.get_state()["mode"] == "FAILOVER_TO_S3" and health_down["current_fast_branch"] == "s3",
        f"Watcher đã tự chuyển luồng ưu tiên sang nhánh dự phòng s3 (mode={watcher.get_state()['mode']})",
        failures,
    )

    # Giai đoạn 3: Khôi phục link s1-s2 (tương đương `link s1 s2 up`)
    t_up = time.time()
    print("\n--- [3] Khôi phục link s1-s2 (tương đương `link s1 s2 up`) ---", flush=True)
    net.configLinkStatus("s1", "s2", "up")

    deadline_fb = time.time() + 15.0
    t_watcher_fb = None
    while time.time() < deadline_fb:
        if watcher.get_state()["mode"] == "NORMAL":
            t_watcher_fb = time.time()
            break
        time.sleep(0.1)
    time.sleep(3.5)

    p_ping.terminate()
    p_ping.wait(timeout=3)

    health_up = engine.get_branch_health()
    check(
        watcher.get_state()["mode"] == "NORMAL" and health_up["current_fast_branch"] == "s2",
        f"Watcher đã tự khôi phục luồng ưu tiên quay về nhánh s2 (mode={watcher.get_state()['mode']})",
        failures,
    )

    # Phân tích stream ping thực tế
    raw_ping = ping_log.read_text(encoding="utf-8", errors="replace")
    samples = parse_ping_stream(raw_ping)

    phase1 = [rtt for ts, _seq, rtt in samples if ts < t_down]
    after_down_s3 = [(ts, seq, rtt) for ts, seq, rtt in samples if t_down <= ts < t_up and rtt > 130.0]
    after_up_s2 = [(ts, seq, rtt) for ts, seq, rtt in samples if ts >= t_up and rtt < 45.0]

    # Tính số gói thực sự bị mất trong cửa sổ chuyển mạch failover (dựa trên icmp_seq bị khuyết)
    received_seqs = {seq for _ts, seq, _rtt in samples}
    seqs_before_down = [seq for ts, seq, _rtt in samples if ts < t_down]
    dropped_during_fo = 0
    if seqs_before_down and after_down_s3:
        last_pre_seq = max(seqs_before_down)
        first_post_seq = after_down_s3[0][1]
        dropped_during_fo = sum(
            1 for s in range(last_pre_seq + 1, first_post_seq) if s not in received_seqs
        )

    avg_p1 = round(sum(phase1) / len(phase1), 2) if phase1 else None
    avg_p2 = round(sum(r for _, _, r in after_down_s3) / len(after_down_s3), 2) if after_down_s3 else None
    avg_p3 = round(sum(r for _, _, r in after_up_s2) / len(after_up_s2), 2) if after_up_s2 else None

    fo_conv_s = round(after_down_s3[0][0] - t_down, 2) if after_down_s3 else None
    fb_conv_s = round(after_up_s2[0][0] - t_up, 2) if after_up_s2 else None

    print("\n--- [4] Tổng hợp kết quả đo chuỗi ping h1 -> h3 (0.5s/gói) ---")
    print(f"  Giai đoạn 1 (trước đứt link - s2)  : {len(phase1)} gói, avg RTT = {avg_p1} ms")
    print(f"  Giai đoạn 2 (sau s1-s2 down - s3)  : {len(after_down_s3)} gói, avg RTT = {avg_p2} ms, hội tụ ~{fo_conv_s}s, rớt {dropped_during_fo} gói")
    print(f"  Giai đoạn 3 (sau s1-s2 up - về s2) : {len(after_up_s2)} gói, avg RTT = {avg_p3} ms, failback ~{fb_conv_s}s")

    check(avg_p1 is not None and avg_p1 < 45.0, f"Pha 1 ổn định trên nhánh s2 (avg RTT = {avg_p1} ms)", failures)
    check(avg_p2 is not None and avg_p2 > 130.0, f"Pha 2 tự chuyển sang nhánh s3 (avg RTT = {avg_p2} ms)", failures)
    check(avg_p3 is not None and avg_p3 < 45.0, f"Pha 3 tự khôi phục về nhánh s2 (avg RTT = {avg_p3} ms)", failures)
    check(fo_conv_s is not None and fo_conv_s < 6.0, f"Thời gian hội tụ Failover hợp lý: {fo_conv_s}s (< 6s)", failures)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_md = f"""# Bảng số liệu đo đạc thực nghiệm — Tự chuyển dự phòng Failover

- **Thời điểm đo:** {now_str}
- **Cấu hình:** Policy Routing (`priority=40000`) đang bật + `FailoverWatcher` poll ONOS `GET /onos/v1/links` chu kỳ **1.0 giây**, chiến lược *best-effort make-before-break*.
- **Lưu lượng kiểm thử:** `h1 ping -D -i 0.5 10.0.0.3` (2 gói/giây, độ phân giải thời gian hội tụ ±0.5s) chạy liên tục xuyên suốt quá trình đánh sập & khôi phục liên kết `s1-s2`.

## Kết quả chuyển mạch thực tế

| Giai đoạn | Trạng thái liên kết | Nhánh định tuyến (`h1 ↔ h3`) | Số gói đo | Avg RTT | Thời gian hội tụ | Ghi chú |
|---|---|---|---:|---:|---:|---|
| 1. Bình thường | `s1-s2 UP`, `s1-s3 UP` | Nhánh ưu tiên `s2` | {len(phase1)} | **{avg_p1} ms** | — | Đúng nhánh ưu tiên |
| 2. Đứt nhánh trên (`link s1 s2 down`) | `s1-s2 DOWN`, `s1-s3 UP` | Dự phòng `s3` | {len(after_down_s3)} | **{avg_p2} ms** | **{fo_conv_s} s** | Rớt **{dropped_during_fo} gói** trong cửa sổ chuyển mạch |
| 3. Hồi phục (`link s1 s2 up`) | `s1-s2 UP`, `s1-s3 UP` | Quay về `s2` | {len(after_up_s2)} | **{avg_p3} ms** | **{fb_conv_s} s** | Bao gồm thời gian LLDP học lại link 2 chiều |

## Nhận xét / Hạn chế kỹ thuật cho báo cáo

- Nhờ `FailoverWatcher` chạy ở tầng ứng dụng Northbound (Python + REST polling 1.0s), hệ thống **tự động chuyển sang nhánh dự phòng và tự khôi phục khi link sống lại mà không cần tắt Policy Routing**.
- **Hạn chế:** Thời gian hội tụ ở mức giây (~{fo_conv_s}s khi đứt link, ~{fb_conv_s}s khi hồi phục, sai số phép đo ±0.5s do chu kỳ ping 0.5s/gói, phụ thuộc chu kỳ polling REST + thời gian LLDP phát hiện lại link). Trong mạng sản xuất yêu cầu hội tụ mức mili-giây (< 50 ms), cần triển khai ứng dụng native Java lắng nghe `LinkEvent` trực tiếp trong ONOS hoặc dùng bảng nhóm OpenFlow `FAST_FAILOVER` (`Group Table`).
"""
    Path("/tmp/failover_measurements.md").write_text(report_md, encoding="utf-8")

    print("\n==================================================")
    if failures:
        print(f"=> KIỂM CHỨNG FAILOVER: CHƯA ĐẠT ({len(failures)} lỗi): {failures}", file=sys.stderr)
        sys.exit(1)
    print("=> KIỂM CHỨNG TỰ CHUYỂN DỰ PHÒNG FAILOVER & FAILBACK: ĐẠT 100%!")
    print("==================================================")
finally:
    watcher.stop()
    try:
        engine.reset_all()
    except Exception:
        pass
    stop_demo_services(service_procs)
    net.stop()
PY

if [[ "$SAVE_EVIDENCE" == "1" ]]; then
  mkdir -p docs/evidence
  docker compose exec -T mininet cat /tmp/failover_measurements.md > docs/evidence/failover_measurements.md
  echo "== Đã cập nhật bảng số liệu tại: docs/evidence/failover_measurements.md"
else
  echo "== Giữ nguyên docs/evidence/failover_measurements.md (chạy kèm SAVE_EVIDENCE=1 hoặc --save nếu muốn ghi đè)"
fi
docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
