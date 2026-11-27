# GNS3 AI Lab

Cho phép AI agent trong VS Code (Cline, GitHub Copilot agent mode, hoặc client MCP bất kỳ) **điều khiển lab GNS3 một cách có kiểm soát**: xem topology, đọc trạng thái thiết bị, dựng lab từ YAML, và thay đổi cấu hình qua quy trình *đề xuất -> người duyệt -> áp dụng -> kiểm tra -> tự rollback*.

```
 VS Code (Cline / Copilot)  ──MCP/stdio──▶  gns3-ai-lab-mcp  ──REST──▶  GNS3 server (:3080)
        LLM: Gemini / Groq /                  │  safety classifier        └─ telnet console ▶ router/switch
        Ollama / OpenRouter ...               │  change manager (duyệt, backup, rollback, audit)
```

## Tính năng

| Thành phần | Chức năng |
|---|---|
| `src/gns3` | Client async cho GNS3 API v2 (project, node, template, link) + deploy topology từ YAML |
| `src/mcp_server` | MCP server 16 công cụ cho agent (không có tool đẩy config thô, không có tool tự duyệt) |
| `src/network/safety` | Phân loại lệnh SAFE / CAUTION / DANGEROUS / DESTRUCTIVE / FORBIDDEN, **fail-closed** |
| `src/network/change` | Change request lưu file JSON, duyệt bằng hash, backup, verify, rollback, audit log |
| `src/network/drivers` | Netmiko qua console telnet của GNS3 (hoặc SSH); driver tự chặn lệnh không an toàn |
| `src/cli` | `doctor`, `safety-check`, `topology deploy`, `changes`, `show-change`, `approve`, `reject` |

## Cài đặt

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"
copy .env.example .env          # chỉnh GNS3AI_GNS3_URL nếu cần
python -m src.cli.main doctor   # kiểm tra kết nối GNS3
pytest -q                       # 80 test
```

Mở GNS3 trước (Server mặc định `127.0.0.1:3080`). Hướng dẫn nối Cline / Copilot và chọn model miễn phí: **[docs/SETUP_CLINE.md](docs/SETUP_CLINE.md)**.

## Quy trình thay đổi cấu hình (agent KHÔNG tự duyệt được)

1. Agent gọi `propose_change` -> nhận `CR-XXXXXXXX`, risk level, bảng phân loại từng lệnh.
2. **Bạn** xem và duyệt trong terminal riêng: `python -m src.cli.main approve CR-XXXXXXXX` (gõ `APPROVE`).
3. Agent gọi `apply_change`: backup running-config -> đẩy config -> chạy `verify` -> nếu lỗi tự đẩy `rollback_commands`.
4. Backup nằm ở `.gns3ai/backups/<CR>/`, nhật ký ở `.gns3ai/audit.jsonl`.

Duyệt gắn với SHA-256 của nội dung: sửa file change sau khi duyệt sẽ bị từ chối khi chạy.

## Giới hạn cần biết

- Chỉ đẩy vào **running-config**, không tự `write memory`.
- Rollback chỉ tự động khi agent cung cấp `rollback_commands`; nếu không, hệ thống chỉ chỉ ra file backup để khôi phục thủ công.
- Phân loại lệnh dựa trên regex, không phải trình phân tích cú pháp IOS: nó chặn theo kiểu *không nhận ra thì coi là nguy hiểm*, nhưng không thay thế được việc bạn đọc diff trước khi duyệt.
- Tầng bảo vệ chống agent tự chạy `approve` dựa vào việc bạn **không bật auto-approve cho lệnh terminal** trong Cline.
- Driver được kiểm thử với console telnet giả lập, chưa thử trên thiết bị GNS3 thật (xem mục kiểm thử trong docs).

## Cấu trúc

```
.cline/ , .clinerules     chính sách cho agent
src/{gns3,mcp_server,network,cli,config.py}
labs/<tên>/topology.yaml  lab khai báo (ospf-basic, enterprise-3-tier)
tests/unit                80 test
```

MIT License
