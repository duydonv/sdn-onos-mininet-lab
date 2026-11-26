#!/usr/bin/env python3
"""
sdnctl.py - CLI điều khiển trung tâm gọi ONOS REST API.

Ví dụ sử dụng (chạy trên máy thật Ubuntu hoặc bên trong container sdn-mininet):
  python3 app/sdnctl.py status
  python3 app/sdnctl.py block --src h2 --dst h3
  python3 app/sdnctl.py block --src h1 --dst h3 --proto tcp --dport 80
  python3 app/sdnctl.py blocks
  python3 app/sdnctl.py unblock 1
  python3 app/sdnctl.py policy apply
  python3 app/sdnctl.py policy list --switch s2
  python3 app/sdnctl.py evidence
  python3 app/sdnctl.py failover check
  python3 app/sdnctl.py failover watch --interval 1.0
  python3 app/sdnctl.py policy clear
  python3 app/sdnctl.py reset
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# Cho phép chạy trực tiếp bằng `python3 app/sdnctl.py` từ bất kỳ thư mục nào
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.onos_client import ONOSClient, ONOSError  # noqa: E402
from app.policy_engine import FailoverWatcher, PolicyEngine  # noqa: E402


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


def cmd_policy_apply(engine: PolicyEngine, args: argparse.Namespace) -> int:
    result = engine.apply_policy(
        fast_branch=args.fast_branch,
        slow_branch=args.slow_branch,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print(
        f"[OK] Đã áp dụng Policy Routing (priority={result['priority']}, "
        f"appId={result['app_id']}): {result['installed_flows']} flow (đủ 2 chiều)."
    )
    if result["removed_obsolete"]:
        print(f"     Đã dọn {result['removed_obsolete']} flow nhánh cũ không còn dùng.")
    for p in result["policies"]:
        svc = f"{p['proto'].upper()}:{p['dport']}" if p["dport"] else p["proto"].upper()
        print(f"  - [{p['group']:<8}] {p['src']} <-> {p['dst']} ({svc:<8}) => nhánh {p['branch']}")
    return 0


def cmd_policy_clear(engine: PolicyEngine, args: argparse.Namespace) -> int:
    removed = engine.clear_policy()
    if args.json:
        print(json.dumps({"removed_policies": removed}, indent=2, ensure_ascii=False))
        return 0

    print(f"[OK] Đã gỡ {removed} flow Policy Routing (org.sdnlab.policy). Mạng quay về fwd mặc định.")
    return 0


def cmd_policy_list(engine: PolicyEngine, args: argparse.Namespace) -> int:
    flows = engine.list_policies(switch=args.switch)
    if args.json:
        print(json.dumps(flows, indent=2, ensure_ascii=False))
        return 0

    if not flows:
        print("Hiện chưa có flow Policy Routing nào (org.sdnlab.policy).")
        return 0

    print(
        f"{'#':<3} {'Switch':<6} {'Prio':<6} {'State':<11} {'Action':<7} "
        f"{'Pkts':>7} {'Bytes':>10}  {'Match'}"
    )
    print("-" * 105)
    for r in flows:
        print(
            f"{r['index']:<3} {r['switch']:<6} {r['priority']:<6} {r['state']:<11} "
            f"{r['action']:<7} {r['packets']:>7} {r['bytes']:>10}  {r['match']}"
        )
    return 0


def cmd_evidence(engine: PolicyEngine, args: argparse.Namespace) -> int:
    data = engine.get_evidence()
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    state_label = "ĐANG BẬT (org.sdnlab.policy)" if data["policy_active"] else "CHƯA BẬT (chỉ có fwd mặc định)"
    print(f"=== BẰNG CHỨNG ĐỊNH TUYẾN TRÊN SWITCH LÕI s2 vs s3 | Policy: {state_label} ===")
    print(f"{'Switch':<8} {'Vai trò':<34} {'Policy Flows':>12} {'Policy Pkts':>12} {'Policy Bytes':>13} {'Fwd Pkts':>10}")
    print("-" * 96)
    for sw_name in ("s2", "s3"):
        b = data["branches"][sw_name]
        print(
            f"{sw_name:<8} {b['role']:<34} {b['policy_flow_count']:>12} "
            f"{b['policy_packets']:>12} {b['policy_bytes']:>13} {b['fwd_packets']:>10}"
        )

    for sw_name in ("s2", "s3"):
        b = data["branches"][sw_name]
        print(f"\n-- Chi tiết flow Policy trên {sw_name} ({b['device_id']}) --")
        if not b["flows"]:
            print("  (chưa có flow org.sdnlab.policy trên switch này)")
            continue
        print(f"  {'Action':<7} {'State':<8} {'Pkts':>8} {'Bytes':>11}  {'Match'}")
        for f in b["flows"]:
            print(f"  {f['action']:<7} {f['state']:<8} {f['packets']:>8} {f['bytes']:>11}  {f['match']}")
    return 0


def cmd_failover_check(engine: PolicyEngine, args: argparse.Namespace) -> int:
    health = engine.get_branch_health()
    if args.json:
        print(json.dumps(health, indent=2, ensure_ascii=False))
        return 0

    links = health["links"]
    branches = health["branches_up"]
    link_str = ", ".join(f"{k}={'UP' if v else 'DOWN'}" for k, v in links.items())
    print(f"Liên kết lõi   : {link_str}")
    print(
        f"Trạng thái nhánh: s2={'UP' if branches['s2'] else 'DOWN'} | "
        f"s3={'UP' if branches['s3'] else 'DOWN'}"
    )
    if health["policy_active"]:
        print(
            f"Policy đang áp : ưu tiên -> {health['current_fast_branch']} | "
            f"thường/bulk -> {health['current_slow_branch']}"
        )
    else:
        print("Policy đang áp : CHƯA BẬT (đang dùng fwd mặc định)")
    return 0


def cmd_failover_watch(engine: PolicyEngine, args: argparse.Namespace) -> int:
    def _printer(event: dict) -> None:
        tag = event["level"].upper()
        print(f"[{event['time']}] [{tag:<5}] [{event['mode']:<14}] {event['message']}", flush=True)

    watcher = FailoverWatcher(engine, interval=args.interval, on_event=_printer)
    print(
        f"Đang chạy Failover Watcher (chu kỳ {args.interval:.1f}s). "
        "Thử `link s1 s2 down` / `link s1 s2 up` trong Mininet. Nhấn Ctrl+C để dừng.",
        flush=True,
    )
    watcher.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nĐang dừng Failover Watcher...", flush=True)
        watcher.stop()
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

    p_policy = sub.add_parser("policy", help="Quản lý định tuyến theo chính sách (Flow Rules, priority=40000)")
    policy_sub = p_policy.add_subparsers(dest="policy_action", required=True)

    p_pol_apply = policy_sub.add_parser("apply", help="Áp dụng bộ chính sách định tuyến (2 chiều đi/về)")
    p_pol_apply.add_argument("--fast-branch", choices=["s2", "s3"], default="s2", help="Nhánh cho nhóm ưu tiên (mặc định: s2)")
    p_pol_apply.add_argument("--slow-branch", choices=["s2", "s3"], default="s3", help="Nhánh cho tải nặng & khách (mặc định: s3)")
    p_pol_apply.set_defaults(func=cmd_policy_apply)

    p_pol_clear = policy_sub.add_parser("clear", help="Gỡ toàn bộ chính sách định tuyến")
    p_pol_clear.set_defaults(func=cmd_policy_clear)

    p_pol_list = policy_sub.add_parser("list", help="Liệt kê các flow Policy Routing đang cài")
    p_pol_list.add_argument("--switch", default=None, help="Lọc theo switch (s1..s4)")
    p_pol_list.set_defaults(func=cmd_policy_list)

    p_evidence = sub.add_parser("evidence", help="In bảng đối chiếu bộ đếm packets/bytes trên s2 vs s3")
    p_evidence.set_defaults(func=cmd_evidence)

    p_failover = sub.add_parser("failover", help="Giám sát link & tự chuyển nhánh dự phòng khi đứt link")
    fo_sub = p_failover.add_subparsers(dest="failover_action", required=True)

    p_fo_check = fo_sub.add_parser("check", help="Kiểm tra nhanh trạng thái 4 cặp link lõi & 2 nhánh")
    p_fo_check.set_defaults(func=cmd_failover_check)

    p_fo_watch = fo_sub.add_parser("watch", help="Chạy vòng lặp giám sát tự chuyển dự phòng (Ctrl+C để dừng)")
    p_fo_watch.add_argument("--interval", type=float, default=1.0, help="Chu kỳ poll ONOS /links tính bằng giây (mặc định: 1.0)")
    p_fo_watch.set_defaults(func=cmd_failover_watch)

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
