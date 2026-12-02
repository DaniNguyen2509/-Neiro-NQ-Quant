"""
Neiro-NQ-Quant: Main Execution Pipeline.
Collects Nasdaq Options (QQQ -> NQ via yfinance), computes Black-76 Greeks & GEX/VEX/CHEX matrix,
evaluates Level State Machine, exports tactical JSON, and renders Dual-View Dark Terminal Dashboard.
100% Cloud-Native, Zero-Waste & ASCII/UTF-8 Compliant.
"""
import os
import sys
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
import argparse
import datetime
import shutil
from typing import Optional

from src.hud.html_dashboard import build_and_export_dashboard


def run_pipeline(
    export_html: bool = True,
    output_html: str = "exports/latest_nq_dashboard.html",
    output_json: str = "exports/nq_tactical_levels.json",
    basis: float = 0.0,
    input_csv: Optional[str] = None,
    multiplier: float = 20.0,
    spot: Optional[float] = None,
) -> None:
    print("=" * 80)
    print("[*] [Neiro-NQ-Quant] Starting E-mini Nasdaq Quant Pipeline (QQQ -> NQ=F)")
    print("=" * 80)

    output_paths = [output_html, "exports/index.html", "index.html"] if export_html else [output_html]
    print(f"[*] Processing Black-76 Quant Matrix (Basis: {basis:+0.1f}, Multiplier: {multiplier})...")
    build_and_export_dashboard(
        csv_path=input_csv or "data/options_prices_NQZ26.csv",
        output_paths=output_paths,
        basis=basis,
        multiplier=multiplier,
        source="csv" if input_csv else "yfinance",
        spot=spot,
        json_output_path=output_json,
        write_root_artifacts=True,
    )

    drive_root = None
    if os.path.exists(r"H:\My Drive\Neiro-NQ"):
        drive_root = r"H:\My Drive\Neiro-NQ"
    elif os.path.exists("/content/drive/MyDrive/Neiro-NQ"):
        drive_root = "/content/drive/MyDrive/Neiro-NQ"

    if drive_root:
        try:
            if os.path.exists(output_json):
                shutil.copy(output_json, os.path.join(drive_root, "nq_tactical_levels.json"))
            if export_html and os.path.exists(output_html):
                shutil.copy(output_html, os.path.join(drive_root, "latest_nq_dashboard.html"))
            print(f"[+] Synchronized dashboard & JSON to Google Drive: {drive_root}")
        except Exception as e:
            print(f"[!] Warning: Could not mirror to Drive root: {e}")

    print("=" * 80)
    print("[DONE] Cloud Pipeline completed successfully!")
    print("=" * 80)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Neiro-NQ-Quant Execution Pipeline")
    parser.add_argument("--export-html", action="store_true", default=True, help="Export interactive HTML dashboard")
    parser.add_argument("--output-html", default="exports/latest_nq_dashboard.html", help="Path to output HTML file")
    parser.add_argument("--output-json", default="exports/nq_tactical_levels.json", help="Path to output JSON feed")
    parser.add_argument("--input-csv", default=None, help="Path to pre-scraped options CSV")
    parser.add_argument("--basis", type=float, default=0.0, help="Spot MT5 Basis offset (Spot_MT5 = Spot_Futures - basis)")
    parser.add_argument("--multiplier", type=float, default=20.0, help="Contract multiplier (20 for NQ, 2 for MNQ)")
    parser.add_argument("--spot", type=float, default=None, help="Explicit market futures price override")
    parser.add_argument("--loop", type=int, default=0, help="Sync loop interval in seconds (e.g. 300 for 5 mins). Default 0 (run once)")

    args = parser.parse_args()

    if args.loop > 0:
        import time
        print(f"[*] [Loop Mode] Auto-synchronizing every {args.loop}s ({args.loop/60:.1f} mins). Press Ctrl+C to stop.")
        while True:
            try:
                run_pipeline(
                    export_html=args.export_html,
                    output_html=args.output_html,
                    output_json=args.output_json,
                    basis=args.basis,
                    input_csv=args.input_csv,
                    multiplier=args.multiplier,
                    spot=args.spot,
                )
                next_time = (datetime.datetime.now() + datetime.timedelta(seconds=args.loop)).strftime("%H:%M:%S")
                print(f"[*] Sleeping {args.loop}s... Next sync at {next_time}\n")
                time.sleep(args.loop)
            except KeyboardInterrupt:
                print("\n[!] Auto-sync stopped by user.")
                break
            except Exception as e:
                print(f"[!] Warning in loop execution ({e}). Retrying in {args.loop}s...")
                time.sleep(args.loop)
    else:
        run_pipeline(
            export_html=args.export_html,
            output_html=args.output_html,
            output_json=args.output_json,
            basis=args.basis,
            input_csv=args.input_csv,
            multiplier=args.multiplier,
            spot=args.spot,
        )

