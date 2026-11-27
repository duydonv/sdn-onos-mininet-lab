#!/usr/bin/env python3
"""
capture_openflow.py - Bắt gói OpenFlow 1.3 trên cổng điều khiển (lo) xuyên suốt các kịch bản mẫu.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.common import ONOS_OF_PORT, lab_network, make_engine  # noqa: E402

PCAP_TMP = "/tmp/openflow_demo.pcap"


def main() -> int:
    # Khởi động tcpdump (-U ghi ngay từng gói) TRƯỚC khi switch nối ONOS để bắt trọn HELLO & FEATURES_REPLY
    cap = subprocess.Popen(
        ["tcpdump", "-U", "-i", "lo", "-s", "0", "-w", PCAP_TMP, "tcp", "port", str(ONOS_OF_PORT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    time.sleep(0.8)
    engine = make_engine()

    try:
        print("  [1/5] Dựng topo & bắt tay OpenFlow 1.3 (HELLO / FEATURES_REPLY)...", flush=True)
        with lab_network(use_tc=False, with_services=False, reset_rules=False) as net:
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
        cap.terminate()
        try:
            _, err = cap.communicate(timeout=5)
            for line in err.decode("utf-8", errors="replace").splitlines():
                if "packets captured" in line or "packets received" in line:
                    print(f"  [tcpdump] {line}")
        except subprocess.TimeoutExpired:
            cap.kill()

    return 0


if __name__ == "__main__":
    sys.exit(main())
