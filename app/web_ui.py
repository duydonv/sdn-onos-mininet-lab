#!/usr/bin/env python3
"""
web_ui.py - Giao diện Web điều khiển SDN trực quan (thuần thư viện chuẩn Python).

Chạy trên máy thật Ubuntu (hoặc trong container):
  python3 app/web_ui.py                       # Mở tại http://127.0.0.1:5000
  python3 app/web_ui.py --port 5000 --auto-failover

Chỉ lắng nghe trên 127.0.0.1 để đồng bộ chính sách cô lập bảo mật với ONOS.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import deque
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.onos_client import ONOSClient, ONOSError  # noqa: E402
from app.policy_engine import (  # noqa: E402
    DEFAULT_POLICIES,
    FailoverWatcher,
    PolicyEngine,
    desired_branches,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class DashboardController:
    """Trạng thái dùng chung (thread-safe) cho Web UI, bộ đếm tích lũy phiên và FailoverWatcher."""

    def __init__(
        self,
        onos_url: str | None = None,
        onos_user: str | None = None,
        onos_pass: str | None = None,
        failover_interval: float = 1.0,
    ) -> None:
        self.onos_url = onos_url
        self.onos_user = onos_user
        self.onos_pass = onos_pass

        self._action_lock = threading.Lock()
        self._events_lock = threading.Lock()
        self._counter_lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=80)

        # Theo dõi bộ đếm tích lũy trong phiên (chỉ đếm gói dữ liệu khớp flow, không lẫn gói điều khiển LLDP):
        # - Policy flows: giữ nguyên tổng của s2 khi Failover gỡ flow trên s2
        # - Fwd flows   : giữ nguyên tổng khi flow fwd hết idleTimeout=10s
        self._flow_seen: dict[tuple[str, str], tuple[int, int]] = {}
        self._fwd_seen: dict[tuple[str, str], tuple[int, int]] = {}
        self._session_policy: dict[str, dict[str, Any]] = {
            "s2": {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0},
            "s3": {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0},
        }
        self._session_fwd: dict[str, dict[str, Any]] = {
            "s2": {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0},
            "s3": {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0},
        }
        self._port_baseline: dict[str, tuple[int, int] | None] = {"s2": None, "s3": None}

        # Dùng 2 ONOSClient tách biệt để không tranh chấp HTTP Session, đồng thời chia sẻ
        # _action_lock để Watcher không ghi đè khi người dùng bấm Clear/Reset trên Web UI.
        self.engine = PolicyEngine(ONOSClient(onos_url, onos_user, onos_pass))
        watcher_engine = PolicyEngine(ONOSClient(onos_url, onos_user, onos_pass))
        self.watcher = FailoverWatcher(
            watcher_engine,
            interval=failover_interval,
            action_lock=self._action_lock,
            on_event=self._on_watcher_event,
        )
        self.log_event("info", "Web UI SDN Controller đã khởi động.")

    def _on_watcher_event(self, event: dict[str, Any]) -> None:
        with self._events_lock:
            self._events.appendleft(
                {
                    "time": event["time"],
                    "source": "FAILOVER",
                    "level": event["level"],
                    "message": f"[{event['mode']}] {event['message']}",
                }
            )

    def log_event(self, level: str, message: str, source: str = "UI") -> None:
        with self._events_lock:
            self._events.appendleft(
                {
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "source": source,
                    "level": level,
                    "message": message,
                }
            )

    def clear_events(self) -> None:
        with self._events_lock:
            self._events.clear()
        self.watcher.clear_events()

    def _update_session_counters(self, evidence: dict[str, Any]) -> None:
        """
        Cập nhật bộ đếm tích lũy phiên cho s2 & s3:
        - Policy packets: cộng dồn theo từng flow_id, giữ nguyên tổng của s2 khi đứt link (đóng băng tại mốc cũ).
        - Port TX packets: tính từ mốc baseline (hiển thị được lưu lượng thực ngay cả khi Policy đang TẮT).
        - Giữ chỉ báo `recent_delta` trong 6 giây (khớp chu kỳ ONOS poll 5s) để hiệu ứng demo trực quan.
        """
        now = time.time()
        with self._counter_lock:
            for sw in ("s2", "s3"):
                b = evidence["branches"][sw]
                active_ids: set[str] = set()
                delta_pol_p = 0
                delta_pol_b = 0

                for f in b["flows"]:
                    fid = f["flow_id"]
                    active_ids.add(fid)
                    pkts = int(f["packets"])
                    byt = int(f["bytes"])
                    key = (sw, fid)
                    if key in self._flow_seen:
                        prev_p, prev_b = self._flow_seen[key]
                        dp = pkts - prev_p if pkts >= prev_p else pkts
                        db = byt - prev_b if byt >= prev_b else byt
                    else:
                        dp, db = pkts, byt
                    self._flow_seen[key] = (pkts, byt)
                    delta_pol_p += dp
                    delta_pol_b += db

                # Dọn khóa của flow đã bị gỡ để nếu cài lại sau này sẽ cộng nối tiếp chính xác
                stale_keys = [k for k in self._flow_seen if k[0] == sw and k[1] not in active_ids]
                for k in stale_keys:
                    del self._flow_seen[k]

                sp = self._session_policy[sw]
                sp["packets"] += delta_pol_p
                sp["bytes"] += delta_pol_b
                if delta_pol_p > 0:
                    sp["recent_delta"] = delta_pol_p
                    sp["last_hit_ts"] = now
                elif now - sp["last_hit_ts"] > 6.5:
                    sp["recent_delta"] = 0

                # Tích lũy flow fwd (chỉ đếm lưu lượng dữ liệu giữa host, không lẫn LLDP, không mất sau idleTimeout=10s)
                active_fwd_ids: set[str] = set()
                delta_fwd_p = 0
                delta_fwd_b = 0
                for f in b.get("fwd_flow_items", []):
                    fid = f["flow_id"]
                    active_fwd_ids.add(fid)
                    pkts = int(f["packets"])
                    byt = int(f["bytes"])
                    key = (sw, fid)
                    if key in self._fwd_seen:
                        prev_p, prev_b = self._fwd_seen[key]
                        dp = pkts - prev_p if pkts >= prev_p else pkts
                        db = byt - prev_b if byt >= prev_b else byt
                    else:
                        dp, db = pkts, byt
                    self._fwd_seen[key] = (pkts, byt)
                    delta_fwd_p += dp
                    delta_fwd_b += db

                stale_fwd = [k for k in self._fwd_seen if k[0] == sw and k[1] not in active_fwd_ids]
                for k in stale_fwd:
                    del self._fwd_seen[k]

                sf = self._session_fwd[sw]
                sf["packets"] += delta_fwd_p
                sf["bytes"] += delta_fwd_b
                if delta_fwd_p > 0:
                    sf["recent_delta"] = delta_fwd_p
                    sf["last_hit_ts"] = now
                elif now - sf["last_hit_ts"] > 6.5:
                    sf["recent_delta"] = 0

                # Port TX phụ tham khảo (bao gồm cả gói điều khiển LLDP)
                raw_port_p = int(b.get("port_tx_packets", 0))
                raw_port_b = int(b.get("port_tx_bytes", 0))
                if self._port_baseline[sw] is None or raw_port_p < self._port_baseline[sw][0]:
                    self._port_baseline[sw] = (raw_port_p, raw_port_b)
                base_p, base_b = self._port_baseline[sw]

                b["session_policy_packets"] = sp["packets"]
                b["session_policy_bytes"] = sp["bytes"]
                b["recent_policy_delta"] = sp["recent_delta"]
                b["session_fwd_packets"] = sf["packets"]
                b["session_fwd_bytes"] = sf["bytes"]
                b["recent_fwd_delta"] = sf["recent_delta"]
                b["session_port_packets"] = max(0, raw_port_p - base_p)
                b["session_port_bytes"] = max(0, raw_port_b - base_b)
                b.pop("fwd_flow_items", None)

    def zero_counters(self) -> dict[str, bool]:
        """Đặt mốc bộ đếm hiển thị về 0 mà KHÔNG làm mất flow Policy hay luật chặn đang chạy."""
        try:
            with self._action_lock:
                evidence = self.engine.get_evidence()
        except ONOSError:
            evidence = None

        with self._counter_lock:
            self._flow_seen.clear()
            self._fwd_seen.clear()
            for sw in ("s2", "s3"):
                self._session_policy[sw] = {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0}
                self._session_fwd[sw] = {"packets": 0, "bytes": 0, "recent_delta": 0, "last_hit_ts": 0.0}
                if evidence is not None:
                    b = evidence["branches"][sw]
                    for f in b["flows"]:
                        self._flow_seen[(sw, f["flow_id"])] = (int(f["packets"]), int(f["bytes"]))
                    for f in b.get("fwd_flow_items", []):
                        self._fwd_seen[(sw, f["flow_id"])] = (int(f["packets"]), int(f["bytes"]))
                    raw_p = int(b.get("port_tx_packets", 0))
                    raw_b = int(b.get("port_tx_bytes", 0))
                    self._port_baseline[sw] = (raw_p, raw_b)
                else:
                    self._port_baseline[sw] = None

        self.log_event("info", "Đã đặt lại mốc bộ đếm hiển thị s2 & s3 về 0 (giữ nguyên các luật đang chạy).")
        return {"zeroed": True}

    def get_snapshot(self) -> dict[str, Any]:
        watcher_state = self.watcher.get_state()
        with self._events_lock:
            events = list(self._events)

        try:
            with self._action_lock:
                bundle = self.engine.get_dashboard_bundle()
            evidence = bundle["evidence"]
            self._update_session_counters(evidence)
            return {
                "connected": True,
                "error": None,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "status": bundle["status"],
                "health": bundle["health"],
                "blocks": bundle["blocks"],
                "evidence": evidence,
                "policies_spec": DEFAULT_POLICIES,
                "failover": {
                    "running": watcher_state["running"],
                    "mode": watcher_state["mode"],
                    "interval": watcher_state["interval"],
                    "last_check": watcher_state["last_check"],
                    "last_error": watcher_state["last_error"],
                },
                "events": events,
            }
        except ONOSError as exc:
            return {
                "connected": False,
                "error": str(exc),
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "status": None,
                "health": None,
                "blocks": [],
                "evidence": None,
                "policies_spec": DEFAULT_POLICIES,
                "failover": {
                    "running": watcher_state["running"],
                    "mode": watcher_state["mode"],
                    "interval": watcher_state["interval"],
                    "last_check": watcher_state["last_check"],
                    "last_error": watcher_state["last_error"],
                },
                "events": events,
            }

    def apply_policy(self, fast_branch: str = "s2", slow_branch: str = "s3") -> dict[str, Any]:
        with self._action_lock:
            health = self.engine.get_branch_health()
            if self.watcher.is_running:
                auto_fast, auto_slow, _mode = desired_branches(health)
                if auto_fast and auto_slow:
                    fast_branch, slow_branch = auto_fast, auto_slow
            res = self.engine.apply_policy(fast_branch=fast_branch, slow_branch=slow_branch)

        down_targets = [
            br for br in dict.fromkeys((fast_branch, slow_branch))
            if not health["branches_up"].get(br, True)
        ]
        if down_targets and not self.watcher.is_running:
            down_str = ", ".join(down_targets)
            self.log_event(
                "warn",
                f"Đã áp dụng Policy tĩnh (ưu tiên->{fast_branch}, thường/bulk->{slow_branch}) "
                f"nhưng nhánh {down_str} đang DOWN — hãy bật Failover Watcher để tự chuyển dự phòng!",
            )
        elif down_targets:
            down_str = ", ".join(down_targets)
            self.log_event(
                "warn",
                f"Đã áp dụng Policy nhưng nhánh {down_str} đang DOWN (cả hai nhánh lõi đều mất liên kết).",
            )
        else:
            self.log_event(
                "ok",
                f"Đã áp dụng Policy Routing (ưu tiên->{fast_branch}, thường/bulk->{slow_branch}; "
                f"giữ {res['kept_unchanged']}, cập nhật {res['added_or_updated']} flow).",
            )
        return res

    def clear_policy(self) -> dict[str, Any]:
        with self._action_lock:
            removed = self.engine.clear_policy()
        self.log_event("info", f"Đã gỡ {removed} flow Policy Routing (quay về fwd mặc định).")
        return {"removed_policies": removed}

    def block_flow(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        src = str(payload.get("src", "")).strip()
        dst = str(payload.get("dst", "")).strip()
        if not src or not dst:
            raise ValueError("Cần nhập đủ địa chỉ nguồn (src) và đích (dst).")

        proto = payload.get("proto") or None
        dport_raw = payload.get("dport")
        dport = int(dport_raw) if dport_raw not in (None, "") else None
        sport_raw = payload.get("sport")
        sport = int(sport_raw) if sport_raw not in (None, "") else None
        switch = payload.get("switch") or None
        bidirectional = bool(payload.get("bidirectional", False))

        with self._action_lock:
            created = self.engine.block_flow(
                src=src,
                dst=dst,
                proto=proto,
                dport=dport,
                sport=sport,
                switch=switch,
                bidirectional=bidirectional,
            )
        desc = f"{src} -> {dst}"
        if proto:
            desc += f" ({str(proto).upper()}" + (f":{dport}" if dport else "") + ")"
        elif dport:
            desc += f" (TCP:{dport})"
        if bidirectional:
            desc += " [2 chiều]"
        self.log_event("warn", f"Đã cài {len(created)} luật chặn DROP: {desc}.")
        return created

    def unblock(self, target: str) -> list[dict[str, Any]]:
        if not target:
            raise ValueError("Thiếu target cần gỡ chặn (flow_id, số thứ tự hoặc 'all').")
        with self._action_lock:
            removed = self.engine.unblock(target)
        self.log_event("ok", f"Đã gỡ {len(removed)} luật chặn (target={target}).")
        return removed

    def start_failover(self) -> dict[str, Any]:
        started = self.watcher.start()
        return {"started": started, "running": self.watcher.is_running}

    def stop_failover(self) -> dict[str, Any]:
        stopped = self.watcher.stop()
        return {"stopped": stopped, "running": self.watcher.is_running}

    def reset_all(self) -> dict[str, int]:
        with self._action_lock:
            summary = self.engine.reset_all()
        self.zero_counters()
        self.log_event(
            "info",
            f"Reset toàn bộ: đã xóa {summary['removed_blocks']} flow chặn & {summary['removed_policies']} flow policy.",
        )
        return summary


MAX_BODY_BYTES = 64 * 1024
ALLOWED_LOCAL_ORIGINS = {"127.0.0.1", "localhost", "::1"}


class PermissionDeniedError(RuntimeError):
    """Yêu cầu POST bị từ chối do vi phạm chính sách CSRF / Origin nội bộ."""


def make_handler(controller: DashboardController, allowed_host: str = "127.0.0.1") -> type[BaseHTTPRequestHandler]:
    index_file = STATIC_DIR / "index.html"
    allowed_hosts = ALLOWED_LOCAL_ORIGINS | {allowed_host}

    class SDNRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _validate_post_security(self, length: int) -> None:
            """Chặn CSRF từ trang web ngoài trình duyệt tới 127.0.0.1:5000."""
            sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site == "cross-site":
                raise PermissionDeniedError("Từ chối yêu cầu cross-site (CSRF protection).")

            origin = self.headers.get("Origin")
            if origin is not None:
                origin_host = (urlparse(origin).hostname or "").lower()
                if origin_host not in allowed_hosts:
                    raise PermissionDeniedError(f"Origin không hợp lệ: '{origin}'.")

            ctype_raw = self.headers.get("Content-Type")
            if ctype_raw is not None or length > 0:
                media_type = (ctype_raw or "").split(";", 1)[0].strip().lower()
                if media_type != "application/json":
                    raise ValueError("Content-Type bắt buộc là 'application/json'.")

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError as exc:
                raise ValueError("Content-Length không hợp lệ.") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError(f"Kích thước body vượt giới hạn cho phép ({MAX_BODY_BYTES} bytes).")

            self._validate_post_security(length)
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSON body không hợp lệ: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("JSON body phải là một object ({...}).")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                if not index_file.exists():
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Thiếu app/static/index.html"})
                    return
                content = index_file.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

            if parsed.path == "/api/state":
                self._send_json(HTTPStatus.OK, controller.get_snapshot())
                return

            if parsed.path == "/api/health":
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Không tìm thấy đường dẫn: {parsed.path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            try:
                payload = self._read_json_body()
                if parsed.path == "/api/policy/apply":
                    res = controller.apply_policy(
                        fast_branch=str(payload.get("fast_branch", "s2")),
                        slow_branch=str(payload.get("slow_branch", "s3")),
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/policy/clear":
                    res = controller.clear_policy()
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/block":
                    res = controller.block_flow(payload)
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/unblock":
                    res = controller.unblock(str(payload.get("target", "")))
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/failover/start":
                    res = controller.start_failover()
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/failover/stop":
                    res = controller.stop_failover()
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/counters/zero":
                    res = controller.zero_counters()
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/reset":
                    res = controller.reset_all()
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": res})
                elif parsed.path == "/api/events/clear":
                    controller.clear_events()
                    self._send_json(HTTPStatus.OK, {"ok": True})
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"API không tồn tại: {parsed.path}"})
            except PermissionDeniedError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            except (ValueError, KeyError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except ONOSError as exc:
                controller.log_event("error", str(exc))
                self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(exc)})
            except Exception as exc:
                controller.log_event("error", f"Lỗi nội bộ: {exc}")
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    return SDNRequestHandler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Chạy Web UI điều khiển SDN ONOS tại 127.0.0.1:5000.")
    parser.add_argument("--host", default="127.0.0.1", help="Địa chỉ bind (mặc định: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5000, help="Cổng Web UI (mặc định: 5000)")
    parser.add_argument("--onos-url", default=None, help="URL ONOS (mặc định: http://127.0.0.1:8181)")
    parser.add_argument("--onos-user", default=None, help="Tài khoản ONOS (mặc định: onos)")
    parser.add_argument("--onos-pass", default=None, help="Mật khẩu ONOS (mặc định: rocks)")
    parser.add_argument("--failover-interval", type=float, default=1.0, help="Chu kỳ poll Failover (giây)")
    parser.add_argument("--auto-failover", action="store_true", help="Tự bật Failover Watcher ngay khi mở Web UI")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    controller = DashboardController(
        onos_url=args.onos_url,
        onos_user=args.onos_user,
        onos_pass=args.onos_pass,
        failover_interval=args.failover_interval,
    )
    if args.auto_failover:
        controller.start_failover()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(controller, allowed_host=args.host))
    print(
        f"=================================================================\n"
        f"  SDN Control Dashboard đang chạy tại: http://{args.host}:{args.port}\n"
        f"  ONOS Web GUI (mở song song)        : http://localhost:8181/onos/ui\n"
        f"  Nhấn Ctrl+C để dừng.\n"
        f"=================================================================",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang dừng Web UI...", flush=True)
    finally:
        controller.stop_failover()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
