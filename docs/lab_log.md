# Nhật ký lab (nguyên liệu cho báo cáo: môi trường, các bước, lỗi & hạn chế)

> Ghi ngắn, ghi ngay khi gặp. Mục "Lỗi / hạn chế" là nguyên liệu cho phần **hạn chế** bắt buộc của báo cáo.

## Môi trường (kiểm tra 22/11/2026 — chốt mô hình Full Docker)

| Thành phần | Giá trị |
|---|---|
| Máy thật (host) | ASUS TUF Gaming F16, Intel Core i7-14650HX (24 luồng), 14 GiB RAM, cài Ubuntu trực tiếp (không VM) |
| OS host | Ubuntu 26.04.1 LTS, kernel 7.0.0-44-generic (có module kernel `openvswitch`) |
| Docker | `docker.io` 29.1.3 (có sẵn), `hello-world` OK |
| Docker Compose | `docker-compose-v2` 2.40.3 (cài qua `scripts/install_host.sh`) |
| Controller (Docker) | `onosproject/onos:2.7.0` (`sdn-onos`) |
| Mininet + OVS (Docker) | Image tự build từ `ubuntu:22.04` (`docker/mininet/Dockerfile`), chạy `privileged` + `network_mode: host`, dùng kernel datapath `openvswitch` của host |
| Python (app điều khiển) | Python 3 + `requests` (chạy trên host hoặc trong container) |

## Các bước triển khai

### Mốc 1 (xong 22/11/2026)
1. Chuẩn bị host (cài Compose v2 + nạp module `openvswitch`, không cài Mininet/OVS lên host):
   ```bash
   sudo ./scripts/install_host.sh
   ```
2. Build và khởi chạy container Mininet:
   ```bash
   make up-mininet
   ```
3. Kiểm tra mốc 1 (`docs/env_check.txt` — 16/16 OK, OVS 2.17.12, `mn --test pingall` 0% dropped):
   ```bash
   ./scripts/check_env.sh | tee docs/env_check.txt
   ```

### Mốc 2 (xong 22/11/2026)
1. Khởi chạy ONOS 2.7.0 (`ONOS_APPS=drivers,openflow,gui2,fwd,proxyarp`):
   ```bash
   make up
   ```
2. Chờ ONOS sẵn sàng & kiểm tra kết nối Mininet `tree,depth=2,fanout=2` (OpenFlow 1.3):
   ```bash
   make test-onos
   ```
   - Kết quả: 2 container `healthy`, 5 app `ACTIVE`, GUI `/onos/ui/` & REST docs `/onos/v1/docs/` HTTP 200.
   - ONOS phát hiện đủ 3 switch (`of:0000000000000001..0003`), 4 directed link, 4 host (`10.0.0.1..4`); `pingall` đạt `0% dropped (12/12 received)`.

## Lỗi gặp phải / hạn chế

| Ngày | Hiện tượng | Nguyên nhân | Cách xử lý |
|---|---|---|---|
| 22/11/2026 | Không thể chạy chuẩn Mininet/OVS trên Docker Desktop (Windows/macOS) | OVS cần module kernel Linux `openvswitch` để chuyển mạch ở kernel datapath | Chốt chạy trên Linux (Ubuntu thật/VM), nạp `modprobe openvswitch` trên host |
| 22/11/2026 | Host không được chạy `openvswitch-switch` cùng lúc với OVS trong container (`network_mode: host`) | Hai tiến trình `ovs-vswitchd` tranh nhau cùng kernel datapath `ovs-system` | `install_host.sh` tắt `openvswitch-switch` trên host; chỉ chạy OVS trong container |
| 25/11/2026 | `mn --test pingall` báo lỗi khi ONOS đang chạy | Controller thử nghiệm mặc định của Mininet cũng dùng cổng 6653, trùng với ONOS | `make test-mn` dùng `--controller ovsc,port=6654` |
| 25/11/2026 | ONOS tự bật mỗi lần khởi động máy (khoảng 1 GB RAM); cổng ONOS mở ra mọi interface trong khi vẫn dùng mật khẩu mặc định | `restart: unless-stopped`; publish cổng trên `0.0.0.0` | Bỏ restart policy; chỉ publish cổng trên `127.0.0.1` |
