#!/usr/bin/env python3
"""
test_blocking.py - Kiểm chứng tự động Chặn & gỡ chặn luồng chọn lọc (L3 & L4) qua app/sdnctl.py.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.common import (  # noqa: E402
    check,
    curl_ok,
    finish_test,
    lab_network,
    ping_blocked,
    ping_ok,
    run_ctl,
)


def wait_blocks_added(expected_count: int, timeout: float = 5.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rules = run_ctl("blocks", parse_json=True)
        if len(rules) == expected_count and all(r.get("state") == "ADDED" for r in rules):
            return rules
        time.sleep(0.25)
    return run_ctl("blocks", parse_json=True)


def main() -> int:
    failures: list[str] = []

    with lab_network(use_tc=True, with_services=True) as net:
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
        check(
            "actions=drop" in ovs_drop and "n_packets=0," not in ovs_drop,
            "OVS s1 xác nhận bộ đếm gói DROP > 0",
            failures,
        )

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
        check(
            "tp_dst=80" in ovs_drop_l4 and "n_packets=0," not in ovs_drop_l4,
            "OVS s1 xác nhận khớp tp_dst=80 với bộ đếm DROP > 0",
            failures,
        )

        print(run_ctl("unblock", "all"))
        time.sleep(0.5)
        check(curl_ok(h1), "Sau gỡ chặn L4: h1 -> h3:80 (HTTP curl) thông trở lại", failures)
        check(len(run_ctl("blocks", parse_json=True)) == 0, "Danh sách luật chặn trở về 0 sau unblock all", failures)

    return finish_test("KIỂM CHỨNG CHẶN / GỠ CHẶN LUỒNG (L3 & L4)", failures)


if __name__ == "__main__":
    sys.exit(main())
