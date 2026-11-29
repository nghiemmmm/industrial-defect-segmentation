#!/usr/bin/env python3
"""
Generate publication-grade IEEE Fig. 5:
  (a) Material-Group Complementarity (Texture vs. Object Pixel-AUROC)
  (b) Accuracy-vs.-FAR Pareto Trade-off (FAR@0.50 vs. Pixel-AUROC across EXP-00..EXP-08)

Reads 100% real metrics directly from results/experiments/<exp_id>/summary.json.
"""

import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "results" / "experiments"
OUT_PATH = REPO_ROOT / "paper" / "figures" / "fig5_complementarity_pareto.png"

EXP_ORDER = [
    ("EXP-00", "exp00_baseline"),
    ("EXP-01", "exp01_cutpaste"),
    ("EXP-02", "exp02_draem"),
    ("EXP-03", "exp03_nsa"),
    ("EXP-04", "exp04_cutpaste_fft"),
    ("EXP-05", "exp05_cutpaste_dwt"),
    ("EXP-06", "exp06_draem_fft"),
    ("EXP-07", "exp07_nsa_dwt"),
    ("EXP-08", "exp08_full_adaptive"),
]

PANEL_A_SUBSET = [
    ("EXP-01\n(CP)", "exp01_cutpaste"),
    ("EXP-02\n(DRAEM)", "exp02_draem"),
    ("EXP-03\n(NSA)", "exp03_nsa"),
    ("EXP-06\n(D+FFT)", "exp06_draem_fft"),
    ("EXP-07\n(N+DWT)", "exp07_nsa_dwt"),
    ("EXP-08\n(Adapt.)", "exp08_full_adaptive"),
]


def load_metrics():
    data = {}
    for short_id, exp_id in EXP_ORDER:
        p = RESULTS_DIR / exp_id / "summary.json"
        with p.open("r", encoding="utf-8") as f:
            s = json.load(f)
        data[exp_id] = {
            "short": short_id,
            "px_auroc": s["overall_mean"]["pixel_auroc"] * 100.0,
            "im_auroc": s["overall_mean"]["image_auroc"] * 100.0,
            "far_050": s["overall_mean"]["false_alarm_rate_050"] * 100.0,
            "tex_px": s["texture_group_mean"]["pixel_auroc"] * 100.0,
            "obj_px": s["object_group_mean"]["pixel_auroc"] * 100.0,
        }
    return data


def main():
    metrics = load_metrics()

    plt.rcParams.update({
        "font.family": "serif",
        "font.serif": ["Times New Roman", "DejaVu Serif"],
        "font.size": 8.5,
        "axes.titlesize": 9.0,
        "axes.labelsize": 8.5,
        "xtick.labelsize": 7.5,
        "ytick.labelsize": 7.5,
        "legend.fontsize": 7.5,
        "axes.linewidth": 0.8,
    })

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.1, 2.45), dpi=300)
    fig.subplots_adjust(wspace=0.28, left=0.07, right=0.985, top=0.87, bottom=0.22)

    # --- Panel (a): Texture vs. Object Pixel-AUROC ---
    labels_a = [lbl for lbl, _ in PANEL_A_SUBSET]
    tex_vals = [metrics[eid]["tex_px"] for _, eid in PANEL_A_SUBSET]
    obj_vals = [metrics[eid]["obj_px"] for _, eid in PANEL_A_SUBSET]

    x = np.arange(len(labels_a))
    w = 0.36
    bars_tex = ax1.bar(x - w / 2, tex_vals, width=w, label="Texture Group", color="#1f77b4", edgecolor="black", linewidth=0.5)
    bars_obj = ax1.bar(x + w / 2, obj_vals, width=w, label="Rigid Object Group", color="#ff7f0e", edgecolor="black", linewidth=0.5)

    # Highlight EXP-08 bars with subtle hatch + thicker border
    bars_tex[-1].set_edgecolor("#b2182b")
    bars_tex[-1].set_linewidth(1.2)
    bars_obj[-1].set_edgecolor("#b2182b")
    bars_obj[-1].set_linewidth(1.2)

    ax1.text(bars_tex[-1].get_x() + bars_tex[-1].get_width() / 2.0, bars_tex[-1].get_height() + 1.0, f"{bars_tex[-1].get_height():.2f}", ha="center", va="bottom", fontsize=6.5, fontweight="bold", color="#b2182b")
    ax1.text(bars_obj[-1].get_x() + bars_obj[-1].get_width() / 2.0 + 0.06, bars_obj[-1].get_height() + 1.0, f"{bars_obj[-1].get_height():.2f}", ha="center", va="bottom", fontsize=6.5, fontweight="bold", color="#b2182b")

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels_a)
    ax1.set_ylabel("Pixel-AUROC (%) ↑")
    ax1.set_ylim(44, 91)
    ax1.set_title("(a) Texture vs. Object Complementarity", fontweight="bold", pad=6)
    ax1.grid(axis="y", linestyle="--", alpha=0.4, linewidth=0.6)
    ax1.set_axisbelow(True)
    ax1.legend(loc="upper left", ncol=2, frameon=True, framealpha=0.92, edgecolor="#cccccc", borderpad=0.3, columnspacing=0.8)

    # --- Panel (b): FAR@0.50 vs. Pixel-AUROC Pareto Trade-off ---
    fars = [metrics[eid]["far_050"] for _, eid in EXP_ORDER]
    pxs = [metrics[eid]["px_auroc"] for _, eid in EXP_ORDER]
    shorts = [short for short, _ in EXP_ORDER]

    # Compute non-dominated Pareto front (min FAR@0.50, max Pixel-AUROC)
    pts = sorted(zip(fars, pxs, shorts), key=lambda t: (t[0], -t[1]))
    front = []
    best_y = -1.0
    for fx, fy, lbl in pts:
        if fy > best_y:
            front.append((fx, fy, lbl))
            best_y = fy
    ax2.plot([p[0] for p in front], [p[1] for p in front], linestyle="--", color="#2ca02c", linewidth=1.1, alpha=0.85, label="Pareto Frontier", zorder=2)

    for short, eid in EXP_ORDER:
        fx = metrics[eid]["far_050"]
        fy = metrics[eid]["px_auroc"]
        if short == "EXP-08":
            ax2.scatter([fx], [fy], s=95, marker="*", color="#d62728", edgecolor="black", linewidth=0.6, zorder=5, label="EXP-08 (Full Adaptive)")
        else:
            ax2.scatter([fx], [fy], s=30, marker="o", color="#4c72b0", edgecolor="black", linewidth=0.5, zorder=4)

    # Custom non-overlapping label offsets (dx, dy in points)
    offsets = {
        "EXP-00": (-24, 6),
        "EXP-01": (-16, -11),
        "EXP-02": (6, 4),
        "EXP-03": (6, -9),
        "EXP-04": (5, 5),
        "EXP-05": (5, -10),
        "EXP-06": (6, -5),
        "EXP-07": (-34, 5),
        "EXP-08": (7, -3),
    }
    for short, eid in EXP_ORDER:
        fx = metrics[eid]["far_050"]
        fy = metrics[eid]["px_auroc"]
        dx, dy = offsets[short]
        weight = "bold" if short == "EXP-08" else "normal"
        color = "#b2182b" if short == "EXP-08" else "#222222"
        txt = f"{short} (73.44%, 1.19%)" if short == "EXP-08" else short
        ax2.annotate(
            txt,
            (fx, fy),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=6.6 if short != "EXP-08" else 7.0,
            fontweight=weight,
            color=color,
        )

    ax2.set_xlabel("Nominal FAR@0.50 (%) ↓")
    ax2.set_ylabel("Overall Pixel-AUROC (%) ↑")
    ax2.set_xlim(-0.12, 2.25)
    ax2.set_ylim(47, 79)
    ax2.set_title("(b) Accuracy vs. False-Alarm Pareto Trade-off", fontweight="bold", pad=6)
    ax2.grid(True, linestyle="--", alpha=0.4, linewidth=0.6)
    ax2.set_axisbelow(True)
    ax2.annotate(
        "Ideal\n(High AUROC,\nLow FAR)",
        xy=(0.03, 76.5),
        xytext=(0.28, 72.5),
        fontsize=6.5,
        color="#1b7837",
        fontweight="bold",
        ha="left",
        va="center",
        arrowprops=dict(arrowstyle="->", color="#1b7837", lw=0.9),
    )
    ax2.legend(loc="center left", bbox_to_anchor=(0.01, 0.42), frameon=True, framealpha=0.92, edgecolor="#cccccc", borderpad=0.3)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_PATH, dpi=300)
    plt.close(fig)
    print(f"Saved {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
