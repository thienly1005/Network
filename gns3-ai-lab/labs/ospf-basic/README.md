# ospf-basic

Lab nhỏ nhất để thử toàn bộ vòng lặp AI agent.

## Prompt mẫu cho Cline

> Dùng gns3_list_templates để xem template có sẵn, sau đó deploy `labs/ospf-basic/topology.yaml`
> (dry_run trước). Khi tôi đồng ý thì tạo thật và start R1, R2. Chờ boot xong, dùng device_show
> kiểm tra interface. Sau đó propose_change: IP 10.0.12.1/30 và 10.0.12.2/30 trên Gi0/0, OSPF area 0,
> có rollback và verify `show ip ospf neighbor` expect `FULL`. Đợi tôi approve rồi mới apply.

## Luồng chuẩn

1. `gns3_deploy_topology` (dry_run) -> (đồng ý) -> `dry_run=false, start=true`
2. `device_show` ... (đọc trạng thái)
3. `propose_change` -> bạn chạy `gns3-ai-lab approve CR-xxxxxxxx` trong terminal riêng
4. `apply_change` -> backup, push, verify, tự rollback nếu lỗi
