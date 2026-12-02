# Neiro-NQ-Quant v4.0 — E-mini Nasdaq-100 Quantitative Terminal

Hệ thống định lượng vi mô dòng tiền Market Maker và Cockpit tác chiến cho **E-mini Nasdaq-100 (`NQ` / `MNQ` / `QQQ` / `^VXN`)**, đã được đồng bộ kiến trúc theo chuẩn **Neiro-Gold-Quant v4.0** (`ADR-030`, `ADR-031`, `ADR-032`).

## Kiến Trúc Đã Đồng Bộ
- **2-Panel Side-by-Side (`ADR-032`):** Biểu đồ nến sạch 70% bên trái (`POC / VAH / VAL`, Air Pockets, Call/Put Wall, Zero Gamma Flip) + Panel 6 cột `[VOL | FLOW | GEX | VEX | CHEX | THETA]` bên phải.
- **Client-Side Vectorized Black-76 (`ADR-031`):** `recomputeLiveGreeksAndWalls` + Bisection Zero Gamma Flip trực tiếp trên JS (`<1ms`).
- **Pure-Python `_brentq` & OTM Wall Lock:** Giải Zero Gamma Flip gần Spot nhất không cần `scipy`; khóa cứng `Call Wall >= Spot` và `Put Wall <= Spot` theo `Gamma Power = OI × Gamma`.
- **Validator Gate (`src/collector/validator.py`):** Chặn cứng lỗi `total_oi <= 0` từ `yfinance` pre-market để bảo vệ `data/options_prices_NQZ26.csv`.
- **Honesty Mandate (`docs/system-honesty-audit.md`):** Xóa bỏ nến random-walk giả (`Math.random()`), gắn nhãn rõ `DELAYED_YAHOO_10M` khi chưa kết nối Cloudflare Worker 0s.

## Chạy Nhanh
```bash
pip install -r requirements.txt
python -m pytest tests/ -v --tb=short
python -m src.hud.html_dashboard --source yfinance --basis 0.0
```
