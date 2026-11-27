"""
common.py - Thư viện tiện ích dùng chung cho các bài kiểm chứng tự động trong `tests/`.

Gom toàn bộ phần dựng/dọn mạng Mininet hình thoi, gọi CLI `sdnctl.py`, kiểm tra ping/HTTP/iperf3
và đối chiếu điều kiện PASS/FAIL về một nơi duy nhất để tránh lặp mã nguồn.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mininet.link import Link, TCLink  # noqa: E402
from mininet.log import setLogLevel  # noqa: E402
from mininet.net import Mininet  # noqa: E402
from mininet.node import OVSSwitch, RemoteController  # noqa: E402

from app.onos_client import ONOSClient  # noqa: E402
from app.policy_engine import PolicyEngine  # noqa: E402
from topo.diamond_topo import (  # noqa: E402
    DiamondTopo,
    disable_ipv6_hosts,
    disable_ipv6_switch_intfs,
    start_demo_services,
    stop_demo_services,
    wait_for_onos_topology,
)

ONOS_URL = os.environ.get("ONOS_URL", "http://127.0.0.1:8181")
ONOS_USER = os.environ.get("ONOS_USER", "onos")
ONOS_PASS = os.environ.get("ONOS_PASS", "rocks")
ONOS_IP = os.environ.get("ONOS_IP", "127.0.0.1")
ONOS_OF_PORT = int(os.environ.get("ONOS_OF_PORT", "6653"))

SDNCTL_BIN = [sys.executable, str(PROJECT_ROOT / "app" / "sdnctl.py")]


def make_engine() -> PolicyEngine:
    """Tạo PolicyEngine kết nối ONOS theo cấu hình môi trường hiện tại."""
    return PolicyEngine(ONOSClient(ONOS_URL, ONOS_USER, ONOS_PASS))


def run_ctl(*args: str, parse_json: bool = False) -> Any:
    """Gọi CLI `app/sdnctl.py` và kiểm tra mã thoát."""
    cmd = (
        SDNCTL_BIN
        + ["--onos-url", ONOS_URL, "--onos-user", ONOS_USER, "--onos-pass", ONOS_PASS]
        + (["--json"] if parse_json else [])
        + list(args)
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Lệnh {' '.join(cmd)} lỗi ({proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout) if parse_json else proc.stdout.strip()


def check(cond: bool, msg: str, failures: list[str]) -> None:
    """Ghi nhận kết quả một tiêu chí kiểm chứng."""
    if cond:
        print(f"  [OK]   {msg}")
    else:
        print(f"  [FAIL] {msg}")
        failures.append(msg)


def finish_test(title: str, failures: list[str]) -> int:
    """In khung tổng kết bài kiểm chứng và trả mã thoát (0 = PASS, 1 = FAIL)."""
    print("\n==================================================")
    if failures:
        print(f"=> {title}: CHƯA ĐẠT ({len(failures)} lỗi): {failures}", file=sys.stderr)
        return 1
    print(f"=> {title}: ĐẠT 100%!")
    print("==================================================")
    return 0


def parse_loss_pct(out: str) -> float | None:
    """Trích xuất tỉ lệ phần trăm mất gói từ output `ping` (tránh dương tính giả với 100%)."""
    m = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", out)
    return float(m.group(1)) if m else None


def measure_ping(host: Any, dst_ip: str, count: int = 5) -> tuple[bool, float | None, bool]:
    """Chạy `ping` và trả về `(zero_loss_with_rtt, avg_rtt_ms, has_dup)`."""
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    zero_loss = parse_loss_pct(out) == 0.0
    has_dup = "DUP!" in out
    m = re.search(r"rtt min/avg/max/mdev = [\d.]+/([\d.]+)/", out)
    avg_rtt = float(m.group(1)) if m else None
    return zero_loss and avg_rtt is not None, avg_rtt, has_dup


def ping_ok(host: Any, dst_ip: str, count: int = 3) -> bool:
    """Kiểm tra `ping` thông hoàn toàn (0% loss và có thống kê RTT)."""
    ok, _rtt, has_dup = measure_ping(host, dst_ip, count=count)
    return ok and not has_dup


def ping_blocked(host: Any, dst_ip: str, count: int = 3) -> bool:
    """Kiểm tra `ping` bị chặn hoàn toàn (100% packet loss)."""
    out = host.cmd(f"ping -c {count} -i 0.2 -W 1 {dst_ip}")
    return parse_loss_pct(out) == 100.0


def curl_ok(host: Any, url: str = "http://10.0.0.3/") -> bool:
    """Kiểm tra truy cập HTTP tới web server thử nghiệm trên h3."""
    out = host.cmd(f"curl -sf --max-time 3 {url}")
    return "SDN Lab Web Server" in out


def measure_http(host: Any, url: str = "http://10.0.0.3/", repeat: int = 5) -> tuple[bool, float | None]:
    """Đo thời gian phản hồi trung bình (ms) của HTTP qua `curl`."""
    times_ms: list[float] = []
    for _ in range(repeat):
        out = host.cmd(f"curl -sf --max-time 3 -w '|%{{time_total}}' {url}").strip()
        if "SDN Lab Web Server" not in out or "|" not in out:
            return False, None
        sec_str = out.rsplit("|", 1)[1].strip()
        times_ms.append(float(sec_str) * 1000.0)
    return True, round(sum(times_ms) / len(times_ms), 2)


def measure_iperf3(host: Any, dst_ip: str, port: int = 5001, seconds: int = 4) -> tuple[bool, float | None]:
    """Đo thông lượng nhận (Mbps) qua `iperf3 -J`."""
    out = host.cmd(f"iperf3 -c {dst_ip} -p {port} -t {seconds} -J")
    try:
        data = json.loads(out)
        bps = data["end"]["sum_received"]["bits_per_second"]
        return True, round(bps / 1_000_000.0, 2)
    except Exception:
        return False, None


@contextmanager
def lab_network(
    *,
    use_tc: bool = True,
    with_services: bool = True,
    wait_onos: bool = True,
    reset_rules: bool = True,
) -> Iterator[Mininet]:
    """
    Context manager dựng mạng hình thoi 4S-4H chuẩn và tự động dọn sạch khi kết thúc:
    - Tắt IPv6 trên host & switch interface
    - Chờ ONOS học đủ 4 switch & 8 directed links
    - Khởi chạy dịch vụ HTTP (:80) / iperf3 (:5001) và xóa sạch rule cũ của app
    """
    setLogLevel("warning")
    link_cls = TCLink if use_tc else Link
    net = Mininet(
        topo=DiamondTopo(use_tc=use_tc),
        controller=lambda name: RemoteController(name, ip=ONOS_IP, port=ONOS_OF_PORT),
        switch=OVSSwitch,
        link=link_cls,
        autoSetMacs=False,
        build=False,
    )
    engine = make_engine()
    service_procs: list[tuple[str, object]] = []

    try:
        net.build()
        disable_ipv6_hosts(net)
        disable_ipv6_switch_intfs(net)
        net.start()
        disable_ipv6_switch_intfs(net)

        if wait_onos:
            wait_for_onos_topology(ONOS_URL, ONOS_USER, ONOS_PASS, timeout=45)
        if with_services:
            service_procs = start_demo_services(net)
        if reset_rules:
            engine.reset_all()

        yield net
    finally:
        if reset_rules:
            try:
                engine.reset_all()
            except Exception:
                pass
        stop_demo_services(service_procs)
        net.stop()
