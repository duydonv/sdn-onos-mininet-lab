#!/usr/bin/env python3
"""
sdnctl.py - CLI điều khiển trung tâm gọi ONOS REST API.

Ví dụ sử dụng (chạy trên máy thật Ubuntu hoặc bên trong container sdn-mininet):
  python3 app/sdnctl.py status
  python3 app/sdnctl.py block --src h2 --dst h3
  python3 app/sdnctl.py block --src h1 --dst h3 --proto tcp --dport 80
  python3 app/sdnctl.py blocks
  python3 app/sdnctl.py unblock 1
  python3 app/sdnctl.py unblock all
  python3 app/sdnctl.py reset
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Cho phép chạy trực tiếp bằng `python3 app/sdnctl.py` từ bất kỳ thư mục nào
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.onos_client import ONOSClient, ONOSError  # noqa: E402
from app.policy_engine import PolicyEngine  # noqa: E402


def cmd_status(engine: PolicyEngine, args: argparse.Namespace) -> int:
    data = engine.get_status()
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    print(f"ONOS API       : {data['onos_url']}")
    sw_parts = [
        f"{s['name']}({'UP' if s['available'] else 'DOWN'})"
        for s in data["switches"]
    ]
    print(f"Switches ({len(data['switches'])})   : {', '.join(sw_parts) if sw_parts else '(trống)'}")
    print(f"Links          : {data['active_links']} ACTIVE / {data['total_links']} tổng")
    if data["hosts"]:
        host_parts = [f"{h['name']}({h['ip']}@{h['switch']}:p{h['port']})" for h in data["hosts"]]
        print(f"Hosts ({len(data['hosts'])})      : {', '.join(host_parts)}")
    else:
        print("Hosts (0)      : (chưa phát hiện — chạy pingall trong Mininet)")
    print(f"Flow chặn      : {data['block_flow_count']} rule (org.sdnlab.block)")
    print(f"Flow policy    : {data['policy_flow_count']} rule (org.sdnlab.policy)")
    return 0


def cmd_block(engine: PolicyEngine, args: argparse.Namespace) -> int:
    created = engine.block_flow(
        src=args.src,
        dst=args.dst,
        proto=args.proto,
        dport=args.dport,
        sport=args.sport,
        switch=args.switch,
        bidirectional=args.bidirectional,
    )
    if args.json:
        print(json.dumps(created, indent=2, ensure_ascii=False))
        return 0

    print(f"[OK] Đã cài {len(created)} luật chặn DROP (priority={created[0]['priority']}):")
    for item in created:
        print(
            f"  - [{item['direction']}] switch={item['switch']} ({item['device_id']}) "
            f"| match=({item['match']}) | flow_id={item['flow_id']}"
        )
    return 0


def cmd_blocks(engine: PolicyEngine, args: argparse.Namespace) -> int:
    rules = engine.list_blocks()
    if args.json:
        print(json.dumps(rules, indent=2, ensure_ascii=False))
        return 0

    if not rules:
        print("Hiện không có luật chặn nào đang hoạt động (org.sdnlab.block).")
        return 0

    print(
        f"{'#':<3} {'Switch':<6} {'Prio':<6} {'State':<11} {'Action':<6} "
        f"{'Pkts':>6} {'Bytes':>8}  {'Match':<42} {'Flow ID'}"
    )
    print("-" * 112)
    for r in rules:
        print(
            f"{r['index']:<3} {r['switch']:<6} {r['priority']:<6} {r['state']:<11} "
            f"{r['action']:<6} {r['packets']:>6} {r['bytes']:>8}  "
            f"{r['match']:<42} {r['flow_id']}"
        )
    return 0


def cmd_unblock(engine: PolicyEngine, args: argparse.Namespace) -> int:
    removed = engine.unblock(args.target)
    if args.json:
        print(json.dumps(removed, indent=2, ensure_ascii=False))
        return 0

    if not removed:
        print("Không có luật chặn nào để gỡ.")
        return 0

    print(f"[OK] Đã gỡ {len(removed)} luật chặn:")
    for r in removed:
        print(f"  - switch={r['switch']} | match=({r['match']}) | flow_id={r['flow_id']}")
    return 0


def cmd_reset(engine: PolicyEngine, args: argparse.Namespace) -> int:
    summary = engine.reset_all()
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(
        f"[OK] Đã xóa toàn bộ luật của app "
        f"(block: {summary['removed_blocks']}, policy: {summary['removed_policies']}). "
        "Mạng trở về chuyển tiếp mặc định (fwd)."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sdnctl",
        description="Công cụ CLI điều khiển ONOS SDN (Chặn luồng & Định tuyến theo chính sách).",
    )
    parser.add_argument("--onos-url", default=None, help="URL ONOS (mặc định: http://127.0.0.1:8181)")
    parser.add_argument("--onos-user", default=None, help="Tài khoản ONOS (mặc định: onos)")
    parser.add_argument("--onos-pass", default=None, help="Mật khẩu ONOS (mặc định: rocks)")
    parser.add_argument("--json", action="store_true", help="Xuất kết quả dạng JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Xem trạng thái switch, link, host và các luật đang áp")
    p_status.set_defaults(func=cmd_status)

    p_block = sub.add_parser("block", help="Chặn một luồng (Flow DROP, priority=50000)")
    p_block.add_argument("--src", required=True, help="Host/IP nguồn (vd: h2 hoặc 10.0.0.2)")
    p_block.add_argument("--dst", required=True, help="Host/IP đích (vd: h3 hoặc 10.0.0.3)")
    p_block.add_argument("--proto", choices=["icmp", "tcp", "udp"], default=None, help="Giao thức lọc (tuỳ chọn)")
    p_block.add_argument("--dport", type=int, default=None, help="Cổng đích L4 (vd: 80, 5001)")
    p_block.add_argument("--sport", type=int, default=None, help="Cổng nguồn L4 (tuỳ chọn)")
    p_block.add_argument("--switch", default=None, help="Chỉ định switch cài luật (mặc định: switch biên nguồn)")
    p_block.add_argument("--bidirectional", action="store_true", help="Chặn cả 2 chiều (tự đảo sport/dport)")
    p_block.set_defaults(func=cmd_block)

    p_blocks = sub.add_parser("blocks", help="Liệt kê các luật chặn đang hoạt động kèm bộ đếm DROP")
    p_blocks.set_defaults(func=cmd_blocks)

    p_unblock = sub.add_parser("unblock", help="Gỡ luật chặn theo số thứ tự (#), flow_id, hoặc 'all'")
    p_unblock.add_argument("target", help="Số thứ tự trong lệnh 'blocks', flow_id (hoặc tiền tố), hoặc 'all'")
    p_unblock.set_defaults(func=cmd_unblock)

    p_reset = sub.add_parser("reset", help="Xóa toàn bộ luật do app tạo (block + policy)")
    p_reset.set_defaults(func=cmd_reset)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    client = ONOSClient(
        base_url=args.onos_url,
        user=args.onos_user,
        password=args.onos_pass,
    )
    engine = PolicyEngine(client=client)

    try:
        return args.func(engine, args)
    except (ONOSError, ValueError, KeyError) as exc:
        print(f"[LỖI] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
