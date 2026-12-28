"""Build print-ready A4 (300 DPI, 2480x3508 px) sticker sheets from pins/.

Outputs:
  - pins1pages/page_01.png, page_02.png, ...
  - pins/_review/  (copies of unsplit / ambiguous / suspect source images)

Dependencies: Pillow, numpy, scipy
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

# --- Paths & A4 / 300 DPI constants ---
BASE_DIR = Path(__file__).resolve().parent
PINS_DIR = BASE_DIR / "pins"
OUT_DIR = BASE_DIR / "pins1pages"
REVIEW_DIR = PINS_DIR / "_review"

DPI = 300
PX_PER_MM = DPI / 25.4
PX_PER_CM = PX_PER_MM * 10.0

A4_W = 2480  # 210 mm @ 300 DPI
A4_H = 3508  # 297 mm @ 300 DPI
MARGIN_MM = 8.0
GAP_MM = 4.0
CONTOUR_MM = 2.0  # 2–3 mm white sticker contour for opaque-bg-removed stickers

MARGIN_PX = int(round(MARGIN_MM * PX_PER_MM))  # ~94 px
GAP_PX = int(round(GAP_MM * PX_PER_MM))        # ~47 px
CONTOUR_PX = int(round(CONTOUR_MM * PX_PER_MM))  # ~24 px

RECT_WIDTH_PX = int(round(2.0 * PX_PER_CM))    # 2.0 cm = ~236 px
UNIQUE_HEIGHT_PX = int(round(1.5 * PX_PER_CM)) # 1.5 cm = ~177 px

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

# Known grid/poster/special sources inside pins/
KNOWN_GRIDS = {
    "003_859061697722439295.jpg": (3, 4, (0, 1536), (0, 2048), 0),
    "005_859061697722439048.jpg": (3, 4, (0, 1200), (263, 1865), 1),
}

KNOWN_RECT_SINGLES = {
    "017_859061697722439017.jpg",
    "020_859061697722438971.jpg",
    "026_859061697722438861.jpg",
    "045_859061697722437707.jpg",
    "056_859061697722437687.jpg",
    "060_859061697722425218.png",
    "072_859061697722424995.jpg",
    "082_859061697722381724.jpg",
}


def has_real_alpha(rgba: np.ndarray) -> bool:
    if rgba.shape[2] < 4:
        return False
    return float((rgba[:, :, 3] < 128).mean()) > 0.02


def border_median_color(rgb: np.ndarray) -> np.ndarray:
    top = rgb[:4, :, :].reshape(-1, 3)
    bot = rgb[-4:, :, :].reshape(-1, 3)
    left = rgb[:, :4, :].reshape(-1, 3)
    right = rgb[:, -4:, :].reshape(-1, 3)
    edge = np.concatenate([top, bot, left, right], axis=0)
    return np.median(edge, axis=0).astype(np.float32)


def flood_bg_mask(rgb: np.ndarray, tol: float = 20.0) -> np.ndarray:
    h, w, _ = rgb.shape
    bg_col = border_median_color(rgb)
    dist = np.linalg.norm(rgb.astype(np.float32) - bg_col[None, None, :], axis=2)
    is_bg = dist <= tol
    border = np.zeros((h, w), dtype=bool)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    seed = is_bg & border
    if not seed.any():
        return np.zeros((h, w), dtype=bool)
    return ndimage.binary_propagation(seed, mask=is_bg, structure=np.ones((3, 3), dtype=bool))


def clean_small_specks(fg: np.ndarray, min_area: int) -> np.ndarray:
    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    if n == 0:
        return fg
    counts = np.bincount(lbl.ravel())
    keep = counts >= min_area
    keep[0] = False
    return keep[lbl]


def smooth_alpha(mask: np.ndarray, sigma: float = 0.7) -> np.ndarray:
    a = ndimage.gaussian_filter(mask.astype(np.float32) * 255.0, sigma=sigma)
    return np.clip(a, 0, 255).astype(np.uint8)


def crop_rgba(rgba: np.ndarray, pad: int = 2) -> np.ndarray:
    ys, xs = np.where(rgba[:, :, 3] > 16)
    if len(xs) == 0:
        return rgba
    h, w = rgba.shape[:2]
    y0 = max(0, int(ys.min()) - pad)
    y1 = min(h, int(ys.max()) + 1 + pad)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(w, int(xs.max()) + 1 + pad)
    return rgba[y0:y1, x0:x1]


def classify_shape(rgba: np.ndarray, force_rule: str | None = None) -> str:
    """Return 'rect' (width = 2.0 cm) or 'unique' (height = 1.5 cm)."""
    if force_rule in ("rect", "unique"):
        return force_rule
    alpha = rgba[:, :, 3] > 24
    ys, xs = np.where(alpha)
    if len(xs) == 0:
        return "unique"
    sub = alpha[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = sub.shape
    fill = float(sub.mean())
    if fill >= 0.89:
        return "rect"
    if fill >= 0.85 and h >= 12 and w >= 12:
        top_cov = float(sub[max(0, h // 12), :].mean())
        bot_cov = float(sub[min(h - 1, h - 1 - h // 12), :].mean())
        left_cov = float(sub[:, max(0, w // 12)].mean())
        right_cov = float(sub[:, min(w - 1, w - 1 - w // 12)].mean())
        if min(top_cov, bot_cov, left_cov, right_cov) >= 0.85:
            return "rect"
    return "unique"


def resize_piece(rgba: np.ndarray, rule: str) -> np.ndarray:
    img = Image.fromarray(rgba, "RGBA")
    w, h = img.size
    if rule == "rect":
        new_w = RECT_WIDTH_PX
        new_h = max(1, int(round(h * (new_w / max(1, w)))))
    else:
        new_h = UNIQUE_HEIGHT_PX
        new_w = max(1, int(round(w * (new_h / max(1, h)))))
    max_w = A4_W - 2 * MARGIN_PX - 2 * CONTOUR_PX - 8
    max_h = A4_H - 2 * MARGIN_PX - 2 * CONTOUR_PX - 8
    if new_w > max_w or new_h > max_h:
        scale = min(max_w / new_w, max_h / new_h)
        new_w = max(1, int(round(new_w * scale)))
        new_h = max(1, int(round(new_h * scale)))
    return np.array(img.resize((new_w, new_h), Image.Resampling.LANCZOS))


def add_white_contour(rgba: np.ndarray, contour_px: int, cutline_px: float = 1.5) -> np.ndarray:
    """Add a smooth white die-cut sticker contour + subtle outer cut-line."""
    h, w = rgba.shape[:2]
    pad = contour_px + 4
    canvas = np.zeros((h + 2 * pad, w + 2 * pad, 4), dtype=np.uint8)
    canvas[pad:pad + h, pad:pad + w] = rgba

    fg = canvas[:, :, 3] > 32
    if not fg.any():
        return canvas

    # Euclidean distance from foreground mask for smooth rounded sticker border
    dist = ndimage.distance_transform_edt(~fg)

    # Anti-aliased outer white sticker shape
    white_alpha = np.clip((contour_px + 0.5 - dist), 0.0, 1.0)
    # Faint light-gray cut-line at the very outer boundary so it's visible on white paper
    cut_mask = np.clip(1.0 - np.abs(dist - contour_px) / max(0.8, cutline_px), 0.0, 1.0)

    out = np.zeros_like(canvas)
    # Base white sticker body
    out[:, :, 0] = 255
    out[:, :, 1] = 255
    out[:, :, 2] = 255
    out[:, :, 3] = np.clip(white_alpha * 255.0, 0, 255).astype(np.uint8)

    # Blend subtle cut-line (#B8B8B8)
    cut_val = (184.0 * cut_mask + 255.0 * (1.0 - cut_mask)).astype(np.uint8)
    has_cut = cut_mask > 0.05
    out[:, :, 0] = np.where(has_cut, cut_val, out[:, :, 0])
    out[:, :, 1] = np.where(has_cut, cut_val, out[:, :, 1])
    out[:, :, 2] = np.where(has_cut, cut_val, out[:, :, 2])
    out[:, :, 3] = np.maximum(out[:, :, 3], np.clip(cut_mask * 255.0, 0, 255).astype(np.uint8))

    # Alpha-composite original artwork on top
    src_a = canvas[:, :, 3:4].astype(np.float32) / 255.0
    dst_a = out[:, :, 3:4].astype(np.float32) / 255.0
    out_a = src_a + dst_a * (1.0 - src_a)
    safe_a = np.where(out_a > 1e-5, out_a, 1.0)
    out_rgb = (canvas[:, :, :3].astype(np.float32) * src_a + out[:, :, :3].astype(np.float32) * dst_a * (1.0 - src_a)) / safe_a
    out[:, :, :3] = np.clip(out_rgb, 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(out_a[:, :, 0] * 255.0, 0, 255).astype(np.uint8)
    return crop_rgba(out, pad=1)


def add_rect_cutline(rgba: np.ndarray, border_px: int = 2) -> np.ndarray:
    """Crisp thin gray cut-line around opaque square/rectangular sticker."""
    img = Image.fromarray(rgba, "RGBA")
    w, h = img.size
    canvas = Image.new("RGBA", (w + 2 * border_px, h + 2 * border_px), (255, 255, 255, 255))
    canvas.paste(img, (border_px, border_px), img)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, canvas.width - 1, canvas.height - 1], outline=(184, 184, 184, 255), width=max(1, border_px))
    return np.array(canvas)


# --- Specialized splitters for complex multi-sticker sheets ---

def extract_grid(rgb: np.ndarray, cols: int, rows: int, trim_x: Tuple[int, int], trim_y: Tuple[int, int], inset: int = 0) -> List[Tuple[np.ndarray, bool, str | None]]:
    sub = rgb[trim_y[0]:trim_y[1], trim_x[0]:trim_x[1]]
    sh, sw, _ = sub.shape
    cw, ch = sw / cols, sh / rows
    out = []
    for r in range(rows):
        for c in range(cols):
            x0 = int(round(c * cw)) + inset
            x1 = int(round((c + 1) * cw)) - inset
            y0 = int(round(r * ch)) + inset
            y1 = int(round((r + 1) * ch)) - inset
            tile = sub[y0:y1, x0:x1]
            rgba = np.dstack([tile, np.full(tile.shape[:2], 255, dtype=np.uint8)])
            out.append((rgba, False, "rect"))
    return out


def extract_components(
    rgb: np.ndarray,
    fg_mask: np.ndarray,
    close_radius: int = 0,
    min_area: int = 1800,
    fill_holes: bool = True,
    pad: int = 2,
    alpha_override: np.ndarray | None = None,
    force_rule: str | None = None,
    keep_alpha: bool = False,
) -> List[Tuple[np.ndarray, bool, str | None]]:
    h, w = rgb.shape[:2]
    work = fg_mask.copy()
    if close_radius > 0:
        yy, xx = np.ogrid[-close_radius:close_radius + 1, -close_radius:close_radius + 1]
        disk = (xx * xx + yy * yy) <= close_radius * close_radius
        grp = ndimage.binary_closing(work, structure=disk)
        if fill_holes:
            grp = ndimage.binary_fill_holes(grp)
    else:
        grp = ndimage.binary_fill_holes(work) if fill_holes else work

    lbl, n = ndimage.label(grp, structure=np.ones((3, 3)))
    boxes = []
    for i in range(1, n + 1):
        comp = lbl == i
        if int(comp.sum()) < min_area:
            continue
        ys, xs = np.where(comp)
        boxes.append((int(ys.min()), int(xs.min()), int(ys.max()) + 1, int(xs.max()) + 1, i))
    boxes.sort(key=lambda b: (b[0] // 80, b[1]))

    pieces = []
    for y0, x0, y1, x1, i in boxes:
        py0, px0 = max(0, y0 - pad), max(0, x0 - pad)
        py1, px1 = min(h, y1 + pad), min(w, x1 + pad)
        comp_crop = lbl[py0:py1, px0:px1] == i
        if alpha_override is not None:
            a_crop = np.where(comp_crop, alpha_override[py0:py1, px0:px1], 0).astype(np.uint8)
        else:
            raw = fg_mask[py0:py1, px0:px1] & comp_crop
            if fill_holes:
                raw = ndimage.binary_fill_holes(raw)
            a_crop = smooth_alpha(raw)
        rgba = crop_rgba(np.dstack([rgb[py0:py1, px0:px1], a_crop]), pad=1)
        if rgba.shape[0] < 12 or rgba.shape[1] < 12:
            continue
        pieces.append((rgba, keep_alpha, force_rule))
    return pieces


def extract_sheet_001(rgb: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    sub = rgb[42:938, 52:684]
    lum = sub.astype(np.float32).mean(axis=2)
    sat = sub.astype(np.float32).max(axis=2) - sub.astype(np.float32).min(axis=2)
    fg = ~((lum >= 240) & (sat <= 20))
    fg = ndimage.binary_opening(fg, structure=np.ones((3, 3)))
    fg = clean_small_specks(fg, min_area=2000)
    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    boxes = []
    for i in range(1, n + 1):
        c = lbl == i
        if int(c.sum()) < 4000:
            continue
        ys, xs = np.where(c)
        boxes.append((int(ys.min()), int(xs.min()), int(ys.max()) + 1, int(xs.max()) + 1, i))
    boxes.sort(key=lambda b: (b[0] // 100, b[1]))
    pieces = []
    for y0, x0, y1, x1, i in boxes:
        pad = 2
        py0, px0 = max(0, y0 - pad), max(0, x0 - pad)
        py1, px1 = min(sub.shape[0], y1 + pad), min(sub.shape[1], x1 + pad)
        comp = ndimage.binary_dilation(ndimage.binary_fill_holes(lbl[py0:py1, px0:px1] == i), iterations=1)
        rgba = crop_rgba(np.dstack([sub[py0:py1, px0:px1], smooth_alpha(comp)]), pad=1)
        pieces.append((rgba, False, None))
    return pieces


def extract_sheet_002(rgb_u8: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    rgb = rgb_u8.astype(np.float32)
    h, w, _ = rgb.shape
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    lum = rgb.mean(axis=2)
    sat = rgb.max(axis=2) - rgb.min(axis=2)
    is_white_border = (lum >= 240) & (sat <= 20)

    is_bg_red = (r > 175) & (g < 88) & (b < 88) & ((r - g) > 105)
    is_bg_leaf = (g > 118) & (r > 65) & (r < 148) & (b > 70) & (b < 138) & ((g - r) > 16) & ((g - b) > 14)
    is_bg_seed = (r > 205) & (g > 175) & (b < 125) & ((r - b) > 100)

    bg_raw = is_bg_red | is_bg_leaf | is_bg_seed
    bg_cand = ndimage.binary_dilation(bg_raw, iterations=2) & (~is_white_border)
    border = np.zeros((h, w), dtype=bool)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    seed = bg_cand & border
    bg = ndimage.binary_propagation(seed, mask=bg_cand, structure=np.ones((3, 3)))

    flat_red = np.linalg.norm(rgb - np.array([218.0, 60.0, 59.0])[None, None, :], axis=2) < 28
    bg = bg | flat_red
    bg = bg | (is_bg_seed & ndimage.binary_dilation(bg, iterations=18))
    bg = bg | (ndimage.binary_dilation(bg, iterations=2) & bg_raw)

    fg = ndimage.binary_opening(~bg, structure=np.ones((5, 5)))
    fg = clean_small_specks(fg, min_area=2000)
    er = ndimage.binary_erosion(fg, structure=np.ones((5, 5)))
    lbl, n = ndimage.label(er, structure=np.ones((3, 3)))
    boxes = []
    for i in range(1, n + 1):
        c = lbl == i
        if int(c.sum()) < 1500:
            continue
        ys, xs = np.where(c)
        boxes.append((int(ys.min()), int(xs.min()), int(ys.max()) + 1, int(xs.max()) + 1, i))
    boxes.sort(key=lambda b: (b[0] // 100, b[1]))
    pieces = []
    for y0, x0, y1, x1, i in boxes:
        pad = 6
        py0, px0 = max(0, y0 - pad), max(0, x0 - pad)
        py1, px1 = min(h, y1 + pad), min(w, x1 + pad)
        comp = ndimage.binary_dilation(lbl[py0:py1, px0:px1] == i, iterations=2)
        comp = ndimage.binary_fill_holes(comp & (~bg[py0:py1, px0:px1]))
        rgba = crop_rgba(np.dstack([rgb_u8[py0:py1, px0:px1], smooth_alpha(comp)]), pad=1)
        pieces.append((rgba, False, None))
    return pieces


def extract_sheet_007(rgb: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    fx0, fx1, fy0, fy1 = 172, 672, 605, 1198
    bg = flood_bg_mask(rgb, tol=14.0)
    fg_main = ~bg
    fg_main[fy0:fy1, fx0:fx1] = False
    fg_main = clean_small_specks(fg_main, min_area=500)
    pieces = extract_components(rgb, fg_main, close_radius=0, min_area=1200, fill_holes=True)

    fsub = rgb[fy0:fy1, fx0:fx1]
    ffg = ~flood_bg_mask(fsub, tol=14.0)
    ffg = clean_small_specks(ndimage.binary_opening(ffg, structure=np.ones((5, 5))), min_area=5000)
    pieces.extend(extract_components(fsub, ffg, close_radius=2, min_area=5000, fill_holes=True, pad=2, force_rule="rect"))
    return pieces


def extract_sheet_010(rgb: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    h, w, _ = rgb.shape
    non_w = ~(rgb.min(axis=2) >= 248)
    er = ndimage.binary_erosion(non_w, structure=np.ones((3, 3)))
    lbl, n = ndimage.label(er)
    boxes = []
    for i in range(1, n + 1):
        c = lbl == i
        if int(c.sum()) < 5000:
            continue
        ys, xs = np.where(c)
        boxes.append((int(ys.min()), int(xs.min()), int(ys.max()) + 1, int(xs.max()) + 1))
    boxes.sort(key=lambda b: (b[0] // 140, b[1]))
    pieces = []
    for y0, x0, y1, x1 in boxes:
        pad = 2
        crop = rgb[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
        pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    return pieces


def extract_sheet_015(rgb: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    h, w, _ = rgb.shape
    pieces = []
    # Top-right Yotsuba poster has white interior
    yots = rgb[12:540, 625:1005]
    pieces.append((np.dstack([yots, np.full(yots.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    non_w = ~(rgb.min(axis=2) >= 245)
    er = ndimage.binary_erosion(non_w, structure=np.ones((3, 3)))
    er[:542, 595:] = False
    lbl, n = ndimage.label(er)
    boxes = []
    for i in range(1, n + 1):
        c = lbl == i
        if int(c.sum()) < 20000:
            continue
        ys, xs = np.where(c)
        boxes.append((int(ys.min()), int(xs.min()), int(ys.max()) + 1, int(xs.max()) + 1))
    boxes.sort(key=lambda b: (b[0] // 200, b[1]))
    for y0, x0, y1, x1 in boxes:
        pad = 2
        crop = rgb[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
        pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    return pieces


def extract_sheet_016(rgb: np.ndarray) -> List[Tuple[np.ndarray, bool, str | None]]:
    bg = flood_bg_mask(rgb, tol=12.0)
    fg = clean_small_specks(~bg, min_area=350)
    h, w, _ = rgb.shape
    used = np.zeros((h, w), dtype=bool)
    pieces = []
    for (x0, y0, x1, y1) in [(0, 0, 545, 760), (0, 770, 825, 1235)]:
        ys, xs = np.where(fg[y0:y1, x0:x1])
        if len(xs) > 0:
            crop = rgb[y0 + ys.min():y0 + ys.max() + 1, x0 + xs.min():x0 + xs.max() + 1]
            pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
            used[y0:y1, x0:x1] = True
    pieces.extend(extract_components(rgb, fg & (~used), close_radius=2, min_area=2000, fill_holes=True))
    return pieces


def process_file(path: Path) -> Tuple[List[Tuple[np.ndarray, bool, str | None]], bool]:
    """Return (list of (rgba, keep_alpha, force_rule), is_suspect_for_review)."""
    name = path.name
    img = Image.open(path).convert("RGBA")
    arr = np.array(img)
    rgb = arr[:, :, :3]
    alpha_flag = has_real_alpha(arr)
    suspect = False

    # 1) Known grid sheets
    if name in KNOWN_GRIDS:
        cols, rows, tx, ty, inset = KNOWN_GRIDS[name]
        return extract_grid(rgb, cols, rows, tx, ty, inset), False

    # 2) Known complex multi-sticker sheets
    if name == "001_859061697722439302.jpg":
        pieces = extract_sheet_001(rgb)
        return pieces, (len(pieces) < 12)
    if name == "002_859061697722439300.jpg":
        pieces = extract_sheet_002(rgb)
        return pieces, (len(pieces) < 38)
    if name == "007_859061697722439041.jpg":
        return extract_sheet_007(rgb), False
    if name == "008_859061697722439036.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=10.0), min_area=300)
        return extract_components(rgb, fg, close_radius=1, min_area=1000), False
    if name == "009_859061697722439035.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1200)
        fg[1345:, 790:] = False  # artist watermark
        return extract_components(rgb, fg, close_radius=2, min_area=4000), False
    if name == "010_859061697722439034.png":
        pieces = extract_sheet_010(rgb)
        return pieces, (len(pieces) < 18)
    if name == "011_859061697722439032.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=500)
        return extract_components(rgb, fg, close_radius=0, min_area=3000), False
    if name == "012_859061697722439031.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=16.0), min_area=500)
        return extract_components(rgb, fg, close_radius=0, min_area=3000), False
    if name == "013_859061697722439030.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=18.0), min_area=250)
        pieces = extract_components(rgb, fg, close_radius=2, min_area=2200)
        return pieces, (len(pieces) < 16)
    if name == "014_859061697722439028.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=300)
        pieces = extract_components(rgb, fg, close_radius=0, min_area=1800)
        return pieces, (len(pieces) < 28)
    if name == "015_859061697722439020.jpg":
        pieces = extract_sheet_015(rgb)
        return pieces, (len(pieces) < 8)
    if name == "016_859061697722439019.jpg":
        pieces = extract_sheet_016(rgb)
        return pieces, (len(pieces) < 16)
    if name == "061_859061697722425192.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=12.0), min_area=500)
        return extract_components(rgb, fg, close_radius=4, min_area=3000), False
    if name == "101_859061697722381438.jpg":
        fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1000)
        return extract_components(rgb, fg, close_radius=6, min_area=10000), False

    # 3) Already-transparent images: NEVER destroy alpha! Auto-split multi-component sheets.
    if alpha_flag:
        fg = clean_small_specks(arr[:, :, 3] > 20, min_area=max(250, int(arr.shape[0] * arr.shape[1] * 0.0005)))
        lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
        big_count = sum(1 for i in range(1, n + 1) if int((lbl == i).sum()) >= 2000)
        if big_count > 1:
            pieces = extract_components(
                rgb, fg, close_radius=1, min_area=2000, fill_holes=False, pad=2, alpha_override=arr[:, :, 3], keep_alpha=True
            )
            return pieces, False
        out = arr.copy()
        out[:, :, 3] = np.where(fg, arr[:, :, 3], 0)
        force = "rect" if name in KNOWN_RECT_SINGLES else None
        return [(crop_rgba(out, pad=2), True, force)], False

    # 4) Known rectangular singles
    if name in KNOWN_RECT_SINGLES:
        bg_col = border_median_color(rgb)
        if float(bg_col.mean()) >= 230:
            rtol = 28.0 if name == "056_859061697722437687.jpg" else 20.0
            fg = ndimage.binary_fill_holes(~flood_bg_mask(rgb, tol=rtol))
            ys, xs = np.where(fg)
            if len(xs) > 0:
                crop = np.dstack([rgb[ys.min():ys.max() + 1, xs.min():xs.max() + 1], smooth_alpha(fg[ys.min():ys.max() + 1, xs.min():xs.max() + 1])])
                return [(crop, False, "rect")], False
        return [(np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)]), False, "rect")], False

    # 5) Special polka-dot background single (043)
    if name == "043_859061697722437709.jpg":
        r, g = rgb[:, :, 0].astype(np.float32), rgb[:, :, 1].astype(np.float32)
        seed_pink = clean_small_specks((r - g) > 14, min_area=2000)
        fg = ndimage.binary_fill_holes(ndimage.binary_closing(ndimage.binary_fill_holes(seed_pink), structure=np.ones((5, 5))))
        fg = clean_small_specks(fg, min_area=5000)
        return [(crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2), False, "unique")], False

    # 6) General opaque image: try local border flood-fill & auto-check for multi-sticker split
    bg_col = border_median_color(rgb)
    lum_bg = float(bg_col.mean())
    if name == "064_859061697722425144.jpg":
        tol = 30.0
    else:
        tol = 20.0 if lum_bg > 248 else 26.0
    bg = flood_bg_mask(rgb, tol=tol)
    fg = clean_small_specks(~bg, min_area=max(120, int(rgb.shape[0] * rgb.shape[1] * 0.0005)))

    # If background removal barely removed anything on a non-white edge image, flag for review
    bg_frac = float((~fg).mean())
    if bg_frac < 0.01:
        suspect = True
    if name != "030_859061697722437724.jpg":
        fg = ndimage.binary_fill_holes(fg)

    # Check if an unknown image unexpectedly contains multiple big disconnected stickers
    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    min_comp = max(2000, int(rgb.shape[0] * rgb.shape[1] * 0.015))
    big_count = sum(1 for i in range(1, n + 1) if int((lbl == i).sum()) >= min_comp)
    if big_count > 1:
        pieces = extract_components(rgb, fg, close_radius=2, min_area=min_comp, fill_holes=True)
        return pieces, True  # unexpected auto-split -> copy source to _review

    out = crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)
    return [(out, False, None)], suspect


def pack_onto_a4(stickers: List[Tuple[np.ndarray, str]]) -> List[Image.Image]:
    """Shelf-pack (image_rgba, rule) onto A4 300 DPI white pages."""
    # Sort tallest first for compact, tidy shelves
    items = sorted(stickers, key=lambda item: (-item[0].shape[0], -item[0].shape[1]))

    pages: List[Image.Image] = []
    cur_page = Image.new("RGBA", (A4_W, A4_H), (0, 0, 0, 0))
    x = MARGIN_PX
    y = MARGIN_PX
    row_h = 0

    for rgba, _rule in items:
        im = Image.fromarray(rgba, "RGBA")
        sw, sh = im.size
        # Wrap to next row if it overflows horizontally
        if x > MARGIN_PX and x + sw > A4_W - MARGIN_PX:
            x = MARGIN_PX
            y += row_h + GAP_PX
            row_h = 0
        # Move to next page if it overflows vertically
        if y > MARGIN_PX and y + sh > A4_H - MARGIN_PX:
            pages.append(cur_page)
            cur_page = Image.new("RGBA", (A4_W, A4_H), (0, 0, 0, 0))
            x = MARGIN_PX
            y = MARGIN_PX
            row_h = 0
        cur_page.paste(im, (x, y), im)
        x += sw + GAP_PX
        row_h = max(row_h, sh)

    if items:
        pages.append(cur_page)
    return pages


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for old in OUT_DIR.glob("page_*.png"):
        old.unlink()

    if REVIEW_DIR.exists():
        shutil.rmtree(REVIEW_DIR)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)

    sources = sorted(
        p for p in PINS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )

    prepared: List[Tuple[np.ndarray, str]] = []
    rect_count = 0
    unique_count = 0
    review_count = 0

    for src in sources:
        pieces, suspect = process_file(src)
        if not pieces:
            suspect = True
        if suspect:
            shutil.copy2(src, REVIEW_DIR / src.name)
            review_count += 1

        for rgba, keep_alpha, force_rule in pieces:
            rule = classify_shape(rgba, force_rule=force_rule)
            resized = resize_piece(rgba, rule)
            if keep_alpha:
                # Preserve existing alpha untouched (no opaque background/contour added)
                final = resized
            elif rule == "rect":
                final = add_rect_cutline(resized, border_px=2)
            else:
                final = add_white_contour(resized, contour_px=CONTOUR_PX, cutline_px=1.5)
            prepared.append((final, rule))
            if rule == "rect":
                rect_count += 1
            else:
                unique_count += 1

    pages = pack_onto_a4(prepared)
    for i, page in enumerate(pages, start=1):
        out_path = OUT_DIR / f"page_{i:02d}.png"
        page.save(out_path, dpi=(DPI, DPI))

    print(f"sources={len(sources)}")
    print(f"stickers={len(prepared)} (rect_2cm={rect_count}, unique_1.5cm={unique_count})")
    print(f"pages={len(pages)} -> {OUT_DIR}")
    print(f"review={review_count} -> {REVIEW_DIR}")


if __name__ == "__main__":
    main()
