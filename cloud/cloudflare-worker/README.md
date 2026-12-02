# Neiro-NQ-Quant Cloudflare Worker (Free Tier $0 · Real-Time Relay)

Worker chạy 2 giai đoạn giống kiến trúc `Neiro-Gold-Quant` (`ADR-030`) nhưng thiết kế riêng cho Nasdaq:

1. **Chế độ mặc định (`FEED_MODE = "auto"`):** Khi chưa nạp token cTrader, Worker tự động phục vụ nến `NQ=F` qua Yahoo Finance (`is_delayed: true`, trễ ~10 phút) để hệ thống không bị chết nguồn nến (`503`).
2. **Chế độ 0 giây (`cTrader Open API` WebSocket `wss://demo.ctraderapi.com:5036`):** Ngay khi gắn `CTRADER_CLIENT_ID`, `CTRADER_CLIENT_SECRET` và cấp quyền chỉ đọc (`scope=accounts`) qua `/auth/url`, Worker bật kết nối WebSocket 0s với Pepperstone Demo.
   - `CTRADER_SYMBOL = "AUTO"` tự kiểm tra xem tài khoản Pepperstone của bạn có mã **Futures CFD Nasdaq** (`NAS100F`, `NQ100F`, `US100F`, `NQ`) hay không; nếu không sẽ chọn **`NAS100`** (Cash Index CFD) và xuất thêm endpoint `/symbols` để kiểm chứng toàn bộ mã Nasdaq trên tài khoản.
   - `BASIS_OFFSET`: Nếu Pepperstone chỉ có `NAS100` (Cash CFD bám theo `^NDX`), có thể đặt `BASIS_OFFSET` trong Cloudflare Worker Variables để dịch tọa độ nến về CME `NQ` (hoặc chỉnh trực tiếp ô Basis trên HUD).

## Cách tạo App trên cTrader & Deploy (Không cần cài CLI trên máy)

1. Vào [cTrader Open API Applications](https://openapi.ctrader.com/apps) -> bấm **`+ Add new app`**:
   - **Application name:** `Neiro NQ Feed`
   - **Redirect URI:** `https://neiro-nq-feed.dani-wind2509.workers.dev/callback`
2. Vào [Cloudflare Dashboard](https://dash.cloudflare.com/) -> **Workers & Pages -> Create application -> Import a repository**:
   - Chọn repo `-Neiro-NQ-Quant`
   - **Project name:** `neiro-nq-feed`
   - **Deploy command:** `npx wrangler deploy`
   - **Path:** `cloud/cloudflare-worker`
3. Trong **Settings -> Variables and Secrets**, thêm 2 Secret (tuyệt đối không đưa lên GitHub):
   - `CTRADER_CLIENT_ID`
   - `CTRADER_CLIENT_SECRET`
4. Mở `https://neiro-nq-feed.dani-wind2509.workers.dev/auth/url` để lấy link cấp quyền (`scope=accounts`), bấm Accept bằng tài khoản **Demo Pepperstone** -> kiểm tra kết quả tại `/health` và `/symbols`.
5. Gắn URL Worker vào `[cloud].live_feed_worker_url` trong `config/settings.toml` hoặc bấm nút **`Cloud Feed`** trên Terminal.
