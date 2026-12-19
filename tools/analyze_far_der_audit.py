#!/usr/bin/env python3
"""
Phase 1 Zero-Retrain FAR-DER Audit — Local CPU Analyzer & Diagnostic Reporter.

Reads raw per-image scores exported by `tools/audit_far_der_inference.py`
(`{exp_id}_clean_scores.csv` and `{exp_id}_mvtec_c_scores.csv`) and generates:
  1. Overall summary tables (both Macro-average over 6 categories and Pooled over 722 images)
     with Mask mAP@50, Image-AUROC@0.001 vs @0.01 comparison, FAR/DER/Recall/F1/F2,
     FAR@90%Recall, FAR@95%Recall, DET-AUC, and post-hoc oracle factory cost optima.
  2. Per-category breakdown tables (focusing on EXP-08 at tau=0.25 & 0.50 + all models).
  3. MVTec-AD-C FAR vs. DER diagnostic tables across Sev 1-3 and Sev 4-5 tiers.
  4. Four publication-quality PNG figures (DET curves, EXP-08 per-category FAR-DER,
     factory cost curves, and MVTec-AD-C FAR-vs-DER comparison).
  5. Honest diagnostic Markdown report (`PHASE1_DIAGNOSTIC_REPORT.md`) explicitly
     noting that cost-optimal thresholds tau*_r on the test split are post-hoc oracle points.
"""

import argparse
import glob
import json
import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    HAS_MATPLOTLIB = True
except ImportError:
    plt = None
    HAS_MATPLOTLIB = False
import numpy as np
import pandas as pd

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from evaluation.far_der_metrics import (
    compute_operating_curve,
    compute_threshold_metrics,
    summarize_score_pair,
)

EXP_ORDER = [
    "exp00_baseline",
    "exp01_cutpaste",
    "exp02_draem",
    "exp03_nsa",
    "exp04_cutpaste_fft",
    "exp05_cutpaste_dwt",
    "exp06_draem_fft",
    "exp07_nsa_dwt",
    "exp08_full_adaptive",
]

EXP_LABELS = {
    "exp00_baseline": "EXP-00 (CutPaste, ρ=0)",
    "exp01_cutpaste": "EXP-01 (CutPaste)",
    "exp02_draem": "EXP-02 (DRAEM)",
    "exp03_nsa": "EXP-03 (NSA)",
    "exp04_cutpaste_fft": "EXP-04 (CP+FFT)",
    "exp05_cutpaste_dwt": "EXP-05 (CP+DWT)",
    "exp06_draem_fft": "EXP-06 (DRAEM+FFT)",
    "exp07_nsa_dwt": "EXP-07 (NSA+DWT)",
    "exp08_full_adaptive": "EXP-08 (Adaptive)",
}

CATEGORY_ORDER = ["grid", "carpet", "tile", "screw", "pill", "bottle"]

SUBGROUP_MAP = {
    "grid": "Periodic Texture",
    "carpet": "Stochastic Texture",
    "tile": "Stochastic Texture",
    "screw": "Rigid Object",
    "pill": "Rigid Object",
    "bottle": "Rigid Object",
}


def _load_legacy_seg_metrics(legacy_results_dir: str, exp_id: str) -> Dict[str, Optional[float]]:
    """
    Reads `mask_mAP50` and `pixel_auroc` from `results/experiments/{exp_id}/summary.json`,
    with fallback to `results/ablation_summary.csv` so segmentation metrics are never None.
    """
    out: Dict[str, Optional[float]] = {"mask_mAP50": None, "pixel_auroc": None}
    path = os.path.join(legacy_results_dir, exp_id, "summary.json")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            ov = data.get("overall_mean", {})
            if ov.get("mask_mAP50") is not None:
                out["mask_mAP50"] = round(float(ov["mask_mAP50"]), 4)
            if ov.get("pixel_auroc") is not None:
                out["pixel_auroc"] = round(float(ov["pixel_auroc"]), 4)
            return out
        except Exception:
            pass

    # Fallback to results/ablation_summary.csv
    csv_fallback = os.path.join(os.path.dirname(os.path.abspath(legacy_results_dir)), "ablation_summary.csv")
    if not os.path.isfile(csv_fallback):
        csv_fallback = os.path.join(PROJECT_ROOT, "results", "ablation_summary.csv")
    if os.path.isfile(csv_fallback):
        try:
            ab_df = pd.read_csv(csv_fallback)
            sub = ab_df[ab_df["Experiment"] == exp_id]
            if not sub.empty:
                out["mask_mAP50"] = round(float(sub["Mask_mAP50"].iloc[0]), 4)
                out["pixel_auroc"] = round(float(sub["Pixel_AUROC"].iloc[0]), 4)
        except Exception:
            pass
    return out


def _df_to_markdown(df: pd.DataFrame) -> str:
    """Converts DataFrame to Markdown table without requiring optional tabulate dependency."""
    cols = list(df.columns)
    header = "| " + " | ".join(str(c) for c in cols) + " |"
    sep = "| " + " | ".join("---" for _ in cols) + " |"
    rows = []
    for _, row in df.iterrows():
        vals = []
        for c in cols:
            v = row[c]
            if isinstance(v, float):
                vals.append(f"{v:.4f}" if not np.isnan(v) else "N/A")
            else:
                vals.append(str(v))
        rows.append("| " + " | ".join(vals) + " |")
    return "\n".join([header, sep] + rows)


def analyze_clean_scores(
    scores_dir: str,
    legacy_results_dir: str,
) -> Dict[str, Any]:
    """Computes Macro (6-cat), Pooled (722-img), and Per-Category summaries for all clean CSVs."""
    clean_files = sorted(glob.glob(os.path.join(scores_dir, "*_clean_scores.csv")))
    if not clean_files:
        raise FileNotFoundError(f"No `*_clean_scores.csv` files found in {scores_dir}")

    exp_dfs: Dict[str, pd.DataFrame] = {}
    for fp in clean_files:
        df = pd.read_csv(fp)
        exp_id = str(df["experiment_id"].iloc[0])
        exp_dfs[exp_id] = df

    ordered_exps = [e for e in EXP_ORDER if e in exp_dfs] + [e for e in sorted(exp_dfs) if e not in EXP_ORDER]

    pooled_rows = []
    macro_rows = []
    per_cat_rows = []
    curves_by_exp: Dict[str, Dict[str, np.ndarray]] = {}

    for exp_id in ordered_exps:
        df = exp_dfs[exp_id]
        seg_metrics = _load_legacy_seg_metrics(legacy_results_dir, exp_id)
        legacy_map50 = seg_metrics["mask_mAP50"]
        legacy_px_auroc = seg_metrics["pixel_auroc"]

        # 1. Pooled (all 722 images combined)
        def_scores = df.loc[df["is_anomaly"] == 1, "max_conf"].to_numpy(dtype=np.float64)
        good_scores = df.loc[df["is_anomaly"] == 0, "max_conf"].to_numpy(dtype=np.float64)
        pooled_summary = summarize_score_pair(def_scores, good_scores)
        pooled_row = {
            "experiment_id": exp_id,
            "mask_mAP50": legacy_map50,
            "pixel_auroc": legacy_px_auroc,
            **pooled_summary,
        }
        pooled_rows.append(pooled_row)

        curves_by_exp[exp_id] = compute_operating_curve(def_scores, good_scores, num_thresholds=99)

        # 2. Per-category summaries
        cat_summaries = []
        cats_present = [c for c in CATEGORY_ORDER if c in set(df["category"])]
        for cat in cats_present:
            sub = df[df["category"] == cat]
            c_def = sub.loc[sub["is_anomaly"] == 1, "max_conf"].to_numpy(dtype=np.float64)
            c_good = sub.loc[sub["is_anomaly"] == 0, "max_conf"].to_numpy(dtype=np.float64)
            cs = summarize_score_pair(c_def, c_good)
            grp = str(sub["group"].iloc[0]) if "group" in sub.columns else "Unknown"
            row = {
                "experiment_id": exp_id,
                "category": cat,
                "group": grp,
                "subgroup": SUBGROUP_MAP.get(cat, grp),
                **cs,
            }
            per_cat_rows.append(row)
            cat_summaries.append(cs)

        # 3. Macro-average across 6 categories
        numeric_keys = [
            "image_auroc_001", "image_auroc_01", "image_auroc_delta", "det_auc",
            "far_025", "der_025", "recall_025", "precision_025", "f1_025", "f2_025",
            "far_050", "der_050", "recall_050", "precision_050", "f1_050", "f2_050",
            "far_at_90_recall", "far_at_95_recall",
            "zero_score_defect_ratio", "zero_score_good_ratio",
            "cost_ratio_1_val", "cost_ratio_1_far", "cost_ratio_1_der",
            "cost_ratio_5_val", "cost_ratio_5_far", "cost_ratio_5_der",
            "cost_ratio_10_val", "cost_ratio_10_far", "cost_ratio_10_der",
        ]
        macro_row: Dict[str, Any] = {
            "experiment_id": exp_id,
            "mask_mAP50": legacy_map50,
            "pixel_auroc": legacy_px_auroc,
            "num_categories": len(cat_summaries),
        }
        for k in numeric_keys:
            macro_row[k] = round(float(np.mean([c[k] for c in cat_summaries])), 4) if cat_summaries else 0.0
        macro_row["cats_achievable_90"] = sum(1 for c in cat_summaries if c["achievable_90_above_zero"])
        macro_row["cats_achievable_95"] = sum(1 for c in cat_summaries if c["achievable_95_above_zero"])
        macro_rows.append(macro_row)

    return {
        "ordered_exps": ordered_exps,
        "pooled_df": pd.DataFrame(pooled_rows),
        "macro_df": pd.DataFrame(macro_rows),
        "per_cat_df": pd.DataFrame(per_cat_rows),
        "curves_by_exp": curves_by_exp,
    }


def analyze_mvtec_c_scores(scores_dir: str) -> Optional[pd.DataFrame]:
    """Aggregates MVTec-AD-C FAR vs. DER metrics by (experiment, corruption, tier)."""
    c_files = sorted(glob.glob(os.path.join(scores_dir, "*_mvtec_c_scores.csv")))
    if not c_files:
        return None

    tier_rows = []
    for fp in c_files:
        df = pd.read_csv(fp)
        exp_id = str(df["experiment_id"].iloc[0])
        for corr in sorted(df["corruption"].unique()):
            for tier_name, sevs in [("Sev 1-3", [1, 2, 3]), ("Sev 4-5", [4, 5])]:
                sub = df[(df["corruption"] == corr) & (df["severity"].isin(sevs))]
                if sub.empty:
                    continue
                # Average per-severity metrics within the tier (consistent with Table V protocol)
                sev_metrics = []
                for sev in sevs:
                    s_sub = sub[sub["severity"] == sev]
                    if s_sub.empty:
                        continue
                    d_sc = s_sub.loc[s_sub["is_anomaly"] == 1, "max_conf"].to_numpy(dtype=np.float64)
                    g_sc = s_sub.loc[s_sub["is_anomaly"] == 0, "max_conf"].to_numpy(dtype=np.float64)
                    m025 = compute_threshold_metrics(d_sc, g_sc, 0.25)
                    m050 = compute_threshold_metrics(d_sc, g_sc, 0.50)
                    s_sum = summarize_score_pair(d_sc, g_sc)
                    sev_metrics.append({
                        "far_025": m025["far"],
                        "der_025": m025["der"],
                        "recall_025": m025["recall"],
                        "f2_025": m025["f2"],
                        "far_050": m050["far"],
                        "der_050": m050["der"],
                        "image_auroc_001": s_sum["image_auroc_001"],
                        "zero_score_defect_ratio": s_sum["zero_score_defect_ratio"],
                    })
                if sev_metrics:
                    agg = {k: round(float(np.mean([m[k] for m in sev_metrics])), 4) for k in sev_metrics[0]}
                    tier_rows.append({
                        "experiment_id": exp_id,
                        "corruption": corr,
                        "tier": tier_name,
                        **agg,
                    })

        # Overall mean across all corruptions per tier
        exp_sub_rows = [r for r in tier_rows if r["experiment_id"] == exp_id]
        for tier_name in ["Sev 1-3", "Sev 4-5"]:
            t_rows = [r for r in exp_sub_rows if r["tier"] == tier_name]
            if t_rows:
                keys = [
                    "far_025", "der_025", "recall_025", "f2_025",
                    "far_050", "der_050", "image_auroc_001", "zero_score_defect_ratio",
                ]
                mean_agg = {k: round(float(np.mean([r[k] for r in t_rows])), 4) for k in keys}
                tier_rows.append({
                    "experiment_id": exp_id,
                    "corruption": "OVERALL_MEAN",
                    "tier": tier_name,
                    **mean_agg,
                })

    return pd.DataFrame(tier_rows) if tier_rows else None


def plot_det_curves(
    curves_by_exp: Dict[str, Dict[str, np.ndarray]],
    ordered_exps: List[str],
    out_path: str,
) -> None:
    """Plots full-range DET curves (X=FAR, Y=DER) with tau=0.25, 0.50 & SLA lines."""
    fig, ax = plt.subplots(figsize=(8.5, 6.2), dpi=220)
    cmap = plt.get_cmap("tab10")

    for i, exp_id in enumerate(ordered_exps):
        curve = curves_by_exp[exp_id]
        is_main = exp_id == "exp08_full_adaptive"
        lw = 2.6 if is_main else 1.5
        alpha = 1.0 if is_main else 0.78
        color = "#D62728" if is_main else cmap(i % 10)
        label = EXP_LABELS.get(exp_id, exp_id)

        ax.plot(curve["far"], curve["der"], label=label, color=color, linewidth=lw, alpha=alpha)

        # Mark tau=0.25 (circle) and tau=0.50 (triangle)
        for tau_mark, marker in [(0.25, "o"), (0.50, "^")]:
            idx = int(np.argmin(np.abs(curve["thresholds"] - tau_mark)))
            ax.scatter(
                curve["far"][idx],
                curve["der"][idx],
                color=color,
                marker=marker,
                s=46 if is_main else 26,
                edgecolors="black",
                linewidths=0.6,
                zorder=5,
            )

    ax.axhline(0.10, color="#2CA02C", linestyle="--", linewidth=1.1, label="DER = 10% (90% Recall SLA)")
    ax.axhline(0.05, color="#1F77B4", linestyle=":", linewidth=1.1, label="DER = 5% (95% Recall SLA)")
    ax.plot([0, 1], [1, 0], color="gray", linestyle="-.", linewidth=0.9, alpha=0.6, label="Random Chance")

    ax.set_xlim(-0.02, 1.02)
    ax.set_ylim(-0.02, 1.02)
    ax.set_xlabel("False Alarm Rate — FAR(τ) ↓", fontsize=11)
    ax.set_ylabel("Defect Escape Rate — DER(τ) = 1 − Recall(τ) ↓", fontsize=11)
    ax.set_title("Phase 1 Zero-Retrain DET Operating Curves (Pooled 722 Test Images, conf=0.001)\nMarkers: ● τ=0.25, ▲ τ=0.50", fontsize=11)
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend(loc="upper right", fontsize=8, framealpha=0.92, ncol=2)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def plot_exp08_per_category(per_cat_df: pd.DataFrame, out_path: str) -> None:
    """Plots per-category FAR vs DER for EXP-08 (or best available model) at tau=0.25 & 0.50."""
    target_exp = "exp08_full_adaptive" if "exp08_full_adaptive" in set(per_cat_df["experiment_id"]) else per_cat_df["experiment_id"].iloc[-1]
    sub = per_cat_df[per_cat_df["experiment_id"] == target_exp].copy()
    sub["cat_order"] = sub["category"].apply(lambda c: CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99)
    sub = sub.sort_values("cat_order")

    cats = sub["category"].tolist()
    x = np.arange(len(cats))
    w = 0.20

    fig, ax = plt.subplots(figsize=(9.0, 4.8), dpi=220)
    ax.bar(x - 1.5 * w, sub["far_025"] * 100, w, label="FAR@0.25 (%)", color="#1F77B4")
    ax.bar(x - 0.5 * w, sub["der_025"] * 100, w, label="DER@0.25 (%)", color="#FF7F0E")
    ax.bar(x + 0.5 * w, sub["far_050"] * 100, w, label="FAR@0.50 (%)", color="#2CA02C")
    ax.bar(x + 1.5 * w, sub["der_050"] * 100, w, label="DER@0.50 (%)", color="#D62728")

    ax.set_xticks(x)
    ax.set_xticklabels([f"{r['category']}\n({r['group']})" for _, r in sub.iterrows()], fontsize=9.5)
    ax.set_ylabel("Error Rate (%) ↓", fontsize=10.5)
    ax.set_ylim(0, 108)
    ax.set_title(f"Per-Category FAR vs. DER Breakdown — {target_exp}", fontsize=11.5)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="upper right", ncol=2, fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def plot_factory_cost_curves(
    curves_by_exp: Dict[str, Dict[str, np.ndarray]],
    ordered_exps: List[str],
    out_path: str,
) -> None:
    """Plots factory cost C_r(tau) = r*DER(tau) + FAR(tau) for r in {1, 5, 10}."""
    ratios = [1.0, 5.0, 10.0]
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2), dpi=220, sharex=True)
    cmap = plt.get_cmap("tab10")

    for ax, r in zip(axes, ratios):
        for i, exp_id in enumerate(ordered_exps):
            curve = curves_by_exp[exp_id]
            mask = (curve["thresholds"] >= 0.001) & (curve["thresholds"] <= 0.99)
            taus = curve["thresholds"][mask]
            costs = r * curve["der"][mask] + curve["far"][mask]
            is_main = exp_id == "exp08_full_adaptive"
            color = "#D62728" if is_main else cmap(i % 10)
            ax.plot(
                taus,
                costs,
                label=EXP_LABELS.get(exp_id, exp_id),
                color=color,
                linewidth=2.3 if is_main else 1.2,
                alpha=1.0 if is_main else 0.72,
            )
            if is_main:
                best_i = int(np.argmin(costs))
                ax.scatter(taus[best_i], costs[best_i], color="#D62728", s=45, zorder=6, edgecolors="black")
                ax.annotate(
                    f"τ*={taus[best_i]:.2f}",
                    xy=(taus[best_i], costs[best_i]),
                    xytext=(min(taus[best_i] + 0.08, 0.72), costs[best_i] + 0.08 * r),
                    fontsize=8.5,
                    fontweight="bold",
                    color="#D62728",
                )
        ax.set_title(f"Factory Cost: w_FN / w_FP = {int(r)}:1", fontsize=10.5)
        ax.set_xlabel("Confidence Threshold τ", fontsize=9.5)
        ax.grid(True, linestyle="--", alpha=0.35)
    axes[0].set_ylabel("Weighted Cost C(τ) = r·DER + FAR ↓", fontsize=10)
    axes[-1].legend(loc="lower right", fontsize=7.2, framealpha=0.9)
    fig.suptitle("Post-Hoc Oracle Factory Cost Curves Across Thresholds τ ∈ [0.001, 0.99]", fontsize=11.5, y=1.02)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def plot_mvtec_c_far_vs_der(mvtec_c_df: pd.DataFrame, out_path: str) -> None:
    """Plots MVTec-AD-C FAR@0.25 vs DER@0.25 across experiments for Sev 1-3 and Sev 4-5."""
    sub = mvtec_c_df[mvtec_c_df["corruption"] == "OVERALL_MEAN"].copy()
    if sub.empty:
        return

    exps = sorted(sub["experiment_id"].unique())
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.4), dpi=220, sharey=True)

    for ax, tier in zip(axes, ["Sev 1-3", "Sev 4-5"]):
        t_df = sub[sub["tier"] == tier].set_index("experiment_id").reindex(exps)
        x = np.arange(len(exps))
        w = 0.34
        ax.bar(x - w / 2, t_df["far_025"] * 100, w, label="FAR@0.25 (%)", color="#1F77B4")
        ax.bar(x + w / 2, t_df["der_025"] * 100, w, label="DER@0.25 (%)", color="#D62728")
        ax.set_xticks(x)
        ax.set_xticklabels([EXP_LABELS.get(e, e).split(" ")[0] for e in exps], fontsize=9)
        ax.set_title(f"MVTec-AD-C ({tier}) — Mean FAR vs. DER", fontsize=10.5)
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        ax.set_ylim(0, 108)
    axes[0].set_ylabel("Error Rate (%) ↓", fontsize=10)
    axes[1].legend(loc="upper right", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def write_diagnostic_report(
    clean_res: Dict[str, Any],
    mvtec_c_df: Optional[pd.DataFrame],
    out_path: str,
) -> None:
    """Generates `PHASE1_DIAGNOSTIC_REPORT.md` with honest silent-model diagnostics."""
    macro_df: pd.DataFrame = clean_res["macro_df"]
    pooled_df: pd.DataFrame = clean_res["pooled_df"]
    per_cat_df: pd.DataFrame = clean_res["per_cat_df"]

    lines: List[str] = [
        "# Phase 1 Diagnostic Report — Zero-Retrain FAR–DER Trade-Off Audit",
        "",
        f"- **Generated:** `{datetime.now().isoformat()}`",
        "- **Protocol:** Zero-Retrain inference at `conf=0.001`, `max_det=300` on isolated 722-image MVTec AD test split (553 defective, 169 good).",
        "- **Important Methodological Note (Post-Hoc Oracle Operating Points):**",
        "  > Các ngưỡng tối ưu $\\tau^*_r$ cực tiểu hóa hàm chi phí nhà máy $C_r(\\tau) = r \\cdot \\text{DER}(\\tau) + \\text{FAR}(\\tau)$ trên tập test dưới đây là **điểm tham chiếu hậu nghiệm (*post-hoc oracle operating points*)** dùng để chẩn đoán giới hạn phân tách của mô hình — **không** được báo cáo như ngưỡng hiệu chỉnh sẵn cho triển khai thực tế nếu chưa tách tập validation hiệu chuẩn riêng.",
        "",
        "---",
        "",
        "## 1. Bảng Tổng Hợp — Macro-Average (6 Lớp MVTec AD)",
        "",
    ]

    macro_cols = [
        "experiment_id", "mask_mAP50", "pixel_auroc", "image_auroc_001", "image_auroc_01", "image_auroc_delta",
        "far_025", "der_025", "f1_025", "f2_025",
        "far_050", "der_050", "f2_050",
        "far_at_90_recall", "far_at_95_recall", "det_auc",
    ]
    lines.append(_df_to_markdown(macro_df[[c for c in macro_cols if c in macro_df.columns]]))
    lines.extend([
        "",
        "## 2. Bảng Tổng Hợp — Pooled (Toàn bộ 722 ảnh: 553 lỗi / 169 tốt)",
        "",
    ])

    pooled_cols = [
        "experiment_id", "mask_mAP50", "pixel_auroc", "image_auroc_001", "image_auroc_01",
        "far_025", "der_025", "f2_025", "far_050", "der_050", "f2_050",
        "far_at_90_recall", "far_at_95_recall", "zero_score_defect_ratio",
        "cost_ratio_5_tau", "cost_ratio_5_far", "cost_ratio_5_der",
        "cost_ratio_10_tau", "cost_ratio_10_far", "cost_ratio_10_der",
    ]
    lines.append(_df_to_markdown(pooled_df[[c for c in pooled_cols if c in pooled_df.columns]]))
    lines.extend(["", "---", "", "## 3. Chẩn đoán Chi tiết Từng Lớp — `EXP-08`", ""])

    if "exp08_full_adaptive" in set(per_cat_df["experiment_id"]):
        e8 = per_cat_df[per_cat_df["experiment_id"] == "exp08_full_adaptive"]
        e8_cols = [
            "category", "group", "num_defect", "num_good",
            "image_auroc_001", "far_025", "der_025", "f2_025",
            "far_050", "der_050", "f2_050", "far_at_90_recall", "far_at_95_recall",
            "cost_ratio_5_tau", "cost_ratio_5_far", "cost_ratio_5_der",
        ]
        lines.append(_df_to_markdown(e8[[c for c in e8_cols if c in e8.columns]]))
    else:
        lines.append("_Chưa có dữ liệu `exp08_full_adaptive` trong `raw_scores/`._")

    lines.extend(["", "---", "", "## 4. Phát hiện Bẫy \"Mô hình Im Lặng\" (Silent-Model Trap Audit)", ""])

    silent_flags = []
    for _, row in pooled_df.iterrows():
        eid = row["experiment_id"]
        if row["der_025"] >= 0.90:
            silent_flags.append(
                f"- **{eid}**: `FAR@0.25 = {row['far_025']*100:.2f}%`, `FAR@0.50 = {row['far_050']*100:.2f}%`, "
                f"nhưng **`DER@0.25 = {row['der_025']*100:.2f}%`** và **`DER@0.50 = {row['der_050']*100:.2f}%`** "
                f"(tỷ lệ ảnh lỗi bị gán `score = 0.0` ngay cả ở `conf=0.001`: `{row['zero_score_defect_ratio']*100:.2f}%`). "
                f"→ **Rơi vào bẫy im lặng**."
            )
    if silent_flags:
        lines.extend(silent_flags)
    else:
        lines.append("- Không có mô hình nào có `DER@0.25 >= 90%` trên tập clean.")

    if mvtec_c_df is not None and not mvtec_c_df.empty:
        lines.extend(["", "---", "", "## 5. Chẩn đoán MVTec-AD-C (FAR vs. DER dưới Suy Thoái Quang Học)", ""])
        ov = mvtec_c_df[mvtec_c_df["corruption"] == "OVERALL_MEAN"]
        mv_cols = [
            "experiment_id", "tier", "far_025", "der_025", "recall_025", "f2_025",
            "far_050", "der_050", "image_auroc_001", "zero_score_defect_ratio",
        ]
        lines.append(_df_to_markdown(ov[[c for c in mv_cols if c in ov.columns]]))
        lines.append("")
        for _, row in ov.iterrows():
            if row["der_025"] >= 0.90:
                lines.append(
                    f"- **Cảnh báo MVTec-AD-C ({row['experiment_id']} — {row['tier']}):** "
                    f"`FAR@0.25 = {row['far_025']*100:.2f}%` nhưng **`DER@0.25 = {row['der_025']*100:.2f}%`** "
                    f"(bỏ sót gần như toàn bộ lỗi)."
                )

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Phase 1 Local CPU FAR-DER Analyzer")
    parser.add_argument("--scores-dir", type=str, default="results/phase1_audit/raw_scores")
    parser.add_argument("--legacy-results-dir", type=str, default="results/experiments")
    parser.add_argument("--output-dir", type=str, default="results/phase1_audit")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    fig_dir = os.path.join(args.output_dir, "figures")
    os.makedirs(fig_dir, exist_ok=True)

    clean_res = analyze_clean_scores(args.scores_dir, args.legacy_results_dir)
    mvtec_c_df = analyze_mvtec_c_scores(args.scores_dir)

    # Save tables
    clean_res["macro_df"].to_csv(os.path.join(args.output_dir, "far_der_overall_macro.csv"), index=False)
    clean_res["pooled_df"].to_csv(os.path.join(args.output_dir, "far_der_overall_pooled.csv"), index=False)
    clean_res["per_cat_df"].to_csv(os.path.join(args.output_dir, "far_der_per_category_all.csv"), index=False)

    if "exp08_full_adaptive" in set(clean_res["per_cat_df"]["experiment_id"]):
        e8_df = clean_res["per_cat_df"][clean_res["per_cat_df"]["experiment_id"] == "exp08_full_adaptive"]
        e8_df.to_csv(os.path.join(args.output_dir, "far_der_per_category_exp08.csv"), index=False)

    if mvtec_c_df is not None:
        mvtec_c_df.to_csv(os.path.join(args.output_dir, "mvtec_c_far_der_diagnostic.csv"), index=False)

    # Generate figures (if matplotlib is installed)
    if HAS_MATPLOTLIB:
        plot_det_curves(
            clean_res["curves_by_exp"],
            clean_res["ordered_exps"],
            os.path.join(fig_dir, "fig_det_curves_all_exps.png"),
        )
        plot_exp08_per_category(
            clean_res["per_cat_df"],
            os.path.join(fig_dir, "fig_exp08_per_category_far_der.png"),
        )
        plot_factory_cost_curves(
            clean_res["curves_by_exp"],
            clean_res["ordered_exps"],
            os.path.join(fig_dir, "fig_factory_cost_curves.png"),
        )
        if mvtec_c_df is not None:
            plot_mvtec_c_far_vs_der(
                mvtec_c_df,
                os.path.join(fig_dir, "fig_mvtec_c_far_vs_der.png"),
            )
    else:
        print("[WARN] matplotlib not installed — skipping PNG figures (CSV/MD tables & report generated).")

    # Write Markdown diagnostic report
    report_path = os.path.join(args.output_dir, "PHASE1_DIAGNOSTIC_REPORT.md")
    write_diagnostic_report(clean_res, mvtec_c_df, report_path)
    print(f"[OK] Phase 1 analysis complete! Report saved to: {report_path}")


if __name__ == "__main__":
    main()
