# Spec: Neiro-NQ-Quant (v4.0 — Đồng Bộ Kiến Trúc Neiro-Gold-Quant Cho Nasdaq)

> **Phiên bản:** v4.0 — 2-Panel Side-by-Side (ADR-032), Động Hóa Black-76 Client-Side (ADR-031), OTM Wall Lock, `_brentq` Thuần Python & Kiểm Toán Trung Thực Nguồn Dữ Liệu.  
> **Tài sản mục tiêu:** E-mini Nasdaq-100 Futures (`NQ` / `NQ=F`), Micro E-mini (`MNQ`), Cash Index (`^NDX` / `NAS100`), QQQ Options Proxy & `^VXN`.  
> **Tài liệu kiểm toán điểm mù:** [docs/system-honesty-audit.md](system-honesty-audit.md).

---

## 1. Kiến Trúc & Khả Năng Cốt Lõi (Synchronized with Gold-Quant v4.0)

1. **Tầng Thu Thập & Cổng Kiểm Định (`src/collector/`):**
   - `nasdaq_collector.py`: Thu thập chuỗi `QQQ` Options, tỷ giá `NQ=F`, `^NDX`, `^VXN` (CBOE Nasdaq-100 Volatility Index), `^IRX`, quy đổi sang điểm `NQ`.
   - `validator.py`: Cổng `validate_options_frame` chặn cứng chuỗi `total_oi <= 0` (lỗi thật của Yahoo trước giờ mở cửa Mỹ) để bảo toàn snapshot CSV hợp lệ (`data/options_prices_NQZ26.csv`), kèm `clean_and_sanitize_options_dataset` khử trùng strike và đảo bid/ask chéo.

2. **Tầng Basis, Phiên Globex & Cloud Worker Template (`src/quant_engine/basis.py`, `cloud/cloudflare-worker/`):**
   - Kiểm tra giờ giao dịch CME Equity Index Globex (`is_cme_globex_market_open`).
   - Ưu tiên `NEIRO_CLOUD_FEED_URL` / `[cloud].live_feed_worker_url` nếu người dùng đã deploy Worker Nasdaq; nếu chưa, dùng Yahoo `NQ=F` với cờ trung thực `feed_honesty = "DELAYED_YAHOO_10M"` (~10 phút trễ).

3. **Lõi Toán Black-76 & Vi Cấu Trúc Nasdaq (`src/quant_engine/`):**
   - **Zero Scipy Dependency:** `_brentq` Dekker-Brent thuần Python (`black76.py`, `dealer.py`) giải IV và Zero Gamma Flip ($S^*$) chọn nghiệm gần Spot nhất.
   - **OTM Wall Lock & Gamma-Weighted Walls:** Call Wall >= Spot, Put Wall <= Spot, xếp hạng theo `Power = OI × Gamma`, đo `Wall Siege Ratio = Vol / max(1, OI)`, phân loại `BOUNCE_WALL` vs `MAGNET_WALL`.
   - **Đặc thù Nasdaq (`institutional.py`, `synthetic.py`, `strategy.py`):**
     * Chu kỳ hợp đồng Quý CME: `H, M, U, Z` (Thứ 6 tuần thứ 3 của tháng 3, 6, 9, 12).
     * Cost-of-carry chỉ số: $F_0 = S_{\text{NDX}} \cdot e^{(r - q)T}$ với $q = 0.58\%$.
     * Equity Index Put Skew (`RR25`, `BF25`), Sizing theo `$20/pt` (`NQ`) & `$2/pt` (`MNQ`), ATR M5 `[8.0, 80.0]` pts, Hard SL >= `20.0` pts.
   - **Orderflow Proxies (`dealer.py`):** BVC CVD, VPIN 5 buckets, Kyle's Lambda OLS, Put-Call Parity Dislocation, Dynamic Liquidity Vacuum, Institutional FVGs & Post-Sweep.

4. **Giao Diện Cockpit v4.0 (`src/hud/`):**
   - **2-Panel Side-by-Side (`ADR-032`):** Panel Trái Lightweight Charts 4.2 (70%) + Panel Phải 6 cột `[VOL | FLOW | GEX | VEX | CHEX | THETA]` + `NQ STK` (30%), nút `Ẩn Profile`, `Mở rộng Chart`, `Lớp phủ: Tinh gọn/Đầy đủ`, `Cloud Feed`, `⚡ Sync NQ`.
   - **Client-Side Vectorized Black-76 (`ADR-031`):** `recomputeLiveGreeksAndWalls(liveSpot)` + Bisection Zero Gamma Flip + `computeVolumeProfile(candles)` (`POC/VAH/VAL`).
   - **Zero-BS Candles Policy:** Không dùng `Math.random()` sinh nến giả.
   - **Cockpit 3 Giây + KHỐI 4 Spine + KHỐI 6 4 Kèo + Drawers + Tab 2 Plotly 3-Panel.**

---

## 2. Lệnh Thực Thi Chuẩn

```bash
pip install -r requirements.txt
python -m pytest tests/ -v --tb=short
python -m src.hud.html_dashboard --source yfinance --basis 0.0
python -m src.main --basis 0.0
```
