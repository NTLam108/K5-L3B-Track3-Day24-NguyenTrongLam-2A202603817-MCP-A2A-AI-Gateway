# Bonus 1 · MCP Apps: `case-review`

MCP server cho người vận hành duyệt kết quả của agent trước khi nộp
([đề bài](../docs/advanced/01-mcp-apps.md)). Server chỉ **đọc** `outputs/` và `traces/`, chỉ
**ghi** `review/flags.jsonl`; không gọi Evidence Gateway, không tạo hay sửa `ev_...`.

| Tệp | Nội dung |
|---|---|
| `case_review/server.py` | `build_server(root)`: `MCPServer("case-review")` + extension `Apps` |
| `case_review/review.html` | UI `ui://case-review/review.html` (HTML thuần, tự chứa, JSON-RPC qua `postMessage`) |
| `case_review/demo_host.py` | Host demo tối giản: sidebar + iframe `sandbox="allow-scripts"` + cầu nối JSON-RPC |
| `case_review/demo.py` | Demo tự động bằng Playwright + Chrome: duyệt 3 case, flag 1 case, chụp ảnh |
| `case_review/screenshots/` | Ảnh chụp của demo |
| `tests/test_case_review.py` | Test bằng client in-process `mcp.Client(server)` |

## Tool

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

## Chạy

Cài: `python -m pip install -e ".[dev,advanced]"`. Chạy từ thư mục gốc repo, sau `day24 run`.

```sh
pytest -q advanced/tests                                     # 15 test in-process
python -m advanced.case_review --root .                      # stdio (cho host MCP desktop)
python -m advanced.case_review --root . --http --port 8002   # Streamable HTTP: http://127.0.0.1:8002/mcp
python -m advanced.case_review.demo_host --root . --port 8765   # mở http://127.0.0.1:8765
pip install playwright && python -m advanced.case_review.demo --root .   # demo tự động + ảnh chụp
```

Với host chính thức `examples/basic-host` của
[ext-apps](https://github.com/modelcontextprotocol/ext-apps): chạy server ở chế độ `--http`, rồi
trỏ basic-host tới `http://127.0.0.1:8002/mcp`.

## Giao thức phía UI (đã cài đặt trong `review.html`)

1. View → Host: request `ui/initialize` (`appInfo`, `appCapabilities`, `protocolVersion: 2026-01-26`).
2. View → Host: `ui/notifications/initialized`.
3. Host → View: `ui/notifications/tool-input`, rồi `ui/notifications/tool-result` (`structuredContent`).
4. View → Host: `tools/call` `flag_case` (và `review_case` để mở case khác ngay trong UI).
5. View → Host: `ui/notifications/size-changed` qua `ResizeObserver`.

Chỉ nhận message có `event.source === window.parent`; render bằng `createElement` + `textContent`
(không dùng `innerHTML`); không tải script ngoài.

## Câu hỏi thảo luận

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
