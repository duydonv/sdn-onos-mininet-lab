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

    def reset_all(self) -> dict[str, int]:
        """Xóa toàn bộ flow do ứng dụng tạo (cả chặn luồng và định tuyến theo chính sách)."""
        block_count = len(self.client.get_flows_by_app(APP_ID_BLOCK))
        policy_count = len(self.client.get_flows_by_app(APP_ID_POLICY))
        self.client.delete_flows_by_app(APP_ID_BLOCK)
        self.client.delete_flows_by_app(APP_ID_POLICY)
        return {"removed_blocks": block_count, "removed_policies": policy_count}
