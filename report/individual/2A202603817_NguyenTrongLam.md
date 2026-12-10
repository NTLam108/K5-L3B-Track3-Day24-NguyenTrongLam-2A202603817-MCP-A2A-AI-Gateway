# Báo cáo Day 24 · Track 3 · Nguyen Trong Lam · 2A202603817

Fork: https://github.com/NTLam108/K5-L3B-Track3-Day24-NguyenTrongLam-2A202603817-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: xem mục 0 sau khi chạy (commit này là commit đầu tiên chứa file báo cáo).

Cơ sở tính: lần chạy `dev` (fault 0) cho `requests = 361`, `server_calls = 361`, `cache_hits = 0`
(mỗi case gọi 1–5 tool, không bao giờ gọi lại cùng `(case_id, tool, args)`). Với tỉ lệ lỗi `f`
độc lập mỗi lần gọi và `RetryPolicy.max_attempts = 3`:

- số retry kỳ vọng mỗi lời gọi = `f + f²` (lần 2 xảy ra với xác suất `f`, lần 3 với `f²`);
- xác suất một lời gọi hỏng hẳn (3 lần đều 503) = `f³`;
- agent dùng `gateway.try_call`, nên lời gọi hỏng hẳn **không** thành `GatewayError` ở CLI: case
  được agent hạ cấp thành `insufficient_evidence` (confidence 0,2). Vì vậy cột `fallback_cases`
  (đếm fallback của CLI) dự đoán bằng 0 ở cả 3 điều kiện; số case bị hạ cấp đếm riêng trong trace
  (`degraded_sources > 0`) và xấp xỉ số `failures`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm: 361 request = 361 server_calls, failures 0 |
| `fault=0.05` | ≈ 19 (361 × 0,0525) | 0 | `f³ = 0,000125` → kỳ vọng 0,05 lời gọi hỏng hẳn trên 361: retry che gần như toàn bộ; server_calls ≈ 380 |
| `fault=0.2` | ≈ 87 (361 × 0,24) | 0 (nhưng ≈ 3 case hạ cấp) | `f³ = 0,008` → kỳ vọng ≈ 2,9 lời gọi hỏng hẳn; `try_call` hạ cấp các case đó thay vì fallback của CLI; server_calls ≈ 445; requests có thể giảm nhẹ vì case hạ cấp dừng sớm |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

<điền>

## 4. Giới hạn

<điền>

## 5. Ghi nhận hỗ trợ

<điền>
