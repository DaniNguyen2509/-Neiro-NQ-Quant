# BÁO CÁO KIỂM TOÁN TRUNG THỰC & ĐIỂM MÙ HỆ THỐNG NEIRO-NQ-QUANT (v4.0)

> **Ngày kiểm toán:** 2026-12-02  
> **Đối chiếu kiến trúc:** `Neiro-Gold-Quant` v4.0 (`ADR-030`, `ADR-031`, `ADR-032`) áp dụng cho **Nasdaq-100 (`NQ` / `MNQ` / `QQQ`)**.  
> **Nguyên tắc:** Không giả lập, không lấp liếm độ trễ dữ liệu hay giới hạn hạ tầng.

---

## 1. NHỮNG GÌ ĐÃ ĐỒNG BỘ THẬT 100% VỚI KIẾN TRÚC NEIRO-GOLD-QUANT v4.0

| Tầng Kiến Trúc | Thành Phần Đã Đồng Bộ Cho Nasdaq | Căn Cứ Mã Nguồn |
|---|---|---|
| **Lõi Toán & Brent Solver** | `_brentq` thuần Python (không phụ thuộc `scipy`), `solve_black76_iv`, `compute_exact_gamma_flip` chọn nghiệm gần Spot nhất | [black76.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/black76.py), [dealer.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/dealer.py) |
| **OTM Wall Lock & Gamma Power** | Khóa `Call Wall >= Spot` và `Put Wall <= Spot`, xếp hạng `Power = OI × Gamma`, `Wall Siege Ratio = Vol / OI` | [dealer.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/dealer.py), [engine.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/engine.py) |
| **Vật Lý Thị Trường Nasdaq** | Equity Index Put Skew (`RR25` / `BF25`), Cổ tức `q = 0.58%`, Multiplier `$20` (`NQ`) / `$2` (`MNQ`), Chu kỳ Quý CME `H, M, U, Z` (thứ 6 tuần thứ 3), chỉ số `^VXN` | [institutional.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/institutional.py), [synthetic.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/quant_engine/synthetic.py) |
| **Validator Chặn `OI = 0`** | `validate_options_frame` kiểm tra `total_oi > 0` và dải strike trước khi ghi CSV, chặn lỗi pre-market `OI = 0` từ Yahoo | [validator.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/collector/validator.py), [data_loader.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/hud/data_loader.py) |
| **2-Panel Side-by-Side + ADR-031/032** | Chart nến 70% bên trái (`POC/VAH/VAL`, Air Pockets, Walls) + Panel 6 cột `[VOL \| FLOW \| GEX \| VEX \| CHEX \| THETA]` bên phải + `recomputeLiveGreeksAndWalls` trên JS + Cockpit 3 giây + KHỐI 4 + KHỐI 6 | [neiro_terminal.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/hud/neiro_terminal.py), [html_dashboard.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/hud/html_dashboard.py) |
| **Zero-BS Candles Policy** | Xóa bỏ hoàn toàn hàm sinh nến random-walk giả (`Math.random()`); fallback chỉ trả 1 nến neo phẳng duy nhất | [neiro_terminal.py](file:///C:/Users/Daniel/Documents/My-Projects/Neiro-NQ-Quant/src/hud/neiro_terminal.py) |

---

## 2. PHÂN TÍCH CÁC ĐIỂM MÙ KHÔNG THỂ THỰC HIỆN / KHÔNG ĐƯỢC PHÉP GIẢ LẬP

1. **Điểm mù #1 — Luồng Nến 0s Real-Time (Cloudflare Worker + Pepperstone cTrader):**
   - `Neiro-Gold-Quant` có Worker đã deploy thật (`neiro-gold-feed`) kèm OAuth Secrets (`CTRADER_CLIENT_ID`, `CTRADER_CLIENT_SECRET`, Refresh Token) đọc cặp `XAUUSDF` (0-basis so với CME `GC`).
   - Trên `Neiro-NQ-Quant`, workspace không có tài khoản/OAuth secrets Cloudflare & cTrader của anh, và **chưa kiểm chứng được Pepperstone cTrader có mã Futures CFD Nasdaq 0-basis hay chỉ có Cash Index CFD (`NAS100`)**.
   - Ngoài giờ Mỹ (`15:24 VN`), kiểm chứng thực tế cho thấy `yfinance` `NQ=F` **trễ đúng 10 phút** (`03:14 ET` khi đồng hồ là `03:24 ET`). Do đó, hệ thống **không xóa `yfinance`** như Gold mà giữ chế độ `FEED_MODE = "auto"` kèm nhãn cảnh báo **`YAHOO NQ=F (~10m DELAY)`** trên HUD và JSON — tuyệt đối không gắn nhãn giả 0s.

2. **Điểm mù #2 — Nguồn Options Chain: `QQQ` Proxy (`yfinance`) vs CME `NQ` Futures Options (`Barchart`):**
   - `Neiro-Gold-Quant` cào trực tiếp CME `GCZ26` Options từ Barchart bằng Playwright.
   - Ở Nasdaq, `yfinance` `QQQ` có 0DTE hàng ngày nhưng là **proxy ETF** (kiểu Mỹ, chịu cổ tức & phí quỹ, bước strike `$1`/`$5` nhân `~41x` ra mốc lẻ không trùng bước `25`/`50` của CME `NQ`). Hơn nữa ngoài giờ RTH Mỹ, `QQQ` đóng băng ở 16:00 ET trong khi `NQ=F` chạy 24h, và **kiểm chứng trực tiếp lúc `15:24 VN` cho thấy cả `QQQ` và `^NDX` trên Yahoo đều trả `openInterest = 0`** trong cửa sổ refresh trước giờ Mỹ!
   - Vì vậy `validator.py` đã được cài để **từ chối dữ liệu `OI = 0`**, bảo toàn snapshot CSV hợp lệ gần nhất thay vì phá hỏng dữ liệu, và HUD hiển thị rõ banner `OPTIONS PROXY: QQQ × (NQ/QQQ)`.

3. **Điểm mù #3 — Orderflow Tick Level 2 / Time & Sales:**
   - Giống như `Neiro-Gold-Quant`, toàn bộ `CVD`, `VPIN`, `Kyle's Lambda`, `Wall Siege Ratio` đều là **proxy thống kê từ nến M1 (BVC) và OI chốt EOD 1 lần/ngày**, không phải dữ liệu sổ lệnh Level 2 / MDP 3.0 CME. Nếu nến từ Yahoo trễ 10 phút hoặc có bar `volume = 0` ngoài phiên RTH, độ nhạy BVC/VPIN sẽ giảm mạnh.

4. **Điểm mù #4 — Thành phần ngoài Web Terminal (`MT5 EA/Indicators`, `TradingView Pine`, `Lean 4 Proofs`):**
   - `Neiro-NQ-Quant` không chứa mã nguồn `.mq5`/`.ex5`, `.pine`, hay thư mục `proofs/` (và máy cục bộ không cài Lean 4 compiler để verify; đồng thời giữ tổng dung lượng repo `< 15 MB` theo Zero-Waste Mandate).
