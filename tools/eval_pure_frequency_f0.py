#!/usr/bin/env python3
"""
Package 2A: Pure Frequency Zero-Train Baseline (`EXP-08-F0`).

Directly evaluates pure frequency-domain anomaly maps WITHOUT any neural network:
  - Texture categories (grid, carpet, tile):
      Applies BOTH High-Pass (Butterworth suppressing DC & low frequencies r <= r_low)
      AND Adaptive 2D-FFT Periodic Notch (`H_hp * H_notch`), inverts via 2D-IFFT to
      obtain the zero-mean NON-PERIODIC high-frequency residual R(x,y) (never |I - T_FFT(I)|
      which would measure the removed background lattice!), takes smoothed local
      magnitude |R(x,y)|, and normalizes per-category against `train/good` statistics.
  - Rigid Object categories (screw, pill, bottle):
      Computes Haar 2D-DWT detail energy |LH| + |HL| + |HH| on luminance, upsamples
      to full resolution, clamps strictly to Otsu foreground silhouette, smooths locally,
      and normalizes per-category against `train/good` statistics.

Outputs:
  - Mask mAP@50 = N/A (zero-train heatmap baseline, no instance polygons)
  - Pixel-AUROC, Image-AUROC, DET-AUC, FAR@90%R, FAR@95%R
  - Independent 20% `cal_good` Conformal Calibration (alpha in {0.05, 0.10, 0.15})
  - Breakdown by 3 physical subgroups: Periodic Texture (grid), Stochastic Texture
    (carpet, tile), and Rigid Object (screw, pill, bottle).
  - Optional MVTec-AD-C evaluation (`--run-mvtec-c`).
"""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List, Tuple

import cv2
import numpy as np
import pandas as pd

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from data_engine.corruptions.corruptions_engine import SUPPORTED_CORRUPTIONS, apply_corruption
from data_engine.frequency.dwt_filter import DWTSubbandFilter, HAS_PYWT, _numpy_haar_dwt2
from data_engine.frequency.fft_filter import FFTPeriodicSuppressionFilter
from data_engine.loaders.mvtec_loader import MVTecLoader
from data_engine.synthesizers.nsa_synthesizer import NSASynthesizer
from evaluation.conformal_calibration import evaluate_calibrated_operating_points
from evaluation.dual_domain_metrics import compute_pixel_auroc
from evaluation.far_der_metrics import summarize_score_pair

if HAS_PYWT:
    import pywt

TARGET_CATEGORIES = ["grid", "carpet", "tile", "screw", "pill", "bottle"]
TEXTURE_SET = {"grid", "carpet", "tile"}
SUBGROUP_MAP = {
    "grid": "Periodic Texture",
    "carpet": "Stochastic Texture",
    "tile": "Stochastic Texture",
    "screw": "Rigid Object",
    "pill": "Rigid Object",
    "bottle": "Rigid Object",
}


def compute_pure_freq_raw_map(
    image_rgb: np.ndarray,
    category: str,
    fft_hp_notch: FFTPeriodicSuppressionFilter,
    nsa_fg_helper: NSASynthesizer,
    eval_size: int = 256,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Computes raw non-negative UNCLAMPED frequency anomaly energy map at
    `eval_size x eval_size`, plus the Otsu foreground mask (full-ones for textures).
    Returning the unclamped map ensures fair Pixel-AUROC comparison against YOLO
    without the Otsu-mask background-zeroing illusion on small rigid objects.
    """
    img = image_rgb
    if eval_size and (img.shape[0] > eval_size or img.shape[1] > eval_size):
        img = cv2.resize(img, (eval_size, eval_size), interpolation=cv2.INTER_AREA)

    h, w = img.shape[:2]
    ycrcb = cv2.cvtColor(img, cv2.COLOR_RGB2YCrCb)
    y_chan = ycrcb[:, :, 0].astype(np.float32)

    if category.lower() in TEXTURE_SET:
        # High-Pass + Periodic Notch residual (non-periodic high-frequency defects ONLY)
        residual = fft_hp_notch._filter_single_channel_2d(y_chan)
        energy = np.abs(residual).astype(np.float32)
        energy = cv2.GaussianBlur(energy, (0, 0), sigmaX=4.0)
        b = 4
        energy[:b, :] = 0.0
        energy[-b:, :] = 0.0
        energy[:, :b] = 0.0
        energy[:, -b:] = 0.0
        fg_mask = np.ones((h, w), dtype=np.uint8)
        return energy, fg_mask
    else:
        # Haar 2D-DWT detail energy |LH| + |HL| + |HH| UNCLAMPED over the entire frame
        if HAS_PYWT:
            _, (lh, hl, hh) = pywt.dwt2(y_chan, "haar", mode="symmetric")
        else:
            _, (lh, hl, hh) = _numpy_haar_dwt2(y_chan)
        detail = (np.abs(lh) + np.abs(hl) + np.abs(hh)).astype(np.float32)
        energy = cv2.resize(detail, (w, h), interpolation=cv2.INTER_LINEAR)
        energy = cv2.GaussianBlur(energy, (0, 0), sigmaX=3.0)
        fg_mask = nsa_fg_helper._extract_foreground_mask(img, category).astype(np.uint8)
        return energy, fg_mask


def compute_fg_only_pixel_auroc(
    gt_masks: List[np.ndarray],
    pred_maps: List[np.ndarray],
    fg_masks: List[np.ndarray],
) -> float:
    """
    Diagnostic Pixel-AUROC evaluated STRICTLY over foreground pixels (fg == 1),
    measuring whether DWT separates defects from nominal object surface without
    any inflation from easy zero-valued background pixels.
    """
    from evaluation.dual_domain_metrics import HAS_SKLEARN, _pure_numpy_roc_auc_score
    if HAS_SKLEARN:
        from sklearn.metrics import roc_auc_score

    gt_chunks, pred_chunks = [], []
    for gt_m, pr_m, fg_m in zip(gt_masks, pred_maps, fg_masks):
        sel = (fg_m > 0)
        if np.any(sel):
            gt_chunks.append((gt_m[sel] > 0).astype(np.uint8))
            pred_chunks.append(pr_m[sel].astype(np.float32))
    if not gt_chunks:
        return 0.5
    gt_flat = np.concatenate(gt_chunks)
    pr_flat = np.concatenate(pred_chunks)
    if len(np.unique(gt_flat)) < 2:
        return 0.5
    return float(roc_auc_score(gt_flat, pr_flat)) if HAS_SKLEARN else _pure_numpy_roc_auc_score(gt_flat, pr_flat)


def normalize_with_train_stats(raw_map: np.ndarray, mean_val: float, std_val: float) -> Tuple[np.ndarray, float]:
    """
    Z-score normalizes a raw frequency energy map against nominal `train/good`
    statistics and maps it via a smooth sigmoid into [0, 1].
    Image score = 99.5th percentile of normalized map (robust to single-pixel noise).
    """
    z_map = (raw_map - mean_val) / (std_val + 1e-6)
    # Center z=3.0 around ~0.5 for intuitive [0, 1] probability-like scaling
    prob_map = 1.0 / (1.0 + np.exp(-(z_map - 3.0) * 0.8))
    prob_map = np.clip(prob_map, 0.0, 1.0).astype(np.float32)
    img_score = float(np.percentile(prob_map, 99.5))
    return prob_map, img_score


def main():
    parser = argparse.ArgumentParser(description="Package 2A: Pure Frequency Zero-Train Baseline (EXP-08-F0)")
    parser.add_argument("--dataset-root", type=str, default="./mvtec_ad")
    parser.add_argument("--output-dir", type=str, default="results/phase2_icisn/exp08_f0")
    parser.add_argument("--eval-size", type=int, default=256)
    parser.add_argument("--run-mvtec-c", action="store_true", help="Also evaluate EXP-08-F0 on MVTec-AD-C")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    t0 = time.time()

    loader = MVTecLoader(
        root_dir=args.dataset_root,
        defect_free=True,
        split_ratio=0.70,
        cal_ratio=0.20,
        seed=42,
    )
    fft_hp_notch = FFTPeriodicSuppressionFilter(
        tau=3.5,
        dc_radius_ratio=0.05,
        notch_sigma=3.5,
        output_mode="residual_highpass",
    )
    nsa_fg = NSASynthesizer()

    per_cat_rows = []
    cal_score_rows = []
    test_score_rows = []
    train_stats: Dict[str, Tuple[float, float]] = {}

    for cat in TARGET_CATEGORIES:
        print(f"[EXP-08-F0] Evaluating category: {cat} ...")
        train_s = loader.load(categories=[cat], split="train")
        cal_s = loader.load(categories=[cat], split="cal_good")
        test_s = loader.load(categories=[cat], split="test")

        # 1. Fit nominal reference statistics strictly on `train/good` (70%) — UNCLAMPED
        ref_maps = [
            compute_pure_freq_raw_map(s.image, cat, fft_hp_notch, nsa_fg, eval_size=args.eval_size)[0]
            for s in train_s
        ]
        ref_stack = np.stack(ref_maps, axis=0)
        mean_val = float(np.mean(ref_stack))
        std_val = float(np.std(ref_stack)) + 1e-6
        train_stats[cat] = (mean_val, std_val)

        # 2. Score independent 20% `cal_good` (unclamped)
        for idx, s in enumerate(cal_s):
            rmap, _ = compute_pure_freq_raw_map(s.image, cat, fft_hp_notch, nsa_fg, eval_size=args.eval_size)
            _, score = normalize_with_train_stats(rmap, mean_val, std_val)
            cal_score_rows.append({
                "experiment_id": "exp08_f0_pure_freq",
                "category": cat,
                "subgroup": SUBGROUP_MAP[cat],
                "image_path": s.image_path or f"{cat}_cal_{idx}",
                "max_conf": round(score, 6),
            })

        # 3. Score isolated `test` (both defective and nominal) — UNCLAMPED + FG-ONLY diagnostic
        gt_masks, pred_maps, fg_masks = [], [], []
        def_scores, good_scores = [], []
        for idx, s in enumerate(test_s):
            rmap, fg_m = compute_pure_freq_raw_map(s.image, cat, fft_hp_notch, nsa_fg, eval_size=args.eval_size)
            pmap, score = normalize_with_train_stats(rmap, mean_val, std_val)
            gt_m = s.mask if s.mask is not None else np.zeros(s.image.shape[:2], dtype=np.uint8)
            gt_ds = cv2.resize(gt_m.astype(np.uint8), (args.eval_size, args.eval_size), interpolation=cv2.INTER_NEAREST)
            gt_masks.append(gt_ds)
            pred_maps.append(pmap)
            fg_masks.append(fg_m)
            if s.is_anomaly:
                def_scores.append(score)
            else:
                good_scores.append(score)
            test_score_rows.append({
                "experiment_id": "exp08_f0_pure_freq",
                "category": cat,
                "group": "Texture" if cat in TEXTURE_SET else "Object",
                "subgroup": SUBGROUP_MAP[cat],
                "image_path": s.image_path or f"{cat}_test_{idx}",
                "defect_type": s.defect_type,
                "is_anomaly": int(bool(s.is_anomaly)),
                "max_conf": round(score, 6),
            })

        px_auroc_unclamped = compute_pixel_auroc(gt_masks, pred_maps, max_eval_size=args.eval_size)
        px_auroc_fg_only = compute_fg_only_pixel_auroc(gt_masks, pred_maps, fg_masks)
        cat_sum = summarize_score_pair(def_scores, good_scores)
        per_cat_rows.append({
            "experiment_id": "exp08_f0_pure_freq",
            "category": cat,
            "subgroup": SUBGROUP_MAP[cat],
            "mask_mAP50": "N/A",
            "pixel_auroc_unclamped": round(px_auroc_unclamped, 4),
            "pixel_auroc_fg_only": round(px_auroc_fg_only, 4),
            "image_auroc": cat_sum["image_auroc_001"],
            "det_auc": cat_sum["det_auc"],
            "far_at_90_recall": cat_sum["far_at_90_recall"],
            "far_at_95_recall": cat_sum["far_at_95_recall"],
        })

    cal_df = pd.DataFrame(cal_score_rows)
    test_df = pd.DataFrame(test_score_rows)
    per_cat_df = pd.DataFrame(per_cat_rows)

    cal_df.to_csv(os.path.join(args.output_dir, "exp08_f0_cal_good_scores.csv"), index=False)
    test_df.to_csv(os.path.join(args.output_dir, "exp08_f0_clean_scores.csv"), index=False)
    per_cat_df.to_csv(os.path.join(args.output_dir, "exp08_f0_per_category.csv"), index=False)

    # Conformal Calibration on independent 20% cal_good (alpha in {0.05, 0.10, 0.15})
    conf_res = evaluate_calibrated_operating_points(cal_df, test_df, alphas=(0.05, 0.10, 0.15))
    conf_res["summary"].to_csv(os.path.join(args.output_dir, "exp08_f0_conformal_summary.csv"), index=False)
    conf_res["per_category"].to_csv(os.path.join(args.output_dir, "exp08_f0_conformal_per_category.csv"), index=False)

    # Subgroup summary (Periodic Texture vs. Stochastic Texture vs. Rigid Object)
    sub_rows = []
    for sg in ["Periodic Texture", "Stochastic Texture", "Rigid Object"]:
        s_df = per_cat_df[per_cat_df["subgroup"] == sg]
        sub_rows.append({
            "subgroup": sg,
            "mask_mAP50": "N/A",
            "pixel_auroc_unclamped": round(float(s_df["pixel_auroc_unclamped"].mean()), 4),
            "pixel_auroc_fg_only": round(float(s_df["pixel_auroc_fg_only"].mean()), 4),
            "image_auroc": round(float(s_df["image_auroc"].mean()), 4),
            "det_auc": round(float(s_df["det_auc"].mean()), 4),
            "far_at_90_recall": round(float(s_df["far_at_90_recall"].mean()), 4),
            "far_at_95_recall": round(float(s_df["far_at_95_recall"].mean()), 4),
        })
    sub_rows.append({
        "subgroup": "OVERALL_MACRO_6CAT",
        "mask_mAP50": "N/A",
        "pixel_auroc_unclamped": round(float(per_cat_df["pixel_auroc_unclamped"].mean()), 4),
        "pixel_auroc_fg_only": round(float(per_cat_df["pixel_auroc_fg_only"].mean()), 4),
        "image_auroc": round(float(per_cat_df["image_auroc"].mean()), 4),
        "det_auc": round(float(per_cat_df["det_auc"].mean()), 4),
        "far_at_90_recall": round(float(per_cat_df["far_at_90_recall"].mean()), 4),
        "far_at_95_recall": round(float(per_cat_df["far_at_95_recall"].mean()), 4),
    })
    sub_df = pd.DataFrame(sub_rows)
    sub_df.to_csv(os.path.join(args.output_dir, "exp08_f0_subgroup_summary.csv"), index=False)

    print(f"\n=== EXP-08-F0 (PURE FREQUENCY, ZERO-TRAIN) COMPLETE in {time.time() - t0:.1f}s ===")
    print(per_cat_df.to_string(index=False))
    print("\n--- 3 Physical Subgroups ---")
    print(sub_df.to_string(index=False))
    print("\n--- Independent 20% cal_good Conformal Calibration ---")
    print(conf_res["summary"].to_string(index=False))

    # Optional MVTec-AD-C sweep
    if args.run_mvtec_c:
        print("\n[EXP-08-F0] Running MVTec-AD-C corruption sweep...")
        all_test = loader.load(categories=TARGET_CATEGORIES, split="test")
        c_rows = []
        for corr in SUPPORTED_CORRUPTIONS:
            for sev in [1, 2, 3, 4, 5]:
                for idx, s in enumerate(all_test):
                    c_img = apply_corruption(s.image, corr, sev)
                    rmap, _ = compute_pure_freq_raw_map(c_img, s.category, fft_hp_notch, nsa_fg, eval_size=args.eval_size)
                    mean_v, std_v = train_stats[s.category]
                    _, score = normalize_with_train_stats(rmap, mean_v, std_v)
                    c_rows.append({
                        "experiment_id": "exp08_f0_pure_freq",
                        "corruption": corr,
                        "severity": sev,
                        "category": s.category,
                        "is_anomaly": int(bool(s.is_anomaly)),
                        "max_conf": round(score, 6),
                    })
        c_df = pd.DataFrame(c_rows)
        c_df.to_csv(os.path.join(args.output_dir, "exp08_f0_mvtec_c_scores.csv"), index=False)
        print(f"Saved MVTec-AD-C scores -> {os.path.join(args.output_dir, 'exp08_f0_mvtec_c_scores.csv')}")


if __name__ == "__main__":
    main()
