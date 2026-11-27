"""
topology.py - Định nghĩa dữ liệu topology hình thoi 4S-4H dùng chung toàn hệ thống.

Module thuần dữ liệu (không phụ thuộc Mininet hay requests) để cả `topo/diamond_topo.py`,
`app/policy_engine.py`, `app/web_ui.py` và `tests/` cùng tham chiếu từ một nguồn duy nhất.
"""

from __future__ import annotations

from typing import Any

# 1. Đặc tả gốc của 4 switch OpenFlow 1.3
SWITCH_SPECS: dict[str, dict[str, str]] = {
    "s1": {"dpid": "0000000000000001"},
    "s2": {"dpid": "0000000000000002"},
    "s3": {"dpid": "0000000000000003"},
    "s4": {"dpid": "0000000000000004"},
}

# 2. Đặc tả gốc của 4 host và vị trí cổng gắn trên switch biên
HOST_SPECS: dict[str, dict[str, Any]] = {
    "h1": {"ip": "10.0.0.1", "cidr": "10.0.0.1/24", "mac": "00:00:00:00:00:01", "edge_switch": "s1", "edge_port": 1},
    "h2": {"ip": "10.0.0.2", "cidr": "10.0.0.2/24", "mac": "00:00:00:00:00:02", "edge_switch": "s1", "edge_port": 2},
    "h3": {"ip": "10.0.0.3", "cidr": "10.0.0.3/24", "mac": "00:00:00:00:00:03", "edge_switch": "s4", "edge_port": 1},
    "h4": {"ip": "10.0.0.4", "cidr": "10.0.0.4/24", "mac": "00:00:00:00:00:04", "edge_switch": "s4", "edge_port": 2},
}

# 3. Thông số TCLink (mỗi hướng trên từng liên kết):
# - Nhánh ưu tiên (s1-s2-s4): 1+5+5+1 = 12ms một chiều => RTT ~24ms, băng thông ~50 Mbps
# - Nhánh phụ/dự phòng (s1-s3-s4): 1+40+40+1 = 82ms một chiều => RTT ~164ms, băng thông ~10 Mbps
ACCESS_LINK_OPTS: dict[str, Any] = {"bw": 100, "delay": "1ms"}
FAST_LINK_OPTS: dict[str, Any] = {"bw": 50, "delay": "5ms"}
SLOW_LINK_OPTS: dict[str, Any] = {"bw": 10, "delay": "40ms"}

# 4. Đặc tả 2 nhánh lõi giữa s1 (biên trái) và s4 (biên phải)
BRANCH_SPECS: dict[str, dict[str, Any]] = {
    "s2": {
        "role": "Nhánh trên (nhanh: 50 Mbps, 5ms)",
        "link_opts": FAST_LINK_OPTS,
        "s1_port": 3,
        "transit_s1_port": 1,
        "transit_s4_port": 2,
        "s4_port": 3,
    },
    "s3": {
        "role": "Nhánh dưới (chậm: 10 Mbps, 40ms)",
        "link_opts": SLOW_LINK_OPTS,
        "s1_port": 4,
        "transit_s1_port": 1,
        "transit_s4_port": 2,
        "s4_port": 4,
    },
}

# ── Các bảng tra cứu dẫn xuất tự động từ đặc tả gốc ở trên ───────────────────

SWITCH_ID: dict[str, str] = {name: f"of:{spec['dpid']}" for name, spec in SWITCH_SPECS.items()}
SWITCH_NAME: dict[str, str] = {dev_id: name for name, dev_id in SWITCH_ID.items()}

HOST_IP: dict[str, str] = {name: str(spec["ip"]) for name, spec in HOST_SPECS.items()}
IP_TO_HOST: dict[str, str] = {str(spec["ip"]): name for name, spec in HOST_SPECS.items()}

HOST_EDGE_PORT: dict[str, tuple[str, int]] = {
    str(spec["ip"]): (SWITCH_ID[str(spec["edge_switch"])], int(spec["edge_port"]))
    for spec in HOST_SPECS.values()
}
HOST_EDGE_SWITCH: dict[str, str] = {ip: dev_id for ip, (dev_id, _port) in HOST_EDGE_PORT.items()}
EXPECTED_HOST_LOCATIONS: dict[str, tuple[str, str]] = {
    ip: (dev_id, str(port)) for ip, (dev_id, port) in HOST_EDGE_PORT.items()
}

BRANCH_PORTS: dict[str, dict[str, Any]] = {
    br: {
        "transit_id": SWITCH_ID[br],
        "s1_to_transit": int(spec["s1_port"]),
        "transit_to_s4": int(spec["transit_s4_port"]),
        "s4_to_transit": int(spec["s4_port"]),
        "transit_to_s1": int(spec["transit_s1_port"]),
    }
    for br, spec in BRANCH_SPECS.items()
}

# Ánh xạ ngược từ cổng ra trên s1 sang tên nhánh lõi ('3' -> 's2', '4' -> 's3')
S1_PORT_TO_BRANCH: dict[str, str] = {
    str(spec["s1_port"]): br for br, spec in BRANCH_SPECS.items()
}

# 4 cặp liên kết song công (8 directed links) giữa switch biên và switch lõi
BRANCH_REQUIRED_LINKS: dict[str, set[tuple[str, str, str, str]]] = {}
for _br, _spec in BRANCH_SPECS.items():
    _sw_id = SWITCH_ID[_br]
    _s1_p = str(_spec["s1_port"])
    _tr_s1_p = str(_spec["transit_s1_port"])
    _tr_s4_p = str(_spec["transit_s4_port"])
    _s4_p = str(_spec["s4_port"])
    BRANCH_REQUIRED_LINKS[f"s1-{_br}"] = {
        (SWITCH_ID["s1"], _s1_p, _sw_id, _tr_s1_p),
        (_sw_id, _tr_s1_p, SWITCH_ID["s1"], _s1_p),
    }
    BRANCH_REQUIRED_LINKS[f"{_br}-s4"] = {
        (_sw_id, _tr_s4_p, SWITCH_ID["s4"], _s4_p),
        (SWITCH_ID["s4"], _s4_p, _sw_id, _tr_s4_p),
    }

EXPECTED_LINKS: set[tuple[str, str, str, str]] = set().union(*BRANCH_REQUIRED_LINKS.values())
