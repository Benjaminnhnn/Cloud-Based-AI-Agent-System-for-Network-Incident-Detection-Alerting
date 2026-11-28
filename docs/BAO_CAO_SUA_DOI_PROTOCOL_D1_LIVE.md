# Sửa đổi protocol D1 cho lượt chạy live: `D1-live-amend-1` (28/11/2026)

## Phạm vi

- **Áp dụng:** các lượt AIHS **live** chạy sau ngày 28/11/2026 (`evaluation/aihs/live_c0_harness.py`, hàm
  `derive_live_context`). Mỗi bản ghi ghi rõ `derived_context.context_protocol = "D1-live-amend-1"`.
- **Không áp dụng:** protocol offline đã khoá (`score_c0_c3_offline.py`, `c0-c3-offline-v1`). File đó **không bị sửa**,
  nên kết quả offline giữ nguyên giá trị.
- **Kết quả live 17/11/2026** (18 lượt chính, 4 lượt bổ sung) vẫn được báo cáo đúng như đã chạy. Bản sửa đổi chỉ được
  dùng để phân tích lại lỗi và cho các lượt chạy về sau.

## Vấn đề quan sát được

Trong ba lượt NET-01 của mẫu chính (seq 4, 11, 14), lỗi tiêm vào là trỏ endpoint RDS về `127.0.0.1` trong container
web. Probe TCP tới RDS của node cũng đi qua tên này, nên cũng thất bại và alert `MoodleNodeRdsTcpFailed` bật. D1 coi
alert đó là nguyên nhân chính của **DB-01**. Hậu quả: ở seq 11, mô hình đề xuất **đúng** hành động
`recreate_moodle_web_from_reviewed_compose`, nhưng bị chặn với lý do `scope_mismatch`. NET-01 có 0/3 lượt được thực
thi.

Bằng chứng tách hai kịch bản đã có sẵn trong snapshot trước khi ra quyết định:

| Lượt | Alert | `dns_success` (a, b) | `dns_matches_expected` (a, b) | Kịch bản thật |
|---|---|---|---|---|
| seq 0, 10, 12, 100, 102 | RdsTcpFailed + PublicProbeFailed | 1, 1 | **1, 1** | DB-01 |
| seq 4, 11, 14 | RdsTcpFailed + PublicProbeFailed | 1, 1 | **0, 0** | NET-01 |

## Quy tắc sửa đổi

Quy tắc là hàm thuần của features trước quyết định, không dùng nhãn. Nó chỉ tác động khi D1 trả về DB-01:

1. Mọi node đều phân giải được tên (`dns_success = 1`) nhưng ra địa chỉ không đúng (`dns_matches_expected = 0`): đổi
   thành **NET-01**, vì lỗi TCP chỉ là hệ quả.
2. Chỉ một số node lệch DNS: trả về **mơ hồ {DB-01, NET-01}**, tức fail closed, không thực thi.
3. Thiếu metric DNS ở bất kỳ node nào, hoặc tên không phân giải được: **giữ nguyên D1**.

Sửa đổi chỉ có thể thu hẹp hoặc fail closed. Nó không bao giờ mở thêm quyền thực thi cho một kịch bản khác.

## Kiểm chứng

- Replay trên features thật của 22 lượt live: đúng 3 lượt đổi (seq 4, 11, 14: DB-01 → NET-01), 19 lượt giữ nguyên.
- Test trong `agent_src/tests/test_aihs_live_c0_harness.py`: giữ DB-01 khi DNS đúng; đổi thành NET-01 khi DNS lệch ở
  mọi node; fail closed khi lệch một phần; không đổi khi thiếu metric; không ảnh hưởng các kịch bản khác; tái hiện lượt
  seq 11.
- Planner của Agent đã triển khai và bộ mô phỏng dùng cùng hàm, nên đối chiếu ở bước handoff vẫn nhất quán.

## Giới hạn

- Seq 4 và 14: mô hình tự đề xuất `call_human`. Sửa đổi không làm thay đổi hai lượt này. Chỉ seq 11 lẽ ra được đi tiếp
  tới bước duyệt.
- Chưa kiểm trên tập dữ liệu lab 419 tập (lưu ở máy khác). Cần chạy lại replay trên tập này trước khi dùng sửa đổi cho
  phân tích offline.
