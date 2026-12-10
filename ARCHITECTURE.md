# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế của `src/student_agent/workflow.py` (hàm `solve_case`). Mọi quyết định
dưới đây kiểm chứng được qua `outputs/` và `traces/trace.jsonl`; không ghi prompt hay nội dung suy
luận riêng.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── classify_claim(message)  ← chỉ để ĐỊNH TUYẾN, không phải sự thật
   │
   ├─ task_assigned → order-agent    : get_order  ──(found=false)──► insufficient_evidence
   │
   ├─ order_status ∈ {canceled, unavailable}  → nhánh REFUND FLOW
   │      refund-agent  get_refunds  → failed  → refund_failed
   │                                 → pending → refund_pending (so received_at với expected_by)
   │      payment-agent get_payments (+ order-agent get_order_items nếu unavailable)
   │                                 → canceled_order_paid / unavailable_order_paid
   │
   ├─ claim ∈ {LATE, NOT_RECEIVED}            → nhánh DELIVERY
   │      shipment-agent get_shipment; nếu order ≠ shipment → policy-agent get_policy(data_sources)
   │      policy-agent get_policy(late_delivery); trễ → order-agent get_order_items
   │                                 → late_delivery_seller / late_delivery_logistics / unsupported_claim
   │
   └─ claim ∈ {DUPLICATE, OVERCHARGE, PAYMENT} → nhánh PAYMENTS
          order-agent get_order_items, payment-agent get_payments, policy-agent get_policy(payments)
                                     → duplicate_charge / payment_mismatch / valid_split_payment
                                       / unsupported_claim
   ▼
Verifier (không gọi tool) → PASS hoặc DOWNGRADED_<lý do>
   ▼
output dict  →  CLI ghi outputs/<case_id>.json, case_finalized
```

Mọi lời gọi MCP đi qua `ResilientGateway.try_call` (idempotency, retry, timeout). Trạng thái của
một case nằm trong object `Investigation` (evidence đã nhận, ref đã trích dẫn, nguồn bị lỗi), tạo
mới cho mỗi case nên không có dữ liệu nào dùng chéo case.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (input JSON) | Đọc lời khách bằng luật từ khoá (`classify_claim`), chọn nhánh theo `order_status` + loại claim, giao việc, ghép output; **không gọi tool** | `task_assigned` cho từng agent và cho verifier (`VERIFY_DRAFT`) |
| Order/item (`order-agent`) | `order_id` từ `referenced_order_ids` | `get_order`, `get_order_items` | `ORDER_FOUND` / `ORDER_NOT_FOUND`, `ITEMS_FOUND` / `NO_ITEMS` |
| Payment (`payment-agent`) | `order_id` | `get_payments`; đếm capture, tổng đã thu | `PAYMENTS_FOUND` / `NO_CAPTURES` (+ `captures`, `captured_total`) |
| Shipment (`shipment-agent`) | `order_id` | `get_shipment` | `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Refund (`refund-agent`) | `order_id` | `get_refunds` | `REFUNDS_FOUND` / `NO_REFUNDS` |
| Policy (`policy-agent`) | `topic` | `get_policy(topic)` với topic ∈ `refund`, `refund_sla`, `late_delivery`, `payments`, `data_sources`; ghi `policy_decided` | mã luật áp dụng, ví dụ `REFUND_DUPLICATE_CAPTURE` |
| Verifier | output nháp + danh sách ref đã nhận | Kiểm invariant mục 6; **không gọi tool** | `verification_completed` `PASS` / `DOWNGRADED_*` |

Quyền gọi tool được cố định trong code: mỗi hàm agent chỉ gọi tool của miền mình
(`order_agent`/`items_agent` → order/item, `payment_agent` → payment, ...). Không agent nào gọi
`get_seller`, `get_customer`, `get_product`: kết luận của 11 loại vấn đề không cần chúng, và gọi
thêm chỉ làm giảm độ chính xác evidence.

## 3. Giao tiếp giữa các agent

- **Envelope**: coordinator gọi hàm agent với `(Investigation, order_id | topic)`; agent trả về
  evidence envelope MCP nguyên vẹn (`evidence_ref`, `domain`, `data`) hoặc `None` nếu nguồn không
  tới được. Mọi trao đổi đều nằm trong `Investigation` của một `case_id` (correlation theo case).
- **Trace**: mỗi bước giao việc = `task_assigned(actor=coordinator, target=<agent>, decision_code)`;
  mỗi evidence agent đọc = `tool_result_consumed(tool_name, evidence_refs=[ref])`; mỗi lần trả kết
  quả = `handoff(target=coordinator, decision_code)`; policy-agent thêm `policy_decided`.
- **Điều kiện handoff / rẽ nhánh**:
  - `ORDER_NOT_FOUND` → dừng, kết luận `insufficient_evidence`, không gọi thêm tool;
  - `order_status` canceled/unavailable → refund-agent trước, chỉ hỏi payment-agent khi chưa có
    refund nào đang chạy;
  - nhánh delivery chỉ gọi `get_order_items` khi đơn **đã trễ** (cần xác định ai chịu trách nhiệm);
  - nhánh policy `data_sources` chỉ được gọi khi phát hiện hai nguồn lệch nhau.
- **Timeout và vòng lặp**: luồng là DAG cố định, mỗi tool tối đa 1 lần cho mỗi bộ tham số trong
  case (idempotency key), không có vòng lặp agent ↔ agent. Timeout mỗi lời gọi là
  `RetryPolicy.call_timeout = 60s`, tối đa 3 lần thử.

## 4. Evidence lifecycle

1. `Investigation.fetch()` gọi `gateway.try_call(tool, case_id=<case>, ...)`. `mcp_gateway.py` đã
   validate envelope theo `mcp-evidence-response-v1`; envelope sai contract thành lỗi
   `invalid_response` và không được dùng.
2. Ref nhận được lưu vào `Investigation.received[ref] = tool` và emit ngay
   `tool_result_consumed` (agent đã đọc evidence).
3. Khi kết luận, nhánh gọi `inv.cite(...)` **chỉ với evidence hỗ trợ kết luận đó** (ví dụ
   `canceled_order_paid` trích order + payments + policy `refund`; evidence refund rỗng dùng để
   loại trừ `refund_pending` nhưng không trích dẫn).
4. Verifier kiểm mọi ref trong output thuộc `received` của chính case này. `gateway.forget_case()`
   (CLI) xoá cache sau mỗi case, nên ref không bao giờ dùng lại giữa các case.
5. Entity `found=false` vẫn là evidence (bằng chứng vắng mặt) và được trích dẫn cho
   `insufficient_evidence`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`). Chuỗi lỗi server tiêm: `503 service unavailable, try again` (khớp marker `503`, `unavailable`, `try again`) | Agent dùng `try_call`: nguồn bắt buộc (order, payments, refunds, items của nhánh payment) hỏng → `insufficient_evidence`, `needs_investigation`, confidence 0,2, chỉ trích ref đã nhận | `handoff` `SOURCE_UNAVAILABLE` (attribute `error_kind`), `verification_completed` với `degraded_sources ≥ 1` |
| Policy không tới được | Có (như trên) | Không chặn kết luận (luật đã biết qua các case khác) nhưng hạ confidence 0,95 → 0,70 | `handoff` `SOURCE_UNAVAILABLE`, `tool_name=get_policy` |
| Not found | Không: cache âm theo idempotency key | `try_call` → agent hạ cấp; entity `found=false` → `insufficient_evidence` | `ORDER_NOT_FOUND`, `FALLBACK_TOOL_NOT_FOUND` (nếu đi qua CLI) |
| Response sai evidence contract | Không | Coi như nguồn không tới được, không dùng dữ liệu đó | `SOURCE_UNAVAILABLE` (`error_kind=invalid_response`) |
| Entity ngoài phạm vi case (`outside the scope of case`) | Không (`invalid_request`) | Như nguồn không tới được | `SOURCE_UNAVAILABLE` (`error_kind=invalid_request`) |
| LLM lỗi / timeout / JSON hỏng | Không dùng LLM: phân loại lời khách bằng luật từ khoá (rules-only, `LLM_PROVIDER` trống) | Không áp dụng | Không áp dụng |
| Source conflict (`order.order_delivered_customer_date` ≠ `shipment.delivered_at`) | Không | Hỏi `get_policy(data_sources)`: carrier tracking (shipment) là nguồn tin cậy → dùng `shipment.delivered_at` | `policy_decided` `CARRIER_TRACKING_AUTHORITATIVE`; output `data_conflicts[{field: delivered_at, sources: [order, shipment], selected_source: shipment}]` |
| Invalid specialist result (verifier phát hiện vi phạm invariant) | Không | Hạ cấp thành `insufficient_evidence`, `needs_investigation`, confidence 0,2, refund 0 | `verification_completed` `DOWNGRADED_<invariant>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

## 6. Verification invariants

Verifier (`verify()` trong `workflow.py`) kiểm trước khi chốt; vi phạm đầu tiên quyết định mã
`DOWNGRADED_*`:

1. **Money totals**: tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (sai số 0,005).
2. **Evidence ownership**: mọi ref trong output nằm trong `Investigation.received` của case này
   (`UNKNOWN_EVIDENCE_REF`).
3. **Claim linkage**: kết luận khác `insufficient_evidence` phải có ít nhất một ref
   (`CONCLUSION_WITHOUT_EVIDENCE`).
4. **Status/refund/action consistency**: `no_action` → không có tiền hoàn; `action_required` →
   có ít nhất một hành động.
5. **Confidence bounds**: `confidence ∈ [0, 1]`; `insufficient_evidence` → confidence ≤ 0,5 và
   không hoàn tiền.
6. **Entity scope**: `order_ids` ⊆ `referenced_order_ids` của case.
7. **Responsibility consistency**: party `seller` có `party_id` thì id đó phải nằm trong
   `seller_ids` lấy từ evidence items.
8. **Schema**: CLI validate output theo `l3a-output-v2` trước khi ghi file.

## 7. Reproducibility

- Python 3.12.6 (venv `.venv`), cài `pip install -e ".[dev]"`; dependency theo `pyproject.toml`
  (`mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `python-dotenv>=1.1,<2`).
- Không dùng LLM (`LLM_PROVIDER` trống): kết quả là hàm xác định của evidence; không có random seed
  trong workflow (chỉ jitter của retry, không ảnh hưởng kết luận).
- Concurrency: CLI chạy tuần tự 100 case; trong một case các agent gọi tuần tự. 361 lời gọi MCP
  cho 100 case ở fault 0; lần chạy fault=0,2 lâu hơn vì backoff của 95 retry.
- Lệnh: `day24 mock-server` (terminal riêng), `day24 run --note "final"`, `day24 validate`,
  `day24 package`, `day24 verify --mssv 2A202603817`.
- `MCP_API_KEY` chỉ nằm trong `.env` (không commit).
