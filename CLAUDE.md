# CLAUDE.md

Luật làm việc trong kho Neiro-NQ-Quant (v4.0 — Đồng bộ kiến trúc Neiro-Gold-Quant cho Nasdaq).

Nguồn sự thật: [docs/spec.md](docs/spec.md), [docs/architecture.md](docs/architecture.md), và [docs/system-honesty-audit.md](docs/system-honesty-audit.md).
Chỗ nào tài liệu nói khác **mã nguồn** thì **mã nguồn đúng**.

---

## 1. Thành phần cốt lõi
| Thành phần | Vai trò | Đường dẫn |
|---|---|---|
| **Quant Engine** | Black-76, pure-Python `_brentq` Zero Gamma, OTM Gamma Walls, Orderflow BVC/VPIN/Kyle, Strategy KHỐI 6 | `src/quant_engine/` |
| **Collector & Validator** | QQQ/NQ collector, `^VXN`, chặn dữ liệu `OI = 0` (`validate_options_frame`) | `src/collector/` |
| **Basis & Tape** | Globex hours, Cloud Worker optional + honest Yahoo `NQ=F` fallback | `src/quant_engine/basis.py` |
| **HUD v4.0** | 2-Panel Side-by-Side (ADR-032), Client-side Vectorized Greeks (ADR-031), 3s Cockpit, KHỐI 4/6 | `src/hud/` |
| **Cloudflare Worker** | Template relay Nasdaq (`/api/yahoo_nq`, `FEED_MODE = "auto"`) | `cloud/cloudflare-worker/` |

## 2. Luật không được phá
1. **Honesty Mandate:** Không giả lập nến random-walk (`generateRealisticNqCandles` chỉ trả 1 nến neo tĩnh); không gắn nhãn 0s cho Yahoo `NQ=F` trễ 10 phút; không ghi đè CSV bằng chain `OI = 0`.
2. **OTM Wall Lock & `_brentq`:** Call Wall >= Spot, Put Wall <= Spot; Zero Gamma Flip giải bằng `_brentq` thuần Python chọn nghiệm gần Spot nhất.
3. **Zero-Waste Mandate:** Giữ toàn bộ repo `< 15 MB`, xóa sạch file tạm sau khi xong việc.
4. **Performance:** Python CPU < 5%, RAM cố định; JavaScript client-side Greeks < 1ms/tick.
