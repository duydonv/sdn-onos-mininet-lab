# Bảng số liệu đo đạc thực nghiệm — Tự chuyển dự phòng Failover (Mốc 6)

- **Thời điểm đo:** 2026-11-26 18:15:44
- **Cấu hình:** Policy Routing (`priority=40000`) đang bật + `FailoverWatcher` poll ONOS `GET /onos/v1/links` chu kỳ **1.0 giây**, chiến lược **make-before-break**.
- **Lưu lượng kiểm thử:** `h1 ping -D -i 0.5 10.0.0.3` (2 gói/giây) chạy liên tục xuyên suốt quá trình đánh sập & khôi phục liên kết `s1-s2`.

## Kết quả chuyển mạch thực tế

| Giai đoạn | Trạng thái liên kết | Nhánh định tuyến (`h1 ↔ h3`) | Số gói đo | Avg RTT | Thời gian hội tụ | Ghi chú |
|---|---|---|---:|---:|---:|---|
| 1. Bình thường | `s1-s2 UP`, `s1-s3 UP` | Nhánh trên `s2` | 7 | **25.21 ms** | — | Đúng nhánh ưu tiên |
| 2. Đứt nhánh trên (`link s1 s2 down`) | `s1-s2 DOWN`, `s1-s3 UP` | Dự phòng `s3` | 7 | **164.57 ms** | **0.67 s** | Rớt **1 gói** trong cửa sổ chuyển mạch |
| 3. Hồi phục (`link s1 s2 up`) | `s1-s2 UP`, `s1-s3 UP` | Quay về `s2` | 7 | **24.84 ms** | **1.42 s** | Bao gồm thời gian LLDP học lại link 2 chiều |

## Nhận xét / Hạn chế kỹ thuật cho báo cáo

- Nhờ `FailoverWatcher` chạy ở tầng ứng dụng Northbound (Python + REST polling 1.0s), hệ thống **tự chuyển nhánh dự phòng và tự khôi phục liền mạch mà không cần tắt Policy Routing**.
- **Hạn chế:** Thời gian hội tụ ở mức giây (~0.67s khi đứt link, ~1.42s khi hồi phục do độ trễ chu kỳ polling REST + thời gian LLDP phát hiện lại link). Trong mạng sản xuất yêu cầu hội tụ mức mili-giây (< 50 ms), cần triển khai ứng dụng native Java lắng nghe `LinkEvent` trực tiếp trong ONOS hoặc dùng bảng nhóm OpenFlow `FAST_FAILOVER` (`Group Table`).
