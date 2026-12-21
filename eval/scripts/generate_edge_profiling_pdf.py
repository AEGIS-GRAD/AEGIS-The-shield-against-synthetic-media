"""
eval/scripts/generate_edge_profiling_pdf.py
===========================================
Generates the AEGIS Edge Hardware Profiling PDF report strictly from measured
CSV artifacts (`engine/benchmark/results_edge_profiling.csv` and
`engine/benchmark/results_edge_batch_profiling.csv`).

All hardcoded benchmark arrays (`340.64`, `373.52`, `217.34`, `5.2%`, `5.5%`, etc.)
have been removed (`M3-L5`). Missing or empty CSV inputs fail closed with a clear
`FileNotFoundError` / `ValueError`.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PARETO_CSV = REPO_ROOT / "engine" / "benchmark" / "results_edge_profiling.csv"
DEFAULT_BATCH_CSV = REPO_ROOT / "engine" / "benchmark" / "results_edge_batch_profiling.csv"
DOCS_DIR = REPO_ROOT / "docs" / "reports"
DEFAULT_OUTPUT_PDF = DOCS_DIR / "AEGIS_Edge_Hardware_Profiling_Guide.pdf"
IMG_DIR = DOCS_DIR / "figures"
SLA_BUDGET_MS = 266.67


def load_edge_profiling_csvs(
    pareto_csv: Path = DEFAULT_PARETO_CSV,
    batch_csv: Path = DEFAULT_BATCH_CSV,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Loads measured Pareto and batching CSV tables, failing closed if missing or empty."""
    if not pareto_csv.is_file():
        raise FileNotFoundError(
            f"Required Pareto CSV missing at {pareto_csv}. Run `python engine/benchmark/profile_edge_hardware.py` first."
        )
    if not batch_csv.is_file():
        raise FileNotFoundError(
            f"Required batch profiling CSV missing at {batch_csv}. Run `python engine/benchmark/profile_edge_hardware.py` first."
        )

    with pareto_csv.open("r", encoding="utf-8", newline="") as handle:
        pareto_rows = list(csv.DictReader(handle))
    with batch_csv.open("r", encoding="utf-8", newline="") as handle:
        batch_rows = list(csv.DictReader(handle))

    if not pareto_rows:
        raise ValueError(f"Pareto CSV is empty: {pareto_csv}")
    if not batch_rows:
        raise ValueError(f"Batch profiling CSV is empty: {batch_csv}")

    required_pareto_cols = {
        "configuration",
        "precision",
        "kernel_fusion",
        "latency_b1_ms",
        "window_16f_ms",
        "spatial_mean_ms",
        "rppg_mean_ms",
        "realtime_ratio",
        "throughput_b16_fps",
        "peak_ram_mb",
        "eer",
        "status",
        "emulation_tag",
        "source_scores_csv",
    }
    missing_p = sorted(required_pareto_cols - set(pareto_rows[0].keys()))
    if missing_p:
        raise ValueError(f"{pareto_csv} missing required columns: {missing_p}")

    return pareto_rows, batch_rows


def generate_pareto_chart(pareto_rows: List[Dict[str, Any]], output_path: Path) -> None:
    """Generates Latency vs Accuracy Pareto Frontier plot from measured CSV rows."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(6.4, 2.7), dpi=300)
    palette = ["#EF4444", "#F59E0B", "#10B981", "#3B82F6"]
    markers = ["o", "s", "*", "D"]

    lats = [float(r["window_16f_ms"]) for r in pareto_rows]
    eers = [float(r["eer"]) * 100.0 for r in pareto_rows]

    x_max = max(max(lats) * 1.15, SLA_BUDGET_MS * 1.3)
    y_min = max(0.0, min(eers) - 1.0)
    y_max = max(eers) + 2.0

    ax.axvline(SLA_BUDGET_MS, color="#DC2626", linestyle="--", linewidth=1.4, label=f"Real-Time SLA Limit ({SLA_BUDGET_MS:.2f} ms)")
    ax.fill_betweenx([y_min, y_max], 0, SLA_BUDGET_MS, color="#ECFDF5", alpha=0.7, label="Passing Real-Time Region (RTR <= 1.0)")
    ax.fill_betweenx([y_min, y_max], SLA_BUDGET_MS, x_max, color="#FEF2F2", alpha=0.5, label="Exceeds Budget (RTR > 1.0)")

    for idx, row in enumerate(pareto_rows):
        lat = float(row["window_16f_ms"])
        eer_pct = float(row["eer"]) * 100.0
        col = palette[idx % len(palette)]
        mk = markers[idx % len(markers)]
        ax.scatter(lat, eer_pct, color=col, s=130, marker=mk, zorder=5, edgecolors="#1E293B", linewidth=1.1)
        ax.annotate(
            f"{row['configuration']}\n{lat:.1f} ms | {eer_pct:.2f}% EER",
            (lat, eer_pct),
            textcoords="offset points",
            xytext=(0, 10 if idx % 2 == 0 else -24),
            ha="center",
            fontsize=7.2,
            fontweight="bold",
            color="#0F172A",
            bbox=dict(boxstyle="round,pad=0.2", fc="#FFFFFF", ec=col, lw=1.0, alpha=0.95),
        )

    ax.set_xlim(0, x_max)
    ax.set_ylim(y_min, y_max)
    ax.set_xlabel("Mean 16-Frame Window Latency (ms)", fontsize=8.2, fontweight="bold")
    ax.set_ylabel("Measured Fused EER (%)", fontsize=8.2, fontweight="bold")
    ax.set_title("Edge Pareto Frontier (Measured from Raw CSV)", fontsize=9.5, fontweight="bold")
    ax.grid(True, linestyle=":", alpha=0.6)
    ax.legend(loc="upper right", fontsize=7.0, framealpha=0.9)
    plt.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=300)
    plt.close(fig)


def generate_subsystem_breakdown(pareto_rows: List[Dict[str, Any]], output_path: Path) -> None:
    """Generates stacked bar chart comparing measured Spatial vs rPPG execution times."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(6.4, 2.2), dpi=300)

    categories = [r["configuration"] for r in pareto_rows]
    spatial = [float(r["spatial_mean_ms"]) for r in pareto_rows]
    rppg = [float(r["rppg_mean_ms"]) for r in pareto_rows]
    y_pos = np.arange(len(categories))

    ax.barh(y_pos, spatial, 0.42, label="Spatiotemporal Inference (Video Swin-Tiny)", color="#3B82F6")
    ax.barh(y_pos, rppg, 0.42, left=spatial, label="Temporal rPPG (Welch PSD)", color="#8B5CF6")
    ax.axvline(SLA_BUDGET_MS, color="#DC2626", linestyle="--", linewidth=1.4, label=f"Budget ({SLA_BUDGET_MS:.2f} ms)")

    max_tot = max((s + r for s, r in zip(spatial, rppg)), default=SLA_BUDGET_MS)
    for idx, row in enumerate(pareto_rows):
        tot = float(row["window_16f_ms"])
        ax.text(tot + 8, idx, f"{tot:.1f} ms ({row['status']})", va="center", ha="left", fontsize=7.0, fontweight="bold")

    ax.set_yticks(y_pos)
    ax.set_yticklabels(categories, fontsize=7.5, fontweight="bold")
    ax.set_xlim(0, max(max_tot * 1.35, SLA_BUDGET_MS * 1.25))
    ax.set_xlabel("Latency per Window Step (ms)", fontsize=8.2, fontweight="bold")
    ax.set_title("Measured Pipeline Latency Decomposition", fontsize=9.5, fontweight="bold")
    ax.grid(axis="x", linestyle=":", alpha=0.6)
    ax.legend(loc="lower right", fontsize=6.8)
    plt.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=300)
    plt.close(fig)


def build_pdf_document(
    pareto_csv: Path = DEFAULT_PARETO_CSV,
    batch_csv: Path = DEFAULT_BATCH_CSV,
    output_pdf: Path = DEFAULT_OUTPUT_PDF,
) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.pdfgen import canvas
    from reportlab.platypus import (
        HRFlowable,
        Image,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    class NumberedCanvas(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            num_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self.draw_header_footer(num_pages)
                super().showPage()
            super().save()

        def draw_header_footer(self, page_count: int) -> None:
            self.saveState()
            self.setFont("Helvetica", 7.5)
            self.setFillColor(colors.HexColor("#64748B"))
            self.drawString(54, 34, "Project AEGIS — CSV-Verified Edge Hardware Profiling Report")
            self.drawRightString(8.5 * inch - 54, 34, f"Page {self._pageNumber} of {page_count}")
            self.restoreState()

    pareto_rows, batch_rows = load_edge_profiling_csvs(pareto_csv, batch_csv)
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)

    pareto_img = IMG_DIR / "pareto_frontier.png"
    breakdown_img = IMG_DIR / "latency_breakdown.png"
    generate_pareto_chart(pareto_rows, pareto_img)
    generate_subsystem_breakdown(pareto_rows, breakdown_img)

    doc = SimpleDocTemplate(
        str(output_pdf),
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=48,
        bottomMargin=48,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("TitleS", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=6)
    h1_style = ParagraphStyle("H1S", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=11, leading=14, spaceBefore=8, spaceAfter=4)
    body_style = ParagraphStyle("BodyS", parent=styles["Normal"], fontName="Helvetica", fontSize=8, leading=11, spaceAfter=4)

    story = [
        Paragraph("AEGIS Edge Hardware Profiling Report (CSV-Verified)", title_style),
        Paragraph(
            f"<b>Pareto CSV Source:</b> {pareto_csv.name} | <b>Batch CSV Source:</b> {batch_csv.name} | "
            f"<b>EER Source:</b> {pareto_rows[0]['source_scores_csv']}",
            body_style,
        ),
        HRFlowable(width="100%", thickness=1.0, color=colors.HexColor("#1E3A8A"), spaceAfter=8),
        Paragraph("1. Measured Pareto Frontier Table", h1_style),
    ]

    p_table_data = [["Configuration", "Precision", "Fusion", "B=1 (ms)", "16F Win (ms)", "RTR", "Fused EER", "RAM (MB)", "Status"]]
    for row in pareto_rows:
        p_table_data.append(
            [
                row["configuration"],
                row["precision"],
                row["kernel_fusion"],
                f"{float(row['latency_b1_ms']):.2f}",
                f"{float(row['window_16f_ms']):.2f}",
                f"{float(row['realtime_ratio']):.4f}",
                f"{float(row['eer'])*100:.2f}%",
                f"{float(row['peak_ram_mb']):.2f}",
                row["status"],
            ]
        )
    t_pareto = Table(p_table_data, repeatRows=1)
    t_pareto.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.2),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ]
        )
    )
    story.extend([t_pareto, Spacer(1, 8), Image(str(pareto_img), width=6.4 * inch, height=2.7 * inch), Spacer(1, 6), Image(str(breakdown_img), width=6.4 * inch, height=2.2 * inch), PageBreak()])

    story.append(Paragraph("2. Measured Dynamic Batching Sweep", h1_style))
    b_table_data = [["Configuration", "Batch Size", "p50 (ms)", "p90 (ms)", "p95 (ms)", "Mean (ms)", "Throughput (FPS)", "ms / Frame"]]
    for brow in batch_rows:
        b_table_data.append(
            [
                brow["configuration"],
                str(brow["batch_size"]),
                f"{float(brow['p50_ms']):.2f}",
                f"{float(brow['p90_ms']):.2f}",
                f"{float(brow['p95_ms']):.2f}",
                f"{float(brow['mean_ms']):.2f}",
                f"{float(brow['throughput_fps']):.1f}",
                f"{float(brow['latency_per_frame_ms']):.2f}",
            ]
        )
    t_batch = Table(b_table_data, repeatRows=1)
    t_batch.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.2),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ]
        )
    )
    story.append(t_batch)

    doc.build(story, canvasmaker=NumberedCanvas)
    print(f"Generated CSV-backed PDF report: {output_pdf}")
    return output_pdf


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate CSV-verified Edge Hardware Profiling PDF.")
    parser.add_argument("--pareto-csv", type=Path, default=DEFAULT_PARETO_CSV)
    parser.add_argument("--batch-csv", type=Path, default=DEFAULT_BATCH_CSV)
    parser.add_argument("--output-pdf", type=Path, default=DEFAULT_OUTPUT_PDF)
    args = parser.parse_args()
    build_pdf_document(args.pareto_csv, args.batch_csv, args.output_pdf)


if __name__ == "__main__":
    main()
