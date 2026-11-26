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
from typing import Any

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


class PolicyEngine:
    """Lõi điều khiển chính sách SDN gọi ONOSClient."""

    def __init__(self, client: ONOSClient | None = None) -> None:
        self.client = client or ONOSClient()

    # ── Trạng thái tổng quan ────────────────────────────────────────────────

    def get_status(self) -> dict[str, Any]:
        devices = self.client.get_devices()
        links = self.client.get_links()
        hosts = self.client.get_hosts()
        block_flows = self.client.get_flows_by_app(APP_ID_BLOCK)
        policy_flows = self.client.get_flows_by_app(APP_ID_POLICY)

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
            "block_flow_count": len(block_flows),
            "policy_flow_count": len(policy_flows),
        }

    def find_edge_switch_for_ip(self, ip: str) -> str:
        """
        Tìm switch biên chứa host nguồn: ưu tiên dữ liệu sống từ ONOS /hosts,
        fallback về bảng HOST_EDGE_SWITCH của topo hình thoi.
        """
        plain_ip = ip.split("/")[0]
        try:
            for h in self.client.get_hosts():
                if plain_ip in h.get("ipAddresses", []):
                    locs = h.get("locations") or []
                    if locs and locs[0].get("elementId"):
                        return locs[0]["elementId"]
        except Exception:
            pass

        if plain_ip in HOST_EDGE_SWITCH:
            return HOST_EDGE_SWITCH[plain_ip]
        # Mặc định chặn tại s1 nếu là địa chỉ ngoài bảng cố định
        return SWITCH_ID["s1"]

    # ── Chặn / Gỡ chặn luồng (Mốc 4) ───────────────────────────────────────

    def list_blocks(self) -> list[dict[str, Any]]:
        """Liệt kê tất cả luật chặn (appId=org.sdnlab.block) kèm bộ đếm gói tin bị DROP."""
        flows = self.client.get_flows_by_app(APP_ID_BLOCK)
        result: list[dict[str, Any]] = []
        for idx, f in enumerate(
            sorted(flows, key=lambda x: (x.get("deviceId", ""), x.get("id", ""))),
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
        - target là số thứ tự (1, 2, ...): xóa đúng rule theo danh sách list_blocks().
        - target là flow_id đầy đủ hoặc tiền tố duy nhất: tìm và xóa đúng flow đó.
        """
        current = self.list_blocks()
        if target.strip().lower() == "all":
            self.client.delete_flows_by_app(APP_ID_BLOCK)
            return current

        matched: list[dict[str, Any]] = []
        if target.isdigit():
            idx = int(target)
            matched = [r for r in current if r["index"] == idx]

        if not matched:
            matched = [r for r in current if r["flow_id"] == target or r["flow_id"].startswith(target)]

        if not matched:
            raise KeyError(
                f"Không tìm thấy luật chặn khớp với '{target}'. "
                "Chạy lệnh 'blocks' để xem danh sách số thứ tự và flow_id."
            )
        if len(matched) > 1:
            raise ValueError(
                f"Tiền tố '{target}' khớp {len(matched)} luật chặn; hãy nhập số thứ tự hoặc flow_id dài hơn."
            )

        rule = matched[0]
        self.client.delete_flow(rule["device_id"], rule["flow_id"])
        return [rule]

    # ── Định tuyến theo chính sách & Bằng chứng (Mốc 5) ────────────────────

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
        (hỗ trợ chuyển nhánh mượt cho chế độ Failover ở Mốc 6).
        """
        if fast_branch not in BRANCH_PORTS or slow_branch not in BRANCH_PORTS:
            raise ValueError("fast_branch và slow_branch phải là 's2' hoặc 's3'")

        existing = self.client.get_flows_by_app(APP_ID_POLICY)
        old_pairs = {(f.get("deviceId", ""), str(f.get("id", ""))) for f in existing}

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

        created = self.client.add_flows(flows_to_install, app_id=APP_ID_POLICY)
        new_pairs = {(item.get("deviceId", ""), str(item.get("flowId", ""))) for item in created}

        obsolete_pairs = old_pairs - new_pairs
        for dev_id, flow_id in sorted(obsolete_pairs):
            if dev_id and flow_id:
                self.client.delete_flow(dev_id, flow_id)

        return {
            "app_id": APP_ID_POLICY,
            "priority": priority,
            "fast_branch": fast_branch,
            "slow_branch": slow_branch,
            "installed_flows": len(created),
            "removed_obsolete": len(obsolete_pairs),
            "policies": policy_summary,
        }

    def list_policies(self, switch: str | None = None) -> list[dict[str, Any]]:
        """Liệt kê toàn bộ flow Policy Routing đang hoạt động (appId=org.sdnlab.policy)."""
        flows = self.client.get_flows_by_app(APP_ID_POLICY)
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
        count = len(self.client.get_flows_by_app(APP_ID_POLICY))
        self.client.delete_flows_by_app(APP_ID_POLICY)
        return count

    def get_evidence(self) -> dict[str, Any]:
        """
        Thu thập bằng chứng định tuyến trực tiếp từ bộ đếm flow trên 2 switch lõi s2 và s3.
        Gồm cả flow của org.sdnlab.policy lẫn flow nền org.onosproject.fwd để so sánh trước/sau.
        """
        branches: dict[str, dict[str, Any]] = {}
        for sw_name in ("s2", "s3"):
            dev_id = SWITCH_ID[sw_name]
            all_flows = self.client.get_flows(dev_id)

            policy_items: list[dict[str, Any]] = []
            fwd_packets = 0
            fwd_bytes = 0
            fwd_flows = 0

            for f in all_flows:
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

            policy_items.sort(key=lambda item: (-item["packets"], item["match"]))
            branches[sw_name] = {
                "device_id": dev_id,
                "role": "Nhánh trên (nhanh: 50 Mbps, 5ms)" if sw_name == "s2" else "Nhánh dưới (chậm: 10 Mbps, 40ms)",
                "policy_flow_count": len(policy_items),
                "policy_packets": sum(i["packets"] for i in policy_items),
                "policy_bytes": sum(i["bytes"] for i in policy_items),
                "fwd_flow_count": fwd_flows,
                "fwd_packets": fwd_packets,
                "fwd_bytes": fwd_bytes,
                "flows": policy_items,
            }

        return {
            "policy_active": (
                branches["s2"]["policy_flow_count"] + branches["s3"]["policy_flow_count"]
            ) > 0,
            "branches": branches,
        }

    def reset_all(self) -> dict[str, int]:
        """Xóa toàn bộ flow do ứng dụng tạo (cả chặn luồng và định tuyến theo chính sách)."""
        block_count = len(self.client.get_flows_by_app(APP_ID_BLOCK))
        policy_count = len(self.client.get_flows_by_app(APP_ID_POLICY))
        self.client.delete_flows_by_app(APP_ID_BLOCK)
        self.client.delete_flows_by_app(APP_ID_POLICY)
        return {"removed_blocks": block_count, "removed_policies": policy_count}
