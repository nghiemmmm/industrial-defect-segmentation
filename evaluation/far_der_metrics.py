"""
Two-Sided FAR-DER Trade-Off Metrics Engine (Phase 1 Zero-Retrain Audit).

Implements image-level operating-point analysis for industrial defect inspection:
1. Co-threshold metrics at tau: FAR@tau, DER@tau (= 1 - Recall@tau), Recall@tau,
   Precision@tau, Image-F1@tau, Image-F2@tau.
2. Manufacturing SLA metrics: FAR@90%Recall (DER <= 10%) and FAR@95%Recall (DER <= 5%),
   with explicit silent-model detection when max achievable recall above tau=0 is below target.
3. Full-range DET / Operating Curve over tau in [0.01, 0.99] (plus boundary points)
   and DET-AUC (area under DER vs. FAR; lower is better).
4. Factory cost-weighted optimal operating point:
   C_r(tau) = r * DER(tau) + 1.0 * FAR(tau) for r = w_FN / w_FP in {1, 5, 10}.
   Note: When evaluated on the test split, tau*_r is a post-hoc oracle operating point.
"""

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import numpy as np

from evaluation.dual_domain_metrics import compute_image_auroc


def compute_threshold_metrics(
    defect_scores: Sequence[float],
    good_scores: Sequence[float],
    threshold: float,
) -> Dict[str, float]:
    """
    Computes image-level two-sided metrics at a fixed confidence threshold tau.
    An image is predicted anomalous iff score >= threshold.
    """
    def_arr = np.asarray(defect_scores, dtype=np.float64)
    good_arr = np.asarray(good_scores, dtype=np.float64)

    n_pos = int(len(def_arr))
    n_neg = int(len(good_arr))

    tp = int(np.sum(def_arr >= threshold)) if n_pos > 0 else 0
    fn = n_pos - tp
    fp = int(np.sum(good_arr >= threshold)) if n_neg > 0 else 0
    tn = n_neg - fp

    recall = float(tp / n_pos) if n_pos > 0 else 0.0
    der = float(fn / n_pos) if n_pos > 0 else 0.0
    far = float(fp / n_neg) if n_neg > 0 else 0.0
    precision = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0

    def _fbeta(p: float, r: float, beta: float) -> float:
        b2 = beta * beta
        denom = b2 * p + r
        return float((1.0 + b2) * p * r / denom) if denom > 0.0 else 0.0

    f1 = _fbeta(precision, recall, beta=1.0)
    f2 = _fbeta(precision, recall, beta=2.0)

    return {
        "threshold": float(threshold),
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "far": far,
        "der": der,
        "recall": recall,
        "precision": precision,
        "f1": f1,
        "f2": f2,
    }


def compute_far_at_recall(
    defect_scores: Sequence[float],
    good_scores: Sequence[float],
    target_recall: float = 0.90,
) -> Dict[str, Any]:
    """
    Computes FAR@TargetRecall (i.e. minimum FAR achievable while keeping
    Recall >= target_recall, equivalently DER <= 1 - target_recall).

    Evaluates all candidate thresholds in unique(scores) U {0.0}.
    If the model outputs 0.0 for too many defective images so that even at the
    smallest positive score Recall < target_recall, the only threshold achieving
    target_recall is tau = 0.0 (flagging every image -> FAR = 1.0), and
    `achievable_above_zero` is set to False to expose the "silent model" trap.
    """
    def_arr = np.asarray(defect_scores, dtype=np.float64)
    good_arr = np.asarray(good_scores, dtype=np.float64)

    n_pos = len(def_arr)
    n_neg = len(good_arr)
    if n_pos == 0 or n_neg == 0:
        return {
            "target_recall": float(target_recall),
            "far": 0.0,
            "der": 0.0,
            "recall": 0.0,
            "threshold": 0.0,
            "achievable_above_zero": False,
            "max_recall_above_zero": 0.0,
        }

    # Check ceiling recall strictly above score == 0.0
    max_recall_above_zero = float(np.sum(def_arr > 0.0) / n_pos)

    all_scores = np.concatenate([def_arr, good_arr])
    pos_candidates = np.unique(all_scores[all_scores > 0.0])
    # Sort descending so we find the highest threshold (lowest FAR) meeting target_recall
    candidates = np.concatenate([pos_candidates[::-1], np.array([0.0], dtype=np.float64)])

    best: Optional[Dict[str, Any]] = None
    for tau in candidates:
        m = compute_threshold_metrics(def_arr, good_arr, float(tau))
        if m["recall"] + 1e-12 >= target_recall:
            # Among thresholds meeting target_recall, choose minimum FAR (tie-break higher tau)
            if best is None or m["far"] < best["far"] - 1e-12:
                best = {
                    "target_recall": float(target_recall),
                    "far": m["far"],
                    "der": m["der"],
                    "recall": m["recall"],
                    "threshold": float(tau),
                    "achievable_above_zero": bool(tau > 0.0),
                    "max_recall_above_zero": max_recall_above_zero,
                }

    if best is None:
        # Fallback at tau = 0.0 (always achieves recall = 1.0, FAR = 1.0)
        best = {
            "target_recall": float(target_recall),
            "far": 1.0,
            "der": 0.0,
            "recall": 1.0,
            "threshold": 0.0,
            "achievable_above_zero": False,
            "max_recall_above_zero": max_recall_above_zero,
        }
    return best


def compute_operating_curve(
    defect_scores: Sequence[float],
    good_scores: Sequence[float],
    num_thresholds: int = 99,
    include_boundary_points: bool = True,
) -> Dict[str, np.ndarray]:
    """
    Sweeps confidence thresholds tau in [0.01, 0.99] (plus optional 0.0, 0.001, 1.0+eps)
    and returns aligned arrays for DET / Operating Curve plotting and cost analysis.
    """
    grid = np.linspace(0.01, 0.99, num_thresholds, dtype=np.float64)
    if include_boundary_points:
        thresholds = np.concatenate([
            np.array([0.0, 0.001], dtype=np.float64),
            grid,
            np.array([1.0001], dtype=np.float64),
        ])
    else:
        thresholds = grid

    fars = np.zeros(len(thresholds), dtype=np.float64)
    ders = np.zeros(len(thresholds), dtype=np.float64)
    recalls = np.zeros(len(thresholds), dtype=np.float64)
    precisions = np.zeros(len(thresholds), dtype=np.float64)
    f1s = np.zeros(len(thresholds), dtype=np.float64)
    f2s = np.zeros(len(thresholds), dtype=np.float64)

    for idx, tau in enumerate(thresholds):
        m = compute_threshold_metrics(defect_scores, good_scores, float(tau))
        fars[idx] = m["far"]
        ders[idx] = m["der"]
        recalls[idx] = m["recall"]
        precisions[idx] = m["precision"]
        f1s[idx] = m["f1"]
        f2s[idx] = m["f2"]

    return {
        "thresholds": thresholds,
        "far": fars,
        "der": ders,
        "recall": recalls,
        "precision": precisions,
        "f1": f1s,
        "f2": f2s,
    }


def compute_det_area(far: Sequence[float], der: Sequence[float]) -> float:
    """
    Computes the area under the DET curve (DER as a function of FAR) using the
    trapezoidal rule after sorting by ascending FAR (and descending DER on ties).
    Ideal model: DET-AUC = 0.0. Random model: DET-AUC = 0.5.
    """
    far_arr = np.asarray(far, dtype=np.float64)
    der_arr = np.asarray(der, dtype=np.float64)
    if len(far_arr) < 2:
        return 0.5

    # Ensure endpoints (FAR=0, DER=1) and (FAR=1, DER=0) are anchored
    far_ext = np.concatenate([[0.0], far_arr, [1.0]])
    der_ext = np.concatenate([[1.0], der_arr, [0.0]])

    # Sort ascending by FAR, descending by DER (so staircase transitions are well-ordered)
    order = np.lexsort((-der_ext, far_ext))
    far_s = far_ext[order]
    der_s = der_ext[order]

    # Use trapezoid (NumPy 2.x compatible) with fallback to trapz
    _trap = getattr(np, "trapezoid", None) or np.trapz
    return float(np.clip(_trap(der_s, far_s), 0.0, 1.0))


def compute_factory_cost_optimum(
    defect_scores: Sequence[float],
    good_scores: Sequence[float],
    cost_ratios: Iterable[float] = (1.0, 5.0, 10.0),
    num_thresholds: int = 99,
) -> Dict[str, Dict[str, float]]:
    """
    Finds the post-hoc oracle operating threshold tau*_r minimizing the factory
    cost function:
        C_r(tau) = r * DER(tau) + 1.0 * FAR(tau)
    where r = w_FN / w_FP in cost_ratios (e.g., 1, 5, 10).

    Sweeps tau in [0.001, 0.01..0.99] (excluding tau=0.0 trivial flag-all unless
    no better point exists, while also checking tau=0.0 so the minimum is exact).
    """
    curve = compute_operating_curve(
        defect_scores,
        good_scores,
        num_thresholds=num_thresholds,
        include_boundary_points=True,
    )
    thresholds = curve["thresholds"]
    fars = curve["far"]
    ders = curve["der"]
    f2s = curve["f2"]

    results: Dict[str, Dict[str, float]] = {}
    for ratio in cost_ratios:
        r = float(ratio)
        costs = r * ders + 1.0 * fars
        # Tie-break: prefer lower DER when cost is equal, then higher threshold
        min_cost = float(np.min(costs))
        tied_idx = np.where(np.abs(costs - min_cost) <= 1e-12)[0]
        best_idx = int(tied_idx[np.argmin(ders[tied_idx])])

        key = f"ratio_{int(r)}" if r.is_integer() else f"ratio_{r:g}"
        results[key] = {
            "cost_ratio": r,
            "tau_opt": float(thresholds[best_idx]),
            "min_cost": min_cost,
            "far_at_opt": float(fars[best_idx]),
            "der_at_opt": float(ders[best_idx]),
            "recall_at_opt": float(1.0 - ders[best_idx]),
            "f2_at_opt": float(f2s[best_idx]),
        }
    return results


def summarize_score_pair(
    defect_scores: Sequence[float],
    good_scores: Sequence[float],
    cost_ratios: Iterable[float] = (1.0, 5.0, 10.0),
) -> Dict[str, Any]:
    """
    Computes the complete Phase 1 FAR-DER diagnostic summary for a single
    (defect_scores, good_scores) pair (either one category or pooled 722 images).
    Also computes Image-AUROC at conf=0.001 (raw) and simulated conf=0.01
    (clipping scores < 0.01 to 0.0) for transparent comparison against legacy logs.
    """
    def_arr = np.asarray(defect_scores, dtype=np.float64)
    good_arr = np.asarray(good_scores, dtype=np.float64)

    gt = [1] * len(def_arr) + [0] * len(good_arr)
    scores_001 = np.concatenate([def_arr, good_arr]).tolist()
    auroc_001 = compute_image_auroc(gt, scores_001)

    def_01 = np.where(def_arr >= 0.01, def_arr, 0.0)
    good_01 = np.where(good_arr >= 0.01, good_arr, 0.0)
    auroc_01 = compute_image_auroc(gt, np.concatenate([def_01, good_01]).tolist())

    m025 = compute_threshold_metrics(def_arr, good_arr, 0.25)
    m050 = compute_threshold_metrics(def_arr, good_arr, 0.50)
    far90 = compute_far_at_recall(def_arr, good_arr, target_recall=0.90)
    far95 = compute_far_at_recall(def_arr, good_arr, target_recall=0.95)

    curve = compute_operating_curve(def_arr, good_arr, num_thresholds=99, include_boundary_points=True)
    det_auc = compute_det_area(curve["far"], curve["der"])
    cost_opt = compute_factory_cost_optimum(def_arr, good_arr, cost_ratios=cost_ratios)

    zero_defect_ratio = float(np.mean(def_arr <= 0.0)) if len(def_arr) > 0 else 0.0
    zero_good_ratio = float(np.mean(good_arr <= 0.0)) if len(good_arr) > 0 else 0.0

    out: Dict[str, Any] = {
        "num_defect": int(len(def_arr)),
        "num_good": int(len(good_arr)),
        "image_auroc_001": round(auroc_001, 4),
        "image_auroc_01": round(auroc_01, 4),
        "image_auroc_delta": round(auroc_001 - auroc_01, 4),
        "det_auc": round(det_auc, 4),
        "far_025": round(m025["far"], 4),
        "der_025": round(m025["der"], 4),
        "recall_025": round(m025["recall"], 4),
        "precision_025": round(m025["precision"], 4),
        "f1_025": round(m025["f1"], 4),
        "f2_025": round(m025["f2"], 4),
        "far_050": round(m050["far"], 4),
        "der_050": round(m050["der"], 4),
        "recall_050": round(m050["recall"], 4),
        "precision_050": round(m050["precision"], 4),
        "f1_050": round(m050["f1"], 4),
        "f2_050": round(m050["f2"], 4),
        "far_at_90_recall": round(far90["far"], 4),
        "tau_at_90_recall": round(far90["threshold"], 4),
        "achievable_90_above_zero": bool(far90["achievable_above_zero"]),
        "far_at_95_recall": round(far95["far"], 4),
        "tau_at_95_recall": round(far95["threshold"], 4),
        "achievable_95_above_zero": bool(far95["achievable_above_zero"]),
        "zero_score_defect_ratio": round(zero_defect_ratio, 4),
        "zero_score_good_ratio": round(zero_good_ratio, 4),
    }

    for k, v in cost_opt.items():
        out[f"cost_{k}_tau"] = round(v["tau_opt"], 4)
        out[f"cost_{k}_val"] = round(v["min_cost"], 4)
        out[f"cost_{k}_far"] = round(v["far_at_opt"], 4)
        out[f"cost_{k}_der"] = round(v["der_at_opt"], 4)

    return out
