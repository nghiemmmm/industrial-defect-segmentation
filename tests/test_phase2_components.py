import os
import numpy as np
import pandas as pd
import pytest

from data_engine.frequency.dwt_filter import DWTSubbandFilter
from data_engine.frequency.fft_filter import FFTPeriodicSuppressionFilter
from data_engine.frequency.spectral_router import (
    AutoSpectralMaterialRouter,
    classify_substrate_two_stage,
    compute_image_physical_descriptors,
)
from data_engine.loaders.mvtec_loader import MVTecLoader
from data_engine.sample import Sample
from data_engine.synthesizers.enhanced_nsa_synthesizer import EnhancedNSASynthesizer
from evaluation.conformal_calibration import (
    compute_conformal_threshold,
    evaluate_calibrated_operating_points,
)


class TestFrequencyOnlyLeakageAndSignPreservation:
    def test_dwt_frequency_only_preserves_negative_and_positive_edges_and_neutralizes_chroma(self):
        """
        Verifies DWTSubbandFilter(alpha=0.0, frequency_only=True):
        1. Preserves BOTH negative (<128) and positive (>128) edge responses on a step image.
        2. Neutralizes chroma (R == G == B) even on a strongly colored red/blue input
           so zero spatial color leaks into Frequency-Only YOLO (`EXP-08-F`).
        """
        img = np.zeros((128, 128, 3), dtype=np.uint8)
        # Step at odd column 63 so Haar (2k, 2k+1) pair (62, 63) straddles the edge!
        img[:, :63] = [30, 40, 200]
        img[:, 63:] = [230, 50, 30]
        sample = Sample(image=img, category="bottle", defect_type="good", is_anomaly=False)

        filt = DWTSubbandFilter(alpha=0.0, gamma=1.6, wavelet="haar", frequency_only=True)
        out = filt.process(sample).image

        # 1. Neutral chroma check: all 3 RGB channels must match (grayscale)
        assert np.max(np.abs(out[:, :, 0].astype(int) - out[:, :, 1].astype(int))) <= 1
        assert np.max(np.abs(out[:, :, 0].astype(int) - out[:, :, 2].astype(int))) <= 1

        # 2. Both negative (< 128) and positive (> 128) edge excursions preserved around center 128
        y_out = out[:, :, 0].astype(int)
        assert int(y_out.min()) < 115, f"Negative edge clipped! min={y_out.min()}"
        assert int(y_out.max()) > 140, f"Positive edge missing! max={y_out.max()}"

    def test_fft_residual_highpass_preserves_negative_and_positive_edges_and_neutralizes_chroma(self):
        """
        Verifies FFTPeriodicSuppressionFilter(output_mode='residual_highpass'):
        1. Preserves both negative (<128) and positive (>128) responses around 128.
        2. Neutralizes chroma (R == G == B) with zero spatial color leakage.
        """
        img = np.full((128, 128, 3), [200, 60, 40], dtype=np.uint8)
        # Inject bright dot and dark dot (positive and negative local impulses)
        img[40:48, 40:48] = [255, 255, 255]
        img[80:88, 80:88] = [0, 0, 0]
        sample = Sample(image=img, category="grid", defect_type="good", is_anomaly=False)

        filt = FFTPeriodicSuppressionFilter(tau=3.5, notch_sigma=3.5, output_mode="residual_highpass")
        out = filt.process(sample).image

        assert np.max(np.abs(out[:, :, 0].astype(int) - out[:, :, 1].astype(int))) <= 1
        assert np.max(np.abs(out[:, :, 0].astype(int) - out[:, :, 2].astype(int))) <= 1

        y_out = out[:, :, 0].astype(int)
        assert int(y_out.min()) < 110, f"Negative residual clipped! min={y_out.min()}"
        assert int(y_out.max()) > 145, f"Positive residual missing! max={y_out.max()}"


class TestConformalCalibration:
    def test_finite_sample_rank_and_monotonicity(self):
        rng = np.random.default_rng(42)
        cal_scores = rng.uniform(0.01, 0.40, size=50)

        r05 = compute_conformal_threshold(cal_scores, alpha=0.05)
        r10 = compute_conformal_threshold(cal_scores, alpha=0.10)
        r15 = compute_conformal_threshold(cal_scores, alpha=0.15)

        assert r05["n_cal"] == 50
        assert r05["rank_k"] == 49
        assert r05["is_fallback"] is False
        assert r05["tau_cal"] >= r10["tau_cal"] >= r15["tau_cal"]

    def test_small_sample_fallback_flag(self):
        cal_scores = [0.05, 0.10, 0.20]
        res = compute_conformal_threshold(cal_scores, alpha=0.05)
        assert res["is_fallback"] is True
        assert res["tau_cal"] > 0.20

    def test_evaluate_calibrated_operating_points(self):
        cal_df = pd.DataFrame({
            "category": ["bottle"] * 42 + ["carpet"] * 56,
            "max_conf": np.concatenate([
                np.linspace(0.001, 0.03, 42),
                np.linspace(0.01, 0.30, 56),
            ]),
        })
        test_df = pd.DataFrame({
            "category": ["bottle"] * 20 + ["carpet"] * 20,
            "is_anomaly": ([1] * 10 + [0] * 10) * 2,
            "max_conf": (
                [0.20] * 10 + [0.01] * 10  # bottle: all defects at 0.20 (<0.50 fixed!), goods at 0.01
                + [0.60] * 10 + [0.05] * 10
            ),
        })
        res = evaluate_calibrated_operating_points(cal_df, test_df, alphas=(0.05, 0.10, 0.15))
        summ = res["summary"].set_index("mode")
        # Fixed tau=0.50 misses all bottle defects (DER=0.50 macro), whereas Conformal alpha=0.05 catches them all!
        assert summ.loc["Fixed_tau_0.50", "macro_der"] == pytest.approx(0.50, abs=1e-4)
        assert summ.loc["Conformal_alpha_0.05", "macro_der"] == pytest.approx(0.0, abs=1e-4)
        assert summ.loc["Conformal_alpha_0.05", "fallback_cats"] == 0


class TestTwoStageSpectralRouter:
    def test_synthetic_three_substrates(self):
        h, w = 256, 256
        yy, xx = np.mgrid[:h, :w]

        # 1. Periodic texture (strong 2D sine lattice covering entire frame)
        grid_y = (128 + 80 * np.sin(2 * np.pi * xx / 16.0) * np.sin(2 * np.pi * yy / 16.0)).astype(np.uint8)
        grid_rgb = np.stack([grid_y, grid_y, grid_y], axis=-1)

        # 2. Stochastic texture (uniform random grain covering entire frame)
        rng = np.random.default_rng(123)
        stoch_rgb = rng.integers(100, 155, size=(h, w, 3), dtype=np.uint8)

        # 3. Rigid object (centered dark circle on clean bright uniform background)
        obj_rgb = np.full((h, w, 3), 235, dtype=np.uint8)
        mask_circle = ((yy - 128) ** 2 + (xx - 128) ** 2) <= (65 ** 2)
        obj_rgb[mask_circle] = [40, 45, 50]

        d_grid = compute_image_physical_descriptors(grid_rgb)
        d_stoch = compute_image_physical_descriptors(stoch_rgb)
        d_obj = compute_image_physical_descriptors(obj_rgb)

        assert classify_substrate_two_stage(d_grid) == "periodic_texture"
        assert classify_substrate_two_stage(d_stoch) == "stochastic_texture"
        assert classify_substrate_two_stage(d_obj) == "rigid_object"


class TestEnhancedNSASynthesizer:
    def test_three_modes_foreground_clamped(self):
        h, w = 256, 256
        yy, xx = np.mgrid[:h, :w]
        img = np.full((h, w, 3), 240, dtype=np.uint8)
        fg = ((yy - 128) ** 2 + (xx - 128) ** 2) <= (70 ** 2)
        img[fg] = [180, 120, 110]
        sample = Sample(image=img, category="pill", defect_type="good", is_anomaly=False)

        for mode_probs in [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]:
            synth = EnhancedNSASynthesizer(mode_probs=mode_probs, anomaly_prob=1.0, seed=42)
            out = synth.process(sample)
            assert out.image.shape == (h, w, 3)
            assert out.mask is not None and out.mask.shape == (h, w)
            assert np.sum(out.mask > 0) > 0


class TestDisjointThreeWaySplit:
    def test_mvtec_loader_disjoint_70_10_20(self):
        if not os.path.isdir(os.path.join("mvtec_ad", "bottle")):
            pytest.skip("Local mvtec_ad not available")
        loader = MVTecLoader(root_dir="./mvtec_ad", defect_free=True, split_ratio=0.70, cal_ratio=0.20, seed=42)
        tr = loader.load(categories=["bottle"], split="train", load_images=False)
        va = loader.load(categories=["bottle"], split="val", load_images=False)
        ca = loader.load(categories=["bottle"], split="cal_good", load_images=False)

        tr_p = {s.image_path for s in tr}
        va_p = {s.image_path for s in va}
        ca_p = {s.image_path for s in ca}

        assert len(tr_p & va_p) == 0
        assert len(tr_p & ca_p) == 0
        assert len(va_p & ca_p) == 0
        assert len(tr) + len(va) + len(ca) == 209
        assert len(ca) == 42  # 20% of 209 -> n_cal >= 42 -> zero fallback at alpha=0.05
