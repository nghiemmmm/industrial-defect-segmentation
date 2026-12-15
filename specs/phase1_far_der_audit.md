# Specification: Phase 1 — Zero-Retrain FAR–DER Trade-Off Audit (`EXP-00`–`EXP-08`)

- **Spec ID:** `SPEC-ICISN-P1-FAR-DER`
- **Target Manuscript:** ICISN (*International Conference on Intelligent Systems & Networks*, Springer LNCS — `paper_icisn/`)
- **Status:** Approved & In Implementation
- **Scope:** Zero-Retrain diagnostic audit of all 9 trained `YOLOv11l-seg@640` checkpoints (`EXP-00`–`EXP-08`) on the isolated 722-image MVTec AD test split (553 defective, 169 good) and MVTec-AD-C optical corruptions.

---

## 1. Objective & Research Questions

Before modifying synthesis/routing algorithms or retraining models for the upgraded ICISN manuscript, Phase 1 audits the true two-sided **False Alarm Rate (FAR) vs. Defect Escape Rate (DER)** trade-off of all 9 existing checkpoints to answer:

1. **Silent-Model Trap Audit:** Which models achieve low FAR simply by staying "silent" (high DER approaching 100%) vs. genuinely separating defective and nominal surfaces?
2. **Per-Category Audit of `EXP-08` at $\tau = 0.50$:** At $\tau = 0.50$ (where `EXP-08` reports $1.19\%$ FAR), what is the actual per-category escape rate $\text{DER}@0.50$ across `grid`, `carpet`, `tile`, `screw`, `pill`, and `bottle`?
3. **MVTec-AD-C Silent Trap Audit:** Do `EXP-04` (clean) and the `EXP-01` vs. `EXP-05` pair on MVTec-AD-C exhibit low FAR alongside near-100% DER? How do `EXP-08`, `EXP-02`, and `EXP-03` behave under MVTec-AD-C corruptions?

---

## 2. Protocol Constraints & Audit Invariants

1. **Zero-Retrain & Zero-Leakage:** No weights are modified or retrained. Each experiment `exp00..exp08` uses its exact YAML frequency filter (`eval_pipeline`) from `configs/experiments/exp*.yaml` and evaluates strictly on the 722 isolated real test images (`553` defective, `169` nominal).
2. **Low Internal Confidence Floor (`conf=0.001`, `max_det=300`):**
   - Previous evaluation in `experiments/run_experiment.py` used `conf=0.01`.
   - Phase 1 lowers internal YOLO inference confidence to `conf=0.001` to avoid truncating low-confidence scores when computing full DET curves, `FAR@90%Recall`, and `FAR@95%Recall`.
   - Analysis scripts explicitly compare `Image-AUROC(conf=0.001)` vs. `Image-AUROC(conf=0.01)` (simulated by zeroing scores `< 0.01`) to transparently account for any minor delta against `results/ablation_summary.md`.
3. **Category-Aware Frequency Routing on MVTec-AD-C:**
   - Fixes the `category="eval"` bug in `run_experiment.py` so `MaterialAdaptiveRouter` (`EXP-08`) routes `grid/carpet/tile` to 2D-FFT Notch and `screw/pill/bottle` to Haar 2D-DWT during corruption sweeps.
4. **Post-Hoc Oracle Operating Point Disclaimer:**
   - Optimal thresholds $\tau^*_r$ minimizing factory cost $C(\tau)$ on the test set MUST be explicitly labeled as **post-hoc oracle operating points** (*điểm tham chiếu hậu nghiệm*), never as production thresholds tuned without a validation split.

---

## 3. Metric Definitions (Image-Level, $s_i = \max_{x,y} A_i(x,y)$)

Given defective test scores $\{s_i\}_{i=1}^{N_+}$ and nominal test scores $\{s_j\}_{j=1}^{N_-}$:

| Metric | Formula / Definition |
| :--- | :--- |
| $\text{FAR}(\tau)$ | $\frac{1}{N_-}\sum_{j=1}^{N_-} \mathbb{I}(s_j \ge \tau)$ |
| $\text{Recall}(\tau)$ | $\frac{1}{N_+}\sum_{i=1}^{N_+} \mathbb{I}(s_i \ge \tau)$ |
| $\text{DER}(\tau)$ | $1 - \text{Recall}(\tau) = \frac{\text{FN}(\tau)}{N_+}$ |
| $\text{Precision}(\tau)$ | $\frac{\text{TP}(\tau)}{\text{TP}(\tau)+\text{FP}(\tau)}$ ($0$ if denominator $=0$) |
| $\text{Image-}F_\beta(\tau)$ | $\frac{(1+\beta^2)\cdot \text{Precision}\cdot \text{Recall}}{\beta^2 \cdot \text{Precision} + \text{Recall}}$ for $\beta \in \{1, 2\}$ |
| $\text{FAR}@r\text{Recall}$ | Minimum $\text{FAR}(\tau)$ over $\tau \in \{0\} \cup \text{unique}(s)$ satisfying $\text{Recall}(\tau) \ge r$ ($r \in \{0.90, 0.95\}$). If $\max_{\tau>0} \text{Recall}(\tau) < r$, reports $\text{FAR}=1.0$ with `achievable_above_zero=False`. |
| **DET Curve & DET-AUC** | Sweep $\tau \in [0.01, 0.99]$ (99 points) plus boundary points `{0.001, 0.0}`; compute area under $\text{DER}(\text{FAR})$ (lower is better; $0.0$ is ideal). |
| **Factory Cost $C(\tau)$** | $C_r(\tau) = r \cdot \text{DER}(\tau) + 1 \cdot \text{FAR}(\tau)$ for $r = w_{\text{FN}}/w_{\text{FP}} \in \{1, 5, 10\}$; find $\tau^*_r = \arg\min_\tau C_r(\tau)$. |

All overall tables report **both**:
- **Macro-average (6 categories):** unweighted mean across `grid`, `carpet`, `tile`, `screw`, `pill`, `bottle`.
- **Pooled (722 images):** computed over all 553 defective and 169 nominal images combined.

---

## 4. Deliverables & Architecture

1. **`evaluation/far_der_metrics.py`** — Pure NumPy/SciPy metric engine (threshold metrics, `FAR@90/95%Recall`, DET curve & area, factory cost optimizer, aggregation helpers).
2. **`evaluation/dual_domain_metrics.py` & `evaluation/robustness_evaluator.py`** — Backward-compatible integration of DER/Recall/F2/FAR@0.50 metrics.
3. **`experiments/run_experiment.py`** — Configurable `eval_conf` (default `0.001` for audit, `0.01` backward-compatible where needed) and fixed `sample.category` propagation in MVTec-AD-C.
4. **`tools/audit_far_der_inference.py`** — Preflight checkpoint/dataset inventory + `conf=0.001` raw per-image score exporter for clean 722-image test set (`EXP-00`–`EXP-08`) and MVTec-AD-C (`EXP-01`, `EXP-05`, `EXP-08`, plus optional `EXP-02`, `EXP-03`).
5. **`tools/analyze_far_der_audit.py`** — Local CPU analyzer generating CSV/Markdown tables (Macro + Pooled + `Mask mAP@50` + `conf=0.01` vs `0.001` AUROC check), 4 publication-grade PNG figures, and `results/phase1_audit/PHASE1_DIAGNOSTIC_REPORT.md`.
6. **`experiments/phase1_far_der_colab.ipynb`** — Lightweight 4-cell Google Colab runner matching Drive layout (`/content/drive/MyDrive/industrial-defect-segmentation/checkpoints/{exp_id}_best.pt`).
7. **`tests/test_far_der_metrics.py`** — Automated unit & end-to-end mock verification suite.
