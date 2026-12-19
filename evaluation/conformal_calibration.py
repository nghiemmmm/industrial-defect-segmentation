"""
Zero-Leakage Per-Category Conformal Operating-Point Calibration (Phase 2).

Uses strictly nominal calibration images (`cal_good` or held-out `val/good`,
never touching `test/`) to compute finite-sample conformal thresholds:
    k = ceil((n_c + 1) * (1 - alpha))
    tau_c(alpha) = s_(k)   if k <= n_c
                   max(s) + eps  (flagged is_fallback=True) if k > n_c

Default nominal FAR budgets: alpha in {0.05, 0.10, 0.15} (chosen so k <= n_c
for all 6 MVTec AD categories under a 20% independent cal_good split, n_c in [42, 64]).
"""

import math
from typing import Any, Dict, Iterable, List, Sequence
import numpy as np
import pandas as pd

from evaluation.far_der_metrics import compute_threshold_metrics


DEFAULT_ALPHAS = (0.05, 0.10, 0.15)


def compute_conformal_threshold(
    cal_good_scores: Sequence[float],
    alpha: float = 0.05,
    eps: float = 1e-6,
) -> Dict[str, Any]:
    """
    Computes the finite-sample conformal quantile threshold for a single category
    from nominal calibration scores `cal_good_scores`.
    """
    arr = np.sort(np.asarray(cal_good_scores, dtype=np.float64))
    n_cal = int(len(arr))
    if n_cal == 0:
        return {
            "alpha": float(alpha),
            "n_cal": 0,
            "rank_k": 0,
            "rank_ratio": 0.0,
            "tau_cal": 0.5,
            "is_fallback": True,
            "cal_far_empirical": 0.0,
        }

    rank_k = int(math.ceil((n_cal + 1) * (1.0 - float(alpha))))
    rank_k = max(1, rank_k)

    if rank_k <= n_cal:
        tau_cal = float(arr[rank_k - 1])
        is_fallback = False
    else:
        tau_cal = float(arr[-1]) + eps
        is_fallback = True

    # Ensure strictly positive floor if all calibration scores are 0.0
    # (so tau_cal=0.0 does not flag every zero-score image as defective)
    if tau_cal <= 0.0:
        tau_cal = eps

    cal_far_emp = float(np.mean(arr >= tau_cal))
    return {
        "alpha": float(alpha),
        "n_cal": n_cal,
        "rank_k": rank_k,
        "rank_ratio": round(rank_k / float(n_cal), 4),
        "tau_cal": round(tau_cal, 6),
        "is_fallback": is_fallback,
        "cal_far_empirical": round(cal_far_emp, 4),
    }


def evaluate_calibrated_operating_points(
    cal_df: pd.DataFrame,
    test_df: pd.DataFrame,
    alphas: Iterable[float] = DEFAULT_ALPHAS,
    fixed_thresholds: Iterable[float] = (0.25, 0.50),
    category_order: Sequence[str] = ("grid", "carpet", "tile", "screw", "pill", "bottle"),
) -> Dict[str, pd.DataFrame]:
    """
    Evaluates fixed global thresholds vs. per-category Conformal calibrated thresholds
    learned strictly from `cal_df` (columns: category, max_conf) on `test_df`
    (columns: category, is_anomaly, max_conf).

    Returns dict with:
      - 'per_category': DataFrame of per-category metrics for each mode/alpha
      - 'summary': DataFrame with Macro (6-cat) and Pooled (722-img) comparison across modes
    """
    cats = [c for c in category_order if c in set(test_df["category"])]
    per_cat_rows: List[Dict[str, Any]] = []
    summary_rows: List[Dict[str, Any]] = []

    # 1. Fixed global thresholds
    for tau in fixed_thresholds:
        mode = f"Fixed_tau_{tau:.2f}"
        cat_metrics = []
        all_tp = all_fn = all_fp = all_tn = 0
        for cat in cats:
            sub = test_df[test_df["category"] == cat]
            d_sc = sub.loc[sub["is_anomaly"] == 1, "max_conf"].to_numpy(dtype=np.float64)
            g_sc = sub.loc[sub["is_anomaly"] == 0, "max_conf"].to_numpy(dtype=np.float64)
            m = compute_threshold_metrics(d_sc, g_sc, float(tau))
            all_tp += m["tp"]
            all_fn += m["fn"]
            all_fp += m["fp"]
            all_tn += m["tn"]
            row = {
                "mode": mode,
                "category": cat,
                "n_cal": 0,
                "rank_k": 0,
                "is_fallback": False,
                "tau_used": round(float(tau), 6),
                "far": round(m["far"], 4),
                "der": round(m["der"], 4),
                "recall": round(m["recall"], 4),
                "f1": round(m["f1"], 4),
                "f2": round(m["f2"], 4),
            }
            per_cat_rows.append(row)
            cat_metrics.append(row)

        summary_rows.append(_aggregate_mode(mode, cat_metrics, all_tp, all_fn, all_fp, all_tn))

    # 2. Per-category Conformal calibrated thresholds
    for alpha in alphas:
        mode = f"Conformal_alpha_{alpha:.2f}"
        cat_metrics = []
        all_tp = all_fn = all_fp = all_tn = 0
        n_fallbacks = 0
        for cat in cats:
            c_sub = cal_df[cal_df["category"] == cat]
            cal_scores = c_sub["max_conf"].to_numpy(dtype=np.float64)
            cal_info = compute_conformal_threshold(cal_scores, alpha=float(alpha))
            if cal_info["is_fallback"]:
                n_fallbacks += 1

            t_sub = test_df[test_df["category"] == cat]
            d_sc = t_sub.loc[t_sub["is_anomaly"] == 1, "max_conf"].to_numpy(dtype=np.float64)
            g_sc = t_sub.loc[t_sub["is_anomaly"] == 0, "max_conf"].to_numpy(dtype=np.float64)
            m = compute_threshold_metrics(d_sc, g_sc, cal_info["tau_cal"])
            all_tp += m["tp"]
            all_fn += m["fn"]
            all_fp += m["fp"]
            all_tn += m["tn"]

            row = {
                "mode": mode,
                "category": cat,
                "n_cal": cal_info["n_cal"],
                "rank_k": cal_info["rank_k"],
                "is_fallback": cal_info["is_fallback"],
                "tau_used": cal_info["tau_cal"],
                "far": round(m["far"], 4),
                "der": round(m["der"], 4),
                "recall": round(m["recall"], 4),
                "f1": round(m["f1"], 4),
                "f2": round(m["f2"], 4),
            }
            per_cat_rows.append(row)
            cat_metrics.append(row)

        agg = _aggregate_mode(mode, cat_metrics, all_tp, all_fn, all_fp, all_tn)
        agg["fallback_cats"] = n_fallbacks
        summary_rows.append(agg)

    return {
        "per_category": pd.DataFrame(per_cat_rows),
        "summary": pd.DataFrame(summary_rows),
    }


def _aggregate_mode(
    mode: str,
    cat_metrics: List[Dict[str, Any]],
    tp: int,
    fn: int,
    fp: int,
    tn: int,
) -> Dict[str, Any]:
    n_pos = tp + fn
    n_neg = fp + tn
    p_far = fp / n_neg if n_neg > 0 else 0.0
    p_der = fn / n_pos if n_pos > 0 else 0.0
    p_rec = tp / n_pos if n_pos > 0 else 0.0
    p_prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    p_f1 = (2 * p_prec * p_rec / (p_prec + p_rec)) if (p_prec + p_rec) > 0 else 0.0
    p_f2 = (5 * p_prec * p_rec / (4 * p_prec + p_rec)) if (4 * p_prec + p_rec) > 0 else 0.0

    return {
        "mode": mode,
        "macro_far": round(float(np.mean([r["far"] for r in cat_metrics])), 4) if cat_metrics else 0.0,
        "macro_der": round(float(np.mean([r["der"] for r in cat_metrics])), 4) if cat_metrics else 0.0,
        "macro_recall": round(float(np.mean([r["recall"] for r in cat_metrics])), 4) if cat_metrics else 0.0,
        "macro_f1": round(float(np.mean([r["f1"] for r in cat_metrics])), 4) if cat_metrics else 0.0,
        "macro_f2": round(float(np.mean([r["f2"] for r in cat_metrics])), 4) if cat_metrics else 0.0,
        "pooled_far": round(p_far, 4),
        "pooled_der": round(p_der, 4),
        "pooled_recall": round(p_rec, 4),
        "pooled_f1": round(p_f1, 4),
        "pooled_f2": round(p_f2, 4),
        "fallback_cats": 0,
    }
