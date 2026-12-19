#!/usr/bin/env python3
"""
Phase 1 Zero-Retrain FAR-DER Audit — Inference & Inventory Runner.

Loads existing YOLOv11-seg checkpoints (EXP-00 to EXP-08) without retraining,
applies each experiment's exact frequency eval_pipeline (T_freq only), and exports
raw per-image anomaly scores at conf=0.001 (max_det=300) for:
  1. Clean isolated MVTec AD test split (722 images: 553 defective, 169 good).
  2. MVTec-AD-C optical corruptions (4 corruptions x 5 severities) for selected
     experiments (e.g., exp01_cutpaste, exp05_cutpaste_dwt, exp08_full_adaptive,
     exp02_draem, exp03_nsa).

All threshold sweeps, DET curves, cost-weighted optima, and figures are then
computed locally on CPU via `tools/analyze_far_der_audit.py`.
"""

import argparse
import gc
import json
import logging
import os
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import pandas as pd

# Ensure project root in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from data_engine.corruptions.corruptions_engine import SUPPORTED_CORRUPTIONS, apply_corruption
from data_engine.loaders.mvtec_loader import MVTecLoader
from data_engine.sample import Sample
from evaluation.dual_domain_metrics import DualDomainEvaluator
from experiments.run_experiment import build_pipelines_from_config, load_yaml

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("Phase1AuditInference")

DEFAULT_EXPERIMENTS = [
    ("exp00_baseline", "configs/experiments/exp00_baseline.yaml"),
    ("exp01_cutpaste", "configs/experiments/exp01_cutpaste.yaml"),
    ("exp02_draem", "configs/experiments/exp02_draem.yaml"),
    ("exp03_nsa", "configs/experiments/exp03_nsa.yaml"),
    ("exp04_cutpaste_fft", "configs/experiments/exp04_cutpaste_fft.yaml"),
    ("exp05_cutpaste_dwt", "configs/experiments/exp05_cutpaste_dwt.yaml"),
    ("exp06_draem_fft", "configs/experiments/exp06_draem_fft.yaml"),
    ("exp07_nsa_dwt", "configs/experiments/exp07_nsa_dwt.yaml"),
    ("exp08_full_adaptive", "configs/experiments/exp08_full_adaptive.yaml"),
    ("exp08_s_spatial_only", "configs/experiments/exp08_s_spatial_only.yaml"),
    ("exp08_f_freq_only", "configs/experiments/exp08_f_freq_only.yaml"),
    ("exp08_cal_spatial_freq", "configs/experiments/exp08_cal_spatial_freq.yaml"),
    ("exp09_self_routing_enhanced", "configs/experiments/exp09_self_routing_enhanced.yaml"),
]

TARGET_CATEGORIES = ["grid", "carpet", "tile", "screw", "pill", "bottle"]


def resolve_checkpoint_path(checkpoints_dir: str, exp_id: str) -> Optional[str]:
    """Looks for `{exp_id}_best.pt` or `{exp_id}/train_run/weights/best.pt`."""
    candidates = [
        os.path.join(checkpoints_dir, f"{exp_id}_best.pt"),
        os.path.join(checkpoints_dir, exp_id, "best.pt"),
        os.path.join(checkpoints_dir, exp_id, "train_run", "weights", "best.pt"),
        os.path.join("results", "experiments", exp_id, "train_run", "weights", "best.pt"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def predict_image_score(
    yolo_model,
    img_rgb: np.ndarray,
    imgsz: int = 640,
    conf: float = 0.001,
    max_det: int = 300,
) -> Tuple[float, int, float]:
    """
    Runs YOLOv11-seg on a single RGB image at low confidence floor (`conf=0.001`)
    and returns: (max_conf, num_dets, sum_area_ratio).
    """
    h, w = img_rgb.shape[:2]
    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    results = yolo_model.predict(
        img_bgr,
        imgsz=imgsz,
        conf=conf,
        max_det=max_det,
        verbose=False,
    )
    if not results:
        return 0.0, 0, 0.0

    r = results[0]
    if r.boxes is None or len(r.boxes) == 0:
        return 0.0, 0, 0.0

    confs = r.boxes.conf.cpu().numpy()
    max_conf = float(np.max(confs)) if len(confs) > 0 else 0.0
    num_dets = int(len(confs))

    sum_area_ratio = 0.0
    if r.masks is not None and r.masks.data is not None and len(r.masks.data) > 0:
        raw_masks = r.masks.data.cpu().numpy()
        # Mask union ratio at prototype resolution (fast, resolution-invariant)
        union_mask = np.any(raw_masks >= 0.5, axis=0)
        sum_area_ratio = float(np.mean(union_mask))

    return max_conf, num_dets, sum_area_ratio


def run_preflight_inventory(
    checkpoints_dir: str,
    dataset_root: str,
    selected_exps: List[Tuple[str, str]],
) -> Tuple[Dict[str, Any], List[Sample]]:
    """
    Verifies all experiment YAML configs, checkpoint files, and the exact
    722-image MVTec AD test split (553 defective, 169 good).
    """
    loader = MVTecLoader(root_dir=dataset_root, defect_free=True)
    test_samples = loader.load(categories=TARGET_CATEGORIES, split="test")

    per_cat_counts: Dict[str, Dict[str, int]] = {}
    for cat in TARGET_CATEGORIES:
        cat_s = [s for s in test_samples if s.category == cat]
        n_def = sum(1 for s in cat_s if s.is_anomaly)
        n_good = sum(1 for s in cat_s if not s.is_anomaly)
        per_cat_counts[cat] = {"defect": n_def, "good": n_good, "total": len(cat_s)}

    total_def = sum(v["defect"] for v in per_cat_counts.values())
    total_good = sum(v["good"] for v in per_cat_counts.values())

    ckpt_status: Dict[str, Any] = {}
    for exp_id, cfg_path in selected_exps:
        abs_cfg = os.path.join(PROJECT_ROOT, cfg_path) if not os.path.isabs(cfg_path) else cfg_path
        ckpt_path = resolve_checkpoint_path(checkpoints_dir, exp_id)
        ckpt_status[exp_id] = {
            "config_exists": os.path.isfile(abs_cfg),
            "config_path": cfg_path,
            "checkpoint_exists": ckpt_path is not None,
            "checkpoint_path": ckpt_path,
            "checkpoint_size_mb": round(os.path.getsize(ckpt_path) / (1024 * 1024), 2) if ckpt_path else None,
        }

    inventory = {
        "timestamp": datetime.now().isoformat(),
        "dataset_root": dataset_root,
        "checkpoints_dir": checkpoints_dir,
        "test_split_counts": {
            "total": len(test_samples),
            "defect": total_def,
            "good": total_good,
            "expected_total": 722,
            "expected_defect": 553,
            "expected_good": 169,
            "exact_match": (len(test_samples) == 722 and total_def == 553 and total_good == 169),
            "per_category": per_cat_counts,
        },
        "experiments": ckpt_status,
    }
    return inventory, test_samples


def run_clean_inference_for_exp(
    exp_id: str,
    cfg_path: str,
    ckpt_path: str,
    test_samples: List[Sample],
    out_csv: str,
    imgsz: int = 640,
    conf: float = 0.001,
    max_det: int = 300,
    device: str = "",
) -> pd.DataFrame:
    """Runs clean test inference for one experiment and writes per-image CSV."""
    from ultralytics import YOLO

    cfg = load_yaml(cfg_path)
    _, eval_pipeline = build_pipelines_from_config(cfg.get("data_engine", {}))

    logger.info(f"[{exp_id}] Applying eval_pipeline ({eval_pipeline}) to {len(test_samples)} test images...")
    processed_test = eval_pipeline.run(test_samples) if len(eval_pipeline) > 0 else test_samples

    logger.info(f"[{exp_id}] Loading checkpoint: {ckpt_path}")
    model = YOLO(ckpt_path)
    if device:
        model.to(device)

    t0 = time.time()
    records = []
    for idx, sample in enumerate(processed_test):
        max_conf, num_dets, area_ratio = predict_image_score(
            model, sample.image, imgsz=imgsz, conf=conf, max_det=max_det
        )
        group = "Texture" if sample.category.lower() in DualDomainEvaluator.TEXTURE_CATEGORIES else "Object"
        records.append({
            "experiment_id": exp_id,
            "category": sample.category,
            "group": group,
            "image_path": sample.image_path or f"{sample.category}_{idx}",
            "defect_type": sample.defect_type,
            "is_anomaly": int(bool(sample.is_anomaly)),
            "max_conf": round(max_conf, 6),
            "num_dets": num_dets,
            "sum_area_ratio": round(area_ratio, 6),
            "eval_conf": conf,
        })

    elapsed = time.time() - t0
    df = pd.DataFrame(records)
    df.to_csv(out_csv, index=False)
    logger.info(f"[{exp_id}] Clean inference done in {elapsed:.1f}s -> {out_csv} ({len(df)} rows)")

    del model, processed_test
    gc.collect()
    return df


def run_mvtec_c_inference_for_exp(
    exp_id: str,
    cfg_path: str,
    ckpt_path: str,
    test_samples: List[Sample],
    out_csv: str,
    corruptions: List[str],
    severities: List[int],
    imgsz: int = 640,
    conf: float = 0.001,
    max_det: int = 300,
    device: str = "",
) -> pd.DataFrame:
    """
    Runs MVTec-AD-C optical corruption inference with exact per-sample category
    routing (`sample.category`) so MaterialAdaptiveRouter (EXP-08) routes
    Texture->2D-FFT and Object->2D-DWT faithfully.
    """
    from ultralytics import YOLO

    cfg = load_yaml(cfg_path)
    _, eval_pipeline = build_pipelines_from_config(cfg.get("data_engine", {}))

    logger.info(f"[{exp_id}] Starting MVTec-AD-C inference ({len(corruptions)} corruptions x {len(severities)} severities)...")
    model = YOLO(ckpt_path)
    if device:
        model.to(device)

    t0 = time.time()
    records = []
    for corr in corruptions:
        for sev in severities:
            c_t0 = time.time()
            for idx, sample in enumerate(test_samples):
                corrupted_rgb = apply_corruption(sample.image, corr, sev)
                if len(eval_pipeline) > 0:
                    tmp_s = Sample(
                        image=corrupted_rgb,
                        category=sample.category,
                        defect_type=sample.defect_type,
                        is_anomaly=sample.is_anomaly,
                    )
                    for proc in eval_pipeline.processors:
                        tmp_s = proc.process(tmp_s)
                    corrupted_rgb = tmp_s.image

                max_conf, num_dets, area_ratio = predict_image_score(
                    model, corrupted_rgb, imgsz=imgsz, conf=conf, max_det=max_det
                )
                group = "Texture" if sample.category.lower() in DualDomainEvaluator.TEXTURE_CATEGORIES else "Object"
                records.append({
                    "experiment_id": exp_id,
                    "corruption": corr,
                    "severity": sev,
                    "category": sample.category,
                    "group": group,
                    "image_path": sample.image_path or f"{sample.category}_{idx}",
                    "defect_type": sample.defect_type,
                    "is_anomaly": int(bool(sample.is_anomaly)),
                    "max_conf": round(max_conf, 6),
                    "num_dets": num_dets,
                    "sum_area_ratio": round(area_ratio, 6),
                    "eval_conf": conf,
                })
            logger.info(f"[{exp_id}] MVTec-AD-C {corr} sev={sev} done in {time.time() - c_t0:.1f}s")

    df = pd.DataFrame(records)
    df.to_csv(out_csv, index=False)
    logger.info(f"[{exp_id}] MVTec-AD-C complete in {time.time() - t0:.1f}s -> {out_csv} ({len(df)} rows)")

    del model
    gc.collect()
    return df


def main():
    parser = argparse.ArgumentParser(description="Phase 1 Zero-Retrain FAR-DER Audit Inference")
    parser.add_argument(
        "--checkpoints-dir",
        type=str,
        default="checkpoints",
        help="Directory containing `{exp_id}_best.pt` checkpoints (e.g. Drive checkpoints folder)",
    )
    parser.add_argument("--dataset-root", type=str, default="./mvtec_ad", help="Root dir of MVTec AD dataset")
    parser.add_argument(
        "--output-dir",
        type=str,
        default="results/phase1_audit/raw_scores",
        help="Output directory for raw per-image score CSVs and inventory_report.json",
    )
    parser.add_argument("--conf", type=float, default=0.001, help="Internal YOLO confidence floor (default: 0.001)")
    parser.add_argument("--max-det", type=int, default=300, help="Max detections per image (default: 300)")
    parser.add_argument("--imgsz", type=int, default=640, help="Inference resolution (default: 640)")
    parser.add_argument("--device", type=str, default="", help="Torch device override (e.g. '0', 'cpu')")
    parser.add_argument(
        "--exps",
        nargs="+",
        default=None,
        help="Subset of experiment IDs for clean inference (default: all 9 EXP-00..EXP-08)",
    )
    parser.add_argument(
        "--robustness-exps",
        nargs="*",
        default=["exp01_cutpaste", "exp05_cutpaste_dwt", "exp08_full_adaptive"],
        help="Experiment IDs to evaluate on MVTec-AD-C (pass empty to skip)",
    )
    parser.add_argument("--skip-existing", action="store_true", help="Skip experiments whose output CSV already exists")
    parser.add_argument("--inventory-only", action="store_true", help="Only run preflight inventory check and exit")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)

    selected_exps = DEFAULT_EXPERIMENTS
    if args.exps:
        allowed = set(args.exps)
        selected_exps = [(eid, cfg) for eid, cfg in DEFAULT_EXPERIMENTS if eid in allowed]

    # 1. Preflight inventory
    inventory, test_samples = run_preflight_inventory(args.checkpoints_dir, args.dataset_root, selected_exps)
    inventory["eval_conf"] = args.conf
    inventory["max_det"] = args.max_det
    inventory["imgsz"] = args.imgsz
    inv_path = os.path.join(args.output_dir, "inventory_report.json")
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2)

    counts = inventory["test_split_counts"]
    logger.info(
        f"Test Split Inventory: total={counts['total']} (defect={counts['defect']}, good={counts['good']}) "
        f"| exact_match_722={counts['exact_match']}"
    )
    missing = [eid for eid, info in inventory["experiments"].items() if not info["checkpoint_exists"]]
    logger.info(
        f"Checkpoints found: {len(selected_exps) - len(missing)}/{len(selected_exps)} "
        f"(missing: {missing if missing else 'None'})"
    )
    logger.info(f"Saved preflight inventory to {inv_path}")

    if args.inventory_only:
        return

    if not counts["exact_match"]:
        logger.warning("Test split count does not equal expected 722 (553 defect / 169 good). Proceeding with caution.")

    # 2. Clean test inference across EXP-00..EXP-08
    for exp_id, cfg_path in selected_exps:
        info = inventory["experiments"][exp_id]
        if not info["checkpoint_exists"]:
            logger.error(f"[{exp_id}] Checkpoint missing! Skipping clean inference.")
            continue
        out_csv = os.path.join(args.output_dir, f"{exp_id}_clean_scores.csv")
        if args.skip_existing and os.path.isfile(out_csv):
            logger.info(f"[{exp_id}] Clean CSV exists, skipping (--skip-existing): {out_csv}")
            continue
        abs_cfg = os.path.join(PROJECT_ROOT, cfg_path)
        run_clean_inference_for_exp(
            exp_id=exp_id,
            cfg_path=abs_cfg,
            ckpt_path=info["checkpoint_path"],
            test_samples=test_samples,
            out_csv=out_csv,
            imgsz=args.imgsz,
            conf=args.conf,
            max_det=args.max_det,
            device=args.device,
        )

    # 3. MVTec-AD-C corruption inference for selected experiments
    rob_set = set(args.robustness_exps or [])
    if rob_set:
        cfg_lookup = dict(DEFAULT_EXPERIMENTS)
        for exp_id in args.robustness_exps:
            if exp_id not in cfg_lookup:
                logger.warning(f"[{exp_id}] Unknown experiment ID for MVTec-AD-C, skipping.")
                continue
            ckpt_path = resolve_checkpoint_path(args.checkpoints_dir, exp_id)
            if not ckpt_path:
                logger.error(f"[{exp_id}] Checkpoint missing! Skipping MVTec-AD-C inference.")
                continue
            out_csv = os.path.join(args.output_dir, f"{exp_id}_mvtec_c_scores.csv")
            if args.skip_existing and os.path.isfile(out_csv):
                logger.info(f"[{exp_id}] MVTec-AD-C CSV exists, skipping (--skip-existing): {out_csv}")
                continue
            abs_cfg = os.path.join(PROJECT_ROOT, cfg_lookup[exp_id])
            run_mvtec_c_inference_for_exp(
                exp_id=exp_id,
                cfg_path=abs_cfg,
                ckpt_path=ckpt_path,
                test_samples=test_samples,
                out_csv=out_csv,
                corruptions=list(SUPPORTED_CORRUPTIONS),
                severities=[1, 2, 3, 4, 5],
                imgsz=args.imgsz,
                conf=args.conf,
                max_det=args.max_det,
                device=args.device,
            )

    logger.info("Phase 1 Zero-Retrain Inference complete!")


if __name__ == "__main__":
    main()
