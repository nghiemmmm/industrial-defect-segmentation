#!/usr/bin/env python3
"""
Package 2A Verification Tool: Two-Stage Physical Spectral-Spatial Router.

Measures real Border-Interior Contrast (FBC), Border-Touch Ratio, FG Area Ratio,
and 2D-FFT Off-DC Peak Energy Ratio (PER) across all categories present in `mvtec_ad/`
(reporting both the 6 core categories and any additional MVTec AD categories found).
Saves a JSON & CSV summary to `results/phase2_icisn/spectral_router_verification.*`.
"""

import argparse
import json
import os
import sys

import pandas as pd

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from data_engine.frequency.spectral_router import AutoSpectralMaterialRouter
from data_engine.loaders.mvtec_loader import MVTecLoader

CORE_6_EXPECTED = {
    "grid": "periodic_texture",
    "carpet": "stochastic_texture",
    "tile": "stochastic_texture",
    "screw": "rigid_object",
    "pill": "rigid_object",
    "bottle": "rigid_object",
}

ALL_15_EXPECTED_STAGE1 = {
    "grid": "texture", "carpet": "texture", "tile": "texture",
    "leather": "texture", "wood": "texture",
    "bottle": "object", "cable": "object", "capsule": "object",
    "hazelnut": "object", "metal_nut": "object", "pill": "object",
    "screw": "object", "toothbrush": "object", "transistor": "object", "zipper": "object",
}


def main():
    parser = argparse.ArgumentParser(description="Verify 2-Stage Physical Spectral Router on real MVTec AD train/good")
    parser.add_argument("--dataset-root", type=str, default="./mvtec_ad")
    parser.add_argument("--output-dir", type=str, default="results/phase2_icisn")
    parser.add_argument("--max-per-cat", type=int, default=30)
    parser.add_argument("--contrast-thresh", type=float, default=4.0)
    parser.add_argument("--border-touch-thresh", type=float, default=0.55)
    parser.add_argument("--per-thresh", type=float, default=0.62)
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)

    loader = MVTecLoader(root_dir=args.dataset_root, defect_free=True, split_ratio=1.0)
    available_cats = loader.get_categories()
    print(f"Found {len(available_cats)} categories in {args.dataset_root}: {available_cats}")

    ref_samples = []
    for cat in available_cats:
        cat_samples = loader.load(categories=[cat], split="train")
        ref_samples.extend(cat_samples[: args.max_per_cat])

    router = AutoSpectralMaterialRouter(
        contrast_threshold=args.contrast_thresh,
        border_touch_threshold=args.border_touch_thresh,
        per_threshold=args.per_thresh,
    )
    report = router.fit(ref_samples, max_per_category=args.max_per_cat)

    rows = []
    core_correct = 0
    core_total = 0
    stage1_correct = 0
    stage1_total = 0

    for cat, info in report.items():
        pred_route = info["route"]
        pred_stage1 = "object" if pred_route == "rigid_object" else "texture"
        exp_route = CORE_6_EXPECTED.get(cat, "N/A")
        exp_stage1 = ALL_15_EXPECTED_STAGE1.get(cat, "N/A")

        is_core_match = (pred_route == exp_route) if exp_route != "N/A" else None
        is_s1_match = (pred_stage1 == exp_stage1) if exp_stage1 != "N/A" else None

        if is_core_match is not None:
            core_total += 1
            core_correct += int(is_core_match)
        if is_s1_match is not None:
            stage1_total += 1
            stage1_correct += int(is_s1_match)

        rows.append({
            "category": cat,
            "border_interior_contrast": info["border_interior_contrast"],
            "border_touch_ratio": info["border_touch_ratio"],
            "fg_area_ratio": info["fg_area_ratio"],
            "spectral_peak_energy_ratio": info["spectral_peak_energy_ratio"],
            "predicted_route": pred_route,
            "expected_core6_route": exp_route,
            "core6_match": is_core_match,
            "stage1_match": is_s1_match,
        })

    df = pd.DataFrame(rows)
    csv_path = os.path.join(args.output_dir, "spectral_router_verification.csv")
    json_path = os.path.join(args.output_dir, "spectral_router_verification.json")
    df.to_csv(csv_path, index=False)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "thresholds": {
                    "contrast_threshold": args.contrast_thresh,
                    "border_touch_threshold": args.border_touch_thresh,
                    "per_threshold": args.per_thresh,
                },
                "core6_accuracy": f"{core_correct}/{core_total}",
                "stage1_accuracy": f"{stage1_correct}/{stage1_total}",
                "per_category": rows,
            },
            f,
            indent=2,
        )

    print("\n=== TWO-STAGE PHYSICAL SPECTRAL ROUTER VERIFICATION ===")
    print(df.to_string(index=False))
    print(f"\nCore-6 Exact 2-Stage Match : {core_correct}/{core_total}")
    print(f"All-Available Stage-1 Match: {stage1_correct}/{stage1_total}")
    print(f"Saved -> {csv_path}")


if __name__ == "__main__":
    main()
