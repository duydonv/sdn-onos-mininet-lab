# SDN Lab: ONOS + Mininet (Policy Routing & Flow Blocking)

Môi trường thực nghiệm SDN sử dụng **ONOS 2.7.0** và **Mininet / Open vSwitch** đóng gói bằng Docker Compose (Đề tài Project giữa kỳ — Mạng thế hệ mới, ĐHBK Hà Nội).

## Yêu cầu hệ thống

- Ubuntu 22.04 / 24.04 / 26.04 LTS (máy thật hoặc máy ảo Linux có module kernel `openvswitch`).
- Không cần cài Mininet hay Open vSwitch lên máy thật (đã đóng gói trong `docker/mininet/`).

## Cài đặt & chạy nhanh

```bash
# 1. Chuẩn bị máy thật (cài Docker Compose v2 nếu thiếu + nạp module kernel openvswitch)
sudo ./scripts/install_host.sh

# 2. Khởi chạy ONOS 2.7.0 + container Mininet
make up

# 3. Kiểm tra ONOS đã sẵn sàng và Mininet kết nối thành công
make test-onos
```

- **ONOS Web GUI:** http://localhost:8181/onos/ui (`onos` / `rocks`)
- **ONOS REST API Docs:** http://localhost:8181/onos/v1/docs/
- **Xem các lệnh hỗ trợ:** `make help`

## Cấu trúc thư mục

```text
.
├── docker-compose.yml        # Dựng ONOS 2.7.0 + container Mininet (OVS)
├── docker/mininet/           # Dockerfile (Ubuntu 22.04) & entrypoint khởi động OVS
├── scripts/                  # Script chuẩn bị host, kiểm tra môi trường & kết nối ONOS
├── topo/                     # Topology Mininet (đang hoàn thiện)
├── app/                      # Ứng dụng điều khiển gọi ONOS REST API (đang hoàn thiện)
├── docs/                     # Nhật ký lab & tư liệu báo cáo
└── Makefile                  # Lệnh tắt dựng/kiểm tra/dọn lab
```
