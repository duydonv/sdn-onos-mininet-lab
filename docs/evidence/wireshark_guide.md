# Hướng dẫn bắt & lọc gói OpenFlow 1.3 bằng Wireshark (Tư liệu báo cáo)

## 1. Cách lấy file bắt gói nhanh (khuyên dùng)

Chạy một lệnh duy nhất (tự bắt trọn chu trình kết nối switch → `ping` → `policy apply` → `block` → `link s1 s2 down/up` trên giao diện `lo`, cổng `6653`):

```bash
make capture-of
```

File kết quả được lưu tại `docs/evidence/openflow_demo.pcap` (tự động bỏ qua trong `.gitignore` để không làm nặng repo Git).

Nếu máy Ubuntu chưa cài Wireshark, cài một lần bằng:
```bash
sudo ./scripts/install_host.sh --with-wireshark
```
*(Đăng xuất/đăng nhập lại hoặc chạy `newgrp wireshark` nếu muốn bắt gói trực tiếp không cần `sudo`.)*

Sau đó mở file capture trong Wireshark:
```bash
wireshark docs/evidence/openflow_demo.pcap &
```

*(Hoặc nếu muốn bắt trực tiếp khi đang demo: mở Wireshark → chọn giao diện **Loopback: lo** → nhập capture filter `tcp port 6653` → Start.)*

---

## 2. Bộ lọc Display Filter cho từng ảnh minh họa báo cáo

| Ảnh cần chụp cho báo cáo | Display Filter trong Wireshark | Nội dung nên mở rộng (Packet Details) để chụp |
|---|---|---|
| **1. Toàn bộ phiên OpenFlow 1.3** | `openflow_v4` | Tổng quan luồng trao đổi giữa `127.0.0.1:<port>` (OVS) và `127.0.0.1:6653` (ONOS) |
| **2. Quá trình bắt tay thiết lập kênh điều khiển** | `openflow_v4.type == 0 \|\| openflow_v4.type == 5 \|\| openflow_v4.type == 6` | `OFPT_HELLO` (version 0x04 = OpenFlow 1.3) & `OFPT_FEATURES_REPLY` (hiện `datapath_id` của `s1..s4`) |
| **3. Gói đi lên Controller (`Packet-In`)** | `openflow_v4.type == 10` | `OFPT_PACKET_IN` kèm nguyên nhân `OFPR_ACTION` (LLDP hoặc gói ICMP đầu tiên gửi lên ONOS) |
| **4. Controller đẩy luật xuống Switch (`Flow-Mod`)** | `openflow_v4.type == 14` | Mở 1 gói **Policy Routing** (`priority: 40000`, `OXM` khớp IPv4/TCP `dport=80` hoặc `sport=80`, `OFPAT_OUTPUT`) và 1 gói **Chặn luồng** (`priority: 50000`, `instructions` rỗng = `DROP`) |
| **5. Switch báo đứt/hồi phục link (`Port-Status`)** | `openflow_v4.type == 12` | `OFPT_PORT_STATUS` (`OFPPR_MODIFY`, cờ `OFPPS_LINK_DOWN` khi `link s1 s2 down`, bỏ cờ khi `up`) |

---

## 3. Gợi ý kiểm tra nhanh bằng dòng lệnh (`tshark`, nếu đã cài)

```bash
tshark -r docs/evidence/openflow_demo.pcap -Y openflow_v4 -T fields \
  -e frame.number -e openflow_v4.type | sort -k2,2 | uniq -c -f1
```
