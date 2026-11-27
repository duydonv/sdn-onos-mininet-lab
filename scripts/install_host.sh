#!/usr/bin/env bash
# install_host.sh - Chuẩn bị máy thật Ubuntu cho lab SDN chạy Full Docker (ONOS + Mininet đều trong Docker)
# Đã kiểm tra trên: Ubuntu 26.04 LTS (kernel 7.0). Tương thích Ubuntu 22.04 / 24.04 (cả docker.io và docker-ce).
# KHÔNG cài Mininet hay openvswitch-switch lên máy thật (đã đóng gói trong docker/mininet/).
# Cách dùng:   sudo ./scripts/install_host.sh [--with-wireshark]
# Chạy lại nhiều lần không sao (idempotent).
set -euo pipefail

WITH_WIRESHARK=0
for arg in "$@"; do
  case "$arg" in
    --with-wireshark) WITH_WIRESHARK=1 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "Tham số không hợp lệ: $arg" >&2; exit 2 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "Cần quyền root. Chạy lại: sudo $0 $*" >&2
  exit 1
fi
REAL_USER="${SUDO_USER:-root}"
export DEBIAN_FRONTEND=noninteractive

log() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

log "Cập nhật danh sách gói apt"
apt-get update

# 1. Công cụ nền trên host (KHÔNG cài mininet / openvswitch-switch trên host)
BASE_PKGS=(git curl jq make python3 python3-requests ca-certificates)

if [[ $WITH_WIRESHARK -eq 1 ]]; then
  echo "wireshark-common wireshark-common/install-setuid boolean true" | debconf-set-selections
  BASE_PKGS+=(wireshark tshark)
fi

log "Cài công cụ nền trên host: ${BASE_PKGS[*]}"
apt-get install -y "${BASE_PKGS[@]}"

# 2. Docker: giữ nguyên nếu máy đã cài (tránh cài đè docker.io làm gỡ mất docker-ce)
if command -v docker >/dev/null 2>&1; then
  log "Docker đã có sẵn: $(docker --version) -> giữ nguyên"
else
  log "Cài Docker (docker.io)"
  apt-get install -y docker.io
fi

# 3. Docker Compose v2: chọn gói khớp với bản Docker đang có
if docker compose version >/dev/null 2>&1; then
  log "Docker Compose đã có sẵn: $(docker compose version) -> giữ nguyên"
elif dpkg -s docker-ce >/dev/null 2>&1; then
  log "Máy đang dùng docker-ce -> cài docker-compose-plugin"
  apt-get install -y docker-compose-plugin
else
  log "Cài docker-compose-v2"
  apt-get install -y docker-compose-v2
fi

log "Bật dịch vụ Docker"
systemctl enable --now docker

# 4. Nạp module kernel openvswitch trên host (bắt buộc để container Mininet dùng kernel datapath)
log "Nạp module kernel openvswitch và cấu hình tự nạp khi khởi động"
if ! modprobe openvswitch; then
  echo "[LỖI] Không nạp được module kernel 'openvswitch'." >&2
  echo "      Kiểm tra gói kernel: sudo apt-get install linux-modules-extra-\$(uname -r)" >&2
  exit 1
fi
echo openvswitch > /etc/modules-load.d/openvswitch.conf

# 5. Đảm bảo máy thật KHÔNG chạy dịch vụ openvswitch-switch (tránh xung đột datapath với OVS trong container)
if systemctl is-active --quiet openvswitch-switch 2>/dev/null; then
  log "Phát hiện openvswitch-switch đang chạy trên host -> tắt để tránh xung đột với container Mininet"
  systemctl disable --now openvswitch-switch
fi
if systemctl is-active --quiet openvswitch-testcontroller 2>/dev/null; then
  log "Phát hiện openvswitch-testcontroller đang chạy trên host -> tắt để nhường cổng 6653 cho ONOS"
  systemctl disable --now openvswitch-testcontroller
fi

# 6. Phân quyền nhóm cho user thường
if [[ "$REAL_USER" != "root" ]]; then
  if ! id -nG "$REAL_USER" | tr ' ' '\n' | grep -qx docker; then
    log "Thêm user '$REAL_USER' vào nhóm docker"
    usermod -aG docker "$REAL_USER"
  fi
  if [[ $WITH_WIRESHARK -eq 1 ]] && getent group wireshark >/dev/null; then
    log "Thêm user '$REAL_USER' vào nhóm wireshark"
    usermod -aG wireshark "$REAL_USER"
  fi
fi

log "Phiên bản trên host"
echo "  docker      : $(docker --version)"
echo "  compose     : $(docker compose version 2>/dev/null || echo 'KHÔNG CÓ')"
echo "  openvswitch : $(lsmod | grep -q '^openvswitch' && echo 'module kernel đã nạp' || echo 'CHƯA NẠP')"
echo "  python3     : $(python3 --version)"

cat <<'EOF'

Xong phần chuẩn bị máy thật. Các bước tiếp theo để khởi chạy lab:
  1. Dựng ONOS + Mininet:     make up && make wait-onos
  2. Kiểm tra môi trường:     make check
  3. Chạy mạng hình thoi:     make topo
(Nếu vừa được thêm vào nhóm docker/wireshark lần đầu: đăng xuất rồi đăng nhập lại, hoặc chạy 'newgrp docker'.)
EOF
