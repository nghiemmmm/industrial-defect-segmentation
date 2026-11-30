<div align="center">

# Frequency-Spatial Anomaly Synthesis for False-Alarm-Suppressed Industrial Surface Defect Segmentation

[![Paper PDF](https://img.shields.io/badge/Paper-IEEE%208--Page%20PDF-b31b1b.svg?style=flat&logo=adobeacrobatreader&logoColor=white)](paper/paper.pdf)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB.svg?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![PyTorch](https://img.shields.io/badge/PyTorch-2.4+-EE4C2C.svg?style=flat&logo=pytorch&logoColor=white)](https://pytorch.org/)
[![YOLOv11](https://img.shields.io/badge/Backbone-YOLOv11l--seg-00BFFF.svg?style=flat)](https://github.com/ultralytics/ultralytics)
[![Dataset](https://img.shields.io/badge/Dataset-MVTec%20AD-orange.svg?style=flat)](https://www.mvtec.com/company/research/datasets/mvtec-ad)
[![Tests](https://img.shields.io/badge/Unit%20Tests-41%2F41%20PASS-brightgreen.svg?style=flat)](tests/)
[![Data Leakage](https://img.shields.io/badge/Data%20Leakage-ZERO%20(Strict)-success.svg?style=flat)](#strict-defect-free-protocol)
[![Throughput](https://img.shields.io/badge/TensorRT%20FP16-158.7%20FPS-blueviolet.svg?style=flat)](#computational-efficiency-table-vi)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<p align="center">
  <b>Official implementation of our IEEE Conference manuscript (under double-blind review for FJCAI).</b><br>
  A coordinate-preserving, material-adaptive frequency–spatial synthesis framework enabling real-time polygonal surface defect segmentation under a <b>strict defect-free training regime</b> (zero real defect samples observed during training).
</p>

<img src="paper/figures/fig1_interdomain_pipeline.png" alt="Inter-Domain Frequency-Spatial Pipeline" width="94%">

</div>

---

## Key Highlights

- **Strict Defect-Free Polygonal Segmentation:** Trains a single-stage `YOLOv11l-seg@640` detector exclusively on nominal (`train/good`) images across six stratified MVTec AD categories (**2,292 unique RGB images**), keeping all 722 test images (553 real defects + 169 nominal parts) completely isolated until final evaluation.
- **Coordinate-Preserving Frequency Preprocessing:** Unfiltered identity roundtrips ($\mathcal{T}^{-1}(\mathcal{T}(I))$) on YCrCb luminance achieve **52.65 dB PSNR / 0.9968 SSIM** (2D-FFT) and **49.71 dB PSNR / 0.9963 SSIM** (Haar 2D-DWT) across all 2,292 images, guaranteeing zero geometric drift of polygonal masks.
- **Material-Adaptive Frequency–Spatial Routing (`EXP-08`):** Pairing **Textures** (`grid`, `carpet`, `tile`) with canonical-grid DRAEM Perlin + adaptive 2D-FFT notch filtering and **Rigid Objects** (`screw`, `pill`, `bottle`) with Otsu foreground-clamped NSA Poisson + Haar 2D-DWT achieves the best overall accuracy across all 9 controlled ablations (**0.1543 Mask mAP@50** — **308×** CutPaste baseline, **73.44% Pixel-AUROC**, **76.72% Image-AUROC**, peaking at **98.49%** on `bottle`) while holding nominal **FAR@0.50 to 1.19%** (**0.00%** on 5/6 categories).
- **Optical Robustness & Inline Throughput:** Haar 2D-DWT reduces severe MVTec-AD-C optical corruption `FAR@0.25` by **21.7% relative** (`9.54% → 7.47%`), and unified NVIDIA A100-SXM4-80GB profiling confirms **6.30 ms (158.7 FPS)** end-to-end FP16 TensorRT throughput with only **0.263 ms (4.2%)** GPU frequency overhead.

---

## Method Overview

1. **Frequency-Domain Preprocessing (`data_engine/frequency/`):**
   - **Adaptive 2D-FFT Periodic Notch Filter:** Operates on YCrCb luminance $I_Y$, detects off-DC periodic impulses via an outlier-resistant median threshold ($\tau_{\text{peak}} = 3.5$, $r_{\text{inner}} = 15\text{ px}$, $N_{\max} = 100$), and applies conjugate-symmetric Gaussian notch rejection ($r_0 = 5.0\text{ px}$).
   - **Haar 2D-DWT Sub-Band Modulation:** Attenuates low-frequency approximation ($\alpha = 0.6$) while boosting directional detail sub-bands $LH, HL, HH$ ($\gamma = 1.4$) to sharpen micro-defect contours against motion and defocus blur.
2. **Spatial Anomaly Synthesis (`data_engine/synthesizers/`):**
   - **CutPaste** (Normal & Scar), **Canonical-Grid DRAEM Perlin** ($512 \times 512$ canonical grid with bilinear mapping for arbitrary resolutions such as $900^2$ and $840^2$; $\beta \in [0.2, 0.8]$), and **Otsu Foreground-Clamped NSA Poisson** ($\Omega \subseteq \Omega_{\text{fg}}$).
3. **Material-Adaptive Routing & Negative Invariant (`data_engine/base.py`):**
   - Routes periodic Textures to `DRAEM + 2D-FFT` and rigid Objects to `NSA + Haar 2D-DWT`, while reserving $\rho_{\text{neg}} = 0.15$ frequency-processed nominal images with empty polygon labels per mini-batch to suppress false alarms.
4. **Polygonal Vectorization & Dual-Domain Evaluation (`data_engine/exporters/`, `evaluation/`):**
   - Extracts contours via Suzuki-Abe + Ramer-Douglas-Peucker ($\eta = 0.002$) for `YOLOv11l-seg` and evaluates both **COCO Mask mAP** and continuous **Pixel/Image-AUROC + nominal FAR@0.25 / FAR@0.50**.

---

## Main Quantitative Results

### 1. Controlled 9-Experiment Defect-Free Ablation (Table III)

All nine runs use standardized `YOLOv11l-seg@640`, AdamW ($\text{lr}_0 = 10^{-3}$, cosine schedule), 100 epochs, batch size 16, deterministic seed `42`, trained strictly on `train/good` and evaluated on 722 real test images (553 defective / 169 nominal).

| Exp. ID | Config | Synthesizer | Freq. Filter | $\rho_{\text{neg}}$ | Mask mAP@50 ↑ | mAP@50-95 ↑ | Px-AUROC ↑ | Im-AUROC ↑ | FAR@0.25 ↓ | FAR@0.50 ↓ |
| :---: | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `EXP-00` | [YAML](configs/experiments/exp00_baseline.yaml) | CutPaste | None | `0.00` | 0.0005 | 0.0002 | 50.58% | 60.54% | 5.92% | 1.89% |
| `EXP-01` | [YAML](configs/experiments/exp01_cutpaste.yaml) | CutPaste | None | `0.15` | 0.0003 | 0.0001 | 50.70% | 59.13% | 5.64% | 2.00% |
| `EXP-02` | [YAML](configs/experiments/exp02_draem.yaml) | DRAEM Perlin | None | `0.15` | 0.1482 | 0.0631 | 66.14% | 63.20% | 3.63% | 1.41% |
| `EXP-03` | [YAML](configs/experiments/exp03_nsa.yaml) | NSA Poisson | None | `0.15` | 0.0475 | 0.0134 | 61.48% | 71.08% | 3.53% | 1.15% |
| `EXP-04` | [YAML](configs/experiments/exp04_cutpaste_fft.yaml) | CutPaste | 2D-FFT Notch | `0.15` | 0.0025 | 0.0014 | 50.67% | 58.84% | **2.73%** | **0.00%** |
| `EXP-05` | [YAML](configs/experiments/exp05_cutpaste_dwt.yaml) | CutPaste | 2D-DWT Boost | `0.15` | 0.0011 | 0.0004 | 50.69% | 55.34% | 5.42% | 0.81% |
| `EXP-06` | [YAML](configs/experiments/exp06_draem_fft.yaml) | DRAEM Perlin | 2D-FFT Notch | `0.15` | 0.1230 | 0.0524 | 64.49% | 62.47% | 5.72% | 1.46% |
| `EXP-07` | [YAML](configs/experiments/exp07_nsa_dwt.yaml) | NSA Poisson | 2D-DWT Boost | `0.15` | 0.0499 | 0.0111 | 65.04% | 75.61% | 3.78% | 1.28% |
| **`EXP-08`** | [YAML](configs/experiments/exp08_full_adaptive.yaml) | **Material-Adaptive** | **Adaptive FFT/DWT** | `0.15` | **0.1543** | **0.0638** | **73.44%** | **76.72%** | 6.55% | 1.19% |

> *Note: Pretrained model checkpoints (`EXP-00`–`EXP-08` `.pt`) and exported FP16 ONNX/TensorRT engines will be released upon paper acceptance. Full consolidated metrics are stored in [`results/ablation_summary.csv`](results/ablation_summary.csv).*

<div align="center">
  <img src="paper/figures/fig5_complementarity_pareto.png" alt="Texture vs Object Complementarity and Pareto Trade-off" width="90%">
  <p><em>Fig. 5: (a) Material-group Pixel-AUROC complementarity showing <code>EXP-08</code> leading both Textures (78.05%) and Rigid Objects (68.83%); (b) Accuracy-vs.-FAR Pareto frontier across all 9 experiments.</em></p>
</div>

---

### 2. Frequency Roundtrip Numerical Fidelity (Table I)

Evaluated across all **2,292 unique RGB images** (unfiltered $\mathcal{T}^{-1}(\mathcal{T}(I))$ on 8-bit YCrCb luminance):

| Transform | MAE (0–255) ↓ | Mean PSNR (dB) ↑ | Global PSNR (dB) ↑ | SSIM ↑ |
| :--- | :---: | :---: | :---: | :---: |
| 2D-FFT | `0.3980` | `52.65` | `51.58` | `0.9968` |
| 2D-DWT (Haar) | `0.6187` | `49.71` | `49.59` | `0.9963` |

---

### 3. Optical Robustness under MVTec-AD-C (Table V)

Stress-testing `EXP-01` (unfiltered baseline) vs. `EXP-05` (+Haar 2D-DWT) across 4 optical corruptions × 5 severities (`FAR@0.25 ↓`):

| Corruption Type | Baseline `EXP-01` (Sev 1–3) | Baseline `EXP-01` (Sev 4–5) | +2D-DWT `EXP-05` (Sev 1–3) | +2D-DWT `EXP-05` (Sev 4–5) |
| :--- | :---: | :---: | :---: | :---: |
| Gaussian Noise | **0.00%** | 0.29% | 0.20% | **0.00%** |
| Gaussian Blur | 1.97% | 0.59% | **1.78%** | 0.59% |
| Motion Blur | 13.41% | 26.63% | **10.85%** | **20.71%** |
| Defocus Blur | 1.38% | 10.65% | 1.38% | **8.58%** |
| **Mean FAR@0.25 ↓** | 4.19% | 9.54% | **3.55%** | **7.47% (-21.7% rel.)** |
| **Mean mAP@50 ↑** | 0.0000 | 0.0000 | **0.0005** | 0.0000 |

---

### 4. Computational Efficiency (Table VI)

Profiled uniformly on a single **NVIDIA A100-SXM4-80GB** GPU (`EXP-08`, `YOLOv11l-seg@640`, 30 warmup + 150 timed iterations; raw log in [`results/table6_latency_benchmark.json`](results/table6_latency_benchmark.json)):

| Stage / Runtime | Precision | Latency (ms) ↓ | Throughput (FPS) ↑ | Viability |
| :--- | :---: | :---: | :---: | :--- |
| PyTorch CPU (Backbone) | FP32 | `418.82` | `2.4` | Offline only |
| PyTorch GPU (Backbone) | FP16 | `29.71` | `33.7` | Offline audit |
| **TensorRT GPU (Backbone)** | **FP16** | **`6.04`** | **`165.6`** | **Inline ready** |
| Freq. Preproc. (cuFFT / Haar DWT) | FP32 | `0.263` / `0.249` | `3,802` / `4,016` | Negligible (4.2%) |
| **End-to-End ($\mathcal{T}_{\text{freq}}$ + TRT)** | **FP16** | **`6.30`** | **`158.7`** | **Inline ready** |

---

## Qualitative Visualizations

<table>
  <tr>
    <td align="center" width="33%">
      <img src="paper/figures/fig2_spatial_synthesis_bottle.png" alt="Spatial Synthesis Comparison"><br>
      <sub><b>Fig. 2:</b> Spatial anomaly synthesis on nominal <code>bottle</code> (CutPaste, DRAEM Perlin, Otsu-clamped NSA Poisson).</sub>
    </td>
    <td align="center" width="33%">
      <img src="paper/figures/fig3_grid_fft_notch.png" alt="2D-FFT Periodic Notch Filtering"><br>
      <sub><b>Fig. 3:</b> Adaptive 2D-FFT Gaussian notch filtering suppressing periodic wire-mesh lattice on <code>grid</code>.</sub>
    </td>
    <td align="center" width="33%">
      <img src="paper/figures/fig4_bottle_defocus_progression.png" alt="MVTec-AD-C Defocus Blur Progression"><br>
      <sub><b>Fig. 4:</b> Optical defocus blur progression on <code>bottle</code> across clean and MVTec-AD-C severities 1, 3, and 5.</sub>
    </td>
  </tr>
</table>

---

## Quickstart & Reproducibility

### 1. Environment Setup
```bash
git clone https://github.com/nghiemmmm/industrial-defect-segmentation.git
cd industrial-defect-segmentation
python -m venv venv
# Windows: venv\Scripts\activate  |  Linux/macOS: source venv/bin/activate
pip install -r requirements.txt
```

### 2. Download the 6 Stratified MVTec AD Categories
```bash
python tools/download_mvtec_categories.py --out datasets/mvtec_ad
```

### 3. Run Automated Verification Suite (41/41 Tests)
```bash
pytest tests/ -v
```

### 4. Reproduce Experiments (`EXP-00`–`EXP-08`)
```bash
# Train & evaluate the full Material-Adaptive system (EXP-08)
python experiments/run_experiment.py --config configs/experiments/exp08_full_adaptive.yaml

# Evaluate an existing trained checkpoint without re-training
python experiments/run_experiment.py \
  --config configs/experiments/exp08_full_adaptive.yaml \
  --eval-only --weights path/to/exp08_full_adaptive_best.pt

# Aggregate all completed summaries into CSV & Markdown tables
python experiments/ablation_matrix.py

# Regenerate Fig. 5 (Complementarity & Pareto Trade-off) from JSON summaries
python tools/generate_fig5_pareto.py
```

For GPU execution on Google Colab (with automatic Drive sync and unified Table VI TensorRT benchmarking), open [`experiments/colab_runner.ipynb`](experiments/colab_runner.ipynb).

---

## Repository Structure

```text
industrial-defect-segmentation/
├── configs/experiments/       # Standardized YAML configs (exp00_baseline.yaml .. exp08_full_adaptive.yaml)
├── data_engine/
│   ├── base.py                # Pipeline & MaterialAdaptiveRouter
│   ├── frequency/             # Adaptive 2D-FFT notch filter & Haar 2D-DWT sub-band modulator
│   ├── synthesizers/          # CutPaste, Canonical-Grid DRAEM Perlin, Otsu-clamped NSA Poisson
│   ├── corruptions/           # MVTec-AD-C 4-corruption x 5-severity optical engine
│   ├── exporters/             # Suzuki-Abe + RDP YOLO polygon exporter
│   └── loaders/               # Strict defect-free MVTec AD / VisA loaders
├── evaluation/                # Dual-domain evaluator (Mask mAP, Pixel/Image-AUROC, FAR) & MVTec-AD-C runner
├── experiments/               # run_experiment.py, ablation_matrix.py, colab_runner.ipynb
├── paper/                     # Complete IEEE LaTeX manuscript (paper.tex, sections/, figures/, paper.pdf)
├── results/                   # Verified JSON/CSV ablation & Table VI latency summaries
├── tools/                     # Dataset downloader, roundtrip benchmark, IEEE figure generators
└── tests/                     # 41 automated unit & real-MVTec smoke tests
```

---

## Citation

If you find this framework or benchmark useful in your research, please consider citing:

```bibtex
@inproceedings{anonymous2026frequency,
  title     = {Frequency-Spatial Anomaly Synthesis for False-Alarm-Suppressed Industrial Surface Defect Segmentation},
  author    = {Anonymous Author(s)},
  booktitle = {Proceedings of the FJCAI Conference (Under Double-Blind Review)},
  year      = {2026}
}
```

## Acknowledgements

This codebase extends the open-source YOLOv11-seg industrial defect segmentation pipeline by [Sid Kudupudi](https://github.com/sidkudupudi/industrial-defect-segmentation) and builds upon the [MVTec AD](https://www.mvtec.com/company/research/datasets/mvtec-ad) benchmark. Released under the [MIT License](LICENSE).
