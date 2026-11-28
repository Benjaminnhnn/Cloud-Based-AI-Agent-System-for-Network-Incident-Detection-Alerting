# Kế hoạch hoàn tất giai đoạn 2–5 (sau ngày 28/11/2026)

Giai đoạn 0–1 đã xong và đã commit (`8146d75`, `85811d9`). Mọi việc còn lại cần **người** (nhãn độc lập, các quyết
định, MFA, duyệt trên Telegram) hoặc **hạ tầng AWS đang chạy**. Tài liệu này ghi sẵn lệnh để làm tiếp. Chạy mọi lệnh
từ thư mục gốc repo trên máy Operator (WSL).

## Giai đoạn 2. Việc cần người và quyết định

### 2.1. Gán nhãn độc lập (người thứ hai)

Điều kiện: thư mục lab campaign (419 tập) và bản export A2 phải có trên máy chạy công cụ. Hai thư mục này đang ở máy
`A:/KLTN`, **không có** trên máy WSL này. Chép vào:

- `evaluation/aihs/.artifacts/lab-campaign/` (bằng chứng các tập; công cụ chỉ đọc các file được phép, không lộ đáp án)
- `evaluation/aihs/.artifacts/new-a2-export/` (`audit-records.jsonl`, `manifest.json`)

```bash
# Người gán thứ hai (ví dụ reviewer id "rater2"): 20% mẫu, seed cố định và ghi lại seed
python evaluation/aihs/label_tool.py --campaign campaign-1 --reviewer rater2 --subset-fraction 0.2 --subset-seed 20261128
# Sau khi gán xong
python evaluation/aihs/label_tool.py export-review --reviewer rater2
python evaluation/aihs/label_tool.py agreement --a tien --b rater2      # Cohen's kappa
```

Quy tắc:
- Người thứ hai **không** xem nhãn của `tien`, không xem báo cáo kết quả trước khi gán xong.
- Không sửa nhãn cũ sau khi thấy kappa. Ghi kappa và cách xử lý các tập lệch nhau (ví dụ: người thứ ba phân xử) vào
  `docs/PHAN_CONG_LDA_GBDT.md`.
- Nhãn đã có của `tien` nằm trong `aihs-label-backups.zip` (Downloads), file `tien-labels-20261116-0059-final.jsonl`.
  Chép vào `evaluation/aihs/.artifacts/labels/tien/labels.jsonl` trước khi chạy `agreement`.

### 2.2–2.4. Quyết định của bạn và giảng viên

| # | Câu hỏi | Quyết định (28/11/2026) |
|---|---|---|
| 2.2 | Nhánh không SEV: chạy lần lặp 2–5 hay báo cáo n = 7? | **Báo cáo mô tả n = 7.** Không chạy 4.3 |
| 2.3 | ERPNext | **Hoãn**: chưa đụng tới ERPNext lúc này, giữ nguyên nội dung hiện có |
| 2.4 | Hạ tầng cho giai đoạn 3–4 | **Bật lại MFA rồi mới dựng** (bạn tự làm bước MFA) |
| 2.1 | Dữ liệu lab cho người gán thứ hai | Bạn tự chép vào `evaluation/aihs/.artifacts/` |

## Giai đoạn 3. Dựng lại hạ tầng

Làm theo `docs/BAO_CAO_HUONG_DAN_TRIEN_KHAI.md`, mục 4–14, kèm các điểm riêng dưới đây.

1. **Bật lại MFA** (trust policy của role và `~/.aws/config`), rồi lấy credential theo mục 5. Chỉ bạn làm được bước
   này.
2. Gỡ runner GitHub cũ (Settings → Actions → Runners). Đăng ký lại `moodle-staging` theo mục 14.4.
3. Terraform (mục 7): `plan` → đọc plan → `apply` đúng file plan.
4. Host key (mục 8), Ansible (mục 9), image, Moodle, monitoring và Agent (mục 10–13). Playbook monitoring giờ cài thêm
   `/usr/local/sbin/moodle-fixture-rpo`, timer metric 15 s (bật) và timer sao lưu (**tắt**, chỉ bật trong drill),
   cùng alert `MoodleFixtureDataLoss`. Playbook Safe Executor có thêm forced command `DATA-01`.
5. Kiểm tra riêng cho DATA-01:

```bash
ssh -F terraform/.artifacts/moodle-ssh.config moodle-app-a \
  'systemctl is-active moodle-fixture-rpo-metrics.timer; ! systemctl is-active --quiet moodle-fixture-rpo-backup.timer; \
   grep -c moodle_fixture_rpo_loss_detected /var/lib/node_exporter/textfile_collector/moodle_fixture_rpo.prom'
```

6. Secret CD (mục 14.5, vì IP, DNS của ALB và host key đều đổi), rồi `bash automation/aihs-live-c0.sh preflight` phải
   ra READY.

## Giai đoạn 4. Đợt chạy live

Quy tắc chung: bạn tự duyệt hoặc từ chối trên Telegram; SEC-01 do bạn tự sửa; không build image trên EC2. Sau mỗi lượt,
baseline phải sạch.

### 4.1. DATA-01 (RPO khác 0)

```bash
for since in 60 150 240; do
  MOODLE_SAFE_EXECUTOR_CONFIRM=staging MOODLE_FAULT_CONFIRM=staging \
    python3 automation/moodle-data01-rpo-drill.py --out "terraform/.artifacts/data01-rpo/since-$since" --since-backup "$since"
done
```

Mỗi lượt ghi `result.json` (RPO, số lượt ghi mất, thời gian chờ duyệt), `heartbeat.jsonl` và evidence của drill. Kỳ
vọng theo mô hình offline (chế độ `merge`): RPO xấp xỉ `--since-backup`, không phụ thuộc thời gian chờ duyệt.

### 4.2. AIHS: chạy lại DB-01 và NET-01 ở C3 (bộ ghi nhịp mới, ngữ cảnh `D1-live-amend-1`)

```bash
out=terraform/.artifacts/aihs-live-rerun-$(date -u +%Y%m%d)
seq=200
for scenario in DB-01 NET-01 DB-01 NET-01 DB-01 NET-01; do
  AIHS_LIVE_CONFIRM=staging bash automation/aihs-live-c0.sh run "$scenario" C3 "$seq" "$out"; seq=$((seq + 1))
done
```

Mỗi `run.json` có `rpo.failed_writes`, `rpo.write_unavailable_s`, `rpo.write_unavailable_excl_approval_s` và file
`heartbeat.jsonl`. Báo cáo đây là **mẫu bổ sung sau sửa đổi protocol**, không gộp với 18 lượt chính.

### 4.3. Nhánh không SEV, lần lặp 2–5 (KHÔNG chạy, theo quyết định 2.2; giữ lệnh để tham khảo)

```bash
export MOODLE_SEC01_CONFIRM=rds-security-group
for rep in 2 3 4 5; do for scenario in BIZ-01 BIZ-02 CON-01 DB-01 RES-01 NET-01 SEC-01; do
  python3 automation/thesis-campaign-trial.py --scenario "$scenario" --method ai_agent_unguarded \
    --repetition "$rep" --campaign-id thesis7-20261117-dc79e78 --aws-cost-per-hour <giá theo giờ>
done; done
```

Ghi rõ trong báo cáo: các lần lặp này chạy trên một lần dựng staging khác so với lần lặp 1.

### 4.4. Kết thúc

`MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fault-reset.sh DATA-01`, lưu và băm artifact, rồi gỡ hạ tầng theo
mục 16. Kiểm tra state rỗng và AWS sạch.

## Giai đoạn 5. Tổng hợp và viết

```bash
python evaluation/benchmark/recovery_time_excl_approval.py --out evaluation/benchmark/results/recovery-time-excl-approval.json
python automation/aihs-live-aggregate.py "$out" --json "$out/aggregate.json" --md "$out/aggregate.md"   # mẫu 4.2
python evaluation/benchmark/statistical_analysis.py --require-complete                              # nếu có 4.3
```

Cập nhật `evaluation/benchmark/results/BENCHMARK_REPORT.md`, `docs/BAO_CAO_KICH_BAN_DATA01_RPO.md` (RPO đo thật so
với mô hình), chương 3–4 của luận văn, rồi tải lên Overleaf.
