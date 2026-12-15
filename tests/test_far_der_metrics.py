import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from evaluation.far_der_metrics import (
    compute_det_area,
    compute_factory_cost_optimum,
    compute_far_at_recall,
    compute_operating_curve,
    compute_threshold_metrics,
    summarize_score_pair,
)


class TestFarDerMetrics:
    def test_perfect_separation(self):
        """Perfect model: all defects high score (0.95), all good low score (0.01)."""
        defects = [0.95] * 50
        goods = [0.01] * 20

        m025 = compute_threshold_metrics(defects, goods, 0.25)
        m050 = compute_threshold_metrics(defects, goods, 0.50)
        assert m025["far"] == 0.0
        assert m025["der"] == 0.0
        assert m025["recall"] == 1.0
        assert m025["f1"] == pytest.approx(1.0, abs=1e-6)
        assert m025["f2"] == pytest.approx(1.0, abs=1e-6)
        assert m050["far"] == 0.0
        assert m050["der"] == 0.0

        far90 = compute_far_at_recall(defects, goods, target_recall=0.90)
        far95 = compute_far_at_recall(defects, goods, target_recall=0.95)
        assert far90["far"] == 0.0
        assert far90["achievable_above_zero"] is True
        assert far95["far"] == 0.0
        assert far95["achievable_above_zero"] is True

        curve = compute_operating_curve(defects, goods)
        assert compute_det_area(curve["far"], curve["der"]) == pytest.approx(0.0, abs=1e-4)

    def test_silent_model_trap(self):
        """Silent model (all 0.0): FAR=0% at tau=0.25/0.50, but DER=100% and FAR@90%R=100%."""
        defects = [0.0] * 50
        goods = [0.0] * 20

        m025 = compute_threshold_metrics(defects, goods, 0.25)
        assert m025["far"] == 0.0
        assert m025["der"] == 1.0
        assert m025["recall"] == 0.0
        assert m025["f1"] == 0.0
        assert m025["f2"] == 0.0

        far90 = compute_far_at_recall(defects, goods, target_recall=0.90)
        assert far90["far"] == 1.0
        assert far90["achievable_above_zero"] is False
        assert far90["max_recall_above_zero"] == 0.0

    def test_all_alarm_model(self):
        """Always-alarm model (all 1.0): DER=0%, FAR=100%, FAR@90%R=100%."""
        defects = [1.0] * 30
        goods = [1.0] * 15

        m050 = compute_threshold_metrics(defects, goods, 0.50)
        assert m050["far"] == 1.0
        assert m050["der"] == 0.0
        assert m050["recall"] == 1.0

        far90 = compute_far_at_recall(defects, goods, target_recall=0.90)
        assert far90["far"] == 1.0

    def test_factory_cost_threshold_monotonicity(self):
        """
        Increasing w_FN / w_FP penalty (1 -> 5 -> 10) must monotonically lower
        (or keep equal) the optimal confidence threshold tau* to avoid escaping defects.
        """
        rng = np.random.default_rng(42)
        defects = np.clip(rng.normal(0.55, 0.20, size=200), 0.01, 0.99)
        goods = np.clip(rng.normal(0.25, 0.15, size=100), 0.01, 0.99)

        opt = compute_factory_cost_optimum(defects, goods, cost_ratios=(1.0, 5.0, 10.0))
        tau_1 = opt["ratio_1"]["tau_opt"]
        tau_5 = opt["ratio_5"]["tau_opt"]
        tau_10 = opt["ratio_10"]["tau_opt"]

        assert tau_10 <= tau_5 + 1e-9
        assert tau_5 <= tau_1 + 1e-9
        assert opt["ratio_10"]["der_at_opt"] <= opt["ratio_1"]["der_at_opt"] + 1e-9

    def test_summarize_score_pair_conf001_vs_conf01_delta(self):
        """Verifies Image-AUROC@0.001 vs simulated @0.01 delta captures sub-0.01 separation."""
        defects = [0.005] * 20 + [0.60] * 10
        goods = [0.001] * 20
        summary = summarize_score_pair(defects, goods)

        assert summary["image_auroc_001"] == pytest.approx(1.0, abs=1e-4)
        # When scores < 0.01 are zeroed, the 20 defects at 0.005 tie with goods at 0.001 -> AUROC drops
        assert summary["image_auroc_01"] < summary["image_auroc_001"]
        assert summary["image_auroc_delta"] > 0.0


class TestPhase1AnalyzerEndToEnd:
    def test_mock_clean_and_mvtec_c_analysis(self, tmp_path):
        """End-to-end test of tools/analyze_far_der_audit.py on mock 722-row score CSVs."""
        scores_dir = tmp_path / "raw_scores"
        out_dir = tmp_path / "audit_out"
        scores_dir.mkdir()

        rng = np.random.default_rng(7)
        cats = [
            ("grid", "Texture", 57, 21),
            ("carpet", "Texture", 89, 28),
            ("tile", "Texture", 84, 33),
            ("screw", "Object", 119, 41),
            ("pill", "Object", 141, 26),
            ("bottle", "Object", 63, 20),
        ]

        # Build mock clean scores for a silent model (exp04) and a strong model (exp08)
        for exp_id, def_mean, good_mean in [
            ("exp04_cutpaste_fft", 0.0, 0.0),
            ("exp08_full_adaptive", 0.65, 0.12),
        ]:
            rows = []
            for cat, grp, n_def, n_good in cats:
                for i in range(n_def):
                    sc = 0.0 if def_mean == 0.0 else float(np.clip(rng.normal(def_mean, 0.18), 0.0, 0.99))
                    rows.append({
                        "experiment_id": exp_id,
                        "category": cat,
                        "group": grp,
                        "image_path": f"{cat}_def_{i}.png",
                        "defect_type": "scratch",
                        "is_anomaly": 1,
                        "max_conf": sc,
                        "num_dets": 1 if sc > 0 else 0,
                        "sum_area_ratio": 0.05 if sc > 0 else 0.0,
                        "eval_conf": 0.001,
                    })
                for i in range(n_good):
                    sc = 0.0 if good_mean == 0.0 else float(np.clip(rng.normal(good_mean, 0.10), 0.0, 0.99))
                    rows.append({
                        "experiment_id": exp_id,
                        "category": cat,
                        "group": grp,
                        "image_path": f"{cat}_good_{i}.png",
                        "defect_type": "good",
                        "is_anomaly": 0,
                        "max_conf": sc,
                        "num_dets": 1 if sc > 0 else 0,
                        "sum_area_ratio": 0.01 if sc > 0 else 0.0,
                        "eval_conf": 0.001,
                    })
            pd.DataFrame(rows).to_csv(scores_dir / f"{exp_id}_clean_scores.csv", index=False)

        # Build mock MVTec-AD-C scores for exp01_cutpaste
        c_rows = []
        for corr in ["gaussian_noise", "motion_blur"]:
            for sev in [1, 4]:
                for i in range(10):
                    c_rows.append({
                        "experiment_id": "exp01_cutpaste",
                        "corruption": corr,
                        "severity": sev,
                        "category": "bottle",
                        "group": "Object",
                        "image_path": f"b_{i}.png",
                        "defect_type": "broken" if i < 6 else "good",
                        "is_anomaly": 1 if i < 6 else 0,
                        "max_conf": 0.0,
                        "num_dets": 0,
                        "sum_area_ratio": 0.0,
                        "eval_conf": 0.001,
                    })
        pd.DataFrame(c_rows).to_csv(scores_dir / "exp01_cutpaste_mvtec_c_scores.csv", index=False)

        cmd = [
            sys.executable,
            os.path.join("tools", "analyze_far_der_audit.py"),
            "--scores-dir", str(scores_dir),
            "--legacy-results-dir", os.path.join("results", "experiments"),
            "--output-dir", str(out_dir),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0, f"Analyzer failed:\n{res.stderr}"

        # Verify all expected outputs exist
        assert (out_dir / "far_der_overall_macro.csv").is_file()
        assert (out_dir / "far_der_overall_pooled.csv").is_file()
        assert (out_dir / "far_der_per_category_exp08.csv").is_file()
        assert (out_dir / "mvtec_c_far_der_diagnostic.csv").is_file()
        assert (out_dir / "PHASE1_DIAGNOSTIC_REPORT.md").is_file()

        try:
            import matplotlib  # noqa: F401
            has_mpl = True
        except ImportError:
            has_mpl = False
        if has_mpl:
            assert (out_dir / "figures" / "fig_det_curves_all_exps.png").is_file()
            assert (out_dir / "figures" / "fig_exp08_per_category_far_der.png").is_file()
            assert (out_dir / "figures" / "fig_factory_cost_curves.png").is_file()
            assert (out_dir / "figures" / "fig_mvtec_c_far_vs_der.png").is_file()

        # Verify silent-model flag & post-hoc oracle disclaimer appear in report
        report_text = (out_dir / "PHASE1_DIAGNOSTIC_REPORT.md").read_text(encoding="utf-8")
        assert "post-hoc oracle operating points" in report_text
        assert "exp04_cutpaste_fft" in report_text
        assert "bẫy im lặng" in report_text
