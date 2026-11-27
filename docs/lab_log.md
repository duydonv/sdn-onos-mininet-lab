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

## Các hạng mục triển khai & kiểm chứng

### 1. Môi trường host & Container Mininet/OVS (22/11/2026)
1. Chuẩn bị host (cài Compose v2 + nạp module `openvswitch`, không cài Mininet/OVS lên host):
   ```bash
   sudo ./scripts/install_host.sh
   ```
2. Build và khởi chạy container Mininet:
   ```bash
   make up-mininet
   ```
3. Kiểm tra môi trường (16/16 tiêu chí OK, OVS 2.17.12, `mn --test pingall` 0% dropped; thông số máy lưu ở bảng đầu file):
   ```bash
   ./scripts/check_env.sh
   ```

### 2. Bộ điều khiển ONOS 2.7.0 & Kết nối OpenFlow 1.3 (22/11/2026)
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

### 3. Topology hình thoi 4S–4H & TCLink (26/11/2026)
1. Triển khai topology hình thoi 4 switch – 4 host trong `topo/diamond_topo.py` (OpenFlow 1.3, cố định DPID/MAC/IP/số cổng, tắt IPv6 trên host & interface switch, chờ đủ 8 directed links `ACTIVE`, tự bật `HTTP :80` trên `h3` và `iperf3 :5001` trên `h3`, `h4`):
   - `s1` (`of:...0001`): `p1→h1 (10.0.0.1)`, `p2→h2 (10.0.0.2)`, `p3→s2`, `p4→s3`
   - `s2` (`of:...0002`): `p1→s1`, `p2→s4` — nhánh trên `TCLink(bw=50, delay='5ms')`
   - `s3` (`of:...0003`): `p1→s1`, `p2→s4` — nhánh dưới `TCLink(bw=10, delay='40ms')`
   - `s4` (`of:...0004`): `p1→h3 (10.0.0.3)`, `p2→h4 (10.0.0.4)`, `p3→s2`, `p4→s3`
   - Link truy cập (`h1/h2-s1`, `h3/h4-s4`): `TCLink(bw=100, delay='1ms')`; có cờ `--no-tc` dự phòng.
2. Kiểm chứng tự động toàn bộ tiêu chí topology:
   ```bash
   make test-topo
   ```
   - Kết quả: ONOS phát hiện đủ 4/4 switch, 8/8 directed links khớp đúng sơ đồ cổng, 4/4 host khớp đúng switch & cổng gắn (`s1:p1,p2`, `s4:p1,p2`); IPv6 đã tắt trên toàn bộ `h1..h4` và `s1..s4`.
   - `pingall` đạt `0% dropped (12/12 received)`; `h1 ping -c 5 h3` đạt `0% packet loss`, **không có `DUP!`**, `avg RTT = 164.204 ms` (trong lần chạy này `fwd` chọn nhánh `s3`).
   - `TCLink` áp dụng đúng `htb + netem` (`delay 5ms` trên `s1-eth3`, `delay 40ms` trên `s1-eth4`).
   - Dịch vụ nền OK: `h1 curl http://10.0.0.3/` trả về `SDN Lab Web Server - h3 (10.0.0.3)`; `iperf3` (`h1→h3:5001` và `h2→h4:5001`, 3s) đạt `7.39 Mbits/sec` (khi đi qua nhánh `s3` 10 Mbps).

### 4. ONOS REST Client, CLI & Chặn luồng L3/L4 (26/11/2026)
1. Xây dựng kiến trúc lõi + CLI điều khiển ONOS REST API:
   - `app/onos_client.py`: giao tiếp `/onos/v1/{devices,links,hosts,flows}`, truyền `appId` qua query string (`?appId=org.sdnlab.block`), tạo selector/treatment OpenFlow 1.3.
   - `app/policy_engine.py`: giải tên host (`h1..h4` ↔ IPv4), tự tìm switch biên nguồn từ ONOS `/hosts` (fallback theo sơ đồ cố định), cài/gỡ luật `DROP` (`priority=50000`, hỗ trợ cả chặn 2 chiều đảo `TCP_DST`/`TCP_SRC`).
   - `app/sdnctl.py`: CLI điều khiển tập trung (`status`, `block`, `blocks`, `unblock <#|flow_id|all>`, `reset`, hỗ trợ `--json`).
2. Kiểm chứng tự động Chặn & gỡ chặn luồng (`scripts/test_blocking.sh`):
   ```bash
   make test-block
   ```
   - **Kịch bản L3 (`block --src h2 --dst h3`):** cài flow `DROP` trên `s1` (`priority=50000`, `appId=org.sdnlab.block`); `h2→h3` mất 100% gói (`n_packets=3` trên OVS `s1`), `h1→h3` và `h2→h4` vẫn thông; `unblock 1` khôi phục `h2→h3` thông ngay.
   - **Kịch bản L4 (`block --src h1 --dst h3 --proto tcp --dport 80`):** cài flow `DROP` khớp `tp_dst=80` trên `s1`; `h1 curl http://10.0.0.3/` bị chặn/timeout (`n_packets=3` trên OVS `s1`), trong khi `h1 ping h3` (ICMP) và `h1 iperf3 -c 10.0.0.3 -p 5001` (TCP cổng khác) vẫn thông; `unblock all` khôi phục `curl` OK ngay.

### 5. Định tuyến theo chính sách đối xứng 2 chiều (26/11/2026)
1. Mở rộng `app/policy_engine.py` & `app/sdnctl.py` cho Định tuyến theo chính sách (`priority=40000`, `?appId=org.sdnlab.policy`, chiến lược make-before-break cài đủ 48 flow cho 2 chiều đi/về với đảo `TCP_DST`/`TCP_SRC`):
   - `policy apply [--fast-branch s2|s3] [--slow-branch s2|s3]`: áp trọn bộ chính sách kết hợp nhóm người dùng (L3) & dịch vụ (L4):
     - `h1 ↔ h3/h4` (`HTTP TCP 80`, `ICMP`) ⇒ nhánh trên `s2` (50 Mbps, 5 ms).
     - `h1 ↔ h3/h4` (`iperf3 TCP 5001`) ⇒ nhánh dưới `s3` (10 Mbps, 40 ms).
     - `h2 ↔ h3/h4` (toàn bộ IPv4 — nhóm khách) ⇒ nhánh dưới `s3`.
   - `policy list [--switch s1..s4]`, `policy clear`, `evidence` (bảng đối chiếu packets/bytes trực tiếp trên `s2` vs `s3`).
2. Kiểm chứng tự động Policy Routing (`scripts/test_policy.sh`):
   ```bash
   make test-policy
   ```
   - **Trước Policy (`fwd` mặc định):** trong lần đo nền này các luồng rơi vào nhánh `s3` — RTT `h1→h3=165.2 ms`, `h1→h4=165.1 ms`, `h2→h3=165.0 ms`, `h2→h4=164.6 ms`; HTTP `h1→h3=332.5 ms`; `iperf3 h1→h3=7.91 Mbps`.
   - **Sau `policy apply` (48/48 flow `ADDED`):**
     - `h1→h3` & `h1→h4` (ICMP): RTT giảm còn **25.1 ms** và **24.8 ms** (đối xứng 2 chiều trên `s2`).
     - HTTP `h1→h3:80` giảm còn **49.29 ms** (trên `s2`), trong khi cùng truy cập `h3:80` nhưng máy khách `h2→h3:80` là **330.23 ms** (trên `s3`).
     - Bulk `h1→h3:5001` (`7.91 Mbps`) & nhóm khách `h2→h3/h4` (`165.0 ms`, `7.91 Mbps`) đi trọn nhánh `s3`.
   - **Bằng chứng `sdnctl.py evidence` (`Fwd Pkts = 0` trên cả `s2`, `s3`):**
     - `s2`: 8 flow Policy, `78 pkts / 7,589 B` (HTTP chiều đi `dport=80: 25 pkts` = chiều về `sport=80: 25 pkts`; ICMP `28 pkts`; không có lưu lượng `h2` hay `:5001`).
     - `s3`: 8 flow Policy, `4,187 pkts / 6.15 MB` (Bulk `:5001` đi `1,949 pkts` / về `1,781 pkts`; nhóm khách `h2`: `457 pkts`).
   - **Chồng lấn ưu tiên (`DROP 50000` > `Policy 40000`):** bật song song chặn `h2→h3` và `h1→h3:80` khi Policy đang chạy ⇒ cả 2 bị chặn 100%, trong khi `h1→h3` (ICMP, `25.0 ms` trên `s2`) và `h2→h4` (`164.7 ms` trên `s3`) vẫn bình thường; `unblock all` khôi phục ngay.
   - Đã xuất bảng số liệu báo cáo tại `docs/evidence/policy_measurements.md`.

### 6. Tự chuyển dự phòng Failover, Web UI & Bắt gói OpenFlow (26/11/2026)
1. **Tự chuyển dự phòng khi đứt liên kết (`FailoverWatcher` trong `app/policy_engine.py` & `sdnctl.py failover check/watch`):**
   - Giám sát sức khỏe 4 cặp link lõi qua `GET /onos/v1/links` (chu kỳ `1.0s`), đọc nhánh thực tế đang áp từ ONOS (`s1`), dùng chiến lược *best-effort make-before-break* tự chuyển luồng ưu tiên sang nhánh dự phòng khi đứt link và tự khôi phục khi link lên lại.
   - Kiểm chứng tự động (`make test-failover`, lưu bảng số liệu tham chiếu tại `docs/evidence/failover_measurements.md`; độ phân giải phép đo `±0.5s` theo chu kỳ `ping -i 0.5`):
     - Trước đứt link (`s2`): 7 gói `h1→h3`, avg RTT **25.21 ms**.
     - Sau `link s1 s2 down`: tự chuyển sang dự phòng `s3` sau **0.67 s** (rớt **1 gói** trong cửa sổ chuyển mạch), avg RTT **164.57 ms**.
     - Sau `link s1 s2 up`: tự khôi phục về `s2` sau **1.42 s** (bao gồm thời gian LLDP học lại 2 chiều), avg RTT **24.84 ms**.
2. **Giao diện Web điều khiển trực quan (`app/web_ui.py` + `app/static/index.html`, chạy qua `make ui`):**
   - Thuần thư viện chuẩn Python (`ThreadingHTTPServer`), bind duy nhất `http://127.0.0.1:5000`, mở song song với ONOS Web GUI (`http://localhost:8181/onos/ui`).
   - Gồm: sơ đồ hình thoi SVG cập nhật trạng thái xanh/đỏ trực tiếp, nút bấm Policy & công tắc Failover Watcher, preset & form Chặn/Gỡ chặn luồng, bảng bằng chứng Flow Counters (`s2` vs `s3`), và Event Log theo thời gian thực. Đã kiểm tra thủ công các endpoint HTTP và thao tác trực tiếp trên trình duyệt.
3. **Bắt gói OpenFlow 1.3 cho Wireshark (`scripts/capture_openflow.sh` / `make capture-of` + `docs/evidence/wireshark_guide.md`):**
   - Chạy `make capture-of` để tự động bắt trên `lo` (`tcp port 6653`), sinh cục bộ file nhị phân `docs/evidence/openflow_demo.pcap` (~200 KB, được `.gitignore` để không đẩy file capture nhị phân lên Git).
   - Xác nhận bằng `tshark` đủ toàn bộ bản tin cần minh họa báo cáo: `8` `OFPT_HELLO`, `4` `OFPT_FEATURES_REPLY`, `118` `OFPT_PACKET_IN`, `14` `OFPT_PORT_STATUS`, `156` `OFPT_FLOW_MOD` (gồm `priority=10`, `40000` Policy, `50000` Block `DROP`).

### 7. Đóng gói & Tài liệu hóa hoàn chỉnh (27/11/2026)
1. **Bổ sung tiện ích vận hành & demo nhanh trong `Makefile`:**
   - Thêm `make h1` / `make h2` / `make h3` / `make h4`: tự dò PID của host Mininet và dùng `mnexec -a` mở thẳng bash tương tác bên trong namespace mạng của từng máy trạm (`[h1 10.0.0.1]# `), phục vụ bắn lưu lượng liên tục từ terminal phụ trong khi cửa sổ `mininet>` rảnh tay điều khiển `link s1 s2 down/up`.
   - Thêm `make test-all`: chạy nối tiếp trọn bộ kiểm chứng tự động (`test-topo`, `test-block`, `test-policy`, `test-failover`).
2. **Hoàn thiện `README.md` chuẩn hướng dẫn lặp lại từ đầu (Clean Run):**
   - Tài liệu hóa đầy đủ kiến trúc 3 tầng `app/`, bảng quy ước cổng/DPID/IP và phân tầng `priority` (`50000 > 40000 > 10`), các bước dựng từ máy sạch, trình tự 3 kịch bản demo trên Web UI + CLI `sdnctl.py`, lệnh kiểm chứng tự động và xử lý sự cố.

## Lỗi gặp phải / hạn chế

| Ngày | Hiện tượng | Nguyên nhân | Cách xử lý |
|---|---|---|---|
| 22/11/2026 | Không thể chạy chuẩn Mininet/OVS trên Docker Desktop (Windows/macOS) | OVS cần module kernel Linux `openvswitch` để chuyển mạch ở kernel datapath | Chốt chạy trên Linux (Ubuntu thật/VM), nạp `modprobe openvswitch` trên host |
| 22/11/2026 | Host không được chạy `openvswitch-switch` cùng lúc với OVS trong container (`network_mode: host`) | Hai tiến trình `ovs-vswitchd` tranh nhau cùng kernel datapath `ovs-system` | `install_host.sh` tắt `openvswitch-switch` trên host; chỉ chạy OVS trong container |
| 25/11/2026 | `mn --test pingall` báo lỗi khi ONOS đang chạy | Controller thử nghiệm mặc định của Mininet cũng dùng cổng 6653, trùng với ONOS | `make test-mn` dùng `--controller ovsc,port=6654` |
| 25/11/2026 | ONOS tự bật mỗi lần khởi động máy (khoảng 1 GB RAM); cổng ONOS mở ra mọi interface trong khi vẫn dùng mật khẩu mặc định | `restart: unless-stopped`; publish cổng trên `0.0.0.0` | Bỏ restart policy; chỉ publish cổng trên `127.0.0.1` |
| 26/11/2026 | Rủi ro bão multicast IPv6 (`33:33:...`) ngắn và nhiễu Wireshark khi bật topo hình thoi có vòng lặp L2 (`s1-s2-s4-s3-s1`) | Interface Linux tự phát multicast IPv6 ngay khi bật, trong khi `org.onosproject.fwd` chưa học xong vòng lặp qua LLDP trong 2–3 giây đầu | Tắt IPv6 (`disable_ipv6=1`) riêng trên host Mininet & interface switch (`s1..s4`, `sX-ethY`), và chờ ONOS nhận đủ 8 directed links `ACTIVE` trước khi phát lưu lượng |
| 26/11/2026 | Dưới `org.onosproject.fwd` mặc định, các luồng có thể rơi ngẫu nhiên vào nhánh chậm `s3` (`164.2 ms`, `7.39 Mbps`) hoặc dùng chung nhánh, bỏ phí nhánh nhanh `s2` (`50 Mbps`, `5 ms`) | `fwd` chỉ chọn đường ngắn nhất theo số chặng (hop count bằng nhau = 2 hop), không xét băng thông/độ trễ hay loại dịch vụ | Hạn chế cố hữu của chuyển tiếp reactive cơ bản — động lực trực tiếp cho ứng dụng Policy Routing |
| 26/11/2026 | Mininet `TCLink` in cảnh báo `Warning: sch_htb: quantum of class 50001 is big` trên các link ≥ 50 Mbps | Mininet mặc định đặt `r2q=10` khi khởi tạo `tc htb`, làm `quantum` vượt ngưỡng khuyến nghị của kernel | Cảnh báo vô hại (băng thông/độ trễ vẫn áp đúng `htb + netem`); giữ cấu hình chuẩn và cung cấp cờ `--no-tc` khi cần chạy gọn |
| 26/11/2026 | Khi đọc lại flow `DROP` từ ONOS 2.7.0 (`GET /onos/v1/flows`), trường `treatment.instructions` trả về `[{"type": "NOACTION"}]` thay vì mảng rỗng `[]` | ONOS tuần tự hóa `emptyTreatment()` thành instruction giả `NOACTION` trong JSON REST | Cập nhật `format_treatment()` trong `app/onos_client.py` ánh xạ cả mảng rỗng lẫn `NOACTION` thành nhãn `DROP` |
| 26/11/2026 | Thời gian hội tụ Failover qua Northbound REST polling đạt mức giây (`0.67s` khi đứt link, `1.42s` khi khôi phục, sai số đo `±0.5s`), rớt 1 gói tin | Chu kỳ poll REST (`1.0s`) cộng độ trễ LLDP phát hiện lại link khi `up` | Chấp nhận được cho demo và dễ triển khai bằng Python; ngoài thực tế cần native Java app bắt `LinkEvent` hoặc OpenFlow `FAST_FAILOVER` Group Table (< 50 ms) |

## Hạn chế của bộ điều khiển ONOS 2.7.0 (quan sát trực tiếp từ thực nghiệm)

> Tư liệu phục vụ mục **"Nêu rõ hạn chế của phần mềm"** và **"So sánh giải pháp"** trong báo cáo:

1. **Chuyển tiếp mặc định (`org.onosproject.fwd`) chỉ dựa trên số chặng (hop count):** Không xét băng thông hay độ trễ của liên kết (`s2` 50 Mbps/5ms và `s3` 10 Mbps/40ms đều được coi như nhau vì cùng 2 hop), đồng thời cài flow theo cơ chế reactive (`idleTimeout=10s`) nên không đảm bảo phân tách dịch vụ L4 hay người dùng L3.
2. **Độ trễ cập nhật thống kê Flow Counters (~5 giây/chu kỳ):** ONOS thu thập `Multipart Flow Stats` từ OVS định kỳ khoảng 5 giây/lần thay vì thời gian thực, khiến REST API `/onos/v1/flows` và giao diện giám sát luôn có độ trễ vài giây so với bộ đếm thực dưới kernel OVS (`ovs-ofctl dump-flows`).
3. **REST API `/onos/v1/flows` không cho gắn `cookie` / `metadata` tùy ý:** ONOS tự sinh `flowId` (và trường `cookie` OpenFlow tương ứng) từ `appId` + hash của selector, không cho ứng dụng Northbound gắn nhãn vai trò riêng vào từng flow; muốn tra cứu ngược vai trò flow phải tách nhiều `appId` hoặc phân tích lại trường `selector`/`treatment`.
4. **Không đảm bảo thứ tự cài đặt nguyên tử giữa nhiều switch trong một batch REST:** Khi gọi `POST /onos/v1/flows` cho 3 switch (`s1`, `s2/s3`, `s4`), ONOS đẩy `OFPT_FLOW_MOD` bất đồng bộ tới từng switch (không có giao thức cam kết 2 pha xuyên switch), nên chiến lược *make-before-break* qua REST chỉ đạt mức *best-effort*.
5. **Hạn chế của ONOS Intent Framework với bài toán ghim nhánh cụ thể:** `PointToPointIntent` / `HostToHostIntent` của ONOS hỗ trợ tự tìm lại đường khi đứt link, nhưng không cho phép ứng dụng REST bên ngoài vừa chỉ định cứng đường đi theo cổng L4 (`HTTP :80` qua `s2`, `iperf3 :5001` qua `s3`) vừa kiểm soát linh hoạt chính sách ưu tiên chồng lấn như Flow Rules trực tiếp.
6. **Phát hiện sự cố liên kết phụ thuộc `PORT_STATUS` hoặc chu kỳ LLDP:** Khi cổng vật lý/veth hạ xuống (`link down`), OVS gửi `OFPT_PORT_STATUS` nên ONOS biết ngay; nhưng nếu lỗi đường truyền ngầm (cổng vẫn `UP` nhưng mất gói 100%, hoặc khi cổng vừa `UP` trở lại), ONOS phải chờ đủ các chu kỳ thăm dò LLDP/BDDP mới cập nhật lại trạng thái liên kết.
7. **Chi phí tài nguyên lớn và khởi động chậm:** Chạy trên nền JVM + Apache Karaf OSGi nên riêng một node ONOS rỗng đã tiêu thụ ~0.9–1.2 GB RAM và mất 45–90 giây khởi động lạnh (nặng hơn đáng kể so với các controller nhẹ bằng Python/C++ trong môi trường lab nhỏ).
8. **Bất đồng nhất nhỏ trong biểu diễn JSON REST & chu kỳ phát triển chậm lại:** Ví dụ hành động `DROP` khi gửi lên là `instructions: []` nhưng khi đọc ra lại trả về `[{"type": "NOACTION"}]`; đồng thời nhánh mã nguồn ONOS 2.7 LTS hiện ít được cập nhật tính năng mới và tài liệu Wiki có nhiều trang cũ.

## Bảng đối chiếu nhanh (tư liệu báo cáo)

| Tiêu chí | Định tuyến truyền thống (OSPF / PBR thủ công) | ONOS `fwd` mặc định (Reactive SDN) | Ứng dụng Policy Routing & Failover (Proactive Northbound SDN) |
|---|---|---|---|
| **Tầm nhìn mạng** | Phân tán trên từng router | Tập trung toàn cục tại ONOS (qua LLDP) | Tập trung toàn cục tại ONOS REST API |
| **Tiêu chí chọn đường** | Theo metric tĩnh (OSPF) hoặc cấu hình ACL/route-map rời rạc trên từng thiết bị | Chỉ xét số hop ngắn nhất (không xét băng thông/độ trễ) | Kết hợp L3 (nhóm host) + L4 (giao thức/cổng dịch vụ) theo chất lượng nhánh |
| **Đảm bảo đối xứng 2 chiều** | Dễ lệch đường chiều về nếu quên cấu hình đồng bộ hai đầu | Phụ thuộc gói đầu tiên từng chiều | Cài đồng bộ cả chiều đi (`TCP_DST`) và chiều về (`TCP_SRC`) từ một điểm |
| **Chặn luồng khẩn cấp** | Phải SSH vào từng thiết bị biên để sửa ACL | Cần cài thêm app ACL riêng | 1 lệnh API/UI cài `DROP` (`priority=50000`) ngay tại switch biên nguồn |
| **Xử lý đứt liên kết** | Hội tụ theo giao thức định tuyến (OSPF hello/dead timer hoặc BFD) | Tự xóa flow hỏng và học lại reactive | Tự phát hiện qua `/onos/v1/links` (~0.7–1.5s); thực tế sản xuất có thể nâng cấp lên OpenFlow `FAST_FAILOVER` Group (< 50 ms) |
