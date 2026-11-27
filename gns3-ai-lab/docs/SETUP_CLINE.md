# Nối AI agent trong VS Code với GNS3

## 1. Chuẩn bị

1. Mở GNS3, xác nhận Server chạy (Edit > Preferences > Server, mặc định `127.0.0.1:3080`).
2. Cài dự án (xem README), rồi `python -m src.cli.main doctor` phải báo `OK GNS3 server ...`.
3. Trong GNS3 phải có **template** cho thiết bị bạn dùng (IOSv, IOU, Dynamips c7200...). Tên template dùng trong `topology.yaml`.
4. Console của node GNS3 là telnet, thường **không có username/password**: để trống các biến `GNS3AI_DEVICE_*`.
   Image dùng AAA/enable secret thì điền vào `.env`.

## 2. Cline

1. Cài extension **Cline**.
2. Biểu tượng MCP Servers (trên thanh Cline) -> *Configure MCP Servers* -> dán nội dung `docs/cline_mcp_settings.example.json`, sửa đường dẫn tới `.venv\Scripts\gns3-ai-lab-mcp.exe`.
3. Mở Cline Settings -> **Auto-approve**:
   - chỉ bật các tool đọc (danh sách `alwaysAllow` trong file mẫu);
   - **KHÔNG** bật auto-approve cho: *Execute terminal commands*, `apply_change`, `gns3_stop_node`, `gns3_deploy_topology`.
4. Cline tự đọc `.clinerules` ở thư mục gốc dự án: nó chứa quy trình bắt buộc cho agent.

## 3. GitHub Copilot (agent mode)

File `.vscode/mcp.json` đã có sẵn trong dự án (đường dẫn kiểu Windows `.venv/Scripts/...exe`; trên Linux/macOS đổi thành `.venv/bin/gns3-ai-lab-mcp`) (VS Code -> Copilot Chat -> chế độ Agent -> Tools). Copilot sẽ hỏi xác nhận từng lần gọi tool.

## 4. Chọn model (LLM)

Cline hỗ trợ nhiều provider. Với MCP, chất lượng **tool calling** quan trọng hơn tốc độ.

| Provider trong Cline | Ghi chú |
|---|---|
| Google Gemini (AI Studio API key) | Có gói miễn phí, context dài; thường là lựa chọn miễn phí đáng thử đầu tiên |
| Groq | Rất nhanh, nhưng giới hạn token/phút thấp; Cline gửi context lớn nên dễ chạm giới hạn |
| Ollama (chạy local) | Không giới hạn nhưng tốn RAM/GPU, cạnh tranh với GNS3; model nhỏ hay gọi tool sai |
| OpenRouter / DeepSeek | Trả phí rất rẻ; thường ổn định hơn cho tool calling |

Hạn mức miễn phí và tên model thay đổi thường xuyên: kiểm tra trang chính thức của nhà cung cấp. Nếu model hay gọi sai tham số tool, thử model khác trước khi nghi ngờ dự án.

## 5. Thử nghiệm đầu tiên

Dán prompt trong `labs/ospf-basic/README.md` vào Cline. Kết quả mong đợi:

1. Agent gọi `gns3_list_templates` và `gns3_deploy_topology` (dry run) và hỏi bạn.
2. Sau khi tạo + start node (đợi IOSv boot 1-3 phút), agent đọc trạng thái bằng `device_show`.
3. Agent `propose_change` -> bạn chạy `python -m src.cli.main approve CR-...` -> agent `apply_change`.

## 6. Xử lý sự cố

| Triệu chứng | Cách xử lý |
|---|---|
| `GNS3ConnectionError` | GNS3 chưa chạy hoặc sai `GNS3AI_GNS3_URL` |
| `Node X is stopped; start it first` | Gọi `gns3_start_node`, đợi boot |
| `ReadTimeout` / `Pattern not detected` khi `device_show` | Thiết bị còn đang boot hoặc console đang ở màn hình hỏi (VD "initial configuration dialog"): mở console trong GNS3, gõ `no`, rồi thử lại |
| `CommandBlockedError` | Lệnh không phải read-only: dùng `propose_change` |
| `Refusing: approval needs an interactive terminal` | Chạy `approve` trong terminal thật của bạn, không qua agent |
| Agent "quên" quy trình | Nhắc nó đọc `.clinerules`; bắt đầu task mới nếu context quá dài |

## 7. Điều chưa được kiểm chứng

Mã được kiểm thử bằng 80 test đơn vị, một phiên MCP thật qua stdio và một router giả lập qua telnet. Chưa được thử với GNS3 server và image thiết bị thật: hãy chạy lab `ospf-basic` trước khi tin cậy cho việc khác và báo lại nếu gặp lỗi.
