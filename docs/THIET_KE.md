# GiftOps Agent: thiết kế (27/12/2026)

## Mục đích
Dự án cá nhân: giải bài toán vận hành của shop bán quà cá nhân hoá, không chỉ gọi được LLM.

## Ba bài toán, ba mức AI
| Nỗi đau | Giải pháp | Vì sao |
|---|---|---|
| CSKH quá tải mùa lễ | **Agent** (LangGraph) | Câu hỏi mở, phải tự chọn tra gì tiếp theo |
| In sai tên, sai nội dung | **Workflow cố định**: luật trước, LLM sau | Các bước biết trước; luật rẻ và lặp lại được |
| Quà tới trễ dịp lễ | **Code thuần** | Là phép tính ngày; LLM chỉ làm sai thêm |

## Nguyên tắc
1. LLM không có tool ghi. Nó chỉ đề xuất; người duyệt; backend mới ghi.
2. Luật tiền và luật sửa đơn nằm trong MCP server, chạy cả lúc đề xuất lẫn lúc ghi.
3. Email khách do phiên đăng nhập gắn vào tool, LLM không truyền được.
4. Mỗi lần ghi có idempotency key: gọi lại không hoàn tiền hai lần.
5. Mọi truy cập đơn hàng đi qua MCP. Đổi sang Shopify thật chỉ sửa một chỗ.

## Phương án đã cân nhắc
- Chatbot RAG đơn thuần: thiếu xử lý đơn.
- Nhiều agent (CrewAI): khó đo, khó giới hạn quyền, chưa cần.
- **Chọn:** một agent, một workflow, một phép tính, chung lớp MCP.

## Không làm
Không tự hoàn tiền, không tự sửa tên khách, không deploy cloud, chưa ghi vào Shopify thật.
