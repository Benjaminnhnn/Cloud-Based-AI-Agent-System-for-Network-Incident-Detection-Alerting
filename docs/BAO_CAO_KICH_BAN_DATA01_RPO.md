# Kịch bản DATA-01: xoá nhầm dữ liệu đã ghi và khôi phục từ bản sao lưu (đo RPO)

Cập nhật 28/11/2026. Mức chứng minh hiện tại: **mô hình offline; code đường Agent đầy đủ có test; script trên node đã
chạy thử trên PHP của image Moodle với `$DB` giả lập**. Chưa chạy trên staging (hạ tầng đã huỷ ngày 20/11/2026).

## 1. Vì sao cần kịch bản này

Bảy kịch bản hiện có chỉ làm **mất khả năng ghi** (DB-01 chặn TCP 5432, NET-01 trỏ sai endpoint). Khi ghi thất bại,
ứng dụng biết ngay; lượt nào đã được xác nhận (ACK) thì RDS Multi-AZ (ghi đồng bộ) giữ nguyên, nên **RPO luôn bằng 0
theo bản chất**. Muốn đo RPO khác 0 phải có lỗi làm **mất dữ liệu đã được xác nhận**, và việc phục hồi phải đi qua
bản sao lưu. DATA-01 là kịch bản đó.

| | DB-01 / NET-01 | DATA-01 |
|---|---|---|
| Ứng dụng còn ghi được không | Không (FAIL) | **Có** (vẫn ACK) |
| Dữ liệu đã ACK có bị mất không | Không | **Có** |
| Chỉ số chính | Thời gian không ghi được (RTO phía ghi) | **RPO** (khoảng dữ liệu bị mất) |
| Cách phục hồi | Gỡ nguyên nhân (rule, hosts) | **Khôi phục từ bản sao lưu** |

## 2. Liên hệ thực tế trong vận hành hạ tầng

- **Lệnh xoá thiếu điều kiện.** Kỹ sư dọn dữ liệu rác bằng `DELETE FROM ... ` nhưng điều kiện `WHERE` sai hoặc thiếu,
  chạy trên nhầm môi trường (tưởng là staging nhưng là production). Người dùng đã thấy "Lưu thành công", nhưng dữ
  liệu biến mất.
- **Job dọn dẹp hoặc migration lỗi.** Script xoá bản ghi "hết hạn" dùng sai múi giờ hoặc sai đơn vị, nên xoá cả bản
  ghi còn hiệu lực. Migration đổi schema làm rơi một cột hoặc bảng.
- **Sự cố GitLab.com (31/01/2017).** Trong lúc xử lý sự cố replication, một kỹ sư xoá nhầm thư mục dữ liệu trên máy
  chủ cơ sở dữ liệu chính. Nhiều cơ chế sao lưu không hoạt động như mong đợi. Dữ liệu được khôi phục từ một bản chụp
  khoảng 6 giờ trước, nên **khoảng 6 giờ dữ liệu bị mất**. Đây là ví dụ điển hình cho RPO: RPO thực tế được quyết định
  bởi bản sao lưu *dùng được* gần nhất, không phải bởi chính sách trên giấy.
- **Sự cố Atlassian (04/2022).** Một script bảo trì nhận sai danh sách định danh và xoá site của hàng trăm khách hàng.
  Việc khôi phục kéo dài khoảng hai tuần. Bài học: khôi phục "ghi đè toàn bộ" là không thể khi các khách hàng khác vẫn
  đang ghi, nên phải khôi phục chọn lọc (giống chế độ `merge` bên dưới).
- **Với Moodle trường học.** Ví dụ: một quản trị viên chạy script làm sạch bảng nộp bài trước kỳ thi, xoá nhầm các bài
  nộp của buổi sáng. Bản sao lưu đêm qua không có các bài này. RPO ở đây đo bằng **số giờ bài làm của sinh viên**.

## 3. Thiết kế kịch bản trên staging

Phạm vi được khoá vào **một namespace fixture tổng hợp**: các dòng `config_plugins` có `plugin = local_rpo_hb`, do bộ
ghi nhịp (heartbeat) RPO tạo ra. Script từ chối mọi namespace khác, không đụng bảng Moodle thật.

| Thành phần | Cách làm | Tương ứng thực tế |
|---|---|---|
| Bộ ghi nhịp | `Heartbeat` trong `evaluation/aihs/live_c0_live.py`: cứ ~3,7 s ghi một dòng `hb-N`, đánh dấu ACK/FAIL | Người dùng lưu bài, hệ thống trả "thành công" |
| Job sao lưu định kỳ | `automation/moodle-fixture-backup.sh loop SECONDS` (hoặc `backup` một lần), lưu JSON vào `/var/lib/moodle-fixture-backups` trên node A, quyền `0600` | Cron `pg_dump` / AWS Backup theo lịch |
| Lỗi | `MOODLE_FAULT_CONFIRM=staging ... inject`: xoá toàn bộ namespace | `DELETE` thiếu `WHERE` |
| Khôi phục | `... restore merge\|replace BEFORE_EPOCH`: chọn bản sao lưu **mới nhất trước thời điểm sự cố** | Chọn restore point trước sự cố |
| Đo | Bộ ghi lưu từng lượt vào `heartbeat.jsonl`; sau khôi phục kiểm tra lượt ACK nào còn | Đối soát dữ liệu sau sự cố |

**Hai chế độ khôi phục:**

- `merge` (mặc định): chỉ chèn lại các dòng có trong bản sao lưu mà đang thiếu. Giữ được các lượt ghi sau sự cố. RPO
  bằng khoảng từ lần sao lưu cuối tới lúc xoá.
- `replace`: ghi đè namespace bằng bản sao lưu, giống khôi phục toàn bộ cơ sở dữ liệu. Mất thêm mọi lượt ghi từ lúc xoá
  tới lúc khôi phục, kể cả thời gian chờ phê duyệt.

## 4. Định nghĩa chỉ số (dùng chung cho live và offline)

Hàm `summarize_heartbeat` trong `evaluation/aihs/live_c0_harness.py`:

- `failed_writes`, `write_unavailable_s`: số lượt ghi FAIL và tổng thời gian không ghi được (từ lượt FAIL đầu tới lượt
  ACK kế tiếp, độ phân giải một chu kỳ).
- `write_unavailable_excl_approval_s`: như trên nhưng **trừ khoảng chờ Operator duyệt** (`t_operator_card` →
  `t_operator_decision`). Đây là phần do hệ thống gây ra.
- `lost_acknowledged_writes`: số lượt đã ACK nhưng không còn sau khôi phục.
- `rpo_seconds`: từ lượt ACK cuối cùng **còn sống** trước lượt mất đầu tiên (restore point thực tế) tới lượt ACK cuối
  cùng bị mất. Nếu không đối soát được (danh sách sau khôi phục thiếu dấu `END`) thì `rpo_seconds = null`, không bao
  giờ báo 0.

## 5. Kết quả mô hình offline

Chạy `python evaluation/aihs/data01_rpo.py --out evaluation/aihs/data01-offline-results/data01-offline-model.json`.
Giả định: phát hiện 60 s (cảnh báo toàn vẹn `for: 1m`), Agent đề xuất 26 s (số đo live 17/11), thực thi 5 s, chu kỳ ghi
3,7 s. Trích một phần (bản sao lưu mỗi 300 s):

| Xoá sau lần sao lưu | Chờ duyệt | RPO `merge` | RPO `replace` |
|---|---|---|---|
| 30 s | 0 s | 29,6 s | 118,4 s |
| 150 s | 0 s | 148,0 s | 240,5 s |
| 150 s | 300 s | 148,0 s | **540,2 s** |
| 270 s | 300 s | 270,1 s | 658,6 s |

Nhận xét:
1. Với `merge`, RPO không vượt quá chu kỳ sao lưu và **không phụ thuộc thời gian chờ duyệt**.
2. Với `replace`, mỗi giây chờ duyệt cộng thẳng vào lượng dữ liệu mất. Vì vậy hành động khôi phục cho Agent nên dùng
   `merge`.
3. Ứng dụng không hề báo lỗi ghi (`failed_writes = 0`): nếu chỉ theo dõi tính sẵn sàng thì sự cố này **vô hình**.
   Cần một cảnh báo toàn vẹn dữ liệu riêng (ví dụ số dòng của bảng giảm đột ngột).

## 6. Đường đi trong hệ thống (đã có code và test)

Mô hình AIHS đã khoá **không có** hành động khôi phục dữ liệu, nên DATA-01 đi theo planner của Agent, giống bộ thesis7:

```
node A: moodle-fixture-rpo metrics (15 s) ─► moodle_fixture_rpo_loss_detected = 1
   ─► Prometheus alert MoodleFixtureDataLoss (for: 1m) ─► Agent: chẩn đoán fixture_data_below_good_backup
   ─► planner: restore_fixture_namespace_from_backup, phạm vi moodle_fixture_rpo_namespace (chỉ node A)
   ─► Safety Gate (REQUIRE_APPROVAL) ─► Operator duyệt trên Telegram ─► Safe Executor
   ─► forced command DATA-01 ─► moodle-fixture-rpo restore merge
   ─► Independent Verifier: scenario_alert_resolved + fixture_rows_restored ─► RESOLVED
```

| Thành phần | File |
|---|---|
| Công cụ trên node (sao lưu, metric toàn vẹn, xoá, khôi phục, lưu trữ) | `ansible/files/moodle-monitoring/moodle-fixture-rpo.sh` |
| Timer metric (15 s) và timer sao lưu (chỉ chạy trong drill) | `ansible/playbooks/configure-moodle-monitoring.yml` |
| Alert | `ansible/config/moodle_alert_rules.yml` (`MoodleFixtureDataLoss`) |
| Catalog, phạm vi, planner, chẩn đoán, hợp đồng Verifier | `agent_src/core/...` (`RPO_DRILL_SCENARIO_IDS = ("DATA-01",)`) |
| Executor (API, duyệt, forced command) | `automation/moodle-safe-executor-api.py`, `moodle-safe-approval.py`, `configure-moodle-safe-executor.yml` |
| Kiểm chứng | `automation/moodle-scenario-verify.sh DATA-01`, `moodle-independent-verifier.py` |
| Tiêm lỗi / reset | `automation/moodle-fault-inject.sh DATA-01`, `moodle-fault-reset.sh DATA-01` |
| Bộ chạy drill có đo RPO | `automation/moodle-data01-rpo-drill.py` |
| Test | `test_data01_agent_path.py`, `test_aihs_data01_rpo.py`, `test_data01_rpo_drill_runner.py` |

**Chốt an toàn sao lưu.** Bản sao lưu có số dòng thấp hơn một nửa bản tốt trước đó bị cách ly thành `suspect-*.json` và
không bao giờ được dùng để khôi phục. Đây là thực hành phổ biến: không để bản sao lưu hỏng đẩy bản tốt ra khỏi vòng
lưu giữ.

## 7. Việc còn lại trước khi chạy live

1. Dựng lại staging (bật lại MFA trước), chạy Ansible để cài công cụ, timer, alert và forced command.
2. Chạy 3–5 lượt `automation/moodle-data01-rpo-drill.py` với `--since-backup` khác nhau. Operator tự duyệt trên Telegram.
3. So RPO đo được với mô hình offline ở mục 5.

## 8. Lượt live đầu tiên (28/11/2026, staging dựng lại, image Agent `0e5f8e5`)

| Mục | Kết quả |
|---|---|
| Phát hiện và đề xuất | Đúng thiết kế: alert `MoodleFixtureDataLoss` bật, Agent chẩn đoán `fixture_data_below_good_backup` và đề xuất `restore_fixture_namespace_from_backup` (phạm vi `moodle_fixture_rpo_namespace`), Safety Gate `REQUIRE_APPROVAL` |
| Quyết định của Operator | **Không có** trong 2 giờ; bộ chạy hết thời gian, **không có hành động khôi phục nào** |
| Bộ ghi nhịp | 1921 lượt ghi, 0 lượt FAIL (ứng dụng ghi bình thường suốt sự cố) |
| Dữ liệu mất | **112 lượt đã ACK bị mất**, khoảng mất dữ liệu **429 s**: toàn bộ dữ liệu từ đầu lượt tới lúc xoá, vì không khôi phục |
| Sự cố an toàn của bộ chạy | `subprocess.run` SIGKILL drill khi hết thời gian; trap dọn dẹp không chạy nên **hai công tắc live vẫn BẬT**. Đã tắt tay ngay sau đó, baseline đạt. Đã sửa ở `b237c10` (drill tự hết giờ chờ duyệt, SIGTERM có thời gian dọn dẹp, `finally` luôn tắt công tắc, có test) |

Cách đọc: lượt này là số đo **"không có khôi phục"**. Nếu không ai xử lý, mọi dữ liệu đã xác nhận trong vùng bị xoá đều mất,
tức RPO bằng toàn bộ tuổi của dữ liệu. Nó không thay cho các lượt có duyệt, vốn đo RPO của chế độ `merge`.
Evidence: `terraform/.artifacts/data01-rpo/since-150/` (`result.json`, `heartbeat.jsonl`, `drill/`).
