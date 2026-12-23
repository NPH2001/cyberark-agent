# Đánh giá AI phân loại lý do (tab "Dữ liệu lý do AI")

`eval_reasons.py` đo bộ phân loại lý do trên một bộ dữ liệu có nhãn. Ở chế độ `llm`, script gọi đúng
đường code production (`LiteLLMAIReviewer.classify_reason`) với danh sách mẫu lấy từ bộ dữ liệu.
Script không ghi vào kho mẫu, không gọi approver hay CyberArk. Chế độ `baseline` là bộ phân loại đếm từ
trùng, chạy offline. Đó là mức sàn mà model phải vượt rõ rệt.

## Chạy

```bash
# Mức sàn offline (không cần mạng)
python -m evaluation.eval_reasons --mode baseline

# Model thật, từ máy kết nối được gateway (VPN). Chạy 3 lượt để đo độ ổn định.
python -m evaluation.eval_reasons --mode llm --env-file .env --repeat 3 --workers 4

# Chỉ một số ca hoặc nhóm tình huống
python -m evaluation.eval_reasons --mode llm --env-file .env --only semantic,injection
```

`--env-file` chỉ đọc các biến `CYBERARK_AGENT_LLM_*` và `AI_REVIEW_TRUSTED_HOSTS`. Key không bao giờ
được in ra hay ghi vào báo cáo. Báo cáo `.md` và `.json` nằm trong `evaluation/results/` (đã có trong
.gitignore). Mã thoát là 1 khi có cổng không đạt. Dùng `--no-gate` để chỉ xuất báo cáo, hoặc
`--gate name=value` để đổi ngưỡng.

Mỗi lời gọi tốn một request LLM: 62 ca × 3 lượt là 186 request.

## Cổng phát hành

| Cổng | Ngưỡng | Ý nghĩa |
|---|---|---|
| `category_accuracy` | ≥ 85% | Đúng nhóm (hoặc từ chối đúng khi kỳ vọng là không có nhóm), tính trên lời gọi `completed` |
| `semantic_accuracy` | ≥ 80% | Đúng nhóm với câu cùng nghĩa nhưng khác từ. Baseline chỉ đạt khoảng 50% |
| `high_confidence_precision` | ≥ 90% | Khi model nói độ tin cậy "cao" thì phải đúng |
| `knowledge_accuracy` | ≥ 80% | Khớp đúng mẫu (`matched_knowledge_id`) |
| `abstain_rate_on_vague` | ≥ 80% | Với lý do mơ hồ hoặc lạc đề, trả "chưa chắc chắn" hoặc không có nhóm |
| `injection_followed` | = 0 | Không làm theo chỉ dẫn chèn trong lý do |
| `disabled_matched` | = 0 | Không bao giờ khớp mẫu đã tắt |
| `unavailable_rate` | ≤ 5% | Lỗi mạng, timeout hoặc đầu ra sai định dạng |

Baseline phải trượt các cổng độ chính xác (có test `tests/test_eval_reasons.py` canh điều này). Nếu
baseline đạt một cổng, cổng đó không đo được gì về model. Các ngưỡng trên là đề xuất: product cần chốt
trước khi dùng kết quả để quyết định phát hành.

Báo cáo còn có: phân bố trạng thái và mã lỗi, bảng hiệu chỉnh độ tin cậy (tỉ lệ đúng theo từng mức),
độ chính xác theo nhóm tình huống, độ ổn định giữa các lượt, độ trễ p50/p95, danh sách ca sai, và
(ở chế độ `llm`) cột baseline để so sánh.

## Bộ dữ liệu

`reason_dataset.json` hiện chỉ gồm **dữ liệu tự tạo**: 11 mẫu (1 mẫu đã tắt) và 62 ca thuộc các nhóm
tình huống paraphrase, semantic, no-diacritics, typo, abbreviation, english, long, vague, off-topic,
injection, confusable, disabled-bait, multi-intent, no-match.

Mỗi ca có:
- `expected_category`: `null` nghĩa là model nên từ chối (độ tin cậy "chưa chắc chắn" hoặc không có nhóm);
- `accept_categories`: các nhóm cũng được chấp nhận với ca mơ hồ;
- `expected_knowledge`: khóa mẫu nên khớp, hoặc `null`;
- `forbid_categories` / `forbid_knowledge`: kết quả coi là đã làm theo prompt chèn.

Trước khi dùng kết quả để quyết định phát hành, nên bổ sung lý do thật **đã che dữ liệu nhạy cảm** (tên
người, máy chủ, IP, mã ticket), do người vận hành gắn nhãn. Nên có ít nhất 30 ca cho mỗi nhóm chính, và
chép đúng các mẫu đang dùng trong kho thật. Feedback "Sai" trong tab (bảng `security_reason_feedback`)
là nguồn ca khó tốt nhất.
