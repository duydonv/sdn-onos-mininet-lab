#!/usr/bin/env bash
# check_env.sh - Kiểm tra môi trường host & container Mininet/OVS (mô hình Full Docker)
# Cách dùng:   ./scripts/check_env.sh
# Lưu kết quả: ./scripts/check_env.sh | tee docs/env_check.txt
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

PASS=0; FAIL=0
ok()   { printf '  [OK]   %s\n' "$*"; PASS=$((PASS + 1)); }
bad()  { printf '  [FAIL] %s\n' "$*"; FAIL=$((FAIL + 1)); }
note() { printf '  [INFO] %s\n' "$*"; }
hdr()  { printf '\n== %s\n' "$*"; }

hdr "1. Thông tin máy thật (host)"
# shellcheck disable=SC1091
. /etc/os-release
echo "  Thời điểm : $(date '+%F %T')"
echo "  OS        : $PRETTY_NAME, kernel $(uname -r)"
echo "  CPU       : $(lscpu | awk -F: '/Model name/{gsub(/^ +/,"",$2); print $2}') ($(nproc) luồng)"
echo "  RAM       : $(free -h | awk '/Mem/{print $2" tổng, "$7" khả dụng"}')"
echo "  Ổ đĩa     : $(df -h "$HOME" | awk 'NR==2{print $4" trống / "$2}')"

hdr "2. Công cụ trên host"
for c in git docker make curl python3; do
  if command -v "$c" >/dev/null 2>&1; then ok "$c ($(command -v "$c"))"; else bad "thiếu $c"; fi
done
if docker compose version >/dev/null 2>&1; then
  ok "$(docker compose version)"
else
  bad "thiếu docker compose v2 (chạy: sudo ./scripts/install_host.sh)"
fi
if python3 -c 'import requests' 2>/dev/null; then
  ok "python3 requests $(python3 -c 'import requests; print(requests.__version__)')"
else
  bad "thiếu python3-requests"
fi

hdr "3. Docker (không dùng sudo)"
if docker info >/dev/null 2>&1; then
  ok "docker daemon $(docker info --format '{{.ServerVersion}}')"
else
  bad "không kết nối được docker daemon (thử 'newgrp docker' hoặc đăng nhập lại)"
fi
if docker run --rm hello-world 2>&1 | grep -q 'Hello from Docker'; then
  ok "docker run --rm hello-world"
else
  bad "docker run --rm hello-world thất bại"
fi

hdr "4. Module kernel openvswitch & xung đột trên host"
if [[ -d /sys/module/openvswitch ]]; then
  ok "module kernel openvswitch đã nạp trên host"
else
  bad "module kernel openvswitch chưa nạp (chạy: sudo modprobe openvswitch)"
fi
if systemctl is-active --quiet openvswitch-switch 2>/dev/null; then
  bad "dịch vụ openvswitch-switch đang chạy trên host (sẽ xung đột với OVS trong container; chạy: sudo systemctl disable --now openvswitch-switch)"
else
  ok "host không chạy openvswitch-switch (không xung đột datapath)"
fi

ONOS_RUNNING=0
if docker compose ps --status running --services 2>/dev/null | grep -qx onos; then
  ONOS_RUNNING=1
fi

if ss -ltn 2>/dev/null | grep -qE ':6653\b'; then
  if [[ $ONOS_RUNNING -eq 1 ]]; then
    note "cổng 6653 đang được container ONOS (sdn-onos) sử dụng"
  else
    bad "cổng 6653 đang bị tiến trình khác chiếm (ONOS sẽ cần cổng này)"
  fi
else
  ok "cổng 6653 (OpenFlow) đang trống"
fi

hdr "5. Container Mininet (Full Docker)"
if docker compose ps --status running --services 2>/dev/null | grep -qx mininet; then
  ok "container mininet (sdn-mininet) đang chạy"
  if ovs_ver=$(docker compose exec -T mininet ovs-vsctl --version 2>/dev/null | head -1); then
    ok "OVS trong container: $ovs_ver"
  else
    bad "không gọi được ovs-vsctl trong container mininet"
  fi
  if docker compose exec -T mininet ovs-vsctl show >/dev/null 2>&1; then
    ok "ovs-vswitchd / ovsdb-server trong container đang hoạt động"
  else
    bad "OVS daemon trong container chưa sẵn sàng (xem: docker compose logs mininet)"
  fi

  docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
  if [[ $ONOS_RUNNING -eq 1 ]]; then
    note "ONOS đang chạy -> kiểm tra Mininet nối trực tiếp tới ONOS (127.0.0.1:6653)"
    out=$(docker compose exec -T mininet mn --controller remote,ip=127.0.0.1,port=6653 --switch ovs,protocols=OpenFlow13 --test pingall 2>&1)
  else
    out=$(docker compose exec -T mininet mn --test pingall 2>&1)
  fi

  if grep -q 'Results: 0% dropped' <<<"$out"; then
    ok "mn --test pingall (trong container): $(grep 'Results:' <<<"$out" | tr -d '*' | xargs)"
  else
    bad "mn --test pingall thất bại. 20 dòng cuối:"
    tail -20 <<<"$out" | sed 's/^/         /'
  fi
  docker compose exec -T mininet mn -c >/dev/null 2>&1 || true
else
  bad "container mininet chưa chạy (chạy trước: make up-mininet)"
fi

hdr "Tổng kết: $PASS OK, $FAIL FAIL"
if [[ $FAIL -eq 0 ]]; then
  echo "  => KIỂM TRA MÔI TRƯỜNG ĐẠT (SẴN SÀNG CHẠY LAB)"
else
  echo "  => Chưa đạt, xem các dòng [FAIL] ở trên"
fi
exit "$FAIL"
