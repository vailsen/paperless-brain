"""Scan quality of one PDF page, from the page itself (no model) — the "scan
score" of docs/hybrid-ingestion-plan.md, shown in the document dialog and used
by the hybrid router (a bad scan goes to the vision pass).

Measured on the page's biggest raster image and a render at a fixed 200 dpi,
so the numbers compare across documents:

  dpi        pixels of the scanned image per inch of page
  sharpness  variance of the Laplacian on text pixels' neighbourhood (blur → low)
  contrast   ink vs paper: p95 - p5 of luminance (faint, grey, thermal → low)
  lighting   unevenness of the paper: background std / background mean (phone shadows → high)
  skew       dominant text angle in degrees (crooked page → high)
  ocr        Docling's mean OCR confidence (added later by the caller)

Each becomes a part 0..1; the page score is 0..100 (half the weakest part,
half the mean) and names the parts below 0.6. Calibrated 2026-12-18 on 20
documents: good scans 69–100, the really bad pages 17–39.
"""

from __future__ import annotations

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as raw

RENDER_DPI = 200
#: Below this a document is shown as "rescan recommended" (document dialog,
#: browser facet). Good scans scored 69–100, bad pages 17–39.
RESCAN_BELOW = 55


def _clamp(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def _biggest_image_dpi(page) -> float | None:
    w_pt, _ = page.get_size()
    best, dpi = 0.0, None
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3):
        try:
            l, b, r, t = obj.get_bounds()
            px_w, px_h = obj.get_px_size()
        except Exception:  # noqa: BLE001
            continue
        area = (r - l) * (t - b)
        if area > best and r > l:
            best, dpi = area, px_w / ((r - l) / 72.0)
    return dpi


def _skew(binary: np.ndarray) -> float:
    """Angle (deg) at which the row profile of the ink is sharpest."""
    small = cv2.resize(binary, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    h, w = small.shape
    centre = (w / 2, h / 2)
    best, best_a = -1.0, 0.0
    for a in np.arange(-6, 6.01, 0.5):
        m = cv2.getRotationMatrix2D(centre, a, 1.0)
        rot = cv2.warpAffine(small, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        prof = rot.sum(axis=1).astype(np.float64)
        s = float(np.var(prof))
        if s > best:
            best, best_a = s, a
    return float(best_a)


def measure(pdf: pdfium.PdfDocument, i: int) -> dict:
    """The raw measurements of page `i` (0-based)."""
    page = pdf[i]
    dpi = _biggest_image_dpi(page)
    img = page.render(scale=RENDER_DPI / 72, grayscale=True).to_numpy()
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)

    # paper: the page with ink closed away (big kernel), then how uneven it is
    bg = cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((31, 31), np.uint8))
    bg = cv2.GaussianBlur(bg, (0, 0), 25)
    inner = bg[bg.shape[0] // 20: -bg.shape[0] // 20, bg.shape[1] // 20: -bg.shape[1] // 20]
    lighting = float(np.std(inner) / max(np.mean(inner), 1))

    # ink: adaptive threshold, robust to the shading measured above
    ink = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    ink_share = float((ink > 0).mean())

    # ink vs paper, each by its own pixels: a percentile of the whole page lands
    # on paper when ink covers under 5 % of it (most letters)
    contrast = (float(np.median(g[ink == 0]) - np.percentile(g[ink > 0], 25))
                if ink_share > 0.001 else 0.0)

    # sharpness only where there is ink nearby — blank paper is not blur
    lap = cv2.Laplacian(g, cv2.CV_64F)
    near_ink = cv2.dilate(ink, np.ones((5, 5), np.uint8)) > 0
    sharpness = float(lap[near_ink].var()) if near_ink.any() else 0.0

    skew = _skew(ink) if ink_share > 0.005 else 0.0

    return {"dpi": round(dpi) if dpi else None, "contrast": round(contrast, 1),
            "lighting": round(lighting, 4), "sharpness": round(sharpness, 1),
            "skew": skew, "ink_share": round(ink_share, 4)}


def score(m: dict, ocr: float | None) -> tuple[int, dict, list[str]]:
    """(score 0..100, parts 0..1, weak parts) from `measure` and Docling's OCR
    confidence for the page."""
    subs = {
        "resolution": _clamp((m["dpi"] - 100) / 200) if m.get("dpi") else None,  # 300 dpi = 1
        "sharpness": _clamp((np.log10(max(m["sharpness"], 1)) - 2.5) / 0.7),     # 300 → 0, 1500 → 1
        "contrast": _clamp((m["contrast"] - 60) / 100),
        "lighting": _clamp(1 - (m["lighting"] - 0.06) / 0.14),
        "straightness": _clamp(1 - (abs(m["skew"]) - 1.0) / 4.0),
        "ocr": _clamp((ocr - 0.80) / 0.18) if ocr is not None else None,
    }
    vals = [v for v in subs.values() if v is not None]
    total = round(100 * (0.5 * min(vals) + 0.5 * sum(vals) / len(vals)))
    issues = [k for k, v in subs.items() if v is not None and v < 0.6]
    return total, {k: (round(v, 2) if v is not None else None) for k, v in subs.items()}, issues
