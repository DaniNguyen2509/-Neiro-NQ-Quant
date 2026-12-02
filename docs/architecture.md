# Kiến Trúc Hệ Thống: Neiro-NQ-Quant v4.0 (Đồng Bộ Neiro-Gold-Quant Cho Nasdaq)

> **Phiên bản:** v4.0 (2-Panel Side-by-Side ADR-032 + Client-Side Black-76 ADR-031 + Validator OI Gate + System Honesty Audit)  
> **Tài sản:** CME E-mini Nasdaq-100 (`NQ` / `MNQ`), `^NDX`, `QQQ` Options Proxy, `^VXN`.

---

## I. SƠ ĐỒ KIẾN TRÚC 5 TẦNG

```
+-----------------------------------------------------------------------------+
| TẦNG 1: NGUỒN DỮ LIỆU & CỔNG TRUNG THỰC (HONEST INGESTION)                  |
|  - Options Chain: yfinance QQQ proxy -> NQ (chỉ nhận khi total_oi > 0)      |
|  - Validator Gate (validator.py): Chặn OI=0 pre-market, giữ CSV hợp lệ      |
|  - Spot/Candles: Cloudflare Worker Nasdaq (nếu cấu hình) hoặc Yahoo NQ=F    |
|    gắn cờ trung thực `DELAYED_YAHOO_10M`                                    |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| TẦNG 2: QUANT ENGINE & BLACK-76 CORE (src/quant_engine/)                    |
|  - black76.py / dealer.py: _brentq thuần Python (không cần scipy)           |
|  - OTM Wall Lock & Gamma Power (Call Wall >= Spot, Put Wall <= Spot)        |
|  - synthetic.py: Chu kỳ Quý CME NQ (H, M, U, Z - 3rd Friday)                |
|  - institutional.py: Put Skew RR25/BF25, ^VXN VRP, MNQ/NQ Risk Sizing       |
|  - strategy.py / level_state.py: KHỐI 6 4 Kèo (ATR M5, Hard SL >= 20 pts)   |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| TẦNG 3: CLIENT-SIDE VECTORIZED GREEKS & VOLUME PROFILE (ADR-031 / ADR-032)  |
|  - recomputeLiveGreeksAndWalls(liveSpot): Tái tính GEX/VEX/CHEX & Bisection |
|    Zero Gamma Flip ngay trên JS (<1ms)                                      |
|  - computeVolumeProfile(candles): POC / VAH / VAL (bin 10 pts NQ)           |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| TẦNG 4: TACTICAL COCKPIT v4.0 & DUAL-VIEW HUD (src/hud/)                    |
|  - Tab 1: 2-Panel Side-by-Side (Chart 70% + Matrix 6 Cột 30%)               |
|  - Tab 2: 3-Panel Plotly Quant Price Ladder                                 |
|  - 3-Second Command Bar + KHỐI 4 Spine + KHỐI 6 4 Kèo + Drawers <details>   |
+--------------------------------------+--------------------------------------+
                                       |
                                       v
+-----------------------------------------------------------------------------+
| TẦNG 5: CI/CD & XUẤT BẢN (GitHub Actions & Pages, < 15MB Zero-Waste)        |
|  - Xuất: index.html, exports/index.html, exports/latest_nq_dashboard.html,  |
|    version.json, exports/version.json, exports/nq_tactical_levels.json      |
+-----------------------------------------------------------------------------+
```

## II. ĐIỂM MÙ & RANH GIỚI TRUNG THỰC

Xem phân tích chi tiết tại [docs/system-honesty-audit.md](system-honesty-audit.md):
1. Chưa có Cloudflare Worker + cTrader OAuth token sống riêng cho Nasdaq -> không giả lập luồng 0s.
2. `QQQ` Options qua `yfinance` là proxy ETF kiểu Mỹ, có cửa sổ trả `OI=0` trước giờ Mỹ -> `validator.py` chặn ghi đè.
3. CVD/VPIN/Kyle là xấp xỉ thống kê BVC trên nến OHLCV, không phải CME Level 2 MDP 3.0.
