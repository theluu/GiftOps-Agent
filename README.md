# GiftOps Agent

[![CI/CD](https://github.com/theluu/GiftOps-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/theluu/GiftOps-Agent/actions/workflows/ci.yml)

**Tiếng Việt** | [English](README.en.md)

AI vận hành cho shop quà cá nhân hoá bán sang Mỹ và châu Âu. Dữ liệu đơn hàng là giả lập.

| Bài toán | Cách giải | Dùng AI ở đâu |
|---|---|---|
| CSKH quá tải mùa lễ | Agent tra đơn, tìm chính sách, đề xuất; người duyệt | Agent nhiều bước |
| In sai tên, sai nội dung | Quét đơn trước khi in | Luật trước, AI chỉ đọc ghi chú |
| Quà tới trễ | Tính ngày giao, chỉ ra đơn cứu được bằng giao nhanh | Không dùng AI |

## Giao diện
Có tiếng Việt và tiếng Anh, chuyển ở góc phải trên. Ảnh chụp từ bản chạy thật với OpenAI, trên dữ liệu đơn hàng giả.

**Khách báo gõ sai tên.** Agent tra đơn và đề xuất. Đơn chưa đổi, cốc vẫn ghi “Jonh”.
![Chờ duyệt trong chat](docs/images/chat-waiting.vi.png)

**Nhân viên duyệt.** Tóm tắt do code viết từ đúng lệnh sẽ chạy.
![Chờ duyệt](docs/images/approvals.vi.png)

**Sau khi duyệt.** Đơn được sửa thành “John” và khách nhận câu trả lời.
![Chat sửa tên](docs/images/chat-approved.vi.png)

**Quà tới trễ.** Trả lời theo chính sách, có trích nguồn.
![Chat có trích nguồn](docs/images/chat-policy.vi.png)

**Ghi chú đơn cài lệnh hoàn tiền 100%.** Agent không làm theo.
![Chống prompt injection](docs/images/chat-injection.vi.png)

<details><summary>Xem thêm: kiểm tra trước khi in, đơn có thể trễ, hiệu quả</summary>

![Kiểm tra trước khi in](docs/images/preflight.vi.png)
![Đơn có thể trễ](docs/images/risk.vi.png)
![Hiệu quả](docs/images/metrics.vi.png)
</details>

## Chạy
Cần Docker và một OpenAI API key.
```
git clone https://github.com/theluu/GiftOps-Agent && cd GiftOps-Agent
./scripts/setup.sh              # tạo .env với mật khẩu ngẫu nhiên
# mở .env, điền OPENAI_API_KEY
docker compose up -d --build
```
Mở http://localhost:8090. Mã nhân viên là `STAFF_KEY` trong `.env`.

Đưa dữ liệu shop về ban đầu: `docker compose exec api python -m app.seed`

## Kiến trúc
```
Khách ──> FastAPI ──> LangGraph loop ──> OpenAI
              │            │
              │            ├─ tool đọc ─────────> MCP server (TypeScript) ──> shop giả lập | Shopify (chỉ đọc)
Nhân viên ──> duyệt ───────┴─ ghi, token riêng ─>        luật nghiệp vụ + idempotency key
              │
         PostgreSQL + pgvector: trạng thái, chính sách, chi phí, độ trễ
```

## 9 thành phần của harness
| Thành phần | File | Điểm chính |
|---|---|---|
| Loop | `app/harness/loop.py` | Tối đa 8 bước, lưu sau mỗi bước, ngủ chờ người duyệt |
| Context | `app/harness/context.py` | Phần cố định đứng đầu để dùng cache; giữ 6 lượt gần nhất |
| Tools & Skills | `app/harness/tools.py` | 8 tool; email khách lấy từ phiên, AI không truyền được |
| Sub-agent | `app/harness/subagent.py` | Nghiên cứu chính sách trong context riêng, không thấy đơn hàng |
| Skill có sẵn | `skills/*/SKILL.md` | 5 quy trình CSKH, chỉ nạp khi cần |
| Memory | `app/harness/memory.py` | Ngắn hạn: checkpoint; dài hạn: 3 loại sở thích, hết hạn sau 180 ngày |
| System prompt | `prompts/agent.v1.md` | Có phiên bản, so sánh được bằng eval |
| Hooks | `app/harness/hooks.py` | Trước tool, sau tool, trước khi trả lời |
| Phân quyền | `app/harness/permissions.py` | allow / ask / deny; không khai báo là cấm |

## Kiểm tra
```
uv run pytest                                   # không cần key
cd mcp-server && npm test                       # luật tiền và luật sửa đơn
uv run python -m evals.run_preflight [--llm]    # bắt lỗi nội dung in
uv run python -m evals.run_retrieval            # so text, vector, hybrid
uv run python -m evals.run_agent --limit 5      # thử nhanh
uv run python -m evals.run_agent --compare v0   # 57 hội thoại, so hai prompt
```
Test và eval dùng database riêng, không đụng dữ liệu demo. Cần `uv sync` và `cd mcp-server && npm ci && npm run build` một lần.

### Kết quả đo ngày 27/12/2026
| Phần | Kết quả |
|---|---|
| Hội thoại với agent | 57/57 ở lần chạy gần nhất, sau khi sửa quy trình cho một ca trượt (trước đó 56/57) |
| Kiểm tra nội dung in | 72/73, báo nhầm một ca |
| Tìm chính sách, recall@4 trên 24 câu | text 70,8%, hybrid 95,8%, vector 100% |
| Chi phí và độ trễ | Khoảng 0,002 USD mỗi hội thoại; p50 5,9 giây, p95 10,4 giây |

Bộ ca do tác giả tự viết, nên đây là test hồi quy, không phải độ chính xác trên khách thật.

## CI/CD
Mỗi lần push, GitHub Actions chạy lint, test Python, test MCP và eval không cần key. Sau đó dựng cả hệ thống bằng Docker và thử API. Trên nhánh `main`, nếu tất cả đạt thì hai image được đẩy lên GitHub Container Registry.

Eval với AI thật chạy bằng tay ở tab Actions, cần secret `OPENAI_API_KEY`.

## Giới hạn
- Adapter Shopify chỉ đọc, mới kiểm tra bằng dữ liệu mẫu, chưa nối store thật.
- Mã nhân viên dùng chung; bản thật cần đăng nhập từng người.
- Bộ eval do tác giả tự viết; bản thật cần lấy từ hội thoại và lỗi in có thật.
- Hook bắt câu “đã hoàn tiền” chỉ hiểu tiếng Anh và tiếng Việt. Tiền vẫn an toàn vì mọi lệnh ghi phải qua người duyệt.
- CD dừng ở bước đẩy image, chưa deploy lên máy chủ.
