# Báo cáo Day 24 · Track 3 · Nguyen Trong Lam · 2A202603817

Fork: https://github.com/NTLam108/K5-L3B-Track3-Day24-NguyenTrongLam-2A202603817-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `d05015a` ("Du doan thi nghiem", 2026-12-10 13:28:48 UTC). Lần chạy thí nghiệm
đầu tiên (`fault=0`) trong `results/runs.csv` có `at = 2026-12-10T13:28:53Z`, tức sau commit dự
đoán. Lần `dev` lúc 13:27:54Z là lần chạy khi viết code, không phải thí nghiệm.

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

| Metric | Điều kiện | Dự đoán | Đo được | Đánh giá |
|---|---|---|---|---|
| `retries` | fault=0,05 | ≈ 19 | 20 | Đúng (lệch 1) |
| `retries` | fault=0,2 | ≈ 87 | 95 | Gần đúng: lệch +8, trong khoảng 1 độ lệch chuẩn (≈ 10) của một quá trình ngẫu nhiên trên 361 lời gọi |
| `failures` | fault=0,2 | ≈ 2,9 | 5 | Cao hơn kỳ vọng nhưng hợp lý với phân phối Poisson trung bình 2,9 (P(≥5) ≈ 17 %) |
| `fallback_cases` | cả 3 điều kiện | 0 | 0 | Đúng: `try_call` chặn lỗi ở agent, CLI không phải fallback |
| `requests` | fault=0,2 | ≤ 361 | 358 | Đúng hướng: case 087 dừng sau khi `get_order` hỏng nên bỏ 3 request (items, payments, policy) |
| Số case hạ cấp thành `insufficient_evidence` | fault=0,2 | ≈ 3 | **1** | **Sai**. Tôi giả định mọi lời gọi hỏng đều chặn kết luận. Thực tế 4/5 lời gọi hỏng là `get_policy`, mà thiết kế của tôi coi policy là *không chặn*: kết luận giữ nguyên, chỉ hạ confidence 0,95 → 0,70. Chỉ 1 lời gọi hỏng (`get_order` của case 087) là nguồn bắt buộc |

Vì sao 4/5 lỗi rơi vào `get_policy`: ở fault 0, `get_policy` chiếm 97/361 lời gọi (≈ 27 %), nên
kỳ vọng chỉ ≈ 0,8 trong 2,9 lời gọi hỏng là policy. 4/5 là kết quả ngẫu nhiên hiếm (xác suất
≈ 2 %), không phải do cơ chế. Bài học: dự đoán số case hạ cấp phải tính theo **loại nguồn** (bắt
buộc hay không), không chỉ theo tổng số lời gọi.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Ba lần chạy cùng một `workflow_sha`, tức cùng code.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `234a6cd37d3f` | 361 | 361 | 0 | 0 | 0 |
| `fault=0.05` | `234a6cd37d3f` | 361 | 381 | 20 | 0 | 0 |
| `fault=0.2` | `234a6cd37d3f` | 358 | 453 | 95 | 5 | 0 |

Lần `final` (fault 0, chạy lại sau thí nghiệm, là lần được chấm): `requests` 361, `server_calls`
361, `retries` 0, `failures` 0, `fallback_cases` 0.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở fault=0,05, retry che 100 % lỗi: 20 lần 503 được
  thử lại thành công, `failures` = 0, không case nào bị ảnh hưởng. Ở fault=0,2, retry che
  95/100 lần 503 (95 retries, 5 failures): 5 lời gọi bị 503 cả 3 lần liên tiếp (xác suất 0,2³ =
  0,8 % mỗi lời gọi). Vậy với 3 lần thử, retry che hoàn toàn ở fault ≤ 0,05 trên 361 lời gọi, và
  bắt đầu lọt lỗi ở fault=0,2 (kỳ vọng 361 × 0,008 ≈ 2,9 lời gọi hỏng mỗi lần chạy).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm
  lời gọi logic của agent; `server_calls` đếm cả mỗi lần thử lại tới server. Vì `cache_hits` = 0
  ở cả ba điều kiện, `server_calls = requests + retries`: fault=0,05 lớn hơn 20 (381 − 361), fault=0,2
  lớn hơn 95 (453 − 358). Ở fault=0 hai số bằng nhau (361 = 361).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận?** `fallback_cases`
  (fallback của CLI) = 0 vì agent dùng `try_call`. Có 5 case bị hạ cấp ở mức agent (trace:
  `handoff SOURCE_UNAVAILABLE`):
  - `L3A_MOCK_087`: `get_order` hỏng → `insufficient_evidence`, confidence 0,2, refund 0, không
    trích ref nào. Ở fault=0 case này là `valid_split_payment` (confidence 0,95), nên ở fault=0,2
    kết luận này **sai loại vấn đề**, nhưng an toàn: không hoàn tiền bịa, chuyển người xem lại.
  - `L3A_MOCK_016`, `L3A_MOCK_024` (`payment_mismatch`), `L3A_MOCK_050` (`unsupported_claim`),
    `L3A_MOCK_082` (`refund_failed`): `get_policy` hỏng → kết luận và số tiền giống fault=0, nhưng
    confidence 0,70 thay vì 0,95 và thiếu 1 ref policy trong `evidence_refs`.
  Vì bài chấm theo lần chạy cuối, tôi đã khởi động lại server không lỗi và chạy `final`: 0 case
  hạ cấp.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Tổng: naive crash 8/11 kịch bản; resilient không crash kịch bản nào (7 OK, 4 FALLBACK có kiểm soát).

Kịch bản minh hoạ:

- **`server_503_twice`**: naive crash ngay lời gọi đầu (1 call) vì `RuntimeError: 503`. Resilient
  thành công sau 4 call, 2 retry. Cơ chế: `classify()` trong `resilience.py` thấy chuỗi `503` /
  `unavailable` thuộc `TRANSIENT_MARKERS` → `ErrorKind.TRANSIENT`; `_call_with_retry()` thử lại tối
  đa `RetryPolicy.max_attempts = 3` với `delay()` exponential backoff (0,5 s, 1 s, ± 25 % jitter).
  Đây đúng là lỗi server tiêm ở `--fault-rate` (`503 service unavailable, try again`), nên số 95
  retries ở fault=0,2 là cơ chế này chạy thật.
- **`duplicate_calls`**: naive gọi server 5 lần, resilient chỉ 2 lần (dedup 3). Cơ chế:
  `idempotency_key(case_id, tool, args)` (SHA-256 của request chuẩn hoá) + cache `_results` và
  `_inflight` future: lời gọi trùng nhận lại cùng evidence (cùng `evidence_ref`) mà không tạo lời
  gọi/audit mới.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.
Ref lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách**: "I paid for order `<order_id>` and never heard back. What happened?"
- **Agent / tool / ref**: coordinator giao `LOOKUP_ORDER` → order-agent gọi `get_order` →
  `ev_MOCK_HrWRpob7J6mLlwRSscZ-dwTaZrlmOhSo` với `data.found = false` và cảnh báo
  "entity not found in source system". Handoff `ORDER_NOT_FOUND`; coordinator dừng, không gọi
  payment/shipment (không có đơn để kiểm).
- **Kết luận**: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, bên
  chịu trách nhiệm `unknown`, hành động `REQUEST_CUSTOMER_INFORMATION`,
  `ESCALATE_TO_MANUAL_REVIEW`. Verifier `PASS` (insufficient + confidence ≤ 0,5 + không hoàn tiền).
- **Vì sao không phải `unsupported_claim`**: `unsupported_claim` cần evidence **nói ngược** lời
  khách (ví dụ đơn giao đúng hạn). Ở đây không có evidence nào về thanh toán hay giao hàng: chỉ có
  bằng chứng *vắng mặt* của đơn. Không thể nói khách sai, chỉ có thể nói hệ thống chưa đủ dữ liệu,
  nên trích chính ref `found=false` làm căn cứ. 9/100 case ra kết luận này, đều là đơn không tồn tại.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách**: "Order `<order_id>` arrived 22 days late. I want compensation."
- **Agent / tool / ref**:
  - order-agent `get_order` → `ev_MOCK_LPPc10BfjDxsOZywGXnInDT_2otdc5PX`:
    `order_delivered_customer_date = 2018-01-08 17:35:24`, `estimated = 2017-12-18`;
  - shipment-agent `get_shipment` → `ev_MOCK_Hu6D9BZwnXTFip5y1chdOcMSPkyFmXCb`:
    `delivered_at = 2018-01-09 19:35:24`, `handed_to_carrier_at = 2017-11-29 18:59:01`,
    carrier `carrier_loggi`;
  - hai nguồn lệch ngày giao → policy-agent `get_policy(data_sources)` →
    `ev_MOCK_qMnzT03hpX6Tii2wipUmNzSVZjgBiOws`: "Carrier tracking (shipment) is authoritative";
  - policy-agent `get_policy(late_delivery)` → `ev_MOCK_uUlOH-5IQpopojezmmm1F_9s7taww_nZ`;
  - đơn trễ → order-agent `get_order_items` → `ev_MOCK_1KZ-oBAwqJlW62fF2upju6aJzNomRqju`:
    `shipping_limit_date = 2017-12-04 03:31:44`, `freight_value = 14.10`.
- **Suy luận**: dùng nguồn shipment → giao 2018-01-09, trễ 22 ngày lịch so với 2017-12-18 (theo
  nguồn order sẽ là 21 ngày; ở case này cả hai nguồn đều cho "trễ", nên xung đột không đổi loại
  vấn đề, nhưng vẫn phải ghi lại). Bàn giao 2017-11-29 18:59 **trước** hạn 2017-12-04 03:31 → seller
  đúng hạn, lỗi hãng vận chuyển.
- **Kết luận**: `late_delivery_logistics`, `action_required`, confidence 0,95, hoàn 14,10 BRL
  (toàn bộ freight theo policy `late_delivery`), `responsible_parties = logistics_provider
  carrier_loggi`, `data_conflicts = [{field: delivered_at, sources: [order, shipment],
  selected_source: shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}]`. 6/100 case có
  xung đột kiểu này (021, 022, 046, 063, 092, 094).

### 3.3 Một case tôi không chắc: `L3A_MOCK_005`

- **Lời khách**: "Order `<order_id>`: item out of stock and I was charged anyway."
- **Agent / tool / ref**: order-agent `get_order` (`ev_MOCK_bXMhNFTnsPz7-gTJRi1aPdCM35hFULYa`,
  `order_status = unavailable`); refund-agent `get_refunds` (rỗng, dùng để loại trừ
  `refund_pending`/`refund_failed`, không trích dẫn); payment-agent `get_payments`
  (`ev_MOCK_FAno465kN1-dbHaenq77TVrLUAB1VUrx`, 1 capture 245,66 BRL); order-agent `get_order_items`
  (`ev_MOCK_tNwYU5gyImqStltfocqbRyuKmkMJI-_P`, `items: []`); policy-agent `get_policy(refund)`
  (`ev_MOCK_4VWL57n5XRlLCiikbz1YpfmTrI8J7gUd`).
- **Kết luận**: `unavailable_order_paid`, `action_required`, confidence 0,95, hoàn 245,66 BRL
  (toàn bộ số đã capture, `entity_id = order_id` theo `refund_line_entity`).
- **Phần không chắc**: *bên chịu trách nhiệm*. Hướng dẫn gợi ý seller khi có item, nhưng
  `items: []` nên không có `seller_id`. Tôi không gọi `get_seller` với id đoán và chọn `platform`
  (sàn đã thu tiền cho một đơn không thể giao). Nếu đáp án mong đợi `unknown` hoặc `seller` với
  `party_id = null`, phần trách nhiệm của 9 case `unavailable_order_paid` sẽ bị trừ điểm. Tương tự,
  tôi không chắc `refund_pending` trong SLA (9 case, ví dụ `L3A_MOCK_004`) nên là `no_action` (tôi
  chọn, vì policy nói "No new refund") hay `action_required` với hành động thông báo khách.
- **Sẽ sửa thế nào**: không có evidence để quyết định, nên không đổi theo cảm tính. Nếu có phản hồi
  từ scorer (điểm thành phần `semantic` theo nhóm vấn đề), tôi sẽ đổi một biến trong
  `_investigate_refund_flow` và đo lại; còn không thì đây là giới hạn cần ghi rõ.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, một hệ quả cụ thể cho kết luận của tôi:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | 11 loại vấn đề phân bố đều (9 case mỗi loại, `canceled_order_paid` 10) và mỗi đơn chỉ có đúng một tình huống, nên luật xác định của tôi đạt phân bố này. Dữ liệu thật có đơn vừa trễ vừa thu thừa, refund hoàn một phần, capture `voided`…: workflow chỉ chọn **một** `primary_issue` theo nhánh, nên sẽ bỏ sót vấn đề thứ hai |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại từ khoá (`classify_claim`) đủ cho 18 mẫu câu tiếng Anh trong bộ case; với tin nhắn thật (tiếng Bồ Đào Nha, viết tắt, nhiều đơn trong một tin) nhánh định tuyến có thể sai. Tôi giảm rủi ro bằng cách ưu tiên `order_status` (evidence) trước lời khách, nhưng nhánh delivery/payment của đơn `delivered` vẫn phụ thuộc từ khoá |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi là 503 độc lập, đồng đều, không có lỗi kéo dài, nên công thức `f + f²` dự đoán được `retries` (95 đo được so với 87 dự đoán ở fault=0,2). Với sự cố thật (một dịch vụ sập vài phút, lỗi tương quan), 3 lần retry trong ≈ 1,5 s sẽ không đủ và số case hạ cấp sẽ lớn hơn nhiều so với 1 case ở fault=0,2 |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không thấy đáp án, nên các lựa chọn không có trong policy (bên chịu trách nhiệm của `canceled_order_paid` = `platform`, mã `reason_code`, mã hành động) là quy ước của tôi; scorer có thể chấm chúng khác. Ngoài ra scorer đo đúng/sai so với đáp án, không đo việc khách có hài lòng hay nhân viên có đồng ý cách xử lý |

## 5. Ghi nhận hỗ trợ

- **AI**: Claude Code (Anthropic, model Claude Opus) hỗ trợ đọc tài liệu repo, viết khung
  `workflow.py`, `ARCHITECTURE.md` và bản nháp báo cáo này; chạy các lệnh `day24` và kiểm tra kết
  quả; viết hai bài bonus MCP Apps và AG-UI (`advanced/`: server, UI, test, host demo, script chụp ảnh). Tôi đã đọc lại, hiểu và chịu trách nhiệm từng dòng logic quyết định `primary_issue`, số tiền
  hoàn và bên chịu trách nhiệm.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, schema `contracts/schemas/l3a-output-v2.schema.json`,
  `trace-event-v1.schema.json`, `contracts/scoring/scoring-policy-v2.json`, mã nguồn
  `src/student_agent/resilience.py`, `cli.py`, `fallback.py`. Bonus: `docs/advanced/01-mcp-apps.md`, `docs/advanced/02-ag-ui.md`, mã nguồn `mcp/server/apps.py` của gói `mcp` 2.x và model event của gói `ag-ui-protocol` (`ag_ui.core`, `ag_ui.encoder`).
- **Người đã trao đổi**: không trao đổi với học viên khác về bài này.

## 6. Bonus

### Bài 1 · MCP Apps: `case-review` (thư mục `advanced/`)

Đã làm cả bài 1 (MCP Apps) và bài 2 (AG-UI, ở mục dưới). Chi tiết và cách chạy:
[`advanced/README.md`](../../advanced/README.md).

- **Server** `advanced/case_review/server.py`: `MCPServer("case-review", extensions=[Apps()])`, chỉ
  đọc `outputs/`, `traces/`, chỉ ghi `review/flags.jsonl`.
  - `review_case(case_id)` gắn `_meta.ui.resourceUri = ui://case-review/review.html`, trả
    `structuredContent` (assessment, refund lines, responsible parties, data conflicts, timeline
    trace, evidence → agent đã `tool_result_consumed`, hoặc `"không liên kết"`) và `content` text
    cho host không hỗ trợ Apps.
  - `flag_case(case_id, reason_code)` với `_meta.ui.visibility = ["app"]`, idempotent theo
    `(case_id, reason_code)`.
  - `list_cases()`, `list_flagged()` cho model.
- **UI** `advanced/case_review/review.html`: HTML thuần tự chứa; `ui/initialize` →
  `ui/notifications/initialized` → nhận `tool-input` / `tool-result` → `tools/call flag_case` →
  `size-changed`; chỉ nhận message từ `window.parent`; render bằng `textContent`.
- **Test** `advanced/tests/test_case_review.py` (client in-process `mcp.Client(server)`), lệnh
  `pytest -q advanced/tests`: **15 passed**. Các test bao phủ đủ tiêu chí hoàn thành:
  - `list_tools` có `resourceUri` và `visibility=["app"]`;
  - `read_resource` trả MIME `text/html;profile=mcp-app`;
  - phát hiện ref không có `tool_result_consumed`;
  - từ chối 6 dạng `case_id` xấu (gồm `../secrets`, `..\secrets`);
  - flag hai lần cùng `(case_id, reason_code)` chỉ tạo 1 dòng, và `outputs/` không đổi byte nào;
  - `reason_code` sai dạng bị từ chối.
- **Demo**: host tối giản `advanced/case_review/demo_host.py` (iframe `sandbox="allow-scripts"`,
  cầu nối JSON-RPC, chặn `flag_case` nếu không do app gọi). Demo được điều khiển bằng Playwright +
  Google Chrome (`python -m advanced.case_review.demo`). Demo duyệt 3 case (021, 007, 005) và đánh
  dấu case 005 là `WRONG_RESPONSIBLE_PARTY`, đúng case tôi không chắc ở mục 3.3. Lần đánh dấu thứ
  hai trả "Đã có flag này (idempotent, không ghi thêm)"; `review/flags.jsonl` có đúng 1 dòng.
  Server cũng đã chạy thử qua Streamable HTTP (`--http --port 8002`) với `mcp.Client`. Tôi
  **không** chạy `examples/basic-host` của ext-apps: host dùng trong demo là host tự viết theo cùng
  giao thức.

Ảnh chụp (trong khung tối ở cuối mỗi ảnh là log JSON-RPC giữa view và host):

| Case | Ảnh |
|---|---|
| `L3A_MOCK_021`: xung đột nguồn `delivered_at`, 5 ref đều liên kết với agent | ![021](../../advanced/case_review/screenshots/01_review_L3A_MOCK_021.png) |
| `L3A_MOCK_007`: `insufficient_evidence`, `LOW_CONFIDENCE` | ![007](../../advanced/case_review/screenshots/02_review_L3A_MOCK_007.png) |
| `L3A_MOCK_005`: `HIGH_REFUND` 245,66 BRL | ![005](../../advanced/case_review/screenshots/03_review_L3A_MOCK_005.png) |
| `flag_case` trên 005, lần 2 idempotent | ![flag](../../advanced/case_review/screenshots/04_flag_L3A_MOCK_005.png) |

Trên 100 output của lần chạy final, `list_cases` gợi ý 22 case nên có người duyệt trước khi hoàn
tiền: 9 case confidence 0,3 (`insufficient_evidence`), 6 case có `data_conflicts`, 7 case hoàn
trên 200 BRL.

### Bài 2 · AG-UI: timeline điều tra và chat (thư mục `advanced/agui/`)

- **Backend** `advanced/agui/backend.py`, endpoint `POST /agui`: nhận `RunAgentInput`, trả SSE.
  - Chạy **chính `solve_case`** của bài nộp, không sửa: `ObservingGateway` bọc `ResilientGateway`
    để phát `TOOL_CALL_START/ARGS/END/RESULT`. `TOOL_CALL_RESULT` chỉ mang
    `{evidence_ref, domain, found, retries}`, không mang `data`.
  - `ObservingTrace` bọc `TraceWriter` (ghi `traces/agui-trace.jsonl`, tách khỏi trace nộp bài) để
    phát `STEP_STARTED/FINISHED` theo cặp `task_assigned` → `handoff`, và một
    `STATE_DELTA add /timeline/-` cho mỗi trace event.
  - Kết thúc: `STATE_DELTA replace /output`, một tin nhắn tóm tắt, `RUN_FINISHED`. Mọi lỗi (kể
    cả `NotImplementedError`) thành `RUN_ERROR`. Đóng tab thì task điều tra bị huỷ.
- **Chat** trong cùng `threadId`: trả lời từ output đã lưu (số tiền hoàn, bên chịu trách nhiệm,
  bằng chứng kèm agent đã dùng, xung đột, kết luận). LLM, nếu bật, chỉ phân loại câu hỏi qua
  `llm_gateway.py` và luôn có luật dự phòng; lần demo chạy rules-only (`LLM_PROVIDER` trống).
- **Frontend** `advanced/agui/index.html`: tự đọc SSE từ `fetch` (`ReadableStream`) và tự áp JSON
  Patch, không dùng React hay CopilotKit.
- **Test** `advanced/tests/test_agui.py`, lệnh `pytest -q advanced/tests`: **23 passed** (15 MCP
  Apps + 8 AG-UI). Test chạy `solve_case` thật trên các tool thật của mock Evidence Gateway qua
  `mcp.Client` in-process và kiểm:
  - toàn bộ quy tắc thứ tự: `RUN_STARTED` đầu; đúng một `RUN_FINISHED`/`RUN_ERROR` ở cuối;
    `TEXT_MESSAGE` cùng `messageId`; mỗi `toolCallId` đủ START/ARGS/END/RESULT; `STEP_*` khớp tên;
  - áp `STATE_SNAPSHOT` + mọi `STATE_DELTA` thu được `status = done`, `output.case_id` đúng,
    timeline đủ 5 loại event workflow;
  - câu hỏi tiếp theo cùng thread trả lời "12.00 BRL", thread khác báo chưa có kết quả;
  - `fault_rate = 0.5`: có retry mà vẫn `RUN_FINISHED`;
  - 3 kiểu lỗi (`NotImplementedError`, server MCP tắt, `case_id = ../etc`) kết thúc bằng
    `RUN_ERROR`;
  - endpoint HTTP trả `text/event-stream`.
- **Demo** (`python -m advanced.agui.demo`, Playwright + Chrome, mock-server `--fault-rate 0.05`):
  điều tra lần lượt `L3A_MOCK_001` → `008`. Case 008 là case đầu tiên có lời gọi bị lỗi 503:
  `get_order` retry 1 lần, lần điều tra vẫn `done` (`payment_mismatch`, hoàn 19,06 BRL, khớp output
  ở lần chạy final). Sau đó hỏi 3 câu; chat trả "Hoàn 19.06 BRL gồm: OVERCHARGE_REFUND…",
  "Bên chịu trách nhiệm: platform…" và 4 evidence kèm agent/tool đã dùng.
  `traces/trace.jsonl` của bài nộp vẫn 1580 dòng.

| Khung | Ảnh |
|---|---|
| Timeline: `get_order` có `retry ×1`, 5 step hoàn tất, 17 trace event, luồng event AG-UI | ![timeline](../../advanced/agui/screenshots/01_timeline_retry_L3A_MOCK_008.png) |
| Chat: 3 câu hỏi tiếp theo, trả lời từ output | ![chat](../../advanced/agui/screenshots/02_chat_L3A_MOCK_008.png) |
