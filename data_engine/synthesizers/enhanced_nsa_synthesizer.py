"""
Enhanced Natural Synthetic Anomalies (EnhancedNSA) Synthesizer (Phase 2 — ICISN).

Addresses the rigid-object domain gap uncovered in Phase 1 (`pill`: 58.62% Im-AUROC,
`screw`: 69.83% Im-AUROC) where pure Poisson `cv2.NORMAL_CLONE` erases local chromatic
discoloration and misses fine high-aspect-ratio scratches.

Combines three foreground-clamped (Otsu silhouette) defect modes:
  1. Poisson Seamless Patch (default p=0.45): retains NSA strength on structural/glass flaws (`bottle`).
  2. Chromatic / Contamination Spot (default p=0.35): small localized Perlin blob strictly inside
     the Otsu foreground with Lab/HSV color shift, darkening, or imprint-smudge alpha blending
     (preserves chromatic contrast for `pill` defects).
  3. High-Aspect Micro-Scar (default p=0.20): narrow rotated high-contrast scratch/chip
     strictly clamped inside the foreground silhouette (targets `screw` thread scratches).
"""

from typing import Optional, Tuple
import math
import random
import cv2
import numpy as np

from data_engine.sample import Sample
from data_engine.synthesizers.nsa_synthesizer import NSASynthesizer


def _generate_small_perlin_blob(h: int, w: int, area_ratio_range: Tuple[float, float] = (0.015, 0.08)) -> np.ndarray:
    """Generates a smooth organic binary blob via upsampled random noise."""
    grid_s = 16
    low = np.random.randn(grid_s, grid_s).astype(np.float32)
    field = cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC)
    field = cv2.GaussianBlur(field, (0, 0), sigmaX=max(3.0, min(h, w) * 0.02))
    field = (field - field.min()) / (field.max() - field.min() + 1e-8)

    target_ratio = random.uniform(area_ratio_range[0], area_ratio_range[1])
    thresh = float(np.quantile(field, 1.0 - target_ratio))
    blob = (field >= thresh).astype(np.uint8)
    return blob


class EnhancedNSASynthesizer(NSASynthesizer):
    """
    Three-mode foreground-clamped rigid-object anomaly synthesizer.
    """

    def __init__(
        self,
        width_ratio_range: Tuple[float, float] = (0.05, 0.22),
        height_ratio_range: Tuple[float, float] = (0.05, 0.22),
        mode_probs: Tuple[float, float, float] = (0.45, 0.35, 0.20),
        anomaly_prob: float = 0.85,
        seed: Optional[int] = None,
        **kwargs,
    ):
        super().__init__(
            width_ratio_range=width_ratio_range,
            height_ratio_range=height_ratio_range,
            anomaly_prob=anomaly_prob,
            seed=seed,
            **kwargs,
        )
        self.name = "EnhancedNSA"
        total = sum(mode_probs)
        self.mode_probs = tuple(p / total for p in mode_probs)

    def _inject_chromatic_spot(self, image: np.ndarray, fg_mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Injects a localized chromatic/contamination spot strictly inside `fg_mask`."""
        h, w = image.shape[:2]
        ys, xs = np.where(fg_mask > 0)
        if len(ys) < 64:
            return image.copy(), np.zeros((h, w), dtype=np.uint8)

        # Pick a foreground anchor point and build a local organic spot around it
        anchor_idx = random.randint(0, len(ys) - 1)
        cy, cx = int(ys[anchor_idx]), int(xs[anchor_idx])

        fg_bbox_h = max(24, int(ys.max() - ys.min()))
        fg_bbox_w = max(24, int(xs.max() - xs.min()))
        spot_h = max(12, int(round(random.uniform(0.06, 0.20) * fg_bbox_h)))
        spot_w = max(12, int(round(random.uniform(0.06, 0.20) * fg_bbox_w)))

        y0 = max(0, cy - spot_h // 2)
        y1 = min(h, y0 + spot_h)
        x0 = max(0, cx - spot_w // 2)
        x1 = min(w, x0 + spot_w)

        local_h, local_w = y1 - y0, x1 - x0
        if local_h < 6 or local_w < 6:
            return image.copy(), np.zeros((h, w), dtype=np.uint8)

        blob = _generate_small_perlin_blob(local_h, local_w, area_ratio_range=(0.25, 0.65))
        # Soft feathering at boundary while clamping strictly to foreground
        full_mask = np.zeros((h, w), dtype=np.uint8)
        full_mask[y0:y1, x0:x1] = blob
        full_mask = (full_mask & fg_mask).astype(np.uint8)

        if np.sum(full_mask) < 16:
            return image.copy(), np.zeros((h, w), dtype=np.uint8)

        # Create realistic discoloration / dark stain / chromatic shift in Lab space
        lab = cv2.cvtColor(image, cv2.COLOR_RGB2Lab).astype(np.float32)
        stain_type = random.choice(["color_shift", "dark_stain", "bright_bleach"])
        if stain_type == "color_shift":
            lab[:, :, 0] = np.clip(lab[:, :, 0] + random.uniform(-35, 25), 0, 255)
            lab[:, :, 1] = np.clip(lab[:, :, 1] + random.choice([-1, 1]) * random.uniform(22, 55), 0, 255)
            lab[:, :, 2] = np.clip(lab[:, :, 2] + random.choice([-1, 1]) * random.uniform(22, 55), 0, 255)
        elif stain_type == "dark_stain":
            lab[:, :, 0] = np.clip(lab[:, :, 0] * random.uniform(0.35, 0.65), 0, 255)
            lab[:, :, 1] = np.clip(lab[:, :, 1] + random.uniform(-15, 20), 0, 255)
            lab[:, :, 2] = np.clip(lab[:, :, 2] + random.uniform(-15, 20), 0, 255)
        else:
            lab[:, :, 0] = np.clip(lab[:, :, 0] + random.uniform(35, 70), 0, 255)
            lab[:, :, 1] = 128.0 + (lab[:, :, 1] - 128.0) * 0.3
            lab[:, :, 2] = 128.0 + (lab[:, :, 2] - 128.0) * 0.3

        altered_rgb = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_Lab2RGB).astype(np.float32)

        alpha_map = cv2.GaussianBlur(full_mask.astype(np.float32), (5, 5), 1.2)
        beta = random.uniform(0.55, 0.92)
        blend = np.clip(alpha_map * beta, 0.0, 1.0)[:, :, None]

        syn_img = (1.0 - blend) * image.astype(np.float32) + blend * altered_rgb
        return np.clip(syn_img, 0, 255).astype(np.uint8), (full_mask * 255).astype(np.uint8)

    def _inject_micro_scar(self, image: np.ndarray, fg_mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Injects a narrow, high-contrast rotated scratch strictly inside `fg_mask`."""
        h, w = image.shape[:2]
        ys, xs = np.where(fg_mask > 0)
        if len(ys) < 64:
            return image.copy(), np.zeros((h, w), dtype=np.uint8)

        anchor_idx = random.randint(0, len(ys) - 1)
        cy, cx = int(ys[anchor_idx]), int(xs[anchor_idx])

        fg_span = max(30, int(min(ys.max() - ys.min(), xs.max() - xs.min())))
        length = max(14, int(round(random.uniform(0.10, 0.30) * fg_span)))
        thickness = max(2, int(round(random.uniform(0.012, 0.035) * fg_span)))
        angle = random.uniform(0.0, math.pi)

        dx = int(round(0.5 * length * math.cos(angle)))
        dy = int(round(0.5 * length * math.sin(angle)))
        p1 = (cx - dx, cy - dy)
        p2 = (cx + dx, cy + dy)

        scar_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.line(scar_mask, p1, p2, 1, thickness=thickness, lineType=cv2.LINE_AA)
        scar_mask = (scar_mask & fg_mask).astype(np.uint8)

        if np.sum(scar_mask) < 12:
            return image.copy(), np.zeros((h, w), dtype=np.uint8)

        # High-contrast bright metallic scratch or dark gouge
        is_dark = random.random() < 0.65
        syn_img = image.astype(np.float32).copy()
        fg_mean = np.mean(image[fg_mask > 0], axis=0)
        if is_dark:
            scar_color = np.clip(fg_mean * random.uniform(0.20, 0.50), 0, 255)
        else:
            scar_color = np.clip(fg_mean + random.uniform(55, 110), 0, 255)

        alpha = cv2.GaussianBlur(scar_mask.astype(np.float32), (3, 3), 0.7)[:, :, None]
        beta = random.uniform(0.65, 0.95)
        syn_img = (1.0 - alpha * beta) * syn_img + (alpha * beta) * scar_color[None, None, :]
        return np.clip(syn_img, 0, 255).astype(np.uint8), (scar_mask * 255).astype(np.uint8)

    def synthesize(self, sample: Sample) -> Sample:
        img = sample.image
        fg_mask = self._extract_foreground_mask(img, sample.category)

        r = random.random()
        p_poisson, p_spot, _ = self.mode_probs
        if r < p_poisson:
            return super().synthesize(sample)
        elif r < p_poisson + p_spot:
            syn_img, syn_mask = self._inject_chromatic_spot(img, fg_mask)
            if np.sum(syn_mask > 0) >= 16:
                out = sample.clone()
                out.image = syn_img
                out.mask = syn_mask
                out.is_anomaly = True
                out.defect_type = "synthetic_enhanced_nsa_spot"
                return out
            return super().synthesize(sample)
        else:
            syn_img, syn_mask = self._inject_micro_scar(img, fg_mask)
            if np.sum(syn_mask > 0) >= 12:
                out = sample.clone()
                out.image = syn_img
                out.mask = syn_mask
                out.is_anomaly = True
                out.defect_type = "synthetic_enhanced_nsa_scar"
                return out
            return super().synthesize(sample)
