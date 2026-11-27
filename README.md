# SDN Lab: ONOS 2.7.0 + Mininet (Policy Routing, Flow Blocking & Failover)

Môi trường thực nghiệm **Software-Defined Networking (SDN)** sử dụng bộ điều khiển **ONOS 2.7.0**, giao thức **OpenFlow 1.3**, và **Mininet / Open vSwitch** đóng gói hoàn toàn bằng Docker Compose.

Dự án triển khai ứng dụng điều khiển Northbound bằng Python (gồm cả **CLI** và **Web Dashboard** trực quan) thực hiện 3 kịch bản cốt lõi trên mạng hình thoi 2 nhánh:
1. **Định tuyến theo chính sách (Policy Routing):** Phân tách đường đi đối xứng 2 chiều kết hợp nhóm người dùng (L3) và loại dịch vụ (L4).
2. **Chặn / gỡ chặn luồng theo yêu cầu (On-demand Flow Blocking):** Lọc chọn lọc theo cặp IP hoặc giao thức/cổng dịch vụ ngay tại switch biên.
3. **Tự chuyển dự phòng khi đứt liên kết (Automated Failover & Failback):** Giám sát liên kết lõi và tự động chuyển nhánh theo chiến lược *best-effort make-before-break*.

---

## 1. Kiến trúc & Sơ đồ mạng thực nghiệm

### Sơ đồ Topology hình thoi (4 Switches – 4 Hosts)

```text
                       ┌──── s2 (Nhánh ưu tiên: 50 Mbps, 5ms) ────────┐
  h1 (10.0.0.1) ─p1─┐  │                                              │  ┌─p1─ h3 (10.0.0.3: HTTP:80, iperf3:5001)
                    ├─ s1 (p3↔s2:p1, p4↔s3:p1)      (p3↔s2:p2, p4↔s3:p2) s4 ─┤
  h2 (10.0.0.2) ─p2─┘  │                                              │  └─p2─ h4 (10.0.0.4: iperf3:5001)
                       └──── s3 (Nhánh phụ / dự phòng: 10 Mbps, 40ms) ┘
```

| Thành phần | Định danh cố định | Cấu hình cổng / Dịch vụ nền |
|---|---|---|
| `s1` | `of:0000000000000001` | Switch biên trái: `p1→h1`, `p2→h2`, `p3→s2`, `p4→s3` |
| `s2` | `of:0000000000000002` | Switch lõi nhánh ưu tiên (`p1→s1`, `p2→s4`) — `TCLink(bw=50, delay='5ms')` ⇒ **RTT ~24 ms** |
| `s3` | `of:0000000000000003` | Switch lõi nhánh phụ / dự phòng (`p1→s1`, `p2→s4`) — `TCLink(bw=10, delay='40ms')` ⇒ **RTT ~164 ms** |
| `s4` | `of:0000000000000004` | Switch biên phải: `p1→h3`, `p2→h4`, `p3→s2`, `p4→s3` |
| `h1` | `10.0.0.1/24` (`00:00:00:00:00:01`) | Máy trạm nhóm nhân viên / ưu tiên (`access link: 100 Mbps, 1ms`) |
| `h2` | `10.0.0.2/24` (`00:00:00:00:00:02`) | Máy trạm nhóm khách (`access link: 100 Mbps, 1ms`) |
| `h3` | `10.0.0.3/24` (`00:00:00:00:00:03`) | Server chính: tự khởi chạy `HTTP :80` & `iperf3 -s -p 5001` |
| `h4` | `10.0.0.4/24` (`00:00:00:00:00:04`) | Server phụ: tự khởi chạy `iperf3 -s -p 5001` |

### Phân tầng mức ưu tiên Flow Rules (OpenFlow 1.3)

Ứng dụng gọi trực tiếp ONOS REST API (`/onos/v1/flows?appId=...`) với 3 tầng `priority` tách biệt rõ ràng:

| Mức `priority` | `appId` trên ONOS | Vai trò & Quy tắc xử lý |
|---:|---|---|
| **`50000`** | `org.sdnlab.block` | **Flow Blocking (`DROP`):** Cài tại switch biên nguồn (hỗ trợ cả 2 chiều), luôn thắng mọi luật định tuyến bên dưới. |
| **`40000`** | `org.sdnlab.policy` | **Policy Routing (48 flows, đối xứng 2 chiều):**<br>• `h1 ↔ h3/h4` (`HTTP TCP 80`, `ICMP`) → đi nhánh ưu tiên **`s2`** (~24 ms)<br>• `h1 ↔ h3/h4` (`iperf3 TCP 5001` tải nặng) → tách sang nhánh phụ **`s3`** (~10 Mbps)<br>• `h2 ↔ h3/h4` (nhóm khách, toàn bộ IPv4) → giới hạn sang nhánh phụ **`s3`** (~164 ms) |
| **`10`** | `org.onosproject.fwd` | **Reactive Forwarding mặc định:** Chuyển tiếp cơ bản của ONOS cho các gói tin không thuộc diện quản lý của Policy/Block. |

---

## 2. Yêu cầu hệ thống & Cài đặt từ đầu (Clean Run)

- **Hệ điều hành:** Máy thật hoặc máy ảo Linux có module kernel `openvswitch`, tối thiểu 4 vCPU & 6 GB RAM trống *(đã kiểm nghiệm thực tế trên Ubuntu 26.04 LTS kernel 7.0; container Mininet đóng gói trên nền Ubuntu 22.04 LTS nên tương thích các bản Ubuntu 22.04 / 24.04 / 26.04 LTS)*.
- **Không cần cài Mininet hay Open vSwitch lên máy thật** — toàn bộ đã được đóng gói trong `docker/mininet/` để giữ sạch môi trường host.

```bash
# Bước 1: Chuẩn bị máy thật một lần (cài Docker/Compose v2 nếu thiếu + nạp module kernel openvswitch)
#         (Thêm cờ --with-wireshark nếu muốn cài sẵn Wireshark/tshark trên host)
sudo ./scripts/install_host.sh

# Bước 2: Build và khởi chạy container ONOS 2.7.0 + Mininet/OVS
make up

# Bước 3: Chờ ONOS khởi động hoàn tất và xác nhận đủ 5 ứng dụng nền đã ACTIVE (~45–90s)
make wait-onos

# Bước 4 (Tuỳ chọn): Kiểm tra nhanh môi trường & kết nối OpenFlow mẫu
make check
make test-onos
```

> **Lưu ý:** Nếu tài khoản Ubuntu của bạn vừa được thêm vào nhóm `docker` lần đầu ở Bước 1, hãy chạy `newgrp docker` (hoặc đăng xuất/đăng nhập lại) trước khi chạy `make up`.

---

## 3. Hướng dẫn chạy Lab & Trình diễn Demo

Mở **2–3 cửa sổ Terminal** song song cùng trình duyệt Web:

### Khởi động Topology & Giao diện điều khiển

- **Terminal 1 — Khởi chạy mạng hình thoi 4S–4H:**
  ```bash
  make topo
  ```
  *(Tự tắt IPv6 chống bão vòng lặp L2, chờ ONOS học đủ 8 liên kết LLDP, bật sẵn dịch vụ `HTTP :80` / `iperf3 :5001` trên `h3, h4` và mở dấu nhắc `mininet>`).*

- **Terminal 2 — Khởi chạy Web Dashboard điều khiển SDN:**
  ```bash
  make ui
  ```
  Sau đó mở 2 tab trình duyệt cạnh nhau:
  - **SDN Control Dashboard:** http://127.0.0.1:5000
  - **ONOS Web GUI:** http://127.0.0.1:8181/onos/ui *(đăng nhập: `onos` / `rocks`)*

- **Terminal 3 — Truy cập trực tiếp vào từng máy trạm (`h1..h4`) từ bên ngoài:**
  ```bash
  make h1    # Mở shell [h1 10.0.0.1]# bên trong namespace mạng của h1 (tương tự: make h2, make h3, make h4)
  ```
  *(Giúp chạy `ping`, `curl`, `iperf3` liên tục trên `h1`/`h2` trong khi cửa sổ `mininet>` ở Terminal 1 vẫn rảnh để gõ lệnh đánh sập/khôi phục liên kết).*

### Trình tự 3 kịch bản Demo gợi ý

1. **Kịch bản 1 — Định tuyến theo chính sách (Policy Routing):**
   - Trước khi bật Policy (`fwd` mặc định): ONOS chỉ chọn đường theo số chặng (cả `s2` và `s3` đều dài 2 hop) mà không xét băng thông/độ trễ hay loại dịch vụ, nên đường đi được chọn tùy ý (có thể qua `s2` ~`24 ms` hoặc rơi vào nhánh chậm `s3` ~`164 ms`, đồng thời không phân tách được nhóm nhân viên `h1` với nhóm khách `h2` hay luồng tải nặng).
   - Trên Web UI (`http://127.0.0.1:5000`), bấm **Áp dụng Policy Routing**:
     - Đường đi được ghim chủ động và đối xứng 2 chiều: `h1 ping -c 4 h3` luôn đạt **~24 ms** (qua nhánh nhanh `s2`), trong khi máy khách `h2 ping -c 4 h3` luôn bị giới hạn ở **~164 ms** (qua nhánh `s3`).
     - Cùng từ `h1`: `h1 curl -w "\nTime: %{time_total}s\n" http://10.0.0.3/` đi nhánh nhanh `s2` (~50 ms), còn tải nặng `h1 iperf3 -c 10.0.0.3 -p 5001 -t 4` tự tách sang nhánh `s3` (~8–10 Mbps) để không gây nghẽn nhánh ưu tiên.
     - Quan sát bộ đếm gói tin trên sơ đồ SVG và bảng Flow Counters (`s2` vs `s3`) tăng tách biệt rõ ràng.

2. **Kịch bản 2 — Chặn & gỡ chặn luồng chọn lọc (Flow Blocking):**
   - Chuyển sang tab **Chặn luồng** trên Web UI:
     - Bấm **Chặn h2 → h3 (L3)**: `h2 ping -c 3 h3` mất 100% gói, nhưng `h1 ping -c 3 h3` và `h2 ping -c 3 h4` vẫn thông bình thường.
     - Bấm **Chặn HTTP h1 → h3:80 (L4)**: `h1 curl --max-time 3 http://10.0.0.3/` bị chặn/timeout, trong khi `h1 ping -c 3 h3` (ICMP) và `iperf3 :5001` vẫn hoạt động.
     - Bấm **Gỡ** (hoặc **Gỡ tất cả**) → các luồng thông trở lại ngay lập tức.

3. **Kịch bản 3 — Đứt liên kết tự chuyển dự phòng (Failover & Failback):**
   - Trên Web UI, giữ **Policy Routing** đang bật và bấm **Bật Failover Watcher**.
   - Ở Terminal 3 (`make h1`), chạy ping liên tục: `ping -i 0.5 10.0.0.3` (đang ổn định ~24 ms qua `s2`).
   - Ở Terminal 1 (`mininet>`), đánh sập nhánh ưu tiên: `link s1 s2 down` → sau khoảng **~0.5–1.5 giây** (chu kỳ poll 1.0s, độ phân giải đo 0.5s/gói), Watcher tự chuyển luồng ưu tiên sang nhánh dự phòng `s3` (RTT tăng lên ~164 ms, sơ đồ báo đỏ `s1-s2 DOWN`).
   - Khôi phục liên kết: `link s1 s2 up` → sau khoảng **~1–2 giây** (bao gồm thời gian LLDP học lại 2 chiều), luồng tự quay về nhánh ưu tiên `s2` (~24 ms).

---

## 4. Điều khiển qua CLI (`app/sdnctl.py`)

Toàn bộ tính năng trên Web UI đều có thể gọi trực tiếp qua CLI (hỗ trợ cờ `--json` cho script tự động):

```bash
python3 app/sdnctl.py status                                         # Xem switch, link, host & số rule đang áp
python3 app/sdnctl.py policy apply                                   # Cài 48 flow Policy Routing (priority=40000)
python3 app/sdnctl.py policy list --switch s2                        # Xem các flow Policy trên switch chỉ định
python3 app/sdnctl.py evidence                                       # Bảng đối chiếu packets/bytes trên s2 vs s3
python3 app/sdnctl.py block --src h2 --dst h3                        # Chặn L3 h2 -> h3 (priority=50000)
python3 app/sdnctl.py block --src h1 --dst h3 --proto tcp --dport 80 # Chặn L4 HTTP h1 -> h3:80
python3 app/sdnctl.py blocks                                         # Liệt kê luật chặn kèm bộ đếm gói DROP
python3 app/sdnctl.py unblock 1                                      # Gỡ luật chặn theo STT (#), flow_id hoặc 'all'
python3 app/sdnctl.py failover check                                 # Kiểm tra sức khỏe 4 cặp link lõi & 2 nhánh
python3 app/sdnctl.py failover watch --interval 1.0                  # Chạy tiến trình tự chuyển dự phòng trên CLI
python3 app/sdnctl.py policy clear                                   # Gỡ Policy Routing, quay về fwd mặc định
python3 app/sdnctl.py reset                                          # Xóa sạch mọi rule của app (block + policy)
```

---

## 5. Kiểm chứng tự động & Bắt gói OpenFlow 1.3

 *(Lưu ý: đóng phiên `make topo` đang mở trước khi chạy các lệnh `make test-*` vì mỗi bài test tự dựng và dọn mạng Mininet riêng).*

```bash
make test-topo      # Kiểm chứng Topology: 4 switch, 8 links, pingall 0% loss, không DUP!, TCLink, HTTP/iperf3
make test-block     # Kiểm chứng Flow Blocking: Chặn & gỡ chặn chọn lọc L3 + L4, xác nhận counter DROP trên OVS
make test-policy    # Kiểm chứng Policy Routing: Đối xứng 2 chiều, ưu tiên 50000 > 40000, bộ đếm s2 vs s3
make test-failover  # Kiểm chứng Failover & Failback: Đứt/hồi phục link tự động, đo thời gian hội tụ
make test-all       # Chạy liên tiếp trọn bộ 4 bài kiểm chứng tự động ở trên
make capture-of     # Bắt gói OpenFlow 1.3 ra docs/evidence/openflow_demo.pcap để mở bằng Wireshark
```

*(Mặc định `make test-policy` và `make test-failover` giữ nguyên các bảng số liệu tham chiếu trong `docs/evidence/*.md`; chạy kèm `SAVE_EVIDENCE=1 make test-all` nếu muốn ghi đè số liệu mới).*

Xem hướng dẫn chi tiết các bộ lọc hiển thị (`openflow_v4`) trên Wireshark trong [docs/evidence/wireshark_guide.md](docs/evidence/wireshark_guide.md).

---

## 6. Cấu trúc thư mục & Luồng mã nguồn

```text
.
├── docker-compose.yml              # Khai báo dịch vụ sdn-onos (2.7.0) & sdn-mininet (privileged, host net)
├── docker/mininet/                 # Dockerfile (Ubuntu 22.04 + Mininet + OVS) & entrypoint khởi tạo OVS
├── topo/
│   └── diamond_topo.py             # Topology hình thoi 4S-4H, cấu hình TCLink, tắt IPv6 & bật HTTP/iperf3
├── app/                            # Kiến trúc điều khiển Northbound 3 tầng (chỉ dùng Python stdlib + requests)
│   ├── topology.py                 # [Dữ liệu chung] Đặc tả switch, host, cổng nối & thông số nhánh s2/s3
│   ├── onos_client.py              # [Tầng 1] HTTP Client giao tiếp ONOS REST API & tạo JSON OpenFlow 1.3
│   ├── policy_engine.py            # [Tầng 2] Nghiệp vụ Block/Unblock, Policy 2 chiều, Evidence & FailoverWatcher
│   ├── sdnctl.py                   # [Tầng 3a] Giao diện dòng lệnh (CLI)
│   ├── web_ui.py                   # [Tầng 3b] Backend Web Dashboard (ThreadingHTTPServer tại 127.0.0.1:5000)
│   └── static/index.html           # Giao diện trực quan SVG topology, KPI s2 vs s3 & bảng điều khiển
├── tests/                          # Bộ kiểm chứng tự động bằng Python (dùng chung helper tests/common.py)
├── scripts/                        # Script chuẩn bị host, chờ ONOS & trình gọi mỏng cho các bài test
├── docs/
│   ├── lab_log.md                  # Nhật ký triển khai, thông số môi trường & phân tích hạn chế kỹ thuật
│   └── evidence/                   # Bảng số liệu thực nghiệm (Policy, Failover) & hướng dẫn lọc Wireshark
└── Makefile                        # Tập hợp toàn bộ lệnh tắt vận hành, truy cập host & kiểm thử
```

---

## 7. Dọn dẹp & Xử lý sự cố thường gặp

- **Dọn veth/bridge Mininet bị kẹt sau khi tắt đột ngột:** `make mn-clean`
- **Tắt toàn bộ container sau khi làm lab xong (giải phóng ~1 GB RAM của ONOS):** `make down`
- **Xem danh sách đầy đủ các lệnh hỗ trợ:** `make help`
- **Xung đột Open vSwitch trên máy thật:** Container `sdn-mininet` dùng `network_mode: host` để chia sẻ module kernel `openvswitch` và cho phép bắt gói trực tiếp trên giao diện `lo`. Không bật dịch vụ `openvswitch-switch` trực tiếp trên máy thật song song với container (`scripts/install_host.sh` đã tự động vô hiệu hóa giúp bạn).
