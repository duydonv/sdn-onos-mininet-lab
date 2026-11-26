# Bảng số liệu đo đạc thực nghiệm — Policy Routing (Mốc 5)

- **Thời điểm đo:** 2026-11-26 04:32:17
- **Topology:** Hình thoi 4 switch (`s1..s4`), 4 host (`h1..h4`), `TCLink`:
  - Nhánh trên (`s1–s2–s4`): `50 Mbps`, `delay 5 ms` mỗi link (access `1 ms`) ⇒ RTT lý thuyết ~24 ms
  - Nhánh dưới (`s1–s3–s4`): `10 Mbps`, `delay 40 ms` mỗi link (access `1 ms`) ⇒ RTT lý thuyết ~164 ms

## 1. So sánh độ trễ & thông lượng trước và sau khi áp dụng Policy Routing

| Luồng kiểm thử | Phân loại chính sách | Trước Policy (`fwd` mặc định) | Sau Policy (`org.sdnlab.policy`, prio `40000`) | Nhánh sau Policy |
|---|---|---:|---:|---|
| `h1 → h3` (ICMP `ping`) | Nhân viên + dịch vụ nhạy trễ | 165.217 ms | **25.1 ms** | Nhánh trên (`s2`) |
| `h1 → h4` (ICMP `ping`) | Nhân viên + dịch vụ nhạy trễ | 165.096 ms | **24.815 ms** | Nhánh trên (`s2`) |
| `h2 → h3` (ICMP `ping`) | Nhóm máy khách (L3) | 164.978 ms | **165.016 ms** | Nhánh dưới (`s3`) |
| `h2 → h4` (ICMP `ping`) | Nhóm máy khách (L3) | 164.587 ms | **165.05 ms** | Nhánh dưới (`s3`) |
| `h1 → h3:80` (HTTP `curl`) | Nhân viên + Web (L4 `TCP 80`) | 332.5 ms | **49.29 ms** | Nhánh trên (`s2`) |
| `h2 → h3:80` (HTTP `curl`) | Nhóm máy khách (L3) | — | **330.23 ms** | Nhánh dưới (`s3`) |
| `h1 → h3:5001` (`iperf3`, 4s) | Tải nặng tách nhánh (L4 `TCP 5001`) | 7.91 Mbps | **7.91 Mbps** | Nhánh dưới (`s3`) |
| `h2 → h4:5001` (`iperf3`, 4s) | Nhóm máy khách (L3) | — | **7.91 Mbps** | Nhánh dưới (`s3`) |

## 2. Bằng chứng bộ đếm gói tin trên 2 switch lõi (`s2` vs `s3` từ ONOS REST API)

| Switch lõi | Vai trò | Số flow Policy | Tổng Packets (Policy) | Tổng Bytes (Policy) | Chi tiết nổi bật |
|---|---|---:|---:|---:|---|
| `s2` (`of:...0002`) | Nhánh trên (nhanh) | 8 | **78** | **7589** | `HTTP :80` chiều đi `25` pkts / chiều về `25` pkts; `ICMP` `28` pkts; `0` lưu lượng `h2`/`:5001` |
| `s3` (`of:...0003`) | Nhánh dưới (chậm) | 8 | **4187** | **6149913** | `Bulk :5001` chiều đi `1949` pkts / chiều về `1781` pkts; nhóm khách `h2`: `457` pkts |

## 3. Kiểm chứng ưu tiên chồng lấn (`DROP 50000` > `Policy 40000` > `fwd 10`)

- Khi bật đồng thời Policy (`40000`) + chặn `h2 → h3` (`50000`) + chặn `h1 → h3:80` (`50000`):
  - `h2 → h3`: **bị chặn 100%** (luật chặn thắng Policy).
  - `h1 → h3:80` (HTTP): **bị chặn/timeout** (luật chặn thắng Policy).
  - `h1 → h3` (ICMP): vẫn thông trên nhánh trên `s2` (**24.983 ms**).
  - `h2 → h4` (ICMP): vẫn thông trên nhánh dưới `s3` (**164.669 ms**).
- Sau `unblock all`: cả `h1 → h3:80` và `h2 → h3` (**164.915 ms**) lập tức hoạt động lại theo đúng nhánh Policy.
