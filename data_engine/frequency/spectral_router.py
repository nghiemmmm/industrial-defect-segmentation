"""
Two-Stage Physical Spectral-Spatial Material Router (Phase 2 — ICISN).

Replaces hardcoded category-name lookup (`texture_categories = {"grid", "carpet", "tile"}`)
with an unsupervised, interpretable two-stage physical router computed strictly from
nominal `train/good` reference imagery:

  Stage 1 — Spatial Substrate Classification (Texture vs. Rigid Object):
    Uses Foreground-Border Contrast (FBC / FGR): measures how sharply the interior
    region separates from the 5-pixel outer image border (isolated objects like
    bottle, pill, screw have clean homogeneous borders contrasting strongly with
    the central object silhouette, whereas full-frame textures like grid, carpet,
    and flat gray tile exhibit statistically uniform border vs. interior color).

  Stage 2 — Spectral Periodicity Gating (Periodic Texture vs. Stochastic Texture):
    For Texture substrates, computes 2D-FFT Off-DC Peak Energy Ratio (PER):
    the fraction of off-DC spectral energy concentrated in strong discrete impulses
    (|F(u,v)| > tau_per_peak * median(|F|)).
    - Periodic Texture (e.g. grid): PER >= tau_per -> enable 2D-FFT Notch Filter.
    - Stochastic Texture (e.g. carpet, tile): PER < tau_per -> bypass 2D-FFT (Identity)
      to prevent unnecessary spectral distortion on non-periodic textures.
    - Rigid Object (e.g. bottle, pill, screw): route to Haar 2D-DWT Detail Boost.
"""

from typing import Any, Dict, List, Optional, Tuple
import cv2
import numpy as np

from data_engine.base import BaseProcessor
from data_engine.sample import Sample


def compute_image_physical_descriptors(
    image_rgb: np.ndarray,
    fft_peak_tau: float = 5.0,
    dc_radius_ratio: float = 0.05,
    eval_size: int = 256,
) -> Dict[str, float]:
    """
    Computes interpretable physical descriptors from a single nominal RGB image:
      - border_interior_contrast (FBC): ratio of interior-to-border color distance
        normalized by border color spread; high for isolated objects on uniform
        backgrounds (bottle, pill, screw), low for full-frame textures (grid, carpet, tile).
      - border_fg_ratio (FGR_compact): fraction of Otsu foreground pixels that touch
        the outer 5px image border (near 1.0 or uniform for textures; near 0.0 for
        centered isolated objects).
      - spectral_peak_energy_ratio (PER): fraction of off-DC 2D-FFT energy concentrated
        in sharp periodic impulses (> fft_peak_tau * median).
    """
    img = image_rgb
    if eval_size and (img.shape[0] > eval_size or img.shape[1] > eval_size):
        img = cv2.resize(img, (eval_size, eval_size), interpolation=cv2.INTER_AREA)

    h, w = img.shape[:2]
    b = max(4, int(round(0.04 * min(h, w))))

    # 1. Border vs. Interior statistics (Stage 1: Texture vs. Rigid Object)
    border_pixels = np.concatenate([
        img[:b, :, :].reshape(-1, 3),
        img[-b:, :, :].reshape(-1, 3),
        img[:, :b, :].reshape(-1, 3),
        img[:, -b:, :].reshape(-1, 3),
    ], axis=0).astype(np.float32)

    interior = img[b : h - b, b : w - b, :].reshape(-1, 3).astype(np.float32)
    bg_med = np.median(border_pixels, axis=0)

    border_dist = np.linalg.norm(border_pixels - bg_med, axis=-1)
    interior_dist = np.linalg.norm(interior - bg_med, axis=-1)

    # Color spread on border vs. 90th-percentile interior excursion from border median
    border_mad = float(np.median(border_dist)) + 1.0
    interior_p90 = float(np.percentile(interior_dist, 90))
    # High when interior contains an object markedly different from a uniform border
    border_interior_contrast = float(interior_p90 / border_mad)

    # Also compute Otsu foreground mask & check whether foreground is isolated from border
    full_dist = np.linalg.norm(img.astype(np.float32) - bg_med, axis=-1)
    if float(np.max(full_dist) - np.min(full_dist)) < 1e-3:
        fg_area_ratio = 0.0
        border_touch_ratio = 1.0
    else:
        norm_diff = cv2.normalize(full_dist, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        _, fg = cv2.threshold(norm_diff, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        fg_bin = (fg > 0)
        fg_area_ratio = float(np.mean(fg_bin))
        border_mask = np.zeros((h, w), dtype=bool)
        border_mask[:b, :] = True
        border_mask[-b:, :] = True
        border_mask[:, :b] = True
        border_mask[:, -b:] = True
        fg_on_border = float(np.mean(fg_bin[border_mask]))
        fg_in_center = float(np.mean(fg_bin[~border_mask])) + 1e-6
        border_touch_ratio = float(fg_on_border / fg_in_center)

    # 2. 2D-FFT Off-DC Isolated Periodic Peak Concentration (Stage 2: Periodic vs. Stochastic)
    # Using radial-decay-invariant local-maxima energy concentration:
    # Periodic lattices (e.g. `grid`) concentrate off-DC power into a handful of sharp
    # isolated spectral impulses (top-24 local maxima), whereas stochastic textures
    # (`carpet`, `tile`) spread power broadly across the spectrum.
    ycrcb = cv2.cvtColor(img, cv2.COLOR_RGB2YCrCb)
    y_chan = ycrcb[:, :, 0].astype(np.float32)
    win_y = np.hanning(h).astype(np.float32)[:, None]
    win_x = np.hanning(w).astype(np.float32)[None, :]
    y_win = (y_chan - float(np.mean(y_chan))) * (win_y * win_x)

    fshift = np.fft.fftshift(np.fft.fft2(y_win))
    power = (np.abs(fshift) ** 2).astype(np.float64)

    cy, cx = h // 2, w // 2
    yy, xx = np.ogrid[:h, :w]
    dist_dc = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
    dc_r = max(8.0, 0.08 * min(h, w))
    outside_dc = dist_dc > dc_r

    off_dc_pow = np.where(outside_dc, power, 0.0)
    total_off_dc_pow = float(np.sum(off_dc_pow)) + 1e-12

    # Detect strict 5x5 local maxima in off-DC power spectrum
    dilated = cv2.dilate(off_dc_pow.astype(np.float32), np.ones((5, 5), np.uint8))
    is_local_max = (off_dc_pow >= dilated) & (off_dc_pow > 0.0) & outside_dc
    local_max_vals = np.sort(off_dc_pow[is_local_max])[::-1]
    top_k = min(24, len(local_max_vals))
    # Integrate 3x3 neighborhood energy around each of the top-K isolated peaks
    if top_k > 0:
        cutoff_val = local_max_vals[top_k - 1]
        top_mask = is_local_max & (off_dc_pow >= cutoff_val)
        top_mask_3x3 = cv2.dilate(top_mask.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        peak_energy_ratio = float(np.sum(off_dc_pow[top_mask_3x3]) / total_off_dc_pow)
    else:
        peak_energy_ratio = 0.0

    return {
        "border_interior_contrast": round(border_interior_contrast, 4),
        "border_touch_ratio": round(border_touch_ratio, 4),
        "fg_area_ratio": round(fg_area_ratio, 4),
        "spectral_peak_energy_ratio": round(peak_energy_ratio, 4),
    }


def classify_substrate_two_stage(
    descriptors: Dict[str, float],
    contrast_threshold: float = 4.0,
    border_touch_threshold: float = 0.55,
    per_threshold: float = 0.62,
) -> str:
    """
    Two-stage physical decision rule returning one of:
      - 'periodic_texture'
      - 'stochastic_texture'
      - 'rigid_object'

    Stage 1 (Texture vs. Rigid Object):
      An isolated rigid object has BOTH high interior-to-border contrast
      (`border_interior_contrast >= contrast_threshold`) AND low foreground presence
      on the outer border relative to interior (`border_touch_ratio <= border_touch_threshold`).
      Full-frame textures (including flat stochastic `tile`) violate at least one of these.

    Stage 2 (Periodic vs. Stochastic Texture):
      Among textures, `spectral_peak_energy_ratio >= per_threshold` gates 2D-FFT Notch.
    """
    is_object = (
        descriptors["border_interior_contrast"] >= contrast_threshold
        and descriptors["border_touch_ratio"] <= border_touch_threshold
    )
    if is_object:
        return "rigid_object"
    if descriptors["spectral_peak_energy_ratio"] >= per_threshold:
        return "periodic_texture"
    return "stochastic_texture"


class AutoSpectralMaterialRouter(BaseProcessor):
    """
    Two-Stage Unsupervised Physical Router for both Spatial Synthesis and Frequency Filtering.

    Dispatches each Sample into one of three regimes:
      - 'periodic_texture'   -> periodic_texture_processor   (e.g., DRAEM / 2D-FFT Notch)
      - 'stochastic_texture' -> stochastic_texture_processor (e.g., DRAEM / Identity pass-through)
      - 'rigid_object'       -> object_processor             (e.g., EnhancedNSA / Haar 2D-DWT)

    Can either be pre-fitted on `train/good` per category (`fit(samples)` -> caches stable
    category-level median descriptors) or classify on-the-fly per image if a category was unseen.
    """

    def __init__(
        self,
        periodic_texture_processor: Optional[BaseProcessor] = None,
        stochastic_texture_processor: Optional[BaseProcessor] = None,
        object_processor: Optional[BaseProcessor] = None,
        contrast_threshold: float = 4.0,
        border_touch_threshold: float = 0.55,
        per_threshold: float = 0.62,
        fft_peak_tau: float = 5.0,
        name: Optional[str] = None,
    ):
        super().__init__(
            name=name or "AutoSpectralMaterialRouter",
            contrast_threshold=contrast_threshold,
            border_touch_threshold=border_touch_threshold,
            per_threshold=per_threshold,
        )
        self.periodic_texture_processor = periodic_texture_processor
        self.stochastic_texture_processor = stochastic_texture_processor
        self.object_processor = object_processor
        self.contrast_threshold = float(contrast_threshold)
        self.border_touch_threshold = float(border_touch_threshold)
        self.per_threshold = float(per_threshold)
        self.fft_peak_tau = float(fft_peak_tau)
        self.category_routes: Dict[str, str] = {}
        self.category_descriptors: Dict[str, Dict[str, float]] = {}

    def fit(self, reference_samples: List[Sample], max_per_category: int = 30) -> Dict[str, Dict[str, Any]]:
        """Learns category-level physical routes strictly from nominal `train/good` samples."""
        by_cat: Dict[str, List[Sample]] = {}
        for s in reference_samples:
            by_cat.setdefault(s.category, []).append(s)

        report: Dict[str, Dict[str, Any]] = {}
        for cat, samples in sorted(by_cat.items()):
            subset = samples[:max_per_category]
            descs = [
                compute_image_physical_descriptors(s.image, fft_peak_tau=self.fft_peak_tau)
                for s in subset
            ]
            agg = {
                k: round(float(np.median([d[k] for d in descs])), 4)
                for k in descs[0].keys()
            }
            route = classify_substrate_two_stage(
                agg,
                contrast_threshold=self.contrast_threshold,
                border_touch_threshold=self.border_touch_threshold,
                per_threshold=self.per_threshold,
            )
            self.category_routes[cat] = route
            self.category_descriptors[cat] = agg
            report[cat] = {"route": route, "num_ref_images": len(subset), **agg}
        return report

    def resolve_route(self, sample: Sample) -> str:
        if sample.category in self.category_routes:
            return self.category_routes[sample.category]
        desc = compute_image_physical_descriptors(sample.image, fft_peak_tau=self.fft_peak_tau)
        return classify_substrate_two_stage(
            desc,
            contrast_threshold=self.contrast_threshold,
            border_touch_threshold=self.border_touch_threshold,
            per_threshold=self.per_threshold,
        )

    def process(self, sample: Sample) -> Sample:
        route = self.resolve_route(sample)
        if route == "periodic_texture":
            proc = self.periodic_texture_processor
        elif route == "stochastic_texture":
            proc = self.stochastic_texture_processor
        else:
            proc = self.object_processor
        return proc.process(sample) if proc is not None else sample
