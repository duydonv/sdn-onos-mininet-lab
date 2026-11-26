#!/usr/bin/env bash
# entrypoint.sh - Khởi động Open vSwitch bên trong container Mininet và dọn dẹp khi tắt
set -euo pipefail

# 1. Kiểm tra module kernel openvswitch đã được nạp trên máy thật (host)
if [[ ! -d /sys/module/openvswitch ]]; then
  echo "[LỖI] Module kernel 'openvswitch' chưa được nạp trên máy thật." >&2
  echo "      Chạy lệnh sau trên máy Ubuntu rồi khởi động lại container:" >&2
  echo "        sudo modprobe openvswitch" >&2
  echo "      (hoặc chạy: sudo ./scripts/install_host.sh)" >&2
  exit 1
fi

# 2. Khởi tạo DB và chạy ovsdb-server + ovs-vswitchd (container không dùng systemd)
mkdir -p /var/run/openvswitch /etc/openvswitch /var/log/openvswitch

if [[ ! -f /etc/openvswitch/conf.db ]]; then
  ovsdb-tool create /etc/openvswitch/conf.db /usr/share/openvswitch/vswitch.ovsschema
fi

# Xóa socket/pid cũ nếu lần trước container dừng đột ngột
rm -f /var/run/openvswitch/db.sock /var/run/openvswitch/*.pid /var/run/openvswitch/*.ctl

ovsdb-server \
  --remote=punix:/var/run/openvswitch/db.sock \
  --remote=db:Open_vSwitch,Open_vSwitch,manager_options \
  --pidfile --detach \
  --log-file=/var/log/openvswitch/ovsdb-server.log

ovs-vsctl --no-wait init

ovs-vswitchd \
  --pidfile --detach \
  --log-file=/var/log/openvswitch/ovs-vswitchd.log

# Xác nhận OVS đã sẵn sàng
ovs-vsctl --timeout=5 show >/dev/null

# Dọn bridge/veth sót lại trên host nếu lần trước container bị kill đột ngột
mn -c >/dev/null 2>&1 || true

# 3. Bắt tín hiệu dừng để dọn bridge/veth Mininet trước khi thoát (tránh để rác trên host)
cleanup() {
  echo "[entrypoint] Đang dọn Mininet và dừng Open vSwitch..."
  mn -c >/dev/null 2>&1 || true
  ovs-appctl -t ovs-vswitchd exit >/dev/null 2>&1 || true
  ovs-appctl -t ovsdb-server exit >/dev/null 2>&1 || true
}
trap cleanup TERM INT

echo "[entrypoint] Open vSwitch sẵn sàng ($(ovs-vsctl --version | head -1))."

# Chạy tiến trình giữ container sống để có thể nhận SIGTERM từ trap
"$@" &
CHILD_PID=$!
wait "$CHILD_PID"
