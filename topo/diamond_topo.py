#!/usr/bin/env python3
"""
diamond_topo.py - Topology hình thoi 4 switch, 4 host cho lab SDN (ONOS + Mininet).

Sơ đồ cố định (OpenFlow 1.3):
                       ┌──── s2 (Nhánh nhanh: 50 Mbps, 5ms) ────┐
  h1 (10.0.0.1) ─p1─┐  │                                        │  ┌─p1─ h3 (10.0.0.3: HTTP:80, iperf3:5001)
                    ├─ s1 (p3→s2, p4→s3)          (p3→s2, p4→s3) s4 ─┤
  h2 (10.0.0.2) ─p2─┘  │                                        │  └─p2─ h4 (10.0.0.4: iperf3:5001)
                       └──── s3 (Nhánh chậm:  10 Mbps, 40ms) ───┘

Cách chạy (bên trong container sdn-mininet):
  python3 /workspace/topo/diamond_topo.py             # Chế độ tương tác (CLI Mininet)
  python3 /workspace/topo/diamond_topo.py --no-tc     # Không dùng TCLink (dự phòng)
  python3 /workspace/topo/diamond_topo.py --test      # Kiểm chứng tự động topology & dịch vụ nền rồi thoát
"""

import argparse
import os
import re
import signal
import sys
import time
from pathlib import Path

import requests
from mininet.cli import CLI
from mininet.link import Link, TCLink
from mininet.log import info, setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController
from mininet.topo import Topo

# Quy ước cố định xuyên suốt repo (topo/, app/, báo cáo)
SWITCH_SPECS = {
    "s1": {"dpid": "0000000000000001"},
    "s2": {"dpid": "0000000000000002"},
    "s3": {"dpid": "0000000000000003"},
    "s4": {"dpid": "0000000000000004"},
}

HOST_SPECS = {
    "h1": {"ip": "10.0.0.1/24", "mac": "00:00:00:00:00:01"},
    "h2": {"ip": "10.0.0.2/24", "mac": "00:00:00:00:00:02"},
    "h3": {"ip": "10.0.0.3/24", "mac": "00:00:00:00:00:03"},
    "h4": {"ip": "10.0.0.4/24", "mac": "00:00:00:00:00:04"},
}

# Thông số TCLink (mỗi hướng trên từng link):
# - Nhánh trên (s1-s2-s4): 1+5+5+1 = 12ms một chiều => RTT ~24ms, băng thông ~50 Mbps
# - Nhánh dưới (s1-s3-s4): 1+40+40+1 = 82ms một chiều => RTT ~164ms, băng thông ~10 Mbps
ACCESS_LINK_OPTS = {"bw": 100, "delay": "1ms"}
FAST_LINK_OPTS = {"bw": 50, "delay": "5ms"}
SLOW_LINK_OPTS = {"bw": 10, "delay": "40ms"}

# 8 directed links chuẩn ONOS phải học được qua LLDP (xác nhận luôn đúng số cổng)
EXPECTED_LINKS = {
    ("of:0000000000000001", "3", "of:0000000000000002", "1"),
    ("of:0000000000000002", "1", "of:0000000000000001", "3"),
    ("of:0000000000000002", "2", "of:0000000000000004", "3"),
    ("of:0000000000000004", "3", "of:0000000000000002", "2"),
    ("of:0000000000000001", "4", "of:0000000000000003", "1"),
    ("of:0000000000000003", "1", "of:0000000000000001", "4"),
    ("of:0000000000000003", "2", "of:0000000000000004", "4"),
    ("of:0000000000000004", "4", "of:0000000000000003", "2"),
}

WEB_ROOT = Path("/tmp/sdn_lab_www")


class DiamondTopo(Topo):
    """Topology hình thoi 4 switch (s1..s4), 4 host (h1..h4) với số cổng đối xứng cố định."""

    def build(self, use_tc: bool = True):
        switches = {
            name: self.addSwitch(name, dpid=spec["dpid"], protocols="OpenFlow13")
            for name, spec in SWITCH_SPECS.items()
        }
        hosts = {
            name: self.addHost(name, ip=spec["ip"], mac=spec["mac"])
            for name, spec in HOST_SPECS.items()
        }

        access_opts = dict(ACCESS_LINK_OPTS) if use_tc else {}
        fast_opts = dict(FAST_LINK_OPTS) if use_tc else {}
        slow_opts = dict(SLOW_LINK_OPTS) if use_tc else {}

        # Thêm liên kết theo đúng thứ tự cổng tăng dần (1, 2, 3, 4) để ofport khớp đúng sơ đồ
        # 1. Liên kết truy cập: s1(p1→h1, p2→h2), s4(p1→h3, p2→h4)
        self.addLink(hosts["h1"], switches["s1"], port1=0, port2=1, **access_opts)
        self.addLink(hosts["h2"], switches["s1"], port1=0, port2=2, **access_opts)
        self.addLink(hosts["h3"], switches["s4"], port1=0, port2=1, **access_opts)
        self.addLink(hosts["h4"], switches["s4"], port1=0, port2=2, **access_opts)

        # 2. Nhánh trên (nhanh / ưu tiên): s1:p3 ↔ s2:p1, s2:p2 ↔ s4:p3
        self.addLink(switches["s1"], switches["s2"], port1=3, port2=1, **fast_opts)
        self.addLink(switches["s2"], switches["s4"], port1=2, port2=3, **fast_opts)

        # 3. Nhánh dưới (chậm / dự phòng): s1:p4 ↔ s3:p1, s3:p2 ↔ s4:p4
        self.addLink(switches["s1"], switches["s3"], port1=4, port2=1, **slow_opts)
        self.addLink(switches["s3"], switches["s4"], port1=2, port2=4, **slow_opts)


def disable_ipv6_hosts(net: Mininet) -> None:
    """Tắt IPv6 trong namespace cô lập của từng host Mininet (không ảnh hưởng host thật)."""
    for host in net.hosts:
        host.cmd(
            "sysctl -w net.ipv6.conf.all.disable_ipv6=1 "
            "net.ipv6.conf.default.disable_ipv6=1 "
            "net.ipv6.conf.lo.disable_ipv6=1 >/dev/null 2>&1"
        )


def disable_ipv6_switch_intfs(net: Mininet) -> None:
    """
    Chỉ tắt IPv6 trên các interface thuộc switch Mininet (s1..s4 và sX-ethY).
    Không sửa all/default ở root namespace vì container chạy network_mode: host.
    """
    intf_names = set()
    for sw in net.switches:
        intf_names.add(sw.name)
        for intf in sw.intfList():
            if intf.name and intf.name != "lo":
                intf_names.add(intf.name)

    for name in sorted(intf_names):
        sysctl_path = Path(f"/proc/sys/net/ipv6/conf/{name}/disable_ipv6")
        if sysctl_path.exists():
            try:
                sysctl_path.write_text("1\n", encoding="utf-8")
            except OSError:
                pass


def wait_for_onos_topology(
    onos_url: str,
    user: str,
    password: str,
    timeout: int = 45,
) -> tuple[list[str], set[tuple[str, str, str, str]]]:
    """Chờ ONOS nhận đủ 4 switch available và đủ 8 directed links ACTIVE đúng sơ đồ cổng."""
    base = f"{onos_url.rstrip('/')}/onos/v1"
    auth = (user, password)
    expected_devices = {f"of:{spec['dpid']}" for spec in SWITCH_SPECS.values()}

    info(f"*** Chờ ONOS tại {onos_url} phát hiện đủ 4 switch & 8 directed links...\n")
    deadline = time.time() + timeout
    last_dev_count = -1
    last_link_count = -1

    while time.time() < deadline:
        try:
            dev_resp = requests.get(f"{base}/devices", auth=auth, timeout=3)
            link_resp = requests.get(f"{base}/links", auth=auth, timeout=3)
            dev_resp.raise_for_status()
            link_resp.raise_for_status()

            online_devs = {
                d["id"]
                for d in dev_resp.json().get("devices", [])
                if d.get("available") and d["id"] in expected_devices
            }
            active_links = {
                (
                    l["src"]["device"],
                    str(l["src"]["port"]),
                    l["dst"]["device"],
                    str(l["dst"]["port"]),
                )
                for l in link_resp.json().get("links", [])
                if l.get("state") == "ACTIVE"
            }

            matched_links = active_links & EXPECTED_LINKS
            if len(online_devs) != last_dev_count or len(matched_links) != last_link_count:
                info(
                    f"    [ONOS] switches online: {len(online_devs)}/4, "
                    f"directed links khớp sơ đồ: {len(matched_links)}/8\n"
                )
                last_dev_count = len(online_devs)
                last_link_count = len(matched_links)

            if online_devs == expected_devices and matched_links == EXPECTED_LINKS:
                info("*** ONOS đã học đủ 4 switch và 8/8 directed links khớp đúng cổng!\n")
                return sorted(online_devs), matched_links
        except requests.RequestException as exc:
            info(f"    [ONOS] đang chờ REST API ({exc.__class__.__name__})...\n")

        time.sleep(1)

    raise TimeoutError(
        f"Quá {timeout}s nhưng ONOS chưa nhận đủ 4 switch & 8 directed links khớp sơ đồ "
        f"(hiện có {max(last_dev_count, 0)}/4 switches, {max(last_link_count, 0)}/8 links)."
    )


def start_demo_services(net: Mininet) -> list[tuple[str, object]]:
    """Khởi chạy sẵn HTTP Server (:80) trên h3 và iperf3 Server (:5001) trên h3, h4."""
    WEB_ROOT.mkdir(parents=True, exist_ok=True)
    (WEB_ROOT / "index.html").write_text(
        "SDN Lab Web Server - h3 (10.0.0.3)\n",
        encoding="utf-8",
    )

    h3 = net.get("h3")
    h4 = net.get("h4")
    procs: list[tuple[str, object]] = []

    with open("/tmp/sdn_h3_http.log", "wb") as http_log:
        p_http = h3.popen(
            ["python3", "-m", "http.server", "80", "--bind", "10.0.0.3", "--directory", str(WEB_ROOT)],
            stdout=http_log,
            stderr=http_log,
        )
    with open("/tmp/sdn_h3_iperf3.log", "wb") as h3_iperf_log:
        p_h3_iperf = h3.popen(
            ["iperf3", "-s", "-B", "10.0.0.3", "-p", "5001"],
            stdout=h3_iperf_log,
            stderr=h3_iperf_log,
        )
    with open("/tmp/sdn_h4_iperf3.log", "wb") as h4_iperf_log:
        p_h4_iperf = h4.popen(
            ["iperf3", "-s", "-B", "10.0.0.4", "-p", "5001"],
            stdout=h4_iperf_log,
            stderr=h4_iperf_log,
        )

    procs.extend(
        [
            ("h3 HTTP :80", p_http),
            ("h3 iperf3 :5001", p_h3_iperf),
            ("h4 iperf3 :5001", p_h4_iperf),
        ]
    )

    time.sleep(0.5)
    for label, proc in procs:
        if proc.poll() is not None:
            raise RuntimeError(f"Dịch vụ nền '{label}' thoát sớm với mã {proc.returncode}")
    info("*** Dịch vụ nền đã sẵn sàng: h3 (HTTP :80, iperf3 :5001), h4 (iperf3 :5001)\n")
    return procs


def stop_demo_services(procs: list[tuple[str, object]]) -> None:
    """Dừng gọn toàn bộ tiến trình dịch vụ nền trước khi tắt Mininet."""
    for _, proc in procs:
        if proc.poll() is None:
            proc.terminate()
    deadline = time.time() + 2.0
    for _, proc in procs:
        while proc.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if proc.poll() is None:
            proc.kill()


def run_self_test(
    net: Mininet,
    onos_url: str,
    user: str,
    password: str,
    use_tc: bool,
    with_services: bool,
) -> bool:
    """Kiểm chứng tự động cấu hình topology, kết nối ONOS, TCLink và dịch vụ nền."""
    ok = True
    h1 = net.get("h1")
    h2 = net.get("h2")
    s1 = net.get("s1")

    info("\n=== [TEST 0] Xác nhận đã tắt IPv6 trên host & interface switch ===\n")
    ipv6_ok = True
    for h in net.hosts:
        val = h.cmd("cat /proc/sys/net/ipv6/conf/all/disable_ipv6").strip()
        if val != "1":
            info(f"[FAIL] {h.name} chưa tắt IPv6 (disable_ipv6={val})\n")
            ipv6_ok = False
    for sw_name in SWITCH_SPECS:
        p = Path(f"/proc/sys/net/ipv6/conf/{sw_name}/disable_ipv6")
        if p.exists() and p.read_text(encoding="utf-8").strip() != "1":
            info(f"[FAIL] Bridge {sw_name} chưa tắt IPv6\n")
            ipv6_ok = False
    if ipv6_ok:
        info("[OK]   IPv6 đã tắt trên toàn bộ host (h1..h4) và bridge switch (s1..s4)\n")
    else:
        ok = False

    info("\n=== [TEST 1] pingAll (kiểm tra thông toàn mạng) ===\n")
    loss = net.pingAll()
    if loss != 0.0:
        info(f"[FAIL] pingAll mất gói: {loss}%\n")
        ok = False
    else:
        info("[OK]   pingAll: 0% dropped\n")

    # Chờ ONOS cập nhật danh sách 4 host và vị trí cổng gắn sau pingAll
    time.sleep(1.5)
    base = f"{onos_url.rstrip('/')}/onos/v1"
    hosts_data = requests.get(f"{base}/hosts", auth=(user, password), timeout=5).json().get("hosts", [])
    expected_host_locs = {
        "10.0.0.1": ("of:0000000000000001", "1"),
        "10.0.0.2": ("of:0000000000000001", "2"),
        "10.0.0.3": ("of:0000000000000004", "1"),
        "10.0.0.4": ("of:0000000000000004", "2"),
    }
    discovered_locs = {}
    for h in hosts_data:
        locs = h.get("locations") or []
        if not locs:
            continue
        loc = (locs[0]["elementId"], str(locs[0]["port"]))
        for ip in h.get("ipAddresses", []):
            if ip in expected_host_locs:
                discovered_locs[ip] = loc

    info("\n=== [TEST 2] ONOS phát hiện host & khớp cổng gắn ===\n")
    for ip in sorted(expected_host_locs):
        info(f"  {ip} -> {discovered_locs.get(ip)} (kỳ vọng {expected_host_locs[ip]})\n")
    if discovered_locs != expected_host_locs:
        info("[FAIL] Danh sách host hoặc cổng gắn trên ONOS chưa khớp sơ đồ!\n")
        ok = False
    else:
        info("[OK]   ONOS thấy đủ 4 host khớp chính xác switch & cổng gắn (s1:p1,p2; s4:p1,p2)\n")

    info("\n=== [TEST 3] Ping kiểm tra không lặp gói (DUP!) & đo RTT ===\n")
    ping_out = h1.cmd("ping -c 5 -i 0.2 10.0.0.3")
    info(ping_out)
    has_dup = "DUP!" in ping_out
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", ping_out)
    loss_pct = float(loss_match.group(1)) if loss_match else None
    has_zero_loss = loss_pct == 0.0
    rtt_match = re.search(r"rtt min/avg/max/mdev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms", ping_out)
    avg_rtt = float(rtt_match.group(2)) if rtt_match else None
    if has_dup or not has_zero_loss or avg_rtt is None:
        info(f"[FAIL] Ping lỗi (loss={loss_pct}%, DUP!={has_dup}, avg_rtt={avg_rtt})\n")
        ok = False
    else:
        info(f"[OK]   Ping h1 → h3 sạch (0% loss, không DUP!, avg RTT = {avg_rtt} ms)\n")

    if use_tc:
        info("\n=== [TEST 4] Xác nhận cấu hình TCLink (htb + netem) trên s1 ===\n")
        qdisc_fast = s1.cmd("tc qdisc show dev s1-eth3").strip()
        qdisc_slow = s1.cmd("tc qdisc show dev s1-eth4").strip()
        info(f"  s1-eth3 (nhánh s2): {qdisc_fast}\n")
        info(f"  s1-eth4 (nhánh s3): {qdisc_slow}\n")
        if "netem" in qdisc_fast and "5.0ms" in qdisc_fast and "netem" in qdisc_slow and "40.0ms" in qdisc_slow:
            info("[OK]   TCLink đã áp dụng đúng netem (5ms trên s2, 40ms trên s3)\n")
        elif "netem" in qdisc_fast and "netem" in qdisc_slow:
            info("[OK]   TCLink đã áp dụng netem trên cả 2 nhánh\n")
        else:
            info("[FAIL] Không thấy qdisc netem trên s1-eth3 / s1-eth4\n")
            ok = False

    if with_services:
        info("\n=== [TEST 5] Dịch vụ nền: HTTP :80 (h3) & iperf3 :5001 (h3, h4) ===\n")
        http_out = h1.cmd("curl -sf --max-time 5 http://10.0.0.3/").strip()
        if "SDN Lab Web Server" in http_out:
            info(f"[OK]   HTTP h1 → h3:80 phản hồi: '{http_out}'\n")
        else:
            info(f"[FAIL] HTTP h1 → h3:80 thất bại (nhận: '{http_out}')\n")
            ok = False

        iperf_h3 = h1.cmd("iperf3 -c 10.0.0.3 -p 5001 -t 3 --forceflush")
        receiver_h3 = [line for line in iperf_h3.splitlines() if "receiver" in line]
        if receiver_h3:
            info(f"[OK]   iperf3 h1 → h3:5001: {receiver_h3[-1].strip()}\n")
        else:
            info(f"[FAIL] iperf3 h1 → h3:5001 thất bại:\n{iperf_h3}\n")
            ok = False

        iperf_h4 = h2.cmd("iperf3 -c 10.0.0.4 -p 5001 -t 3 --forceflush")
        receiver_h4 = [line for line in iperf_h4.splitlines() if "receiver" in line]
        if receiver_h4:
            info(f"[OK]   iperf3 h2 → h4:5001: {receiver_h4[-1].strip()}\n")
        else:
            info(f"[FAIL] iperf3 h2 → h4:5001 thất bại:\n{iperf_h4}\n")
            ok = False

    info("\n==================================================\n")
    if ok:
        info("=> KIỂM CHỨNG TOPOLOGY HÌNH THOI 4S-4H: ĐẠT!\n")
    else:
        info("=> KIỂM CHỨNG TOPOLOGY HÌNH THOI 4S-4H: CHƯA ĐẠT — kiểm tra các dòng [FAIL] ở trên.\n")
    info("==================================================\n")
    return ok


def print_banner(use_tc: bool, with_services: bool) -> None:
    tc_note = "BẬT (s2: 50 Mbps / 5ms ≈ RTT 24ms | s3: 10 Mbps / 40ms ≈ RTT 164ms)" if use_tc else "TẮT (--no-tc)"
    svc_note = "h3 (HTTP :80, iperf3 :5001), h4 (iperf3 :5001)" if with_services else "TẮT (--no-services)"
    info(
        "\n======================================================================\n"
        "  SDN Lab - Diamond Topology (4 switches, 4 hosts, OpenFlow 1.3)\n"
        f"  TCLink      : {tc_note}\n"
        f"  Dịch vụ nền : {svc_note}\n"
        "  ONOS GUI    : http://localhost:8181/onos/ui  (onos / rocks)\n"
        "  Lệnh thử nhanh trong Mininet CLI:\n"
        "    pingall\n"
        "    h1 ping -c 4 h3\n"
        "    h1 curl -s http://10.0.0.3/\n"
        "    h1 iperf3 -c 10.0.0.3 -p 5001 -t 5\n"
        "    link s1 s2 down   /   link s1 s2 up\n"
        "======================================================================\n\n"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Chạy topology hình thoi 4S-4H kết nối ONOS.")
    parser.add_argument("--controller-ip", default=os.environ.get("ONOS_IP", "127.0.0.1"))
    parser.add_argument("--controller-port", type=int, default=int(os.environ.get("ONOS_OF_PORT", "6653")))
    parser.add_argument("--onos-url", default=os.environ.get("ONOS_URL", "http://127.0.0.1:8181"))
    parser.add_argument("--onos-user", default=os.environ.get("ONOS_USER", "onos"))
    parser.add_argument("--onos-pass", default=os.environ.get("ONOS_PASS", "rocks"))
    parser.add_argument("--no-tc", action="store_true", help="Không dùng TCLink (bỏ giới hạn bw/delay)")
    parser.add_argument("--no-services", action="store_true", help="Không tự bật HTTP/iperf3 trên h3, h4")
    parser.add_argument("--no-wait", action="store_true", help="Không chờ ONOS REST API nhận đủ 8 links")
    parser.add_argument("--no-warmup", action="store_true", help="Không chạy pingAll lúc khởi động CLI")
    parser.add_argument("--wait-timeout", type=int, default=45, help="Thời gian chờ ONOS học topology (giây)")
    parser.add_argument("--test", action="store_true", help="Chạy kiểm chứng tự động topology rồi thoát")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setLogLevel("info")

    use_tc = not args.no_tc
    with_services = not args.no_services

    topo = DiamondTopo(use_tc=use_tc)
    link_cls = TCLink if use_tc else Link

    net = Mininet(
        topo=topo,
        controller=lambda name: RemoteController(name, ip=args.controller_ip, port=args.controller_port),
        switch=OVSSwitch,
        link=link_cls,
        autoSetMacs=False,
        build=False,
    )

    service_procs: list[tuple[str, object]] = []

    def _handle_sigterm(signum, _frame):
        raise KeyboardInterrupt(f"Nhận tín hiệu {signum}")

    signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        info("*** Dựng mạng hình thoi 4S-4H...\n")
        net.build()
        # Tắt IPv6 trước khi bật switch để tránh multicast IPv6 (33:33:...) flood trên vòng lặp L2
        disable_ipv6_hosts(net)
        disable_ipv6_switch_intfs(net)

        net.start()
        # Tắt IPv6 luôn trên các bridge OVS (s1..s4) vừa tạo sau net.start()
        disable_ipv6_switch_intfs(net)

        if not args.no_wait:
            wait_for_onos_topology(
                onos_url=args.onos_url,
                user=args.onos_user,
                password=args.onos_pass,
                timeout=args.wait_timeout,
            )

        if with_services:
            service_procs = start_demo_services(net)

        if args.test:
            passed = run_self_test(
                net=net,
                onos_url=args.onos_url,
                user=args.onos_user,
                password=args.onos_pass,
                use_tc=use_tc,
                with_services=with_services,
            )
            return 0 if passed else 1

        if not args.no_warmup:
            info("*** Khởi động nhanh: chạy pingAll để ONOS phát hiện sẵn 4 host trên GUI...\n")
            net.pingAll()

        print_banner(use_tc=use_tc, with_services=with_services)
        CLI(net)
        return 0
    except KeyboardInterrupt:
        info("\n*** Đang dừng topology...\n")
        return 0
    finally:
        stop_demo_services(service_procs)
        net.stop()


# Cho phép dùng trực tiếp với `mn --custom topo/diamond_topo.py --topo diamond`
topos = {"diamond": lambda: DiamondTopo(use_tc=True)}

if __name__ == "__main__":
    sys.exit(main())
