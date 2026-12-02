"""Neiro-NQ-Quant HUD / Tactical Terminal Module."""

__all__ = [
    "clean_val",
    "load_options_dataset",
    "build_plotly_terminal",
    "build_plotly_view_html",
    "generate_html_terminal",
    "build_and_export_dashboard",
    "render_neiro_orderflow_component",
]


def __getattr__(name: str):
    if name in ("clean_val", "load_options_dataset"):
        from .data_loader import clean_val, load_options_dataset
        return {"clean_val": clean_val, "load_options_dataset": load_options_dataset}[name]
    if name in ("build_plotly_terminal", "build_plotly_view_html"):
        from .plotly_panel import build_plotly_terminal, build_plotly_view_html
        return {"build_plotly_terminal": build_plotly_terminal, "build_plotly_view_html": build_plotly_view_html}[name]
    if name in ("generate_html_terminal", "build_and_export_dashboard"):
        from .html_dashboard import generate_html_terminal, build_and_export_dashboard
        return {"generate_html_terminal": generate_html_terminal, "build_and_export_dashboard": build_and_export_dashboard}[name]
    if name == "render_neiro_orderflow_component":
        from .neiro_terminal import render_neiro_orderflow_component
        return render_neiro_orderflow_component
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
