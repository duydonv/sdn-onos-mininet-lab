"""
policy_engine.py - Tầng nghiệp vụ điều khiển SDN (dùng chung cho CLI & Web UI).

Quy ước đồng bộ với topo/diamond_topo.py:
- Switch: s1 (of:...0001), s2 (of:...0002), s3 (of:...0003), s4 (of:...0004)
- Host  : h1 (10.0.0.1 @ s1), h2 (10.0.0.2 @ s1), h3 (10.0.0.3 @ s4), h4 (10.0.0.4 @ s4)
- Phân tầng priority:
    fwd mặc định (ONOS) : 10
    Policy Routing      : 40000  (appId = org.sdnlab.policy)
    Flow Blocking DROP  : 50000  (appId = org.sdnlab.block)
"""

from __future__ import annotations

import ipaddress
import threading
from collections import deque
from datetime import datetime
from typing import Any, Callable

from app.onos_client import (
    ONOSClient,
    build_flow_rule,
    build_ipv4_criteria,
    format_criteria,
    format_treatment,
)

# Tên ứng dụng gắn qua query string (?appId=...) trên ONOS
APP_ID_BLOCK = "org.sdnlab.block"
APP_ID_POLICY = "org.sdnlab.policy"

# Thứ tự ưu tiên nhất quán toàn hệ thống
PRIORITY_POLICY = 40000
PRIORITY_BLOCK = 50000

# Bảng ánh xạ cố định của topo hình thoi (dùng để giải tên host và làm fallback khi ONOS chưa thấy host)
SWITCH_ID = {
    "s1": "of:0000000000000001",
    "s2": "of:0000000000000002",
    "s3": "of:0000000000000003",
    "s4": "of:0000000000000004",
}
SWITCH_NAME = {v: k for k, v in SWITCH_ID.items()}

HOST_IP = {
    "h1": "10.0.0.1",
    "h2": "10.0.0.2",
    "h3": "10.0.0.3",
    "h4": "10.0.0.4",
}
IP_TO_HOST = {v: k for k, v in HOST_IP.items()}

HOST_EDGE_SWITCH = {
    "10.0.0.1": SWITCH_ID["s1"],
    "10.0.0.2": SWITCH_ID["s1"],
    "10.0.0.3": SWITCH_ID["s4"],
    "10.0.0.4": SWITCH_ID["s4"],
}

# Cổng gắn host trên switch biên (đồng bộ với topo/diamond_topo.py)
HOST_EDGE_PORT = {
    "10.0.0.1": (SWITCH_ID["s1"], 1),
    "10.0.0.2": (SWITCH_ID["s1"], 2),
    "10.0.0.3": (SWITCH_ID["s4"], 1),
    "10.0.0.4": (SWITCH_ID["s4"], 2),
}

# Cổng nối giữa switch biên (s1, s4) và 2 nhánh lõi (s2 nhanh, s3 chậm)
BRANCH_PORTS = {
    "s2": {
        "transit_id": SWITCH_ID["s2"],
        "s1_to_transit": 3,
        "transit_to_s4": 2,
        "s4_to_transit": 3,
        "transit_to_s1": 1,
    },
    "s3": {
        "transit_id": SWITCH_ID["s3"],
        "s1_to_transit": 4,
        "transit_to_s4": 2,
        "s4_to_transit": 4,
        "transit_to_s1": 1,
    },
}

# 4 cặp liên kết song công giữa switch biên và switch lõi (đồng bộ với topo/diamond_topo.py)
BRANCH_REQUIRED_LINKS = {
    "s1-s2": {
        (SWITCH_ID["s1"], "3", SWITCH_ID["s2"], "1"),
        (SWITCH_ID["s2"], "1", SWITCH_ID["s1"], "3"),
    },
    "s2-s4": {
        (SWITCH_ID["s2"], "2", SWITCH_ID["s4"], "3"),
        (SWITCH_ID["s4"], "3", SWITCH_ID["s2"], "2"),
    },
    "s1-s3": {
        (SWITCH_ID["s1"], "4", SWITCH_ID["s3"], "1"),
        (SWITCH_ID["s3"], "1", SWITCH_ID["s1"], "4"),
    },
    "s3-s4": {
        (SWITCH_ID["s3"], "2", SWITCH_ID["s4"], "4"),
        (SWITCH_ID["s4"], "4", SWITCH_ID["s3"], "2"),
    },
}

# Bộ chính sách định tuyến chuẩn (không chồng lấn, kết hợp cả L3 nhóm người dùng & L4 dịch vụ)
DEFAULT_POLICIES: list[dict[str, Any]] = [
    # 1. Nhóm nhân viên (h1) + dịch vụ nhạy trễ (HTTP:80, ICMP) -> nhánh nhanh (s2)
    {"name": "h1-h3-http", "group": "priority", "src": "h1", "dst": "h3", "proto": "tcp", "dport": 80, "role": "fast"},
    {"name": "h1-h4-http", "group": "priority", "src": "h1", "dst": "h4", "proto": "tcp", "dport": 80, "role": "fast"},
    {"name": "h1-h3-icmp", "group": "priority", "src": "h1", "dst": "h3", "proto": "icmp", "dport": None, "role": "fast"},
    {"name": "h1-h4-icmp", "group": "priority", "src": "h1", "dst": "h4", "proto": "icmp", "dport": None, "role": "fast"},
    # 2. Cùng nhóm h1 nhưng lưu lượng tải nặng (iperf3:5001) -> nhánh chậm (s3)
    {"name": "h1-h3-bulk", "group": "bulk", "src": "h1", "dst": "h3", "proto": "tcp", "dport": 5001, "role": "slow"},
    {"name": "h1-h4-bulk", "group": "bulk", "src": "h1", "dst": "h4", "proto": "tcp", "dport": 5001, "role": "slow"},
    # 3. Nhóm máy khách (h2) toàn bộ IPv4 -> nhánh chậm (s3)
    {"name": "h2-h3-guest", "group": "guest", "src": "h2", "dst": "h3", "proto": None, "dport": None, "role": "slow"},
    {"name": "h2-h4-guest", "group": "guest", "src": "h2", "dst": "h4", "proto": None, "dport": None, "role": "slow"},
]


# Độ dài tối thiểu khi gỡ chặn bằng tiền tố flow_id (tránh nhầm với số thứ tự #)
MIN_FLOW_PREFIX_LEN = 6


def resolve_host_ip(target: str) -> str:
    """
    Chấp nhận tên host (h1..h4) hoặc địa chỉ IPv4 (10.0.0.x hoặc CIDR).
    Trả về chuỗi IPv4 chuẩn (không kèm /32 nếu là single host).
    """
    cleaned = target.strip().lower()
    if cleaned in HOST_IP:
        return HOST_IP[cleaned]
    # Kiểm tra hợp lệ IPv4 hoặc CIDR
    if "/" in cleaned:
        net = ipaddress.ip_network(cleaned, strict=False)
        if net.version != 4:
            raise ValueError(f"Chỉ hỗ trợ IPv4, nhận được: '{target}'")
        if net.prefixlen == 32:
            return str(net.network_address)
        return str(net)
    addr = ipaddress.ip_address(cleaned)
    if addr.version != 4:
        raise ValueError(f"Chỉ hỗ trợ IPv4, nhận được: '{target}'")
    return str(addr)


def resolve_switch_id(switch: str) -> str:
    """Chấp nhận tên ngắn (s1..s4) hoặc DPID đầy đủ (of:...)."""
    cleaned = switch.strip()
    if cleaned.lower() in SWITCH_ID:
        return SWITCH_ID[cleaned.lower()]
    if cleaned.startswith("of:"):
        return cleaned
    raise ValueError(f"Switch không hợp lệ: '{switch}' (dùng s1..s4 hoặc of:...)")


INACTIVE_FLOW_STATES = {"PENDING_REMOVE", "REMOVED", "FAILED"}


def _is_active_flow(flow: dict[str, Any]) -> bool:
    """Bỏ qua các flow đang chờ xóa (PENDING_REMOVE) hoặc lỗi để tránh đọc trạng thái bóng."""
    return str(flow.get("state", "ADDED")).upper() not in INACTIVE_FLOW_STATES


def _flow_signature(flow: dict[str, Any]) -> tuple[Any, ...]:
    """
    Chữ ký chuẩn hóa (deviceId, priority, criteria, action) để so sánh flow mong muốn
    với flow đang có trên ONOS, tránh gửi đè các flow không đổi làm reset bộ đếm OVS.
    """
    dev_id = str(flow.get("deviceId", ""))
    prio = int(flow.get("priority", 0))
    norm_criteria: list[tuple[str, Any]] = []
    for c in (flow.get("selector") or {}).get("criteria", []):
        ctype = str(c.get("type", ""))
        if ctype == "ETH_TYPE":
            raw_eth = str(c.get("ethType", "0"))
            val = int(raw_eth, 16) if raw_eth.lower().startswith("0x") else int(raw_eth)
            norm_criteria.append((ctype, val))
        elif ctype in ("IPV4_SRC", "IPV4_DST"):
            norm_criteria.append((ctype, str(c.get("ip", ""))))
        elif ctype == "IP_PROTO":
            norm_criteria.append((ctype, int(c.get("protocol", 0))))
        elif ctype in ("TCP_SRC", "TCP_DST"):
            norm_criteria.append((ctype, int(c.get("tcpPort", 0))))
        elif ctype in ("UDP_SRC", "UDP_DST"):
            norm_criteria.append((ctype, int(c.get("udpPort", 0))))
        elif ctype == "IN_PORT":
            norm_criteria.append((ctype, str(c.get("port", ""))))
        else:
            norm_criteria.append((ctype, str(sorted(c.items()))))
    norm_criteria.sort()
    action = format_treatment(flow.get("treatment") or {})
    return (dev_id, prio, tuple(norm_criteria), action)


def desired_branches(health: dict[str, Any]) -> tuple[str | None, str | None, str]:
    """
    Chọn cặp nhánh đích (fast_branch, slow_branch, mode) theo trạng thái 2 nhánh s2/s3:
    - Cả hai UP      -> ('s2', 's3', 'NORMAL')
    - s2 DOWN, s3 UP -> ('s3', 's3', 'FAILOVER_TO_S3')
    - s2 UP, s3 DOWN -> ('s2', 's2', 'FAILOVER_TO_S2')
    - Cả hai DOWN    -> (None, None, 'BOTH_DOWN')
    """
    s2_up = bool(health["branches_up"]["s2"])
    s3_up = bool(health["branches_up"]["s3"])
    if s2_up and s3_up:
        return "s2", "s3", "NORMAL"
    if (not s2_up) and s3_up:
        return "s3", "s3", "FAILOVER_TO_S3"
    if s2_up and (not s3_up):
        return "s2", "s2", "FAILOVER_TO_S2"
    return None, None, "BOTH_DOWN"


class PolicyEngine:
    """Lõi điều khiển chính sách SDN gọi ONOSClient."""

    def __init__(self, client: ONOSClient | None = None) -> None:
        self.client = client or ONOSClient()

    # ── Trạng thái tổng quan ────────────────────────────────────────────────

    def get_status(
        self,
        *,
        devices: list[dict[str, Any]] | None = None,
        links: list[dict[str, Any]] | None = None,
        hosts: list[dict[str, Any]] | None = None,
        block_flows: list[dict[str, Any]] | None = None,
        policy_flows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        devices = self.client.get_devices() if devices is None else devices
        links = self.client.get_links() if links is None else links
        hosts = self.client.get_hosts() if hosts is None else hosts
        raw_blocks = self.client.get_flows_by_app(APP_ID_BLOCK) if block_flows is None else block_flows
        raw_policies = self.client.get_flows_by_app(APP_ID_POLICY) if policy_flows is None else policy_flows
        active_blocks = [f for f in raw_blocks if _is_active_flow(f)]
        active_policies = [f for f in raw_policies if _is_active_flow(f)]

        return {
            "onos_url": self.client.base_url,
            "switches": [
                {
                    "id": d["id"],
                    "name": SWITCH_NAME.get(d["id"], d["id"]),
                    "available": bool(d.get("available")),
                }
                for d in devices
            ],
            "active_links": sum(1 for l in links if l.get("state") == "ACTIVE"),
            "total_links": len(links),
            "hosts": sorted(
                [
                    {
                        "ip": ip,
                        "name": IP_TO_HOST.get(ip, ip),
                        "mac": h.get("mac", ""),
                        "switch": SWITCH_NAME.get(
                            (h.get("locations") or [{}])[0].get("elementId", ""),
                            (h.get("locations") or [{}])[0].get("elementId", ""),
                        ),
                        "port": str((h.get("locations") or [{}])[0].get("port", "")),
                    }
                    for h in hosts
                    for ip in h.get("ipAddresses", [])
                ],
                key=lambda item: item["ip"],
            ),
            "block_flow_count": len(active_blocks),
            "policy_flow_count": len(active_policies),
        }

    def find_edge_switch_for_ip(self, ip: str) -> str:
        """
        Tìm switch biên chứa host: ưu tiên dữ liệu sống từ ONOS /hosts,
        fallback về bảng HOST_EDGE_SWITCH của topo hình thoi (h1..h4).
        Từ chối dải CIDR hoặc IP lạ ngoài sơ đồ nếu người dùng không truyền --switch.
        """
        if "/" in ip:
            raise ValueError(
                f"Không thể tự suy switch biên cho dải mạng CIDR '{ip}'; "
                "hãy chỉ định rõ switch cần cài luật (ví dụ: --switch s1)."
            )

        for h in self.client.get_hosts():
            if ip in h.get("ipAddresses", []):
                locs = h.get("locations") or []
                if locs and locs[0].get("elementId"):
                    return locs[0]["elementId"]

        if ip in HOST_EDGE_SWITCH:
            return HOST_EDGE_SWITCH[ip]

        raise ValueError(
            f"Không xác định được switch biên cho địa chỉ '{ip}' "
            "(chưa thấy trên ONOS /hosts và không thuộc h1..h4). "
            "Hãy chỉ định rõ '--switch s1..s4' nếu vẫn muốn cài luật."
        )

    # ── Chặn / Gỡ chặn luồng (Flow Blocking) ───────────────────────────────

    def list_blocks(self, *, flows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Liệt kê tất cả luật chặn (appId=org.sdnlab.block) kèm bộ đếm gói tin bị DROP."""
        raw_flows = self.client.get_flows_by_app(APP_ID_BLOCK) if flows is None else flows
        active_flows = [f for f in raw_flows if _is_active_flow(f)]
        result: list[dict[str, Any]] = []
        for idx, f in enumerate(
            sorted(active_flows, key=lambda x: (x.get("deviceId", ""), x.get("id", ""))),
            start=1,
        ):
            dev_id = f.get("deviceId", "")
            result.append(
                {
                    "index": idx,
                    "flow_id": str(f.get("id", "")),
                    "device_id": dev_id,
                    "switch": SWITCH_NAME.get(dev_id, dev_id),
                    "priority": f.get("priority", 0),
                    "state": f.get("state", ""),
                    "match": format_criteria((f.get("selector") or {}).get("criteria", [])),
                    "action": format_treatment(f.get("treatment") or {}),
                    "packets": int(f.get("packets", 0)),
                    "bytes": int(f.get("bytes", 0)),
                    "life": int(f.get("life", 0)),
                    "app_id": f.get("appId", ""),
                }
            )
        return result

    def block_flow(
        self,
        src: str,
        dst: str,
        *,
        proto: str | None = None,
        dport: int | None = None,
        sport: int | None = None,
        switch: str | None = None,
        bidirectional: bool = False,
        priority: int = PRIORITY_BLOCK,
    ) -> list[dict[str, Any]]:
        """
        Cài luật chặn (DROP) ở mức priority=50000 qua POST /onos/v1/flows?appId=org.sdnlab.block.
        - Mặc định chặn ngay tại switch biên nguồn (tiết kiệm băng thông lõi).
        - Nếu bidirectional=True: cài thêm chiều ngược trên switch biên đích và tự đảo sport/dport.
        """
        src_ip = resolve_host_ip(src)
        dst_ip = resolve_host_ip(dst)
        if src_ip == dst_ip:
            raise ValueError(f"Địa chỉ nguồn và đích trùng nhau ('{src_ip}'); hãy chọn hai đích khác nhau.")

        if (dport is not None or sport is not None) and not proto:
            # Mặc định TCP nếu người dùng chỉ chỉ định cổng mà quên --proto
            proto = "tcp"

        src_device = resolve_switch_id(switch) if switch else self.find_edge_switch_for_ip(src_ip)

        flows_to_install: list[dict[str, Any]] = []

        # Chiều đi (src -> dst): khớp dport ở đích, sport ở nguồn
        fwd_criteria = build_ipv4_criteria(
            src_ip=src_ip,
            dst_ip=dst_ip,
            proto=proto,
            src_port=sport,
            dst_port=dport,
        )
        flows_to_install.append(
            build_flow_rule(
                device_id=src_device,
                priority=priority,
                criteria=fwd_criteria,
                out_port=None,  # DROP
            )
        )

        # Chiều về (dst -> src) nếu yêu cầu chặn 2 chiều: bắt buộc đảo TCP_DST <-> TCP_SRC
        if bidirectional:
            dst_device = resolve_switch_id(switch) if switch else self.find_edge_switch_for_ip(dst_ip)
            rev_criteria = build_ipv4_criteria(
                src_ip=dst_ip,
                dst_ip=src_ip,
                proto=proto,
                src_port=dport,
                dst_port=sport,
            )
            flows_to_install.append(
                build_flow_rule(
                    device_id=dst_device,
                    priority=priority,
                    criteria=rev_criteria,
                    out_port=None,  # DROP
                )
            )

        created = self.client.add_flows(flows_to_install, app_id=APP_ID_BLOCK)
        return [
            {
                "flow_id": str(item.get("flowId", "")),
                "device_id": item.get("deviceId", ""),
                "switch": SWITCH_NAME.get(item.get("deviceId", ""), item.get("deviceId", "")),
                "direction": "forward" if i == 0 else "reverse",
                "match": format_criteria(flows_to_install[i]["selector"]["criteria"]),
                "priority": priority,
            }
            for i, item in enumerate(created)
        ]

    def unblock(self, target: str) -> list[dict[str, Any]]:
        """
        Gỡ luật chặn:
        - target == 'all': xóa toàn bộ flow thuộc org.sdnlab.block.
        - target khớp chính xác flow_id: xóa đúng flow đó (ưu tiên cao nhất).
        - target là số thứ tự (1, 2, ...): xóa đúng rule theo danh sách list_blocks()
          (không fallback sang khớp tiền tố flow_id với số ngắn để tránh xóa nhầm).
        - target là tiền tố flow_id duy nhất (độ dài >= 6 ký tự): tìm và xóa đúng flow đó.
        """
        cleaned = target.strip()
        if not cleaned:
            raise ValueError("Thiếu tham số gỡ chặn (nhập số thứ tự #, flow_id hoặc 'all').")

        current = self.list_blocks()
        if cleaned.lower() == "all":
            self.client.delete_flows_by_app(APP_ID_BLOCK)
            return current

        # 1. Ưu tiên khớp chính xác flow_id đầy đủ
        exact = [r for r in current if r["flow_id"] == cleaned]
        if len(exact) == 1:
            rule = exact[0]
            self.client.delete_flow(rule["device_id"], rule["flow_id"])
            return [rule]
        if len(exact) > 1:
            raise ValueError(
                f"Flow ID '{cleaned}' xuất hiện trên {len(exact)} switch; hãy gỡ toàn bộ bằng 'all'."
            )

        # 2. Khớp theo số thứ tự (#) trong danh sách blocks; không để số ngắn trượt sang prefix flow_id
        if cleaned.isdigit():
            idx = int(cleaned)
            if 1 <= idx <= len(current):
                by_index = [r for r in current if r["index"] == idx]
                if by_index:
                    rule = by_index[0]
                    self.client.delete_flow(rule["device_id"], rule["flow_id"])
                    return [rule]
            if len(cleaned) < MIN_FLOW_PREFIX_LEN:
                raise KeyError(
                    f"Không có luật chặn ở số thứ tự #{idx} (hiện có {len(current)} luật). "
                    "Chạy lệnh 'blocks' để xem danh sách."
                )

        # 3. Khớp tiền tố flow_id chỉ khi chuỗi đủ dài (>= 6 ký tự)
        if len(cleaned) < MIN_FLOW_PREFIX_LEN:
            raise KeyError(
                f"Không tìm thấy luật chặn '{cleaned}' "
                f"(tiền tố flow_id cần tối thiểu {MIN_FLOW_PREFIX_LEN} ký tự)."
            )

        matched = [r for r in current if r["flow_id"].startswith(cleaned)]
        if not matched:
            raise KeyError(
                f"Không tìm thấy luật chặn khớp với '{cleaned}'. "
                "Chạy lệnh 'blocks' để xem danh sách số thứ tự và flow_id."
            )
        if len(matched) > 1:
            raise ValueError(
                f"Tiền tố '{cleaned}' khớp {len(matched)} luật chặn; hãy nhập số thứ tự hoặc flow_id dài hơn."
            )

        rule = matched[0]
        self.client.delete_flow(rule["device_id"], rule["flow_id"])
        return [rule]

    # ── Định tuyến theo chính sách & Bằng chứng (Policy Routing) ───────────

    def _build_bidirectional_path_flows(
        self,
        src_host: str,
        dst_host: str,
        branch: str,
        *,
        proto: str | None = None,
        dport: int | None = None,
        priority: int = PRIORITY_POLICY,
    ) -> list[dict[str, Any]]:
        """
        Tạo đủ 6 flow (3 switch × 2 chiều đi/về) cho một chính sách giữa biên trái (s1) và biên phải (s4).
        - Chiều đi (src -> dst): khớp dport (TCP_DST / UDP_DST).
        - Chiều về (dst -> src): BẮT BUỘC đảo sang sport (TCP_SRC / UDP_SRC) để tránh định tuyến bất đối xứng.
        """
        if branch not in BRANCH_PORTS:
            raise ValueError(f"Nhánh định tuyến không hợp lệ: '{branch}' (chỉ nhận 's2' hoặc 's3')")

        src_ip = resolve_host_ip(src_host)
        dst_ip = resolve_host_ip(dst_host)
        src_dev, src_port = HOST_EDGE_PORT[src_ip]
        dst_dev, dst_port = HOST_EDGE_PORT[dst_ip]
        if src_dev != SWITCH_ID["s1"] or dst_dev != SWITCH_ID["s4"]:
            raise ValueError(f"Chính sách hình thoi chỉ áp dụng giữa nhóm trái (h1,h2) và phải (h3,h4): {src_host}->{dst_host}")

        bp = BRANCH_PORTS[branch]
        transit_id = bp["transit_id"]

        fwd_criteria = build_ipv4_criteria(src_ip=src_ip, dst_ip=dst_ip, proto=proto, dst_port=dport)
        rev_criteria = build_ipv4_criteria(src_ip=dst_ip, dst_ip=src_ip, proto=proto, src_port=dport)

        return [
            # Chiều đi: s1 -> transit (s2/s3) -> s4 -> dst_host
            build_flow_rule(SWITCH_ID["s1"], priority, fwd_criteria, out_port=bp["s1_to_transit"]),
            build_flow_rule(transit_id, priority, fwd_criteria, out_port=bp["transit_to_s4"]),
            build_flow_rule(SWITCH_ID["s4"], priority, fwd_criteria, out_port=dst_port),
            # Chiều về: s4 -> transit (s2/s3) -> s1 -> src_host
            build_flow_rule(SWITCH_ID["s4"], priority, rev_criteria, out_port=bp["s4_to_transit"]),
            build_flow_rule(transit_id, priority, rev_criteria, out_port=bp["transit_to_s1"]),
            build_flow_rule(SWITCH_ID["s1"], priority, rev_criteria, out_port=src_port),
        ]

    def apply_policy(
        self,
        *,
        fast_branch: str = "s2",
        slow_branch: str = "s3",
        priority: int = PRIORITY_POLICY,
    ) -> dict[str, Any]:
        """
        Áp dụng trọn bộ chính sách định tuyến (priority=40000, appId=org.sdnlab.policy).
        Sử dụng chiến lược make-before-break: cài flow mới trước rồi mới gỡ flow cũ không còn dùng
        (hỗ trợ chuyển nhánh mượt khi tự động chuyển dự phòng Failover).
        """
        if fast_branch not in BRANCH_PORTS or slow_branch not in BRANCH_PORTS:
            raise ValueError("fast_branch và slow_branch phải là 's2' hoặc 's3'")

        existing = [f for f in self.client.get_flows_by_app(APP_ID_POLICY) if _is_active_flow(f)]
        existing_by_sig: dict[tuple[Any, ...], tuple[str, str]] = {}
        for f in existing:
            sig = _flow_signature(f)
            existing_by_sig[sig] = (str(f.get("deviceId", "")), str(f.get("id", "")))

        flows_to_install: list[dict[str, Any]] = []
        policy_summary: list[dict[str, Any]] = []

        for spec in DEFAULT_POLICIES:
            branch = fast_branch if spec["role"] == "fast" else slow_branch
            flows_to_install.extend(
                self._build_bidirectional_path_flows(
                    spec["src"],
                    spec["dst"],
                    branch,
                    proto=spec["proto"],
                    dport=spec["dport"],
                    priority=priority,
                )
            )
            policy_summary.append(
                {
                    "name": spec["name"],
                    "group": spec["group"],
                    "src": spec["src"],
                    "dst": spec["dst"],
                    "proto": spec["proto"] or "ipv4",
                    "dport": spec["dport"],
                    "branch": branch,
                }
            )

        # Chỉ đẩy các flow thực sự mới hoặc đổi cổng ra; giữ nguyên các flow không đổi để bảo toàn counter OVS
        kept_pairs: set[tuple[str, str]] = set()
        flows_delta: list[dict[str, Any]] = []
        for flow in flows_to_install:
            sig = _flow_signature(flow)
            if sig in existing_by_sig:
                kept_pairs.add(existing_by_sig[sig])
            else:
                flows_delta.append(flow)

        created = self.client.add_flows(flows_delta, app_id=APP_ID_POLICY)
        new_pairs = {(item.get("deviceId", ""), str(item.get("flowId", ""))) for item in created}

        all_old_pairs = {(str(f.get("deviceId", "")), str(f.get("id", ""))) for f in existing}
        active_pairs = kept_pairs | new_pairs
        obsolete_pairs = all_old_pairs - active_pairs
        for dev_id, flow_id in sorted(obsolete_pairs):
            if dev_id and flow_id:
                self.client.delete_flow(dev_id, flow_id)

        return {
            "app_id": APP_ID_POLICY,
            "priority": priority,
            "fast_branch": fast_branch,
            "slow_branch": slow_branch,
            "installed_flows": len(flows_to_install),
            "added_or_updated": len(created),
            "kept_unchanged": len(kept_pairs),
            "removed_obsolete": len(obsolete_pairs),
            "policies": policy_summary,
        }

    def list_policies(self, switch: str | None = None) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ flow Policy Routing đang hoạt động (appId=org.sdnlab.policy)."""
        flows = [f for f in self.client.get_flows_by_app(APP_ID_POLICY) if _is_active_flow(f)]
        target_dev = resolve_switch_id(switch) if switch else None

        result: list[dict[str, Any]] = []
        filtered = [f for f in flows if not target_dev or f.get("deviceId") == target_dev]
        for idx, f in enumerate(
            sorted(
                filtered,
                key=lambda x: (
                    x.get("deviceId", ""),
                    format_criteria((x.get("selector") or {}).get("criteria", [])),
                ),
            ),
            start=1,
        ):
            dev_id = f.get("deviceId", "")
            result.append(
                {
                    "index": idx,
                    "flow_id": str(f.get("id", "")),
                    "device_id": dev_id,
                    "switch": SWITCH_NAME.get(dev_id, dev_id),
                    "priority": f.get("priority", 0),
                    "state": f.get("state", ""),
                    "match": format_criteria((f.get("selector") or {}).get("criteria", [])),
                    "action": format_treatment(f.get("treatment") or {}),
                    "packets": int(f.get("packets", 0)),
                    "bytes": int(f.get("bytes", 0)),
                    "app_id": f.get("appId", ""),
                }
            )
        return result

    def clear_policy(self) -> int:
        """Gỡ toàn bộ flow Policy Routing (trả về chuyển tiếp mặc định fwd)."""
        count = sum(1 for f in self.client.get_flows_by_app(APP_ID_POLICY) if _is_active_flow(f))
        self.client.delete_flows_by_app(APP_ID_POLICY)
        return count

    def get_evidence(self, *, all_flows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """
        Thu thập bằng chứng định tuyến trực tiếp từ bộ đếm flow trên 2 switch lõi s2 và s3.
        Gồm cả flow của org.sdnlab.policy lẫn flow nền org.onosproject.fwd để so sánh trước/sau.
        """
        branches: dict[str, dict[str, Any]] = {}
        for sw_name in ("s2", "s3"):
            dev_id = SWITCH_ID[sw_name]
            sw_flows = (
                self.client.get_flows(dev_id)
                if all_flows is None
                else [f for f in all_flows if f.get("deviceId") == dev_id]
            )

            policy_items: list[dict[str, Any]] = []
            fwd_items: list[dict[str, Any]] = []
            fwd_packets = 0
            fwd_bytes = 0
            fwd_flows = 0

            for f in sw_flows:
                if not _is_active_flow(f):
                    continue
                app_id = f.get("appId", "")
                pkts = int(f.get("packets", 0))
                b = int(f.get("bytes", 0))
                if app_id == APP_ID_POLICY:
                    policy_items.append(
                        {
                            "flow_id": str(f.get("id", "")),
                            "state": f.get("state", ""),
                            "priority": f.get("priority", 0),
                            "match": format_criteria((f.get("selector") or {}).get("criteria", [])),
                            "action": format_treatment(f.get("treatment") or {}),
                            "packets": pkts,
                            "bytes": b,
                        }
                    )
                elif app_id == "org.onosproject.fwd":
                    fwd_flows += 1
                    fwd_packets += pkts
                    fwd_bytes += b
                    fwd_items.append(
                        {
                            "flow_id": str(f.get("id", "")),
                            "packets": pkts,
                            "bytes": b,
                        }
                    )

            policy_items.sort(key=lambda item: (-item["packets"], item["match"]))

            # Bộ đếm vật lý trên 2 cổng chuyển tiếp (port 1 & port 2) của s2/s3 (không mất khi idleTimeout=10s)
            port_tx_packets = 0
            port_tx_bytes = 0
            try:
                for ps in self.client.get_port_stats(dev_id):
                    if str(ps.get("port")) in ("1", "2"):
                        port_tx_packets += int(ps.get("packetsSent", 0))
                        port_tx_bytes += int(ps.get("bytesSent", 0))
            except Exception:
                pass

            branches[sw_name] = {
                "device_id": dev_id,
                "role": "Nhánh trên (nhanh: 50 Mbps, 5ms)" if sw_name == "s2" else "Nhánh dưới (chậm: 10 Mbps, 40ms)",
                "policy_flow_count": len(policy_items),
                "policy_packets": sum(i["packets"] for i in policy_items),
                "policy_bytes": sum(i["bytes"] for i in policy_items),
                "fwd_flow_count": fwd_flows,
                "fwd_packets": fwd_packets,
                "fwd_bytes": fwd_bytes,
                "fwd_flow_items": fwd_items,
                "port_tx_packets": port_tx_packets,
                "port_tx_bytes": port_tx_bytes,
                "flows": policy_items,
            }

        return {
            "policy_active": (
                branches["s2"]["policy_flow_count"] + branches["s3"]["policy_flow_count"]
            ) > 0,
            "branches": branches,
        }

    # ── Kiểm tra sức khỏe nhánh & Tự chuyển dự phòng (Failover) ────────────

    def get_branch_health(
        self,
        *,
        devices: list[dict[str, Any]] | None = None,
        links: list[dict[str, Any]] | None = None,
        policy_flows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """
        Kiểm tra trạng thái từng trong 4 cặp link lõi và 2 nhánh (s2, s3) từ ONOS.
        Đồng thời suy ra nhánh thực tế đang được cài cho nhóm ưu tiên (h1) & nhóm thường (h2).
        """
        raw_devices = self.client.get_devices() if devices is None else devices
        dev_avail = {d["id"]: bool(d.get("available")) for d in raw_devices}

        raw_active_links = (
            self.client.get_links(only_active=True)
            if links is None
            else [l for l in links if l.get("state") == "ACTIVE"]
        )
        active_links = {
            (
                l["src"]["device"],
                str(l["src"]["port"]),
                l["dst"]["device"],
                str(l["dst"]["port"]),
            )
            for l in raw_active_links
        }

        link_status = {
            name: required.issubset(active_links)
            for name, required in BRANCH_REQUIRED_LINKS.items()
        }
        s2_up = dev_avail.get(SWITCH_ID["s2"], False) and link_status["s1-s2"] and link_status["s2-s4"]
        s3_up = dev_avail.get(SWITCH_ID["s3"], False) and link_status["s1-s3"] and link_status["s3-s4"]

        # Đọc nhánh thực tế đang cài trên s1 (lọc bỏ PENDING_REMOVE để không đọc nhầm flow vừa gỡ)
        raw_policy_flows = (
            self.client.get_flows_by_app(APP_ID_POLICY) if policy_flows is None else policy_flows
        )
        active_policy_flows = [f for f in raw_policy_flows if _is_active_flow(f)]
        policy_active = len(active_policy_flows) > 0
        current_fast_branch: str | None = None
        current_slow_branch: str | None = None

        for f in active_policy_flows:
            if f.get("deviceId") != SWITCH_ID["s1"]:
                continue
            criteria = (f.get("selector") or {}).get("criteria", [])
            action = format_treatment(f.get("treatment") or {})
            branch = "s2" if action == "OUT:3" else ("s3" if action == "OUT:4" else None)
            if not branch:
                continue
            crit_str = format_criteria(criteria)
            if "src=10.0.0.1/32" in crit_str and "dst=10.0.0.3/32" in crit_str and "proto=ICMP" in crit_str:
                current_fast_branch = branch
            elif "src=10.0.0.2/32" in crit_str and "dst=10.0.0.3/32" in crit_str and "proto=" not in crit_str:
                current_slow_branch = branch

        return {
            "links": link_status,
            "branches_up": {"s2": s2_up, "s3": s3_up},
            "policy_active": policy_active,
            "current_fast_branch": current_fast_branch,
            "current_slow_branch": current_slow_branch,
        }

    def get_dashboard_bundle(self) -> dict[str, Any]:
        """
        Thu thập đồng bộ dữ liệu cho Web UI chỉ với 1 lượt đọc /devices, /links, /hosts, /flows
        (giảm từ 13 xuống 6 request REST mỗi chu kỳ poll, tránh gọi lặp API).
        """
        devices = self.client.get_devices()
        links = self.client.get_links()
        hosts = self.client.get_hosts()
        all_flows = [f for f in self.client.get_flows() if _is_active_flow(f)]
        block_flows = [f for f in all_flows if f.get("appId") == APP_ID_BLOCK]
        policy_flows = [f for f in all_flows if f.get("appId") == APP_ID_POLICY]

        return {
            "status": self.get_status(
                devices=devices,
                links=links,
                hosts=hosts,
                block_flows=block_flows,
                policy_flows=policy_flows,
            ),
            "health": self.get_branch_health(
                devices=devices,
                links=links,
                policy_flows=policy_flows,
            ),
            "blocks": self.list_blocks(flows=block_flows),
            "evidence": self.get_evidence(all_flows=all_flows),
        }

    def reconcile_failover(self) -> dict[str, Any]:
        """
        Thực hiện một chu kỳ kiểm tra & tự chuyển dự phòng (idempotent).
        Trả về dict mô tả trạng thái (mode, changed, message, health).
        """
        health = self.get_branch_health()
        if not health["policy_active"]:
            return {
                "mode": "IDLE",
                "changed": False,
                "message": "Policy Routing chưa bật — Failover chờ sẵn.",
                "health": health,
            }

        cur_fast = health["current_fast_branch"]
        cur_slow = health["current_slow_branch"]
        desired_fast, desired_slow, mode = desired_branches(health)

        if mode == "BOTH_DOWN" or desired_fast is None or desired_slow is None:
            return {
                "mode": "BOTH_DOWN",
                "changed": False,
                "message": "CẢ HAI nhánh s2 và s3 đều đứt — không còn đường dự phòng!",
                "health": health,
            }

        if cur_fast == desired_fast and cur_slow == desired_slow:
            return {
                "mode": mode,
                "changed": False,
                "message": f"Giữ nguyên trạng thái {mode} (ưu tiên={desired_fast}, thường={desired_slow}).",
                "health": health,
            }

        res = self.apply_policy(fast_branch=desired_fast, slow_branch=desired_slow)
        detail = (
            f"giữ nguyên {res['kept_unchanged']} flow, cập nhật {res['added_or_updated']} flow, "
            f"dọn {res['removed_obsolete']} flow cũ"
        )
        if mode == "FAILOVER_TO_S3":
            msg = f"PHÁT HIỆN ĐỨT NHÁNH s2 -> Tự chuyển luồng ưu tiên sang nhánh dự phòng s3 ({detail})."
        elif mode == "FAILOVER_TO_S2":
            msg = f"PHÁT HIỆN ĐỨT NHÁNH s3 -> Tự chuyển luồng thường/bulk sang nhánh dự phòng s2 ({detail})."
        else:
            msg = f"NHÁNH s2 & s3 ĐÃ HỒI PHỤC -> Khôi phục Policy chuẩn ưu tiên->s2, thường->s3 ({detail})."

        health["current_fast_branch"] = desired_fast
        health["current_slow_branch"] = desired_slow
        return {
            "mode": mode,
            "changed": True,
            "message": msg,
            "health": health,
        }

    def reset_all(self) -> dict[str, int]:
        """Xóa toàn bộ flow do ứng dụng tạo (cả chặn luồng và định tuyến theo chính sách)."""
        block_count = sum(1 for f in self.client.get_flows_by_app(APP_ID_BLOCK) if _is_active_flow(f))
        policy_count = sum(1 for f in self.client.get_flows_by_app(APP_ID_POLICY) if _is_active_flow(f))
        self.client.delete_flows_by_app(APP_ID_BLOCK)
        self.client.delete_flows_by_app(APP_ID_POLICY)
        return {"removed_blocks": block_count, "removed_policies": policy_count}


class FailoverWatcher:
    """
    Luồng nền giám sát ONOS /links theo chu kỳ (mặc định 1.0s) để tự chuyển nhánh dự phòng
    khi Policy Routing đang bật và có sự cố đứt link.
    """

    def __init__(
        self,
        engine: PolicyEngine,
        *,
        interval: float = 1.0,
        action_lock: threading.Lock | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        max_events: int = 50,
    ) -> None:
        self.engine = engine
        self.interval = max(0.2, float(interval))
        self._action_lock = action_lock
        self.on_event = on_event
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._mode = "STOPPED"
        self._last_error: str | None = None
        self._last_check_ts: str | None = None
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)

    def _record(self, level: str, message: str, mode: str | None = None) -> dict[str, Any]:
        event = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "mode": mode or self._mode,
            "message": message,
        }
        with self._lock:
            self._events.appendleft(event)
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                pass
        return event

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._mode = "STARTING"
            self._last_error = None
            self._thread = threading.Thread(target=self._run_loop, name="failover-watcher", daemon=True)
            self._thread.start()
        self._record("info", f"Đã bật Failover Watcher (chu kỳ poll {self.interval:.1f}s).", mode="STARTING")
        return True

    def stop(self) -> bool:
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._mode = "STOPPED"
                return False
            self._stop_event.set()
        thread.join(timeout=3.0)
        with self._lock:
            self._thread = None
            self._mode = "STOPPED"
        self._record("info", "Đã dừng Failover Watcher.", mode="STOPPED")
        return True

    def _run_loop(self) -> None:
        last_mode: str | None = None
        while not self._stop_event.is_set():
            try:
                if self._action_lock is not None:
                    with self._action_lock:
                        outcome = self.engine.reconcile_failover()
                else:
                    outcome = self.engine.reconcile_failover()
                mode = outcome["mode"]
                with self._lock:
                    self._mode = mode
                    self._last_error = None
                    self._last_check_ts = datetime.now().strftime("%H:%M:%S")

                if outcome["changed"]:
                    level = "warn" if mode.startswith("FAILOVER") else "ok"
                    self._record(level, outcome["message"], mode=mode)
                elif mode != last_mode:
                    level = "error" if mode == "BOTH_DOWN" else "info"
                    self._record(level, outcome["message"], mode=mode)
                last_mode = mode
            except Exception as exc:
                err_msg = str(exc)
                with self._lock:
                    prev_err = self._last_error
                    self._last_error = err_msg
                    self._mode = "ERROR"
                    self._last_check_ts = datetime.now().strftime("%H:%M:%S")
                if err_msg != prev_err:
                    self._record("error", f"Lỗi polling ONOS: {err_msg}", mode="ERROR")

            self._stop_event.wait(self.interval)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.is_running,
                "mode": self._mode,
                "interval": self.interval,
                "last_check": self._last_check_ts,
                "last_error": self._last_error,
                "events": list(self._events),
            }

    def clear_events(self) -> None:
        with self._lock:
            self._events.clear()
