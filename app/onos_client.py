"""
onos_client.py - Lớp giao tiếp ONOS REST API (/onos/v1/...).

Chịu trách nhiệm:
- Xác thực Basic Auth và gọi HTTP tới ONOS (devices, links, hosts, flows).
- Tạo cấu trúc JSON Flow Rule chuẩn OpenFlow 1.3 (Match / Action / Priority).
- Truyền appId qua query string (?appId=...) khi cài flow để tách biệt hoàn toàn
  với flow hệ thống của ONOS (openflow, fwd, proxyarp).
"""

from __future__ import annotations

import os
from typing import Any

import requests

# Mã giao thức IP chuẩn IANA dùng trong OpenFlow 1.3 (IP_PROTO)
PROTO_MAP = {
    "icmp": 1,
    "tcp": 6,
    "udp": 17,
}
PROTO_NAMES = {v: k.upper() for k, v in PROTO_MAP.items()}


class ONOSError(RuntimeError):
    """Lỗi khi gọi ONOS REST API (mất kết nối, sai mật khẩu, HTTP 4xx/5xx)."""


def ensure_cidr(ip: str) -> str:
    """Chuẩn hóa địa chỉ IPv4 sang dạng CIDR (/32 nếu chưa có prefix)."""
    return ip if "/" in ip else f"{ip}/32"


def build_ipv4_criteria(
    src_ip: str | None = None,
    dst_ip: str | None = None,
    proto: str | int | None = None,
    src_port: int | None = None,
    dst_port: int | None = None,
    in_port: int | str | None = None,
) -> list[dict[str, Any]]:
    """Tạo danh sách selector criteria chuẩn OpenFlow 1.3 cho ONOS."""
    criteria: list[dict[str, Any]] = [{"type": "ETH_TYPE", "ethType": "0x0800"}]

    if in_port is not None:
        criteria.append({"type": "IN_PORT", "port": str(in_port)})
    if src_ip:
        criteria.append({"type": "IPV4_SRC", "ip": ensure_cidr(src_ip)})
    if dst_ip:
        criteria.append({"type": "IPV4_DST", "ip": ensure_cidr(dst_ip)})

    proto_num: int | None = None
    if proto is not None:
        if isinstance(proto, int):
            proto_num = proto
        else:
            key = proto.strip().lower()
            if key not in PROTO_MAP:
                raise ValueError(f"Giao thức không hỗ trợ: '{proto}' (chỉ nhận icmp, tcp, udp)")
            proto_num = PROTO_MAP[key]
        criteria.append({"type": "IP_PROTO", "protocol": proto_num})

    if src_port is not None or dst_port is not None:
        if proto_num not in (6, 17):
            raise ValueError("Chỉ dùng src_port / dst_port khi giao thức là tcp hoặc udp")
        port_prefix = "TCP" if proto_num == 6 else "UDP"
        field_name = "tcpPort" if proto_num == 6 else "udpPort"
        if src_port is not None:
            criteria.append({"type": f"{port_prefix}_SRC", field_name: int(src_port)})
        if dst_port is not None:
            criteria.append({"type": f"{port_prefix}_DST", field_name: int(dst_port)})

    return criteria


def build_flow_rule(
    device_id: str,
    priority: int,
    criteria: list[dict[str, Any]],
    out_port: int | str | None = None,
    timeout: int = 0,
    is_permanent: bool = True,
    table_id: int = 0,
) -> dict[str, Any]:
    """
    Tạo một OpenFlow 1.3 flow dict cho ONOS POST /onos/v1/flows.
    - out_port=None  => instructions=[] (hành động DROP).
    - out_port=<num> => instructions=[{"type": "OUTPUT", "port": "<num>"}].
    """
    instructions: list[dict[str, Any]] = []
    if out_port is not None:
        instructions.append({"type": "OUTPUT", "port": str(out_port)})

    return {
        "priority": int(priority),
        "timeout": int(timeout),
        "isPermanent": bool(is_permanent),
        "deviceId": device_id,
        "tableId": int(table_id),
        "treatment": {"instructions": instructions},
        "selector": {"criteria": criteria},
    }


def format_criteria(criteria: list[dict[str, Any]]) -> str:
    """Chuyển danh sách selector criteria thành chuỗi ngắn dễ đọc cho CLI/UI."""
    parts: list[str] = []
    for c in criteria:
        ctype = c.get("type", "")
        if ctype == "ETH_TYPE":
            continue
        if ctype == "IPV4_SRC":
            parts.append(f"src={c.get('ip')}")
        elif ctype == "IPV4_DST":
            parts.append(f"dst={c.get('ip')}")
        elif ctype == "IP_PROTO":
            proto_val = c.get("protocol")
            parts.append(f"proto={PROTO_NAMES.get(proto_val, proto_val)}")
        elif ctype == "TCP_SRC":
            parts.append(f"sport={c.get('tcpPort')}")
        elif ctype == "TCP_DST":
            parts.append(f"dport={c.get('tcpPort')}")
        elif ctype == "UDP_SRC":
            parts.append(f"sport={c.get('udpPort')}")
        elif ctype == "UDP_DST":
            parts.append(f"dport={c.get('udpPort')}")
        elif ctype == "IN_PORT":
            parts.append(f"in_port={c.get('port')}")
        else:
            parts.append(f"{ctype}={c}")
    return ", ".join(parts) if parts else "ANY_IPv4"


def format_treatment(treatment: dict[str, Any]) -> str:
    """Chuyển treatment của flow thành nhãn hành động (DROP hoặc OUTPUT:<port>)."""
    instructions = treatment.get("instructions") or []
    if not instructions or all(ins.get("type") == "NOACTION" for ins in instructions):
        return "DROP"
    out = []
    for ins in instructions:
        if ins.get("type") == "OUTPUT":
            out.append(f"OUT:{ins.get('port')}")
        elif ins.get("type") != "NOACTION":
            out.append(str(ins.get("type")))
    return ",".join(out) if out else "DROP"


class ONOSClient:
    """HTTP Client gọi ONOS REST API (/onos/v1)."""

    def __init__(
        self,
        base_url: str | None = None,
        user: str | None = None,
        password: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        raw_url = (base_url or os.environ.get("ONOS_URL") or "http://127.0.0.1:8181").rstrip("/")
        self.base_url = raw_url if raw_url.endswith("/onos/v1") else f"{raw_url}/onos/v1"
        self.auth = (
            user or os.environ.get("ONOS_USER") or "onos",
            password or os.environ.get("ONOS_PASS") or "rocks",
        )
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = self.auth
        self.session.headers.update({"Accept": "application/json"})

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_404: bool = False,
        return_status: bool = False,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = self.session.request(
                method,
                url,
                params=params,
                json=json_body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ONOSError(
                f"Không kết nối được ONOS tại {self.base_url} ({exc.__class__.__name__}: {exc}). "
                "Kiểm tra ONOS đã chạy chưa (make status / make wait-onos)."
            ) from exc

        if allow_404 and resp.status_code == 404:
            return (404, None) if return_status else None

        if not resp.ok:
            detail = resp.text.strip()[:300]
            raise ONOSError(f"ONOS REST {method} {path} trả về HTTP {resp.status_code}: {detail}")

        if resp.status_code == 204 or not resp.content:
            return (resp.status_code, None) if return_status else None
        payload = resp.json()
        return (resp.status_code, payload) if return_status else payload

    # ── Topology & Inventory ────────────────────────────────────────────────

    def get_devices(self, only_available: bool = False) -> list[dict[str, Any]]:
        data = self._request("GET", "/devices") or {}
        devices = data.get("devices", [])
        if only_available:
            devices = [d for d in devices if d.get("available")]
        return sorted(devices, key=lambda d: d.get("id", ""))

    def get_links(self, only_active: bool = False) -> list[dict[str, Any]]:
        data = self._request("GET", "/links") or {}
        links = data.get("links", [])
        if only_active:
            links = [l for l in links if l.get("state") == "ACTIVE"]
        return links

    def get_hosts(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/hosts") or {}
        return data.get("hosts", [])

    def get_port_stats(self, device_id: str) -> list[dict[str, Any]]:
        """Lấy bộ đếm vật lý theo cổng từ /onos/v1/statistics/ports/{deviceId}."""
        data = self._request("GET", f"/statistics/ports/{device_id}", allow_404=True) or {}
        stats = data.get("statistics") or []
        if not stats:
            return []
        return stats[0].get("ports") or []

    # ── Flow Rules ──────────────────────────────────────────────────────────

    def get_flows(self, device_id: str | None = None) -> list[dict[str, Any]]:
        path = f"/flows/{device_id}" if device_id else "/flows"
        data = self._request("GET", path, allow_404=True) or {}
        return data.get("flows", [])

    def get_flows_by_app(self, app_id: str) -> list[dict[str, Any]]:
        """Trả về danh sách flow gắn appId; trả [] nếu ONOS chưa có appId này (HTTP 404)."""
        data = self._request("GET", f"/flows/application/{app_id}", allow_404=True)
        if not data:
            return []
        return data.get("flows", [])

    def add_flows(self, flows: list[dict[str, Any]], app_id: str) -> list[dict[str, str]]:
        """
        Cài một hoặc nhiều flow qua POST /onos/v1/flows?appId=<app_id>.
        Trả về danh sách [{"deviceId": ..., "flowId": ...}] do ONOS cấp.
        """
        if not flows:
            return []
        resp = self._request(
            "POST",
            "/flows",
            params={"appId": app_id},
            json_body={"flows": flows},
        )
        return (resp or {}).get("flows", [])

    def delete_flow(self, device_id: str, flow_id: str) -> bool:
        """Xóa một flow cụ thể theo deviceId và flowId. Trả False nếu không tồn tại."""
        status, _ = self._request(
            "DELETE",
            f"/flows/{device_id}/{flow_id}",
            allow_404=True,
            return_status=True,
        )
        return status != 404

    def delete_flows_by_app(self, app_id: str) -> None:
        """Xóa toàn bộ flow thuộc appId; bỏ qua nhẹ nhàng nếu appId chưa tồn tại."""
        self._request("DELETE", f"/flows/application/{app_id}", allow_404=True)
