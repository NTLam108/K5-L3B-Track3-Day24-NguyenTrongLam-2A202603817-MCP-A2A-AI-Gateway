# Bài nâng cao (bonus)

- [Bonus 1 · MCP Apps](#bonus-1--mcp-apps-case-review)
- [Bonus 2 · AG-UI](#bonus-2--ag-ui-timeline-điều-tra-và-chat)

Cài: `python -m pip install -e ".[dev,advanced]"` (test HTTP của AG-UI cần thêm `httpx`; demo chụp ảnh cần `playwright` + Google Chrome).

## Bonus 1 · MCP Apps: `case-review`

MCP server cho người vận hành duyệt kết quả của agent trước khi nộp
([đề bài](../docs/advanced/01-mcp-apps.md)). Server chỉ **đọc** `outputs/` và `traces/`, chỉ
**ghi** `review/flags.jsonl`; không gọi Evidence Gateway, không tạo hay sửa `ev_...`.

| Tệp | Nội dung |
|---|---|
| `case_review/server.py` | `build_server(root)`: `MCPServer("case-review")` + extension `Apps` |
| `case_review/review.html` | UI `ui://case-review/review.html` (HTML thuần, tự chứa, JSON-RPC qua `postMessage`) |
| `case_review/demo_host.py`, `demo_host.html` | Host demo tối giản: sidebar + iframe `sandbox="allow-scripts"` + cầu nối JSON-RPC |
| `case_review/demo.py` | Demo tự động bằng Playwright + Chrome: duyệt 3 case, flag 1 case, chụp ảnh |
| `case_review/screenshots/` | Ảnh chụp của demo |
| `tests/test_case_review.py` | Test bằng client in-process `mcp.Client(server)` |

### Tool

| Tool | Ai thấy | Việc |
|---|---|---|
| `review_case(case_id)` | model + app, `_meta.ui.resourceUri = ui://case-review/review.html` | Trả `structuredContent`: `assessment`, refund + `refund_lines`, `responsible_parties`, `ranked_causes`, `data_conflicts`, **timeline trace**, `evidence` (mỗi ref: agent nào đã `tool_result_consumed`, hoặc `"không liên kết"`), `unlinked_evidence_refs`, `review.reasons`, `flags`. `content` text cho host không hỗ trợ Apps |
| `flag_case(case_id, reason_code)` | **chỉ app** (`_meta.ui.visibility = ["app"]`) | Ghi `review/flags.jsonl`; idempotent theo `(case_id, reason_code)` |
| `list_cases()` | model | Danh sách case + `needs_human_review` |
| `list_flagged()` | model | Các flag đã ghi |

Kiểm tra đầu vào: `case_id` theo `CASE_ID_PATTERN` (`student_agent/cases.py`) **trước** khi dựng
đường dẫn (chặn `../secrets`); `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`; chỉ flag được case có
output.

Gợi ý cần người duyệt (`review.reasons`): `LOW_CONFIDENCE` (< 0,8), `HIGH_REFUND` (> 200 BRL),
`DATA_CONFLICT`, `UNLINKED_EVIDENCE`.

### Chạy

Cài: `python -m pip install -e ".[dev,advanced]"`. Chạy từ thư mục gốc repo, sau `day24 run`.

```sh
pytest -q advanced/tests                                     # 15 test MCP Apps + 8 test AG-UI
python -m advanced.case_review --root .                      # stdio (cho host MCP desktop)
python -m advanced.case_review --root . --http --port 8002   # Streamable HTTP: http://127.0.0.1:8002/mcp
python -m advanced.case_review.demo_host --root . --port 8765   # mở http://127.0.0.1:8765
pip install playwright && python -m advanced.case_review.demo --root .   # demo tự động + ảnh chụp
```

Với host chính thức `examples/basic-host` của
[ext-apps](https://github.com/modelcontextprotocol/ext-apps): chạy server ở chế độ `--http`, rồi
trỏ basic-host tới `http://127.0.0.1:8002/mcp`.

### Giao thức phía UI (đã cài đặt trong `review.html`)

1. View → Host: request `ui/initialize` (`appInfo`, `appCapabilities`, `protocolVersion: 2026-01-26`).
2. View → Host: `ui/notifications/initialized`.
3. Host → View: `ui/notifications/tool-input`, rồi `ui/notifications/tool-result` (`structuredContent`).
4. View → Host: `tools/call` `flag_case` (và `review_case` để mở case khác ngay trong UI).
5. View → Host: `ui/notifications/size-changed` qua `ResizeObserver`.

Chỉ nhận message có `event.source === window.parent`; render bằng `createElement` + `textContent`
(không dùng `innerHTML`); không tải script ngoài.

### Câu hỏi thảo luận

1. **Vì sao tách server duyệt khỏi Evidence Gateway?** Hai server khác quyền và khác trách nhiệm:
   Gateway là nguồn sự thật, cấp `evidence_ref` và ghi audit; server duyệt chỉ đọc sản phẩm của
   agent và ghi ý kiến người duyệt. Gộp lại thì một UI có thể gọi tool lấy dữ liệu và sinh ref mới
   (làm bẩn audit, tăng số lời gọi bị chấm), và lỗi của UI có thể ảnh hưởng tới nguồn evidence.
   Tách ra thì quyền tối thiểu: `case-review` không có key MCP của Gateway, không thể tạo `ev_...`.
2. **Khi nào con người nên duyệt trước khi hoàn tiền?** Khi confidence thấp (< 0,8), số tiền lớn
   (> 200 BRL), có `data_conflicts` (kết luận phụ thuộc vào việc chọn nguồn), hoặc có ref không
   liên kết với trace. Ở lần chạy final: 22 case cần duyệt (9 `insufficient_evidence` confidence
   0,3; 6 có xung đột nguồn; 7 hoàn > 200 BRL).
3. **Dữ liệu nào không được đi qua `postMessage`?** `.env`, `MCP_API_KEY` hay token bất kỳ, prompt
   và chain-of-thought, dữ liệu evidence thô/dữ liệu cá nhân của khách không cần cho việc duyệt
   (UI chỉ nhận ref, mã quyết định, số tiền, id entity). Iframe chạy `sandbox="allow-scripts"`
   (không same-origin) nên không đọc được gì của host ngoài các message.

---

## Bonus 2 · AG-UI: timeline điều tra và chat

Web app hai khung ([đề bài](../docs/advanced/02-ag-ui.md)): bên trái là timeline điều tra chạy
**chính `solve_case`** của bài nộp và stream qua SSE; bên phải là chat chỉ trả lời từ output đã có.
`solve_case` không bị sửa.

| Tệp | Nội dung |
|---|---|
| `agui/backend.py` | `ObservingGateway`, `ObservingTrace`, `AguiAgent` (investigate / chat), app Starlette `POST /agui` |
| `agui/index.html` | Frontend thuần: tự parse SSE từ `fetch` (`ReadableStream`), tự áp JSON Patch (add/replace/remove) |
| `agui/demo.py` | Demo Playwright + Chrome trên mock-server `--fault-rate 0.05` |
| `agui/screenshots/` | Ảnh timeline có retry và ảnh chat |
| `tests/test_agui.py` | 8 test: thứ tự event, dựng lại state, chat cùng `threadId`, retry, 3 kiểu `RUN_ERROR`, endpoint SSE |

### Ánh xạ sự kiện

| Nguồn | Event AG-UI |
|---|---|
| Bắt đầu / kết thúc | `RUN_STARTED`, `STATE_SNAPSHOT {status: running, timeline: [], tool_calls: [], output: null}` … `RUN_FINISHED` hoặc `RUN_ERROR` |
| Mỗi lời gọi MCP (`ObservingGateway.call/try_call`) | `TOOL_CALL_START` → `TOOL_CALL_ARGS` (`{case_id, args}`) → `TOOL_CALL_END` → `TOOL_CALL_RESULT` (chỉ `{status, evidence_ref, domain, found, retries}`, **không** có `data`) + `STATE_DELTA add /tool_calls/-` |
| `task_assigned` → agent | `STEP_STARTED` `<agent>:<decision_code>`; `handoff` của agent đó (hoặc `verification_completed` của verifier) → `STEP_FINISHED` cùng tên |
| Mỗi trace event | `STATE_DELTA add /timeline/-` (chỉ actor, event_type, target, decision_code, tool_name, thời gian) |
| Output cuối | `STATE_DELTA replace /output`, `replace /status = done`, `add /retries`; rồi `TEXT_MESSAGE_START/CONTENT+/END` tóm tắt |
| Lỗi (kể cả `NotImplementedError`, server MCP tắt, `case_id` sai) | đóng các step đang mở, `STATE_DELTA replace /status = error`, `RUN_ERROR` (không gửi gì sau đó) |

Số retry của từng lời gọi = `ResilientGateway.stats.retries` sau trừ trước lời gọi đó (các agent gọi
tuần tự trong một case nên phép trừ này chính xác).

Trace của demo ghi vào `traces/agui-trace.jsonl`, không đụng `traces/trace.jsonl` của bài nộp.

**Chat**: `AguiAgent.threads[threadId]` lưu output + trace của lần điều tra gần nhất trong thread.
Câu hỏi được phân loại thành một intent (refund, responsible, evidence, issue, conflict, actions).
Nếu `LLM_PROVIDER` được cấu hình, việc phân loại đi qua `llm_gateway.py`: model chỉ nhận **câu
hỏi**, không nhận dữ liệu case, và luôn có `fallback` bằng luật từ khoá. Câu trả lời luôn được dựng
từ output đã lưu, nên không thể bịa số. Thread chưa điều tra trả lời "Chưa có kết quả điều tra".

### Chạy

```sh
day24 mock-server --fault-rate 0.05            # terminal 1
python -m advanced.agui --root . --port 8770   # terminal 2, mở http://127.0.0.1:8770
python -m advanced.agui.demo --root .          # hoặc: demo tự động + ảnh chụp
pytest -q advanced/tests/test_agui.py
```

Test chạy `solve_case` thật trên các tool thật của mock Evidence Gateway
(`evidence_mock.server.build_server`) qua `mcp.Client` in-process, với một world nhỏ. Test retry
dùng `fault_rate=0.5`, seed 7.

### Câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Frontend là vùng tin cậy thấp nhất (trình duyệt,
   extension, log mạng). Toàn bộ `data` có id khách hàng, địa chỉ thanh toán… mà người xem timeline
   không cần. `evidence_ref` + `domain` + `found` đủ để thấy agent đã dùng bằng chứng gì, và ref có
   thể tra lại trong audit khi cần. Payload nhỏ cũng giúp stream nhanh, không phình state.
2. **`STATE_SNAPSHOT` so với `STATE_DELTA`?** Snapshot ở đầu mỗi run (state mới, client có thể
   đang giữ state của case trước), và gửi lại khi client kết nối lại hoặc lệch phiên bản (một patch
   áp lỗi, mất event). Delta cho mọi thay đổi nhỏ trong lúc chạy, ví dụ thêm một dòng timeline.
   Một lần điều tra ở đây có 1 snapshot và 20–30 delta (case 008: 22, case 021: 27).
3. **Người dùng đóng tab giữa chừng?** Generator SSE bị huỷ, và khối `finally` trong
   `AguiAgent.investigate` gọi `task.cancel()` cho lần điều tra đang chạy: không tốn thêm lời gọi
   MCP (vốn bị audit và tính efficiency), không để task mồ côi. Những gì đã ghi vào
   `agui-trace.jsonl` vẫn giữ để truy vết, còn output không được lưu vì run chưa hoàn tất.
