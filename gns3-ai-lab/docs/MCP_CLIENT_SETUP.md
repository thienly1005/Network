# 🤖 MCP Client Setup (Cline, Copilot, Claude, ...)

MCP server cho phép AI agent tự động hóa end-to-end với GNS3 lab.

## 1. Cấu hình Cline (VS Code)

Thêm vào `.vscode/mcp.json` (hoặc settings của Cline extension):

```json
{
  "mcpServers": {
    "gns3-ai-lab": {
      "command": "python",
      "args": ["-m", "src.mcp_server"],
      "cwd": "D:/GNS3_AI/gns3-ai-lab",
      "env": {
        "PYTHONPATH": "D:/GNS3_AI/gns3-ai-lab/src",
        "GNS3AI_GNS3_URL": "http://127.0.0.1:3080",
        "GNS3AI_GNS3_USER": "admin",
        "GNS3AI_GNS3_PASSWORD": "<your-gns3-password>",
        "GNS3AI_DEVICE_USERNAME": "admin",
        "GNS3AI_DEVICE_PASSWORD": "admin",
        "GNS3AI_DEVICE_SECRET": "admin",
        "GNS3AI_DEVICE_TYPE": "cisco_ios_telnet"
      }
    }
  }
}
```

Hoặc chạy độc lập:
```bash
uv run python -m src.mcp_server
# hoặc
gns3-ai-lab-mcp
```

## 2. Danh sách 18 tools

| Nhóm | Tool | Mô tả |
|------|------|-------|
| **GNS3** | `gns3_status` | Kiểm tra kết nối GNS3 server |
| | `gns3_list_projects` | Liệt kê projects |
| | `gns3_open_project` | Mở project |
| | `gns3_list_nodes` | Liệt kê nodes + console port |
| | `gns3_list_links` | Liệt kê links |
| | `gns3_list_templates` | Liệt kê templates |
| | `gns3_start_node` | Khởi động node |
| | `gns3_stop_node` | Dừng node (cần confirm) |
| | `gns3_deploy_topology` | Deploy topology từ YAML string |
| | `gns3_deploy_topology_file` | Deploy topology từ file YAML (Phase 1/2) |
| **Device** | `device_show` | Chạy lệnh show/ping read-only |
| | `device_config_diff` | Diff running-config vs intended |
| | `device_backup_config` | Backup running-config |
| | `classify_command` | Phân loại mức độ an toàn lệnh |
| **Change** | `propose_change` | Đề xuất thay đổi (cần human approve) |
| | `get_change` | Xem chi tiết change request |
| | `list_changes` | Liệt kê tất cả changes |
| | `apply_change` | Áp dụng change đã được approve |

## 3. Workflow an toàn (Defense in Depth)

```
AI Agent
   │
   ├── device_show "show ip route"          ✅ SAFE - chạy ngay
   │
   ├── propose_change (config commands)     ⚠️ DANGEROUS - tạo ChangeRequest
   │      │
   │      ▼  Human runs: gns3-ai-lab approve CR-xxx
   │
   └── apply_change CR-xxx                  ✅ Chỉ sau khi human approve
```

**Quan trọng:** AI agent KHÔNG bao giờ được approve hoặc apply config tự alone. Con người phải confirm.

## 4. Ví dụ sử dụng (Cline chat)

```
Bạn: "Tạo lab Enterprise 3-tier từ file labs/enterprise-3-tier/topology.yaml"

Cline: Gọi gns3_deploy_topology_file("labs/enterprise-3-tier/topology.yaml", dry_run=True)
       → Hiển thị plan: 8 nodes, 9 links, 298 commands cần approval

Bạn: "Deploy lab này"

Cline: Gọi gns3_deploy_topology_file(..., dry_run=False)
       → Tạo project GNS3, tạo nodes + links, start nodes

Bạn: "Kiểm tra OSPF neighbor trên CORE-1"

Cline: Gọi device_show(project_id, "CORE-1", "show ip ospf neighbor")
       → Hiển thị output

Bạn: "Thay đổi IP loopback CORE-1 thành 10.0.0.10/32"

Cline: Gọi propose_change(title="Update CORE-1 loopback", device_commands={"CORE-1": ["interface loopback0", "ip address 10.0.0.10 255.255.255.0"]})
       → Tạo ChangeRequest, yêu cầu bạn approve

Bạn: (Chạy terminal: gns3-ai-lab approve CR-ABCD1234)

Bạn: "Áp dụng thay đổi"

Cline: Gọi apply_change("CR-ABCD1234")
       → Backup → Push config → Verify → Rollback nếu fail
```

## 5. Troubleshooting

| Lỗi | Nguyên nhân | Cách xử lý |
|-----|-------------|-------------|
| `GNS3Error: Cannot reach GNS3 server` | GNS3 chưa chạy | Mở GNS3 GUI, bật server |
| `GNS3Error: 401` | Sai user/pass | Kiểm tra `.env` |
| `CommandBlockedError` | Lệnh không an toàn | Dùng `device_show` chỉ cho lệnh read-only |
| `ChangeStateError` | Change chưa được approve | Chạy `gns3-ai-lab approve <CR-id>` trước |
