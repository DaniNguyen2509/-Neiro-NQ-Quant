# Neiro-NQ-Quant Cloudflare Worker (Nasdaq Feed Relay Template)

Worker template đồng bộ kiến trúc `Neiro-Gold-Quant` (`ADR-030`) nhưng áp dụng riêng cho Nasdaq (`NQ=F` / `NAS100`):

## Điểm khác biệt & Lưu ý Trung thực (Blind Spots)
1. **Chưa cấu hình Secrets/OAuth cTrader cho Nasdaq:** Mặc định `FEED_MODE = "auto"` sẽ phục vụ nến Yahoo `NQ=F` (có `is_delayed: true`, trễ ~10 phút) qua CORS proxy miễn phí.
2. **Cảnh báo Basis nếu dùng cTrader `NAS100`:** Khác với Vàng (`XAUUSDF` khớp 0.0 basis với CME `GC`), Pepperstone cTrader thường cung cấp `NAS100` là **Cash Index CFD** (`^NDX`), lệch **~150–250 điểm** so với CME `NQ` Futures (`NQ=F`). Không nên chuyển `FEED_MODE = "ctrader_only"` trừ khi bạn đã kiểm chứng symbol trên tài khoản cTrader có khớp giá CME `NQ` hay cần cộng dynamic basis offset.

## Deploy nhanh
1. Cloudflare Dashboard -> Workers & Pages -> Import repo `Neiro-NQ-Quant`, Root/Path: `cloud/cloudflare-worker`, Deploy command: `npx wrangler deploy`.
2. Gắn URL Worker đã deploy vào `[cloud].live_feed_worker_url` trong `config/settings.toml` hoặc bấm nút `Cloud Feed` trên Terminal.
