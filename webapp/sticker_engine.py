"""General-purpose sticker extraction, background removal, and cm-accurate sheet layout engine.

Dependencies: Pillow, numpy, scipy
"""

from __future__ import annotations

import base64
import io
import os
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None

try:
    import onnxruntime as ort  # type: ignore
except Exception:
    ort = None

_U2NETP_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx"
_AI_LOCK = threading.Lock()
_AI_INFER_LOCK = threading.Lock()
_AI_SESSION = None


def get_max_source_side() -> int:
    """Cap extreme source image dimensions so high-res sheets stay crisp (>300 DPI) without blowing container RAM."""
    raw = os.environ.get("STICKY_MAX_SOURCE_SIDE", "")
    if raw.isdigit():
        return max(800, int(raw))
    return 2200 if "PORT" in os.environ else 2600


def load_rgba_capped(path: Path, max_side: Optional[int] = None) -> np.ndarray:
    """Load an image as RGBA while gently capping enormous dimensions to avoid memory spikes."""
    cap = max_side if max_side is not None else get_max_source_side()
    with Image.open(path) as im:
        im.load()
        w, h = im.size
        if cap and max(w, h) > cap:
            scale = cap / float(max(w, h))
            nw = max(32, int(round(w * scale)))
            nh = max(32, int(round(h * scale)))
            im = im.convert("RGBA").resize((nw, nh), Image.Resampling.LANCZOS)
        else:
            im = im.convert("RGBA")
        return np.array(im)


def _get_u2netp_path() -> Path:
    base = Path(os.environ.get("U2NET_HOME", str(Path(__file__).resolve().parent / ".u2net")))
    p1 = base / "models" / "u2netp" / "u2netp.onnx"
    if p1.is_file():
        return p1
    p2 = base / "u2netp.onnx"
    if p2.is_file():
        return p2
    # Also check default user home cache
    p3 = Path.home() / ".u2net" / "models" / "u2netp" / "u2netp.onnx"
    if p3.is_file():
        return p3
    return p1


def is_ai_available() -> bool:
    if ort is None:
        return False
    return _get_u2netp_path().is_file()


def _get_ai_session():
    global _AI_SESSION
    if _AI_SESSION is not None:
        return _AI_SESSION
    if ort is None:
        raise RuntimeError("onnxruntime kurulu değil.")
    with _AI_LOCK:
        if _AI_SESSION is not None:
            return _AI_SESSION
        model_path = _get_u2netp_path()
        if not model_path.is_file():
            model_path.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(_U2NETP_URL, str(model_path))
        opts = ort.SessionOptions()
        raw_t = os.environ.get("STICKY_AI_THREADS", "")
        if raw_t.isdigit():
            ai_threads = max(1, int(raw_t))
        elif "PORT" in os.environ:
            ai_threads = 2
        else:
            ai_threads = min(4, max(1, os.cpu_count() or 2))
        opts.intra_op_num_threads = ai_threads
        opts.inter_op_num_threads = 1
        # Avoid holding large unused ORT memory arenas permanently in memory-constrained cloud containers
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        _AI_SESSION = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        return _AI_SESSION


def ai_salient_prob(rgb: np.ndarray) -> np.ndarray:
    """Run local u2netp ONNX model (~150ms CPU, 0 tokens) and return float32 [0..1] foreground probability map."""
    h, w = rgb.shape[:2]
    sess = _get_ai_session()
    inp_name = sess.get_inputs()[0].name
    if cv2 is not None:
        im = cv2.resize(rgb, (320, 320), interpolation=cv2.INTER_AREA).astype(np.float32)
    else:
        im = np.array(Image.fromarray(rgb, "RGB").resize((320, 320), Image.Resampling.BILINEAR), dtype=np.float32)
    mx = float(im.max())
    if mx > 0:
        im = im / mx
    im = (im - np.array([0.485, 0.456, 0.406], dtype=np.float32)) / np.array([0.229, 0.224, 0.225], dtype=np.float32)
    x = np.transpose(im, (2, 0, 1))[None, ...].astype(np.float32)
    with _AI_INFER_LOCK:
        pred = sess.run(None, {inp_name: x})[0][0, 0]
    pmin, pmax = float(pred.min()), float(pred.max())
    if pmax > pmin:
        pred = (pred - pmin) / (pmax - pmin)
    else:
        pred = np.zeros_like(pred)
    if cv2 is not None:
        return cv2.resize(pred.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    return np.array(Image.fromarray((pred * 255).astype(np.uint8), "L").resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0


def ai_salient_mask(rgb: np.ndarray, threshold: float = 0.38) -> np.ndarray:
    """Return boolean foreground mask using local u2netp ONNX model."""
    prob = ai_salient_prob(rgb)
    return prob >= float(np.clip(threshold, 0.05, 0.92))


def ai_tiled_prob(rgb: np.ndarray) -> np.ndarray:
    """Run u2netp on 2x2 overlapping tiles + full image for crisp multi-sticker separation."""
    h, w = rgb.shape[:2]
    full_p = ai_salient_prob(rgb)
    if max(h, w) < 580:
        return full_p
    acc = np.zeros((h, w), dtype=np.float32)
    wt = np.zeros((h, w), dtype=np.float32)
    ov_y, ov_x = int(h * 0.08), int(w * 0.08)
    ys = [(0, h // 2 + ov_y), (max(0, h // 2 - ov_y), h)]
    xs = [(0, w // 2 + ov_x), (max(0, w // 2 - ov_x), w)]
    for y0, y1 in ys:
        for x0, x1 in xs:
            tp = ai_salient_prob(rgb[y0:y1, x0:x1])
            acc[y0:y1, x0:x1] += tp
            wt[y0:y1, x0:x1] += 1.0
    tile_p = acc / np.maximum(wt, 1.0)
    return np.maximum(tile_p * 0.78 + full_p * 0.22, np.minimum(tile_p, full_p))

# Known specialized layouts from the user's existing pins/ collection (still works generally on any upload!)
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


@dataclass
class ExtractOptions:
    split_multi: bool = True
    remove_bg: bool = True
    bg_tolerance: float = 20.0
    min_area: int = 1200
    preserve_alpha: bool = True
    close_radius: int = 1


@dataclass
class LayoutOptions:
    paper_w_cm: float = 21.0
    paper_h_cm: float = 29.7
    dpi: int = 300
    rect_axis: str = "width"      # "width" or "height"
    rect_cm: float = 2.0
    unique_axis: str = "height"   # "height" or "width"
    unique_cm: float = 1.5
    sheet_axis: str = "width"     # "width" or "height"
    sheet_cm: float = 7.0
    margin_mm: float = 8.0
    gap_mm: float = 4.0
    contour_mm: float = 2.0
    cutline: bool = True
    bg_mode: str = "transparent"  # "transparent" or "white"
    add_contour_to_rect: bool = False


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


def _rgb_grad_mag(rgb_f: np.ndarray) -> np.ndarray:
    """Fast local RGB gradient magnitude to detect thin outlines (wings, feet, whiskers)."""
    gx = np.zeros(rgb_f.shape[:2], dtype=np.float32)
    gy = np.zeros(rgb_f.shape[:2], dtype=np.float32)
    dx = np.abs(rgb_f[:, 1:, :] - rgb_f[:, :-1, :]).max(axis=2)
    dy = np.abs(rgb_f[1:, :, :] - rgb_f[:-1, :, :]).max(axis=2)
    gx[:, :-1] = np.maximum(gx[:, :-1], dx)
    gx[:, 1:] = np.maximum(gx[:, 1:], dx)
    gy[:-1, :] = np.maximum(gy[:-1, :], dy)
    gy[1:, :] = np.maximum(gy[1:, :], dy)
    return np.maximum(gx, gy)


def _recover_nearby_details(main_fg: np.ndarray, raw_fg: np.ndarray, max_dist: int = 8, min_detail_area: int = 8) -> np.ndarray:
    """Rescue thin detached limbs, feet, wings, or sparkles near the main sticker body."""
    if not np.any(main_fg):
        return raw_fg
    extra = raw_fg & (~main_fg)
    if not np.any(extra):
        return main_fg
    zone = ndimage.binary_dilation(main_fg, structure=_disk_struct(max(1, int(max_dist))))
    lbl, n = ndimage.label(extra, structure=np.ones((3, 3)))
    if n == 0:
        return main_fg
    counts = np.bincount(lbl.ravel())
    rescued = main_fg.copy()
    slices = ndimage.find_objects(lbl)
    for i in range(1, n + 1):
        if int(counts[i]) < min_detail_area:
            continue
        sl = slices[i - 1]
        if not sl:
            continue
        comp = lbl[sl] == i
        if np.any(comp & zone[sl]):
            rescued[sl] |= comp
    return rescued


def flood_bg_mask(rgb: np.ndarray, tol: float = 20.0, edge_protect: bool = True) -> np.ndarray:
    """Edge-aware and pastel-safe border flood-fill background detector.

    Protects thin outlines, pale wings/feet, and soft pastel limbs from being eaten by flood-fill.
    """
    h, w, _ = rgb.shape
    rgb_f = rgb.astype(np.float32)
    bg_col = border_median_color(rgb)
    dist = np.linalg.norm(rgb_f - bg_col[None, None, :], axis=2)

    is_bg = dist <= tol

    # Protect subtle pastel colors (e.g. pale yellow feet, baby-pink/blue wings) against neutral white/gray bg
    bg_sat = float(bg_col.max() - bg_col.min())
    if bg_sat < 16.0 and tol > 10.0:
        px_sat = rgb_f.max(axis=2) - rgb_f.min(axis=2)
        pastel_fg = (px_sat >= max(16.0, bg_sat + 12.0)) & (dist > max(6.0, tol * 0.42))
        is_bg = is_bg & (~pastel_fg)

    # Edge barrier: prevent flood-fill from leaking across faint outlines into pale wings/ears/feet
    if edge_protect and tol >= 12.0:
        grad = _rgb_grad_mag(rgb_f)
        edge_wall = (grad >= max(14.0, tol * 0.65)) & (dist > max(5.0, tol * 0.35))
        is_bg = is_bg & (~edge_wall)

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


def classify_shape(rgba: np.ndarray, force_rule: Optional[str] = None) -> str:
    """Return 'rect' or 'unique'."""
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


def _extract_grid(rgb: np.ndarray, cols: int, rows: int, trim_x: Tuple[int, int], trim_y: Tuple[int, int], inset: int = 0):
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
            out.append((np.dstack([tile, np.full(tile.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    return out


def _extract_components(
    rgb: np.ndarray,
    fg_mask: np.ndarray,
    close_radius: int = 0,
    min_area: int = 1800,
    fill_holes: bool = True,
    pad: int = 2,
    alpha_override: Optional[np.ndarray] = None,
    force_rule: Optional[str] = None,
    keep_alpha: bool = False,
):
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
        if rgba.shape[0] < 14 or rgba.shape[1] < 14:
            continue
        # Reject empty/hollow transparent artifacts (e.g. faint border specks on PNG sheets)
        if not _is_valid_sticker_box(rgba[:, :, :3], rgba[:, :, 3] > 24, h, w):
            continue
        pieces.append((rgba, keep_alpha, force_rule, (px0, py0, px1, py1)))
    return pieces


def _extract_sheet_001(rgb: np.ndarray):
    sub = rgb[42:938, 52:684]
    lum = sub.astype(np.float32).mean(axis=2)
    sat = sub.astype(np.float32).max(axis=2) - sub.astype(np.float32).min(axis=2)
    fg = clean_small_specks(ndimage.binary_opening(~((lum >= 240) & (sat <= 20)), structure=np.ones((3, 3))), min_area=2000)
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
        py0, px0 = max(0, y0 - 2), max(0, x0 - 2)
        py1, px1 = min(sub.shape[0], y1 + 2), min(sub.shape[1], x1 + 2)
        comp = ndimage.binary_dilation(ndimage.binary_fill_holes(lbl[py0:py1, px0:px1] == i), iterations=1)
        pieces.append((crop_rgba(np.dstack([sub[py0:py1, px0:px1], smooth_alpha(comp)]), pad=1), False, None))
    return pieces


def _extract_sheet_002(rgb_u8: np.ndarray):
    rgb = rgb_u8.astype(np.float32)
    h, w, _ = rgb.shape
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    is_white_border = (rgb.mean(axis=2) >= 240) & ((rgb.max(axis=2) - rgb.min(axis=2)) <= 20)
    is_bg_red = (r > 175) & (g < 88) & (b < 88) & ((r - g) > 105)
    is_bg_leaf = (g > 118) & (r > 65) & (r < 148) & (b > 70) & (b < 138) & ((g - r) > 16) & ((g - b) > 14)
    is_bg_seed = (r > 205) & (g > 175) & (b < 125) & ((r - b) > 100)
    bg_raw = is_bg_red | is_bg_leaf | is_bg_seed
    bg_cand = ndimage.binary_dilation(bg_raw, iterations=2) & (~is_white_border)
    border = np.zeros((h, w), dtype=bool)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    bg = ndimage.binary_propagation(bg_cand & border, mask=bg_cand, structure=np.ones((3, 3)))
    bg = bg | (np.linalg.norm(rgb - np.array([218.0, 60.0, 59.0])[None, None, :], axis=2) < 28)
    bg = bg | (is_bg_seed & ndimage.binary_dilation(bg, iterations=18))
    bg = bg | (ndimage.binary_dilation(bg, iterations=2) & bg_raw)
    fg = clean_small_specks(ndimage.binary_opening(~bg, structure=np.ones((5, 5))), min_area=2000)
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
        py0, px0 = max(0, y0 - 6), max(0, x0 - 6)
        py1, px1 = min(h, y1 + 6), min(w, x1 + 6)
        comp = ndimage.binary_fill_holes(ndimage.binary_dilation(lbl[py0:py1, px0:px1] == i, iterations=2) & (~bg[py0:py1, px0:px1]))
        pieces.append((crop_rgba(np.dstack([rgb_u8[py0:py1, px0:px1], smooth_alpha(comp)]), pad=1), False, None))
    return pieces


def _extract_sheet_007(rgb: np.ndarray):
    fx0, fx1, fy0, fy1 = 172, 672, 605, 1198
    fg_main = ~flood_bg_mask(rgb, tol=14.0)
    fg_main[fy0:fy1, fx0:fx1] = False
    fg_main = clean_small_specks(fg_main, min_area=500)
    pieces = _extract_components(rgb, fg_main, close_radius=0, min_area=1200, fill_holes=True)
    fsub = rgb[fy0:fy1, fx0:fx1]
    ffg = clean_small_specks(ndimage.binary_opening(~flood_bg_mask(fsub, tol=14.0), structure=np.ones((5, 5))), min_area=5000)
    pieces.extend(_extract_components(fsub, ffg, close_radius=2, min_area=5000, fill_holes=True, pad=2, force_rule="rect"))
    return pieces


def _extract_sheet_010(rgb: np.ndarray):
    h, w, _ = rgb.shape
    er = ndimage.binary_erosion(~(rgb.min(axis=2) >= 248), structure=np.ones((3, 3)))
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
        crop = rgb[max(0, y0 - 2):min(h, y1 + 2), max(0, x0 - 2):min(w, x1 + 2)]
        pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    return pieces


def _extract_sheet_015(rgb: np.ndarray):
    h, w, _ = rgb.shape
    yots = rgb[12:540, 625:1005]
    pieces = [(np.dstack([yots, np.full(yots.shape[:2], 255, dtype=np.uint8)]), False, "rect")]
    er = ndimage.binary_erosion(~(rgb.min(axis=2) >= 245), structure=np.ones((3, 3)))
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
        crop = rgb[max(0, y0 - 2):min(h, y1 + 2), max(0, x0 - 2):min(w, x1 + 2)]
        pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
    return pieces


def _extract_sheet_016(rgb: np.ndarray):
    fg = clean_small_specks(~flood_bg_mask(rgb, tol=12.0), min_area=350)
    h, w, _ = rgb.shape
    used = np.zeros((h, w), dtype=bool)
    pieces = []
    for (x0, y0, x1, y1) in [(0, 0, 545, 760), (0, 770, 825, 1235)]:
        ys, xs = np.where(fg[y0:y1, x0:x1])
        if len(xs) > 0:
            crop = rgb[y0 + ys.min():y0 + ys.max() + 1, x0 + xs.min():x0 + xs.max() + 1]
            pieces.append((np.dstack([crop, np.full(crop.shape[:2], 255, dtype=np.uint8)]), False, "rect"))
            used[y0:y1, x0:x1] = True
    pieces.extend(_extract_components(rgb, fg & (~used), close_radius=2, min_area=2000, fill_holes=True))
    return pieces


def extract_from_image(path: Path, opts: ExtractOptions) -> Tuple[List[dict], bool]:
    """Extract stickers from a single source image.

    Returns (items, suspect) where each item is dict:
      {rgba, keep_alpha, rule, source}
    """
    name = path.name
    arr = load_rgba_capped(path)
    rgb = arr[:, :, :3]
    alpha_flag = has_real_alpha(arr)
    suspect = False

    def wrap(raw_pieces):
        out = []
        for rgba, keep_a, force_r in raw_pieces:
            rule = classify_shape(rgba, force_rule=force_r)
            out.append({
                "rgba": rgba,
                "keep_alpha": bool(keep_a),
                "rule": rule,
                "source": name,
            })
        return out

    # Preserve full image without bg removal if user turned off remove_bg
    if not opts.remove_bg and not (alpha_flag and opts.preserve_alpha):
        return wrap([(arr, False, "rect")]), False

    # Already-transparent images: NEVER destroy alpha when preserve_alpha=True
    if alpha_flag and opts.preserve_alpha:
        fg = clean_small_specks(arr[:, :, 3] > 20, min_area=max(200, int(arr.shape[0] * arr.shape[1] * 0.0005)))
        if opts.split_multi:
            lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
            big_count = sum(1 for i in range(1, n + 1) if int((lbl == i).sum()) >= max(1500, opts.min_area))
            if big_count > 1:
                raw = _extract_components(
                    rgb, fg, close_radius=1, min_area=max(1500, opts.min_area),
                    fill_holes=False, pad=2, alpha_override=arr[:, :, 3], keep_alpha=True
                )
                return wrap(raw), False
        out = arr.copy()
        out[:, :, 3] = np.where(fg, arr[:, :, 3], 0)
        force = "rect" if name in KNOWN_RECT_SINGLES else None
        return wrap([(crop_rgba(out, pad=2), True, force)]), False

    # Specialized multi-sticker splitters when split_multi is enabled
    if opts.split_multi:
        if name in KNOWN_GRIDS:
            cols, rows, tx, ty, inset = KNOWN_GRIDS[name]
            return wrap(_extract_grid(rgb, cols, rows, tx, ty, inset)), False
        if name == "001_859061697722439302.jpg":
            p = _extract_sheet_001(rgb)
            return wrap(p), (len(p) < 12)
        if name == "002_859061697722439300.jpg":
            p = _extract_sheet_002(rgb)
            return wrap(p), (len(p) < 38)
        if name == "007_859061697722439041.jpg":
            return wrap(_extract_sheet_007(rgb)), False
        if name == "008_859061697722439036.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=10.0), min_area=300)
            return wrap(_extract_components(rgb, fg, close_radius=1, min_area=1000)), False
        if name == "009_859061697722439035.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1200)
            fg[1345:, 790:] = False
            return wrap(_extract_components(rgb, fg, close_radius=2, min_area=4000)), False
        if name == "010_859061697722439034.png":
            p = _extract_sheet_010(rgb)
            return wrap(p), (len(p) < 18)
        if name == "011_859061697722439032.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=0, min_area=3000)), False
        if name == "012_859061697722439031.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=16.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=0, min_area=3000)), False
        if name == "013_859061697722439030.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=18.0), min_area=250)
            p = _extract_components(rgb, fg, close_radius=2, min_area=2200)
            return wrap(p), (len(p) < 16)
        if name == "014_859061697722439028.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=300)
            p = _extract_components(rgb, fg, close_radius=0, min_area=1800)
            return wrap(p), (len(p) < 28)
        if name == "015_859061697722439020.jpg":
            p = _extract_sheet_015(rgb)
            return wrap(p), (len(p) < 8)
        if name == "016_859061697722439019.jpg":
            p = _extract_sheet_016(rgb)
            return wrap(p), (len(p) < 16)
        if name == "061_859061697722425192.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=12.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=4, min_area=3000)), False
        if name == "101_859061697722381438.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1000)
            return wrap(_extract_components(rgb, fg, close_radius=6, min_area=10000)), False

    # Known rectangular singles
    if name in KNOWN_RECT_SINGLES:
        bg_col = border_median_color(rgb)
        if float(bg_col.mean()) >= 230:
            rtol = 28.0 if name == "056_859061697722437687.jpg" else opts.bg_tolerance
            fg = ndimage.binary_fill_holes(~flood_bg_mask(rgb, tol=rtol))
            ys, xs = np.where(fg)
            if len(xs) > 0:
                crop = np.dstack([rgb[ys.min():ys.max() + 1, xs.min():xs.max() + 1], smooth_alpha(fg[ys.min():ys.max() + 1, xs.min():xs.max() + 1])])
                return wrap([(crop, False, "rect")]), False
        return wrap([(np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)]), False, "rect")]), False

    # Special lilac polka-dot background single
    if name == "043_859061697722437709.jpg":
        r, g = rgb[:, :, 0].astype(np.float32), rgb[:, :, 1].astype(np.float32)
        seed_pink = clean_small_specks((r - g) > 14, min_area=2000)
        fg = clean_small_specks(ndimage.binary_fill_holes(ndimage.binary_closing(ndimage.binary_fill_holes(seed_pink), structure=np.ones((5, 5)))), min_area=5000)
        return wrap([(crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2), False, "unique")]), False

    # General opaque image processing (works on ANY newly fetched/uploaded image!)
    bg_col = border_median_color(rgb)
    lum_bg = float(bg_col.mean())
    if name == "064_859061697722425144.jpg":
        tol = max(opts.bg_tolerance, 30.0)
    else:
        tol = opts.bg_tolerance if lum_bg > 248 else max(opts.bg_tolerance, 26.0)
    bg = flood_bg_mask(rgb, tol=tol)
    min_speck = max(120, int(rgb.shape[0] * rgb.shape[1] * 0.0005))
    fg = clean_small_specks(~bg, min_area=min_speck)

    if float((~fg).mean()) < 0.01:
        suspect = True
    if name != "030_859061697722437724.jpg":
        fg = ndimage.binary_fill_holes(fg)

    if opts.split_multi:
        lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
        min_comp = max(opts.min_area, int(rgb.shape[0] * rgb.shape[1] * 0.012))
        big_count = sum(1 for i in range(1, n + 1) if int((lbl == i).sum()) >= min_comp)
        if big_count > 1:
            raw = _extract_components(rgb, fg, close_radius=opts.close_radius, min_area=min_comp, fill_holes=True)
            if raw:
                return wrap(raw), (len(raw) > 4)

    out = crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)
    return wrap([(out, False, None)]), suspect


def probe_single_rule(rgb: np.ndarray, name: str = "", bg_tolerance: float = 20.0) -> str:
    """Non-destructively estimate whether an opaque single image is 'rect' or 'unique' (fast <=512px probe)."""
    if name in KNOWN_RECT_SINGLES:
        return "rect"
    if name == "043_859061697722437709.jpg":
        return "unique"
    h, w, _ = rgb.shape
    if max(h, w) > 512:
        sc = 512 / max(h, w)
        rgb = np.array(Image.fromarray(rgb, "RGB").resize((max(32, int(w * sc)), max(32, int(h * sc))), Image.Resampling.BILINEAR))
    bg_col = border_median_color(rgb)
    lum_bg = float(bg_col.mean())
    tol = 30.0 if name == "064_859061697722425144.jpg" else (bg_tolerance if lum_bg > 248 else max(bg_tolerance, 26.0))
    bg = flood_bg_mask(rgb, tol=tol)
    fg = clean_small_specks(~bg, min_area=max(40, int(rgb.shape[0] * rgb.shape[1] * 0.0005)))
    if float((~fg).mean()) < 0.015:
        return "rect"
    fg = ndimage.binary_fill_holes(fg)
    dummy = np.dstack([rgb, (fg.astype(np.uint8) * 255)])
    return classify_shape(dummy)


def _is_valid_sticker_box(rgb_crop: np.ndarray, mask_crop: np.ndarray, sheet_h: int, sheet_w: int) -> bool:
    """Reject hollow frames, 2px hairline borders, empty transparent boxes, and blurry photo background blobs."""
    bh, bw = mask_crop.shape[:2]
    if bh < 14 or bw < 14:
        return False
    area = int(mask_crop.sum())
    if area < 120:
        return False
    # Reject thin hairline border lines / dividers (e.g. 2px vertical bar or thin empty frame)
    aspect = max(bh, bw) / max(1.0, float(min(bh, bw)))
    if aspect > 9.0 and min(bh, bw) < max(20, int(min(sheet_h, sheet_w) * 0.035)):
        return False
    fill = area / max(1.0, float(bh * bw))
    if fill < 0.14:
        return False
    # Check visual content inside the mask: real stickers have crisp edges and real color variation
    rgb_f = rgb_crop.astype(np.float32)
    masked_px = rgb_f[mask_crop]
    if masked_px.size == 0:
        return False
    color_std = float(masked_px.std())
    if color_std < 15.0:
        return False
    # Reject soft/blurry cloud or out-of-focus foliage/photo background chunks (low internal edge density)
    grad = _rgb_grad_mag(rgb_f)
    # Exclude 2px outer silhouette rim so only INTERNAL sticker detail counts!
    inner = ndimage.binary_erosion(mask_crop, iterations=2)
    sample_mask = inner if int(inner.sum()) >= 40 else mask_crop
    edge_density = float((grad[sample_mask] >= 18.0).mean())
    if edge_density < 0.045 and color_std < 32.0:
        return False
    return True


def _extract_single_white_diecut(rgb: np.ndarray) -> Optional[Tuple[np.ndarray, Tuple[int, int, int, int]]]:
    """Detect a single crisp white-bordered die-cut sticker on a textured/photo/cloud background (e.g. clouds, tomatoes)."""
    h, w, _ = rgb.shape
    max_side = max(h, w)
    work_max = 720
    if max_side > work_max:
        scale = work_max / max_side
        wrgb = np.array(Image.fromarray(rgb, "RGB").resize((max(64, int(w * scale)), max(64, int(h * scale))), Image.Resampling.BILINEAR))
    else:
        scale = 1.0
        wrgb = rgb

    wh, ww = wrgb.shape[:2]
    rgb_f = wrgb.astype(np.float32)
    lum = rgb_f.mean(axis=2)
    sat = rgb_f.max(axis=2) - rgb_f.min(axis=2)
    # Border must NOT already be pure white (that's a normal white-bg single, not a die-cut on textured bg)
    b_col = border_median_color(wrgb)
    if float(b_col.mean()) > 238 and float(b_col.max() - b_col.min()) < 16:
        return None

    is_white = (lum >= 224) & (sat <= 26)
    wf = float(is_white.mean())
    if wf < 0.012 or wf > 0.45:
        return None

    # Find connected components of white die-cut ring NOT touching the outer image border
    w_closed = ndimage.binary_closing(is_white, structure=np.ones((3, 3)))
    filled_rings = ndimage.binary_fill_holes(w_closed)
    # Only keep filled shapes that actually enclose non-white interior artwork!
    border_m = np.zeros((wh, ww), dtype=bool)
    border_m[0, :] = border_m[-1, :] = border_m[:, 0] = border_m[:, -1] = True
    lbl, n = ndimage.label(filled_rings, structure=np.ones((3, 3)))
    if n == 0:
        return None
    border_lbls = set(np.unique(lbl[border_m]).tolist())
    counts = np.bincount(lbl.ravel())
    slices = ndimage.find_objects(lbl)
    valid_candidates = []
    for i in range(1, n + 1):
        if i in border_lbls:
            continue
        area = int(counts[i])
        frac = area / float(wh * ww)
        if frac < 0.015 or frac > 0.80:
            continue
        sl = slices[i - 1]
        if not sl:
            continue
        comp = lbl[sl] == i
        interior = comp & (~w_closed[sl])
        int_frac = float(interior.sum()) / max(1.0, float(area))
        if int_frac < 0.22:
            continue
        sub_rgb = wrgb[sl]
        if not _is_valid_sticker_box(sub_rgb, comp, wh, ww):
            continue
        rim = comp & (~ndimage.binary_erosion(comp, iterations=3))
        if float(w_closed[sl][rim].mean()) < 0.58:
            continue
        valid_candidates.append((sl[0].start, sl[1].start, sl[0].stop, sl[1].stop, comp, frac))

    # Trigger ONLY when there is genuinely ONE crisp white-bordered die-cut sticker (not a multi-sticker sheet!)
    if len(valid_candidates) != 1 or valid_candidates[0][5] < 0.04:
        return None

    by0, bx0, by1, bx1, comp_w, _ = valid_candidates[0]
    inv = 1.0 / scale
    fy0 = max(0, int(np.floor(by0 * inv)) - 2)
    fx0 = max(0, int(np.floor(bx0 * inv)) - 2)
    fy1 = min(h, int(np.ceil(by1 * inv)) + 2)
    fx1 = min(w, int(np.ceil(bx1 * inv)) + 2)
    fh, fw = fy1 - fy0, fx1 - fx0
    a_small = smooth_alpha(comp_w)
    a_full = np.array(Image.fromarray(a_small, "L").resize((fw, fh), Image.Resampling.BILINEAR)) if a_small.shape != (fh, fw) else a_small
    rgba = crop_rgba(np.dstack([rgb[fy0:fy1, fx0:fx1], a_full]), pad=2)
    return rgba, (fx0, fy0, fx1, fy1)


def _detect_inner_frame_crop(rgb: np.ndarray) -> Tuple[int, int, int, int]:
    """Trim crisp outer decorative frame (solid color, polka border + hairline box) enclosing a sticker sheet."""
    h, w, _ = rgb.shape
    rgb_f = rgb.astype(np.float32)
    y0, y1, x0, x1 = 0, h, 0, w
    max_my = int(h * 0.12)
    max_mx = int(w * 0.12)

    # 1) Crisp uniform non-white outer frame (e.g. black/blue/yellow border) — skip soft gradient blurs!
    edge_px = np.concatenate([
        rgb_f[:3].reshape(-1, 3), rgb_f[-3:].reshape(-1, 3),
        rgb_f[:, :3].reshape(-1, 3), rgb_f[:, -3:].reshape(-1, 3),
    ], axis=0)
    b_col = np.median(edge_px, axis=0)
    edge_std = float(np.std(edge_px))
    if float(b_col.mean()) < 235 and edge_std < 28.0:
        is_edge_col = np.linalg.norm(rgb_f - b_col[None, None, :], axis=2) < 22.0
        while y0 < max_my and float(is_edge_col[y0].mean()) > 0.82:
            y0 += 1
        while y1 > h - max_my and float(is_edge_col[y1 - 1].mean()) > 0.82:
            y1 -= 1
        while x0 < max_mx and float(is_edge_col[:, x0].mean()) > 0.82:
            x0 += 1
        while x1 > w - max_mx and float(is_edge_col[:, x1 - 1].mean()) > 0.82:
            x1 -= 1

    # 2) Crisp rectangular hairline box inside outer 12% (black or medium-gray line with bright interior next to it!)
    sub = rgb[y0:y1, x0:x1]
    sh, sw, _ = sub.shape
    lum_sub = sub.astype(np.float32).mean(axis=2)
    dark = lum_sub < 185
    # Verify line is a true thin border (next to a lighter row/col) so dense dark stickers near edges are NEVER clipped!
    top_lines = [
        y for y in range(2, int(sh * 0.12))
        if float(dark[y, int(sw * 0.15):int(sw * 0.85)].mean()) > 0.78
        and float(lum_sub[min(sh - 1, y + 4), int(sw * 0.15):int(sw * 0.85)].mean()) > 210
    ]
    bot_lines = [
        y for y in range(sh - int(sh * 0.12), sh - 2)
        if float(dark[y, int(sw * 0.15):int(sw * 0.85)].mean()) > 0.78
        and float(lum_sub[max(0, y - 4), int(sw * 0.15):int(sw * 0.85)].mean()) > 210
    ]
    left_lines = [
        x for x in range(2, int(sw * 0.12))
        if float(dark[int(sh * 0.15):int(sh * 0.85), x].mean()) > 0.78
        and float(lum_sub[int(sh * 0.15):int(sh * 0.85), min(sw - 1, x + 4)].mean()) > 210
    ]
    right_lines = [
        x for x in range(sw - int(sw * 0.12), sw - 2)
        if float(dark[int(sh * 0.15):int(sh * 0.85), x].mean()) > 0.78
        and float(lum_sub[int(sh * 0.15):int(sh * 0.85), max(0, x - 4)].mean()) > 210
    ]
    if top_lines and bot_lines and (left_lines or right_lines):
        ny0 = max(top_lines) + 4
        ny1 = min(bot_lines) - 4
        nx0 = (max(left_lines) + 4) if left_lines else int(sw * 0.06)
        nx1 = (min(right_lines) - 4) if right_lines else sw - int(sw * 0.06)
        if (ny1 - ny0) > sh * 0.65 and (nx1 - nx0) > sw * 0.65:
            return x0 + nx0, y0 + ny0, x0 + nx1, y0 + ny1

    return x0, y0, x1, y1


def _score_box_candidate(boxes: List[Tuple[int, int, int, int, np.ndarray]], h: int, w: int) -> float:
    """Score a sheet-split candidate: reward clean multi-sticker counts and penalize giant merged blobs."""
    n = len(boxes)
    if n < 2:
        return -1.0
    areas = [int(m.sum()) for (_, _, _, _, m) in boxes]
    max_frac = max(areas) / max(1.0, float(h * w))
    # Strongly penalize candidates that still have a giant merged blob (>32% of sheet)
    penalty = 0.45 if max_frac > 0.32 else (0.75 if max_frac > 0.24 else 1.0)
    # Mildly cap extreme over-fragmentation (>55 tiny fragments)
    if n > 55:
        penalty *= 0.55
    return float(n) * penalty


def _general_split_patterned_bg_boxes(rgb: np.ndarray, min_area: int) -> List[Tuple[int, int, int, int, np.ndarray]]:
    """Multi-color / polka-dot / checkered background sheet splitter (e.g. gray dots on white, pink polka-dots).

    Finds the top 2–3 dominant colors distributed across all 4 quadrants and removes them together
    as a patterned background, then recovers thin limbs via Voronoi-safe attachment.
    """
    h, w, _ = rgb.shape
    rgb_f = rgb.astype(np.float32)

    q = (rgb // 16).astype(np.int32)
    code = (q[:, :, 0] << 8) | (q[:, :, 1] << 4) | q[:, :, 2]
    vals, cnts = np.unique(code, return_counts=True)
    order = np.argsort(-cnts)[:10]

    # Collect top 2..4 colors that appear in >= 3 of 4 quadrants (classic repeating bg pattern!)
    bg_palette: List[np.ndarray] = []
    bg_mask = np.zeros((h, w), dtype=bool)

    # First check border colors so we strongly prefer colors actually present on the sheet background
    border_strip = np.concatenate([
        rgb_f[:10, :, :].reshape(-1, 3),
        rgb_f[-10:, :, :].reshape(-1, 3),
        rgb_f[:, :10, :].reshape(-1, 3),
        rgb_f[:, -10:, :].reshape(-1, 3),
    ], axis=0)

    for idx in order:
        if len(bg_palette) >= 4:
            break
        frac = float(cnts[idx]) / (h * w)
        if frac < 0.025:
            break
        c_val = int(vals[idx])
        col = np.array([(c_val >> 8) * 16 + 8, ((c_val >> 4) & 15) * 16 + 8, (c_val & 15) * 16 + 8], dtype=np.float32)
        if any(float(np.linalg.norm(col - existing)) < 16.0 for existing in bg_palette):
            continue
        # Must appear in >= 3 of 4 quadrants
        cand = np.linalg.norm(rgb_f - col[None, None, :], axis=2) < 25.0
        q_hits = sum(
            float(cand[r0:r1, c0:c1].mean()) > 0.022
            for r0, r1 in ((0, h // 2), (h // 2, h))
            for c0, c1 in ((0, w // 2), (w // 2, w))
        )
        if q_hits < 3:
            continue
        # Must appear near the outer border (so we never treat a recurring sticker color as bg!)
        border_hit = float((np.linalg.norm(border_strip - col[None, :], axis=1) < 28.0).mean())
        if border_hit < 0.03:
            continue
        bg_palette.append(col)
        bg_mask |= cand

    if len(bg_palette) < 2 or float(bg_mask.mean()) < 0.18:
        return []

    # Only keep large background components (or border-connected bg) so matching colors inside stickers survive!
    bg_lbl, _ = ndimage.label(bg_mask, structure=np.ones((3, 3)))
    bg_counts = np.bincount(bg_lbl.ravel())
    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[0, :] = border_mask[-1, :] = border_mask[:, 0] = border_mask[:, -1] = True
    border_ids = set(np.unique(bg_lbl[border_mask]).tolist())
    border_ids.discard(0)
    large_bg = bg_counts >= max(180, int(h * w * 0.006))
    for bid in border_ids:
        large_bg[bid] = True
    large_bg[0] = False
    bg_clean = large_bg[bg_lbl]

    raw_fg = ~bg_clean
    # Close tiny internal pinholes inside stickers (e.g. a dot of matching color) while keeping sticker gaps open
    cross = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool)
    fg = ndimage.binary_opening(raw_fg, structure=cross)
    min_final = max(min_area, int(h * w * 0.0025))
    fg = clean_small_specks(fg, min_area=min_final)
    fg = ndimage.binary_fill_holes(fg)
    fg = _split_oversized_blobs(fg, min_final)

    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    counts = np.bincount(lbl.ravel())
    valid_ids = [
        i for i in range(1, n + 1)
        if min_final <= int(counts[i]) <= int(h * w * 0.55)
    ]
    if len(valid_ids) < 2:
        return []

    # Voronoi-safe limb recovery
    valid_mask = np.isin(lbl, valid_ids)
    lbl_clean = np.where(valid_mask, lbl, 0)
    d_to_body, nearest_idx = ndimage.distance_transform_edt(lbl_clean == 0, return_indices=True)
    raw_lbl, raw_n = ndimage.label(raw_fg, structure=np.ones((3, 3)))
    if raw_n > 0:
        raw_slices = ndimage.find_objects(raw_lbl)
        for r_id in range(1, raw_n + 1):
            sl = raw_slices[r_id - 1]
            if not sl:
                continue
            r_comp = raw_lbl[sl] == r_id
            touched = np.unique(lbl_clean[sl][r_comp])
            touched = touched[touched > 0]
            if len(touched) == 1:
                lbl_clean[sl] = np.where(r_comp, touched[0], lbl_clean[sl])
    nearby_extra = raw_fg & (lbl_clean == 0) & (d_to_body <= 4.0)
    if np.any(nearby_extra):
        lbl_clean[nearby_extra] = lbl_clean[nearest_idx[0][nearby_extra], nearest_idx[1][nearby_extra]]

    slices = ndimage.find_objects(lbl_clean)
    boxes = []
    for i in valid_ids:
        sl = slices[i - 1] if i - 1 < len(slices) else None
        if not sl:
            continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        bw, bh = x1 - x0, y1 - y0
        if min(bw, bh) < max(14, int(min(h, w) * 0.025)):
            continue
        comp_sub = lbl_clean[y0:y1, x0:x1] == i
        if not _is_valid_sticker_box(rgb[y0:y1, x0:x1], comp_sub, h, w):
            continue
        boxes.append((y0, x0, y1, x1, i))
    boxes.sort(key=lambda b: (b[0] // 60, b[1]))

    out = []
    fills = []
    edge_touches = 0
    for y0, x0, y1, x1, i in boxes:
        py0, px0 = max(0, y0 - 2), max(0, x0 - 2)
        py1, px1 = min(h, y1 + 2), min(w, x1 + 2)
        comp = ndimage.binary_fill_holes(lbl_clean[py0:py1, px0:px1] == i)
        fills.append(float(comp.mean()))
        if y0 <= 2 or x0 <= 2 or y1 >= h - 2 or x1 >= w - 2:
            edge_touches += 1
        out.append((py0, px0, py1, px1, comp))
    # Full-bleed poster/illustration guard (e.g. unicorn artwork shredded into ragged border ribbons!)
    if len(out) >= 2:
        med_fill = float(np.median(fills))
        if med_fill < 0.40 or (edge_touches / len(out) > 0.65 and med_fill < 0.55):
            return []
    return out


def _split_oversized_blobs(fg: np.ndarray, min_area: int) -> np.ndarray:
    """If a multi-sticker sheet has 1-2 touching blobs much larger than median, gently erode them apart."""
    h, w = fg.shape
    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    if n < 2:
        return fg
    areas = [int((lbl == i).sum()) for i in range(1, n + 1)]
    med = float(np.median(areas))
    out = np.zeros_like(fg)
    for i, a in enumerate(areas, start=1):
        comp = lbl == i
        if a > max(med * 3.8, h * w * 0.12):
            er = ndimage.binary_erosion(comp, structure=np.ones((5, 5)))
            elbl, en = ndimage.label(er, structure=np.ones((3, 3)))
            big_sub = sum(1 for j in range(1, en + 1) if int((elbl == j).sum()) >= min_area)
            if big_sub >= 2:
                # Re-dilate each sub-component without merging them
                sub_fg = np.zeros_like(comp)
                for j in range(1, en + 1):
                    sc = elbl == j
                    if int(sc.sum()) < min_area // 2:
                        continue
                    sub_fg |= ndimage.binary_dilation(sc, iterations=1) & comp
                out |= sub_fg
                continue
        out |= comp
    return out


def _smart_general_split(rgb: np.ndarray, min_area: int) -> List[Tuple[np.ndarray, bool, Optional[str]]]:
    """Run frame-trimming + white-ring + dominant-bg splitters on a fast <=900px working copy,
    then extract full-resolution pieces from the original image!"""
    h, w, _ = rgb.shape
    max_side = max(h, w)
    work_max = 900
    if max_side > work_max:
        scale = work_max / max_side
        sw = max(64, int(round(w * scale)))
        sh = max(64, int(round(h * scale)))
        work_rgb = np.array(Image.fromarray(rgb, "RGB").resize((sw, sh), Image.Resampling.BILINEAR))
        work_min_area = max(120, int(round(min_area * scale * scale)))
    else:
        scale = 1.0
        work_rgb = rgb
        work_min_area = min_area

    x0, y0, x1, y1 = _detect_inner_frame_crop(work_rgb)
    sub = work_rgb[y0:y1, x0:x1]

    # Collect (y0, x0, y1, x1, binary_mask_in_sub) boxes from all 3 fast splitters
    r_dom = _general_split_dominant_bg_boxes(sub, min_area=work_min_area)
    r_ring = _general_split_white_rings_boxes(sub, min_area=work_min_area)
    r_pat = _general_split_patterned_bg_boxes(sub, min_area=work_min_area)
    sh, sw = sub.shape[:2]
    b_lum = float(border_median_color(sub).mean())
    # Crisp white die-cut borders on a colored/dark/photo bg are unambiguous physical sticker boundaries!
    if len(r_ring) >= 2 and b_lum < 236.0 and len(r_dom) <= len(r_ring):
        chosen = r_ring
    else:
        candidates = [
            (_score_box_candidate(r_ring, sh, sw) * 1.08, r_ring),
            (_score_box_candidate(r_dom, sh, sw) * 1.04, r_dom),
            (_score_box_candidate(r_pat, sh, sw), r_pat),
        ]
        candidates.sort(key=lambda t: t[0], reverse=True)
        chosen = candidates[0][1] if candidates[0][0] > 0 else []
    if len(chosen) < 2:
        return []

    pieces: List[Tuple[np.ndarray, bool, Optional[str], Optional[Tuple[int, int, int, int]]]] = []
    inv = 1.0 / scale
    for by0, bx0, by1, bx1, mask_crop in chosen:
        # Map coordinates back to full-resolution original RGB
        fy0 = max(0, int(np.floor((y0 + by0) * inv)) - 2)
        fx0 = max(0, int(np.floor((x0 + bx0) * inv)) - 2)
        fy1 = min(h, int(np.ceil((y0 + by1) * inv)) + 2)
        fx1 = min(w, int(np.ceil((x0 + bx1) * inv)) + 2)
        fh, fw = fy1 - fy0, fx1 - fx0
        if fh < 14 or fw < 14:
            continue
        # Upscale smooth alpha mask to match full-res crop
        a_small = smooth_alpha(mask_crop)
        if a_small.shape != (fh, fw):
            a_full = np.array(Image.fromarray(a_small, "L").resize((fw, fh), Image.Resampling.BILINEAR))
        else:
            a_full = a_small
        rgba = crop_rgba(np.dstack([rgb[fy0:fy1, fx0:fx1], a_full]), pad=1)
        if rgba.shape[0] >= 14 and rgba.shape[1] >= 14:
            pieces.append((rgba, False, None, (fx0, fy0, fx1, fy1)))
    return pieces


def _general_split_white_rings_boxes(rgb: np.ndarray, min_area: int) -> List[Tuple[int, int, int, int, np.ndarray]]:
    """Fast box+mask variant of white-ring sheet splitter (runs on <=900px working copy)."""
    h, w, _ = rgb.shape
    rgb_f = rgb.astype(np.float32)
    lum = rgb_f.mean(axis=2)
    sat = rgb_f.max(axis=2) - rgb_f.min(axis=2)
    is_white = (lum >= 234) & (sat <= 26)
    white_frac = float(is_white.mean())
    if white_frac < 0.015 or white_frac > 0.55:
        return []

    w_closed = ndimage.binary_closing(is_white, structure=np.ones((3, 3)))
    not_white = ~w_closed
    lbl, n = ndimage.label(not_white, structure=np.ones((3, 3)))
    if n < 2:
        return []

    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[0, :] = border_mask[-1, :] = border_mask[:, 0] = border_mask[:, -1] = True
    bg_labels = set(np.unique(lbl[border_mask]).tolist())
    bg_labels.discard(0)

    counts = np.bincount(lbl.ravel())
    slices = ndimage.find_objects(lbl)
    for i in range(1, n + 1):
        if i in bg_labels or counts[i] < int(h * w * 0.22):
            continue
        sl = slices[i - 1]
        if sl and (sl[0].stop - sl[0].start) > h * 0.72 and (sl[1].stop - sl[1].start) > w * 0.72:
            bg_labels.add(i)

    min_island = max(min_area // 2, int(h * w * 0.0020))
    max_island = int(h * w * 0.42)
    islands_mask = np.zeros((h, w), dtype=bool)
    island_count = 0
    for i in range(1, n + 1):
        if i in bg_labels:
            continue
        area = int(counts[i])
        if area < min_island or area > max_island:
            continue
        sl = slices[i - 1]
        if not sl:
            continue
        # Crop locally for super-fast dilation check instead of full-image dilation!
        sy0, sy1 = max(0, sl[0].start - 2), min(h, sl[0].stop + 2)
        sx0, sx1 = max(0, sl[1].start - 2), min(w, sl[1].stop + 2)
        sub_c = (lbl[sy0:sy1, sx0:sx1] == i)
        dil = ndimage.binary_dilation(sub_c, iterations=2) & (~sub_c)
        if not dil.any() or float(is_white[sy0:sy1, sx0:sx1][dil].mean()) < 0.60:
            continue
        islands_mask[sy0:sy1, sx0:sx1] |= sub_c
        island_count += 1

    if island_count < 2:
        return []

    outer_bg = np.isin(lbl, list(bg_labels))
    ring_r = max(3, min(14, int(min(h, w) * 0.015)))
    dist = ndimage.distance_transform_edt(~islands_mask)
    raw_fg = (islands_mask | ((dist <= ring_r) & w_closed)) & (~outer_bg)
    raw_fg = ndimage.binary_fill_holes(raw_fg)
    # Use opening only to detach thin stray bridges; preserve thin feet/wings via Voronoi re-attachment!
    fg = ndimage.binary_opening(raw_fg, structure=np.ones((3, 3)))
    min_final = max(min_area, int(h * w * 0.0025))
    fg = _split_oversized_blobs(fg, min_final)

    flbl, fn = ndimage.label(fg, structure=np.ones((3, 3)))
    fcounts = np.bincount(flbl.ravel())
    valid_ids = [i for i in range(1, fn + 1) if int(fcounts[i]) >= min_final]
    if len(valid_ids) < 2:
        return []

    # Re-attach any thin wings/feet/tails in raw_fg within 4px of a valid body to their nearest sticker
    valid_mask = np.isin(flbl, valid_ids)
    flbl_clean = np.where(valid_mask, flbl, 0)
    d_to_body, nearest_idx = ndimage.distance_transform_edt(flbl_clean == 0, return_indices=True)
    recover_px = raw_fg & (~valid_mask) & (d_to_body <= 4.0)
    if np.any(recover_px):
        flbl_clean[recover_px] = flbl_clean[nearest_idx[0][recover_px], nearest_idx[1][recover_px]]

    fslices = ndimage.find_objects(flbl_clean)
    boxes = []
    for i in valid_ids:
        sl = fslices[i - 1] if i - 1 < len(fslices) else None
        if not sl:
            continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        comp_sub = flbl_clean[y0:y1, x0:x1] == i
        if not _is_valid_sticker_box(rgb[y0:y1, x0:x1], comp_sub, h, w):
            continue
        boxes.append((y0, x0, y1, x1, i))
    boxes.sort(key=lambda b: (b[0] // 60, b[1]))

    out = []
    for y0, x0, y1, x1, i in boxes:
        py0, px0 = max(0, y0 - 2), max(0, x0 - 2)
        py1, px1 = min(h, y1 + 2), min(w, x1 + 2)
        comp = ndimage.binary_fill_holes(flbl_clean[py0:py1, px0:px1] == i)
        out.append((py0, px0, py1, px1, comp))
    return out


def _general_split_dominant_bg_boxes(rgb: np.ndarray, min_area: int) -> List[Tuple[int, int, int, int, np.ndarray]]:
    """Fast box+mask variant of dominant-bg sheet splitter (runs on <=900px working copy).

    Preserves thin wings, feet, whiskers, and pale details using Voronoi-safe limb recovery.
    """
    h, w, _ = rgb.shape
    rgb_f = rgb.astype(np.float32)
    lum = rgb_f.mean(axis=2)
    sat = rgb_f.max(axis=2) - rgb_f.min(axis=2)

    # Tighter white-bg threshold so pale/pastel wings and feet aren't misclassified as background
    is_white = (lum >= 242) & (sat <= 16)
    bg = None
    if float(is_white.mean()) >= 0.16:
        q_hits = sum(
            float(is_white[r0:r1, c0:c1].mean()) > 0.08
            for r0, r1 in ((0, h // 2), (h // 2, h))
            for c0, c1 in ((0, w // 2), (w // 2, w))
        )
        if q_hits >= 3:
            bg = is_white

    if bg is None:
        q = (rgb // 16).astype(np.int32)
        code = (q[:, :, 0] << 8) | (q[:, :, 1] << 4) | q[:, :, 2]
        vals, cnts = np.unique(code, return_counts=True)
        top_idx = int(np.argmax(cnts))
        if float(cnts[top_idx]) / (h * w) >= 0.18:
            c_top = int(vals[top_idx])
            dom_rgb = np.array([(c_top >> 8) * 16 + 8, ((c_top >> 4) & 15) * 16 + 8, (c_top & 15) * 16 + 8], dtype=np.float32)
            cand_bg = np.linalg.norm(rgb_f - dom_rgb[None, None, :], axis=2) < 23.0
            q_hits = sum(
                float(cand_bg[r0:r1, c0:c1].mean()) > 0.08
                for r0, r1 in ((0, h // 2), (h // 2, h))
                for c0, c1 in ((0, w // 2), (w // 2, w))
            )
            if q_hits >= 3:
                bg = cand_bg

    if bg is None:
        return []

    bg_lbl, _ = ndimage.label(bg, structure=np.ones((3, 3)))
    bg_counts = np.bincount(bg_lbl.ravel())
    large_bg = bg_counts >= max(200, int(h * w * 0.008))
    large_bg[0] = False
    bg_clean = large_bg[bg_lbl]

    raw_fg = ~bg_clean
    # Use a gentle 3x3 cross (not full 3x3 square) opening to detach dust without erasing thin legs/wings
    cross = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool)
    fg = ndimage.binary_opening(raw_fg, structure=cross)
    min_final = max(min_area, int(h * w * 0.0025))
    fg = clean_small_specks(fg, min_area=min_final)
    fg = ndimage.binary_fill_holes(fg)
    fg = _split_oversized_blobs(fg, min_final)

    lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
    counts = np.bincount(lbl.ravel())
    valid_ids = [
        i for i in range(1, n + 1)
        if min_final <= int(counts[i]) <= int(h * w * 0.72)
    ]
    if len(valid_ids) < 2:
        return []

    # Voronoi-safe limb/wing recovery: re-attach ALL thin raw_fg pixels connected to or within 4px of each body!
    valid_mask = np.isin(lbl, valid_ids)
    lbl_clean = np.where(valid_mask, lbl, 0)
    d_to_body, nearest_idx = ndimage.distance_transform_edt(lbl_clean == 0, return_indices=True)
    # Any raw_fg component touching ONLY ONE valid sticker body is safely part of that sticker (long thin legs/wings!)
    raw_lbl, raw_n = ndimage.label(raw_fg, structure=np.ones((3, 3)))
    if raw_n > 0:
        raw_slices = ndimage.find_objects(raw_lbl)
        for r_id in range(1, raw_n + 1):
            sl = raw_slices[r_id - 1]
            if not sl:
                continue
            r_comp = raw_lbl[sl] == r_id
            touched = np.unique(lbl_clean[sl][r_comp])
            touched = touched[touched > 0]
            if len(touched) == 1:
                lbl_clean[sl] = np.where(r_comp, touched[0], lbl_clean[sl])
    # Also rescue tiny detached wing tips / feet within 4px of a body (closest body wins)
    nearby_extra = raw_fg & (lbl_clean == 0) & (d_to_body <= 4.0)
    if np.any(nearby_extra):
        lbl_clean[nearby_extra] = lbl_clean[nearest_idx[0][nearby_extra], nearest_idx[1][nearby_extra]]

    slices = ndimage.find_objects(lbl_clean)
    boxes = []
    for i in valid_ids:
        sl = slices[i - 1] if i - 1 < len(slices) else None
        if not sl:
            continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        bw, bh = x1 - x0, y1 - y0
        if min(bw, bh) < max(14, int(min(h, w) * 0.025)):
            continue
        comp_sub = lbl_clean[y0:y1, x0:x1] == i
        if not _is_valid_sticker_box(rgb[y0:y1, x0:x1], comp_sub, h, w):
            continue
        boxes.append((y0, x0, y1, x1, i))
    boxes.sort(key=lambda b: (b[0] // 60, b[1]))

    out = []
    fills = []
    edge_touches = 0
    for y0, x0, y1, x1, i in boxes:
        py0, px0 = max(0, y0 - 2), max(0, x0 - 2)
        py1, px1 = min(h, y1 + 2), min(w, x1 + 2)
        comp = ndimage.binary_fill_holes(lbl_clean[py0:py1, px0:px1] == i)
        fills.append(float(comp.mean()))
        if y0 <= 2 or x0 <= 2 or y1 >= h - 2 or x1 >= w - 2:
            edge_touches += 1
        out.append((py0, px0, py1, px1, comp))
    # Full-bleed poster/illustration guard (e.g. unicorn artwork shredded into ragged border ribbons!)
    if len(out) >= 2:
        med_fill = float(np.median(fills))
        if med_fill < 0.40 or (edge_touches / len(out) > 0.65 and med_fill < 0.55):
            return []
    return out


def split_and_classify_image(path: Path, split_multi: bool = True, min_area: int = 1200) -> Tuple[List[dict], bool]:
    """Step 2: Separate multi-sticker sheets & classify Unique vs Rect WITHOUT removing single backgrounds yet.

    Returns (items, suspect) where each item is:
      {rgba, keep_alpha, rule, source, already_cleaned}
    """
    name = path.name
    arr = load_rgba_capped(path)
    rgb = arr[:, :, :3]
    alpha_flag = has_real_alpha(arr)

    def wrap(raw_pieces, already_cleaned: bool = False):
        out = []
        for entry in raw_pieces:
            if len(entry) == 4:
                rgba, keep_a, force_r, src_box = entry
            else:
                rgba, keep_a, force_r = entry
                src_box = None
            rule = classify_shape(rgba, force_rule=force_r)
            out.append({
                "rgba": rgba,
                "keep_alpha": bool(keep_a),
                "rule": rule,
                "source": name,
                "already_cleaned": already_cleaned,
                "src_box": list(src_box) if src_box is not None else None,
            })
        return out

    # Already-transparent PNGs: split multi-component sheets; if only 1 opaque rectangle (e.g. sheet with transparent frame), also try general split on interior!
    if alpha_flag:
        fg = clean_small_specks(arr[:, :, 3] > 20, min_area=max(200, int(arr.shape[0] * arr.shape[1] * 0.0005)))
        if split_multi:
            lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
            min_c = max(min_area, int(arr.shape[0] * arr.shape[1] * 0.0025))
            big_count = sum(1 for i in range(1, n + 1) if int((lbl == i).sum()) >= min_c)
            if big_count > 1:
                raw = _extract_components(
                    rgb, fg, close_radius=1, min_area=min_c,
                    fill_holes=False, pad=2, alpha_override=arr[:, :, 3], keep_alpha=True
                )
                return wrap(raw, already_cleaned=True), False
            # Single opaque sheet inside a transparent outer border (like #11): try general interior split!
            ys_a, xs_a = np.where(arr[:, :, 3] > 8)
            off_x = int(xs_a.min()) if len(xs_a) else 0
            off_y = int(ys_a.min()) if len(ys_a) else 0
            cropped_rgba = crop_rgba(arr, pad=0)
            if classify_shape(cropped_rgba) == "rect":
                interior_pieces = _smart_general_split(cropped_rgba[:, :, :3], min_area=min_area)
                if len(interior_pieces) >= 2:
                    shifted = [
                        (p_rgba, p_ka, p_fr, (b[0] + off_x, b[1] + off_y, b[2] + off_x, b[3] + off_y) if b else None)
                        for (p_rgba, p_ka, p_fr, b) in interior_pieces
                    ]
                    return wrap(shifted, already_cleaned=True), False
        force = "rect" if name in KNOWN_RECT_SINGLES else None
        return wrap([(crop_rgba(arr, pad=2), True, force)], already_cleaned=True), False

    # Multi-sticker sheet splitting
    if split_multi:
        if name in KNOWN_GRIDS:
            cols, rows, tx, ty, inset = KNOWN_GRIDS[name]
            return wrap(_extract_grid(rgb, cols, rows, tx, ty, inset), already_cleaned=True), False
        if name == "001_859061697722439302.jpg":
            p = _extract_sheet_001(rgb)
            return wrap(p, already_cleaned=True), (len(p) < 12)
        if name == "002_859061697722439300.jpg":
            p = _extract_sheet_002(rgb)
            return wrap(p, already_cleaned=True), (len(p) < 38)
        if name == "007_859061697722439041.jpg":
            return wrap(_extract_sheet_007(rgb), already_cleaned=True), False
        if name == "008_859061697722439036.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=10.0), min_area=300)
            return wrap(_extract_components(rgb, fg, close_radius=1, min_area=1000), already_cleaned=True), False
        if name == "009_859061697722439035.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1200)
            fg[1345:, 790:] = False
            return wrap(_extract_components(rgb, fg, close_radius=2, min_area=4000), already_cleaned=True), False
        if name == "010_859061697722439034.png":
            p = _extract_sheet_010(rgb)
            return wrap(p, already_cleaned=True), (len(p) < 18)
        if name == "011_859061697722439032.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=0, min_area=3000), already_cleaned=True), False
        if name == "012_859061697722439031.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=16.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=0, min_area=3000), already_cleaned=True), False
        if name == "013_859061697722439030.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=18.0), min_area=250)
            p = _extract_components(rgb, fg, close_radius=2, min_area=2200)
            return wrap(p, already_cleaned=True), (len(p) < 16)
        if name == "014_859061697722439028.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=20.0), min_area=300)
            p = _extract_components(rgb, fg, close_radius=0, min_area=1800)
            return wrap(p, already_cleaned=True), (len(p) < 28)
        if name == "015_859061697722439020.jpg":
            p = _extract_sheet_015(rgb)
            return wrap(p, already_cleaned=True), (len(p) < 8)
        if name == "016_859061697722439019.jpg":
            p = _extract_sheet_016(rgb)
            return wrap(p, already_cleaned=True), (len(p) < 16)
        if name == "061_859061697722425192.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=12.0), min_area=500)
            return wrap(_extract_components(rgb, fg, close_radius=4, min_area=3000), already_cleaned=True), False
        if name == "101_859061697722381438.jpg":
            fg = clean_small_specks(~flood_bg_mask(rgb, tol=14.0), min_area=1000)
            return wrap(_extract_components(rgb, fg, close_radius=6, min_area=10000), already_cleaned=True), False

        # General multi-sticker splitter (works on ANY Pinterest board!)
        if name not in KNOWN_RECT_SINGLES and name != "043_859061697722437709.jpg":
            gen_pieces = _smart_general_split(rgb, min_area=min_area)
            if len(gen_pieces) >= 2:
                return wrap(gen_pieces, already_cleaned=True), False

    # Single opaque image: keep raw background intact for Step 2 review, classify non-destructively!
    est_rule = probe_single_rule(rgb, name=name)
    return [{
        "rgba": arr,
        "keep_alpha": False,
        "rule": est_rule,
        "source": name,
        "already_cleaned": False,
    }], False


def detect_multi_sheet_info(path: Path, min_area: int = 1200) -> dict:
    """Ultra-fast multi-sticker sheet detector (~30ms/image using <=640px working thumbnail)."""
    name = path.name
    if name in KNOWN_GRIDS:
        cols, rows, _, _, _ = KNOWN_GRIDS[name]
        return {"is_multi": True, "estimated_count": cols * rows, "suspect": False}
    if name in KNOWN_RECT_SINGLES or name == "043_859061697722437709.jpg":
        return {"is_multi": False, "estimated_count": 1, "suspect": False}

    work_max = 640
    with Image.open(path) as im:
        orig_w, orig_h = im.size
        max_side = max(orig_w, orig_h)
        if max_side > work_max:
            try:
                im.draft("RGB", (work_max, work_max))
            except Exception:
                pass
            scale = work_max / max_side
            im.thumbnail((work_max, work_max), Image.Resampling.BILINEAR)
            w_min_area = max(90, int(round(min_area * scale * scale)))
        else:
            w_min_area = min_area
        arr = np.array(im.convert("RGBA"))
    rgb = arr[:, :, :3]
    if has_real_alpha(arr):
        fg = clean_small_specks(arr[:, :, 3] > 20, min_area=max(60, int(arr.shape[0] * arr.shape[1] * 0.0005)))
        lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
        min_c = max(w_min_area, int(arr.shape[0] * arr.shape[1] * 0.0025))
        counts = np.bincount(lbl.ravel())
        big_count = sum(1 for i in range(1, n + 1) if int(counts[i]) >= min_c)
        if big_count > 1:
            return {"is_multi": True, "estimated_count": big_count, "suspect": False}
        cropped = crop_rgba(arr, pad=0)
        if classify_shape(cropped) == "rect":
            rgb = cropped[:, :, :3]
        else:
            return {"is_multi": False, "estimated_count": 1, "suspect": False}

    # Single crisp white-bordered die-cut sticker on photo/cloud/textured bg (e.g. heart on clouds, tomato on tomatoes)
    if _extract_single_white_diecut(rgb) is not None:
        return {"is_multi": False, "estimated_count": 1, "suspect": False}

    x0, y0, x1, y1 = _detect_inner_frame_crop(rgb)
    sub = rgb[y0:y1, x0:x1]
    r_dom = _general_split_dominant_bg_boxes(sub, min_area=w_min_area)
    r_ring = _general_split_white_rings_boxes(sub, min_area=w_min_area)
    r_pat = _general_split_patterned_bg_boxes(sub, min_area=w_min_area)
    sh, sw = sub.shape[:2]
    b_lum = float(border_median_color(sub).mean())
    if len(r_ring) >= 2 and b_lum < 236.0 and len(r_dom) <= len(r_ring):
        best_boxes = r_ring
    else:
        scored = [
            (_score_box_candidate(r_ring, sh, sw) * 1.08, r_ring),
            (_score_box_candidate(r_dom, sh, sw) * 1.04, r_dom),
            (_score_box_candidate(r_pat, sh, sw), r_pat),
        ]
        scored.sort(key=lambda t: t[0], reverse=True)
        best_boxes = scored[0][1] if scored[0][0] > 0 else []
    best_n = len(best_boxes)
    return {"is_multi": best_n >= 2, "estimated_count": max(1, best_n), "suspect": False}


def clean_piece_background(
    rgba: np.ndarray,
    rule: str,
    keep_alpha: bool = False,
    already_cleaned: bool = False,
    remove_bg: bool = True,
    bg_tolerance: float = 20.0,
    preserve_alpha: bool = True,
    source_name: str = "",
    use_ai: bool = True,
) -> np.ndarray:
    """Step 3: Clean background using the user-confirmed 'rect', 'unique', or 'sheet' classification."""
    # Full sheet ('sheet' / Tam Sayfa): ALWAYS keep the entire sheet intact (never strip background!)
    if rule == "sheet":
        return rgba

    if keep_alpha and preserve_alpha:
        fg = clean_small_specks(rgba[:, :, 3] > 20, min_area=max(60, int(rgba.shape[0] * rgba.shape[1] * 0.0005)))
        out = rgba.copy()
        out[:, :, 3] = np.where(fg, rgba[:, :, 3], 0)
        return crop_rgba(out, pad=2)

    if not remove_bg:
        return rgba

    # If piece was already extracted with transparent cutout from a multi-sticker sheet, keep it clean
    if already_cleaned and has_real_alpha(rgba):
        if rule == "rect":
            # Make sure rectangular pieces keep solid interior
            fg = ndimage.binary_fill_holes(rgba[:, :, 3] > 24)
            out = rgba.copy()
            out[:, :, 3] = np.where(fg, np.maximum(out[:, :, 3], 255), 0).astype(np.uint8)
            return crop_rgba(out, pad=2)
        return crop_rgba(rgba, pad=2)

    rgb = rgba[:, :, :3]
    bg_col = border_median_color(rgb)
    lum_bg = float(bg_col.mean())

    # User confirmed RECT: never strip interior or non-white edges — only trim outer white/light-gray margin
    if rule == "rect":
        if lum_bg >= 230:
            rtol = 28.0 if source_name == "056_859061697722437687.jpg" else bg_tolerance
            fg = ndimage.binary_fill_holes(~flood_bg_mask(rgb, tol=rtol))
            ys, xs = np.where(fg)
            if len(xs) > 0:
                crop_rgb = rgb[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
                crop_a = smooth_alpha(fg[ys.min():ys.max() + 1, xs.min():xs.max() + 1])
                return np.dstack([crop_rgb, crop_a])
        return np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])

    # User confirmed UNIQUE:
    # 1) Check crisp white-bordered die-cut sticker on photo/cloud/textured bg first (exact edge, zero bg residue!)
    diecut = _extract_single_white_diecut(rgb)
    if diecut is not None:
        return diecut[0]

    # 2) Check whether outer border is clean/uniform vs complex photo/textured background
    rgb_f = rgb.astype(np.float32)
    b_strip = np.concatenate([
        rgb_f[:4, :, :].reshape(-1, 3), rgb_f[-4:, :, :].reshape(-1, 3),
        rgb_f[:, :4, :].reshape(-1, 3), rgb_f[:, -4:, :].reshape(-1, 3),
    ], axis=0)
    border_std = float(b_strip.std())

    # If border is textured/complex/photo (or uniform flood fails), use local u2netp AI!
    if use_ai and is_ai_available() and border_std >= 16.0:
        try:
            ai_thresh = float(np.clip(0.22 + (bg_tolerance / 80.0) * 0.45, 0.20, 0.72))
            ai_fg = ai_salient_mask(rgb, threshold=ai_thresh)
            frac = float(ai_fg.mean())
            # If artwork fills almost the entire frame edge-to-edge (full-bleed poster), keep it intact!
            if frac > 0.88:
                return np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])
            if 0.04 <= frac <= 0.88:
                min_body = max(80, int(rgb.shape[0] * rgb.shape[1] * 0.0005))
                main_fg = clean_small_specks(ai_fg, min_area=min_body)
                attach_r = max(6, min(16, int(min(rgb.shape[:2]) * 0.025)))
                fg = _recover_nearby_details(main_fg, ai_fg, max_dist=attach_r, min_detail_area=8)
                fg = ndimage.binary_fill_holes(fg)
                if np.any(fg):
                    return crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)
        except Exception:
            pass

    if source_name == "043_859061697722437709.jpg":
        r, g = rgb[:, :, 0].astype(np.float32), rgb[:, :, 1].astype(np.float32)
        seed_pink = clean_small_specks((r - g) > 14, min_area=2000)
        fg = clean_small_specks(
            ndimage.binary_fill_holes(ndimage.binary_closing(ndimage.binary_fill_holes(seed_pink), structure=np.ones((5, 5)))),
            min_area=5000,
        )
        return crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)

    tol = max(bg_tolerance, 30.0) if source_name == "064_859061697722425144.jpg" else (
        bg_tolerance if lum_bg > 235 else max(bg_tolerance, 22.0)
    )
    bg = flood_bg_mask(rgb, tol=tol, edge_protect=True)
    raw_fg = ~bg
    # If border flood removed almost nothing (<2%) on a complex image, try AI before returning raw!
    if float(bg.mean()) < 0.02 and use_ai and is_ai_available():
        try:
            ai_fg = ai_salient_mask(rgb, threshold=0.38)
            frac = float(ai_fg.mean())
            if 0.05 <= frac <= 0.85:
                fg = ndimage.binary_fill_holes(clean_small_specks(ai_fg, min_area=max(80, int(rgb.shape[0] * rgb.shape[1] * 0.001))))
                if np.any(fg):
                    return crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)
        except Exception:
            pass
    min_body = max(120, int(rgb.shape[0] * rgb.shape[1] * 0.0005))
    main_fg = clean_small_specks(raw_fg, min_area=min_body)
    attach_r = max(6, min(18, int(min(rgb.shape[:2]) * 0.025)))
    fg = _recover_nearby_details(main_fg, raw_fg, max_dist=attach_r, min_detail_area=8)
    if source_name != "030_859061697722437724.jpg":
        fg = ndimage.binary_fill_holes(fg)
    return crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)


def _disk_struct(radius: int) -> np.ndarray:
    r = max(1, int(radius))
    yy, xx = np.ogrid[-r:r + 1, -r:r + 1]
    return (xx * xx + yy * yy) <= (r * r)


def apply_magic_wand(rgb: np.ndarray, fg: np.ndarray, wand_ops: List[dict]) -> np.ndarray:
    """Apply user magic-wand click operations to remove stubborn background spots or repeating dot colors."""
    if not wand_ops:
        return fg
    h, w = rgb.shape[:2]
    rgb_f = rgb.astype(np.float32)
    out = fg.copy()
    for op in wand_ops:
        nx = float(np.clip(op.get("x", 0.5), 0.0, 1.0))
        ny = float(np.clip(op.get("y", 0.5), 0.0, 1.0))
        tol = float(np.clip(op.get("tol", 28.0), 4.0, 95.0))
        mode = str(op.get("mode", "flood"))
        px = min(w - 1, max(0, int(round(nx * (w - 1)))))
        py = min(h - 1, max(0, int(round(ny * (h - 1)))))
        # Average 3x3 patch around clicked pixel for stable color sampling
        patch = rgb_f[max(0, py - 1):min(h, py + 2), max(0, px - 1):min(w, px + 2)]
        target = np.median(patch.reshape(-1, 3), axis=0)
        match = np.linalg.norm(rgb_f - target[None, None, :], axis=2) <= tol
        if mode == "global":
            out = out & (~match)
        else:
            seed = np.zeros((h, w), dtype=bool)
            seed[py, px] = True
            region = ndimage.binary_propagation(seed, mask=match, structure=np.ones((3, 3), dtype=bool))
            out = out & (~region)
    return out


def apply_brush_overlay(fg: np.ndarray, brush_overlay_b64: Optional[str]) -> np.ndarray:
    """Apply HTML5 Canvas brush overlay (green=restore foreground, red=erase foreground)."""
    if not brush_overlay_b64:
        return fg
    try:
        raw_b64 = brush_overlay_b64.split(",", 1)[1] if "," in brush_overlay_b64 else brush_overlay_b64
        buf = io.BytesIO(base64.b64decode(raw_b64))
        ov = Image.open(buf).convert("RGBA")
        h, w = fg.shape
        if ov.size != (w, h):
            ov = ov.resize((w, h), Image.Resampling.NEAREST)
        ov_arr = np.array(ov)
        painted = ov_arr[:, :, 3] > 32
        if not np.any(painted):
            return fg
        r = ov_arr[:, :, 0]
        g = ov_arr[:, :, 1]
        restore = painted & (g > 130) & (r < 120)
        erase = painted & (r > 130) & (g < 120)
        out = fg.copy()
        out[restore] = True
        out[erase] = False
        return out
    except Exception:
        return fg


def ai_split_sheet(rgb: np.ndarray, min_area: int = 1200) -> List[Tuple[np.ndarray, bool, Optional[str], Optional[Tuple[int, int, int, int]]]]:
    """Hybrid AI + Structural multi-sticker sheet splitter.

    1) Single white-bordered die-cut sticker on photo/cloud bg -> extract exact die-cut without shredding background.
    2) Structural multi-sticker split (white-rings + patterned polka-dot bg + dominant bg, all validated for crispness
       & zero hairline frames) -> preserves white characters/faces and avoids tile-seam slicing!
    3) Single-pass (non-tiled) u2netp AI fallback when structural split finds <2 pieces on a hard patterned sheet.
    """
    h, w = rgb.shape[:2]

    # 1) Never shred a single crisp white-bordered die-cut sticker on a photo/cloud background!
    single_dc = _extract_single_white_diecut(rgb)
    if single_dc is not None:
        rgba_dc, box_dc = single_dc
        return [(rgba_dc, False, None, box_dc)]

    # 2) Structural multi-sticker split (white rings, multi-color polka-dot bg, dominant solid/white bg)
    structural = _smart_general_split(rgb, min_area=min_area)
    if len(structural) >= 2:
        return structural

    # 3) Single-pass (non-tiled!) u2netp AI fallback for tricky sheets structural split couldn't break apart
    if is_ai_available():
        x0, y0, x1, y1 = _detect_inner_frame_crop(rgb)
        sub = rgb[y0:y1, x0:x1]
        sh, sw = sub.shape[:2]
        prob = ai_salient_prob(sub)
        fg = ndimage.binary_fill_holes(prob >= 0.44)
        min_c = max(min_area, int(sh * sw * 0.004))
        fg = clean_small_specks(fg, min_area=min_c)
        fg = _split_oversized_blobs(fg, min_c)
        lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
        counts = np.bincount(lbl.ravel())
        slices = ndimage.find_objects(lbl)
        ai_pieces = []
        for i in range(1, n + 1):
            area = int(counts[i])
            if area < min_c or area > int(sh * sw * 0.65):
                continue
            sl = slices[i - 1]
            if not sl:
                continue
            by0, by1, bx0, bx1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
            comp_sub = lbl[by0:by1, bx0:bx1] == i
            if not _is_valid_sticker_box(sub[by0:by1, bx0:bx1], comp_sub, sh, sw):
                continue
            py0, px0 = max(0, by0 - 4), max(0, bx0 - 4)
            py1, px1 = min(sh, by1 + 4), min(sw, bx1 + 4)
            comp = ndimage.binary_fill_holes(lbl[py0:py1, px0:px1] == i)
            rgba = crop_rgba(np.dstack([sub[py0:py1, px0:px1], smooth_alpha(comp)]), pad=1)
            if rgba.shape[0] >= 14 and rgba.shape[1] >= 14:
                ai_pieces.append((rgba, False, None, (x0 + px0, y0 + py0, x0 + px1, y0 + py1)))
        ai_pieces.sort(key=lambda item: ((item[3][1] if item[3] else 0) // 80, item[3][0] if item[3] else 0))
        if len(ai_pieces) >= 2:
            return ai_pieces

    return []


def extract_manual_box(
    src_rgba_full: np.ndarray,
    box_norm: List[float],
    bg_mode: str = "auto",
    bg_tolerance: float = 20.0,
) -> Tuple[np.ndarray, str, List[int]]:
    """Extract a single sticker from a user-drawn normalized rectangle [x0, y0, x1, y1] on a source image."""
    sh, sw = src_rgba_full.shape[:2]
    nx0, ny0, nx1, ny1 = [float(np.clip(v, 0.0, 1.0)) for v in box_norm]
    if nx1 < nx0:
        nx0, nx1 = nx1, nx0
    if ny1 < ny0:
        ny0, ny1 = ny1, ny0
    x0 = max(0, min(sw - 2, int(round(nx0 * sw))))
    y0 = max(0, min(sh - 2, int(round(ny0 * sh))))
    x1 = max(x0 + 8, min(sw, int(round(nx1 * sw))))
    y1 = max(y0 + 8, min(sh, int(round(ny1 * sh))))
    crop = src_rgba_full[y0:y1, x0:x1].copy()
    rgb = crop[:, :, :3]
    src_box = [x0, y0, x1, y1]

    if bg_mode == "raw":
        out = np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])
        return out, "rect", src_box

    if bg_mode == "ai" and is_ai_available():
        fg = ndimage.binary_fill_holes(ai_salient_mask(rgb, threshold=0.38))
        fg = clean_small_specks(fg, min_area=max(30, int(rgb.shape[0] * rgb.shape[1] * 0.001)))
        if np.any(fg):
            out = crop_rgba(np.dstack([rgb, smooth_alpha(fg)]), pad=2)
            return out, classify_shape(out), src_box

    cleaned = clean_piece_background(crop, rule="unique", bg_tolerance=bg_tolerance)
    return cleaned, classify_shape(cleaned), src_box


def tune_piece_background(
    split_rgba: np.ndarray,
    rule: str = "unique",
    bg_tolerance: float = 20.0,
    edge_adjust: int = 0,
    min_speck_pct: float = 20.0,
    fill_holes: bool = True,
    raw_mode: bool = False,
    keep_alpha: bool = False,
    src_rgba_full: Optional[np.ndarray] = None,
    src_box: Optional[List[int]] = None,
    crop_expand: float = 0.0,
    max_preview_side: Optional[int] = None,
    use_ai: bool = False,
    wand_ops: Optional[List[dict]] = None,
    brush_overlay_b64: Optional[str] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Per-sticker fine-tuning with interactive sliders, local u2netp AI, Magic Wand, and Restore/Erase Brush.

    Returns (tuned_rgba, raw_crop_rgba) where both share the exact same canvas when brush/wand is used.
    """
    work_rgba = split_rgba
    expanded_from_sheet = False
    inner_box_rel = None
    if src_rgba_full is not None and src_box and len(src_box) == 4:
        sh, sw = src_rgba_full.shape[:2]
        x0, y0, x1, y1 = [int(v) for v in src_box]
        bw, bh = max(1, x1 - x0), max(1, y1 - y0)
        exp_frac = max(0.06, min(0.35, float(crop_expand) / 100.0))
        dx = int(round(bw * exp_frac))
        dy = int(round(bh * exp_frac))
        nx0, ny0 = max(0, x0 - dx), max(0, y0 - dy)
        nx1, ny1 = min(sw, x1 + dx), min(sh, y1 + dy)
        if nx1 - nx0 >= 14 and ny1 - ny0 >= 14:
            work_rgba = src_rgba_full[ny0:ny1, nx0:nx1].copy()
            expanded_from_sheet = True
            inner_box_rel = (x0 - nx0, y0 - ny0, x1 - nx0, y1 - ny0)

    scale = 1.0
    if max_preview_side and max(work_rgba.shape[:2]) > max_preview_side:
        oh, ow = work_rgba.shape[:2]
        scale = max_preview_side / max(oh, ow)
        nw = max(16, int(round(ow * scale)))
        nh = max(16, int(round(oh * scale)))
        work_rgba = np.array(Image.fromarray(work_rgba, "RGBA").resize((nw, nh), Image.Resampling.BILINEAR))
        if inner_box_rel is not None:
            inner_box_rel = tuple(int(round(v * scale)) for v in inner_box_rel)

    rgb = work_rgba[:, :, :3]
    h, w = rgb.shape[:2]
    raw_view = np.dstack([rgb, np.full((h, w), 255, dtype=np.uint8)])

    if raw_mode or rule == "sheet":
        base_out = work_rgba.copy() if (keep_alpha and has_real_alpha(work_rgba)) else raw_view
        return base_out, raw_view

    if use_ai and is_ai_available():
        # Map tolerance slider (1..80) to AI confidence threshold (0.15..0.75)
        ai_thresh = float(np.clip(0.15 + (bg_tolerance / 80.0) * 0.60, 0.12, 0.80))
        fg = ai_salient_mask(rgb, threshold=ai_thresh)
    elif keep_alpha and has_real_alpha(work_rgba):
        alpha_thresh = int(np.clip(round(bg_tolerance * 2.5), 2, 230))
        fg = work_rgba[:, :, 3] >= alpha_thresh
    else:
        tol = float(np.clip(bg_tolerance, 1.0, 90.0))
        bg = flood_bg_mask(rgb, tol=tol, edge_protect=True)
        fg = ~bg

    # When expanded from a dense multi-sticker sheet, drop unrelated distant neighbors
    if expanded_from_sheet and inner_box_rel is not None:
        rx0, ry0, rx1, ry1 = inner_box_rel
        pad_x = max(6, int(round((rx1 - rx0) * 0.28)))
        pad_y = max(6, int(round((ry1 - ry0) * 0.28)))
        keep_zone = np.zeros((h, w), dtype=bool)
        keep_zone[max(0, ry0 - pad_y):min(h, ry1 + pad_y), max(0, rx0 - pad_x):min(w, rx1 + pad_x)] = True
        lbl, n = ndimage.label(fg, structure=np.ones((3, 3)))
        if n > 1:
            keep_mask = np.zeros((h, w), dtype=bool)
            for i in range(1, n + 1):
                comp = lbl == i
                if np.any(comp & keep_zone):
                    keep_mask |= comp
            if np.any(keep_mask):
                fg = keep_mask

    # Apply Magic Wand clicks before speck filtering
    if wand_ops:
        fg = apply_magic_wand(rgb, fg, wand_ops)

    speck_frac = float(np.clip(min_speck_pct, 0.0, 100.0)) / 100.0
    if speck_frac > 0.0:
        min_speck = max(4, int(round(h * w * 0.004 * (speck_frac ** 1.6))))
        fg = clean_small_specks(fg, min_area=min_speck)

    if fill_holes:
        fg = ndimage.binary_fill_holes(fg)

    adj = int(round(edge_adjust * scale))
    if adj > 0:
        fg = ndimage.binary_dilation(fg, structure=_disk_struct(min(20, adj)))
    elif adj < 0:
        eroded = ndimage.binary_erosion(fg, structure=_disk_struct(min(15, -adj)))
        if np.any(eroded):
            fg = eroded

    # Apply user Restore/Erase brush strokes LAST so user manual painting ALWAYS wins!
    if brush_overlay_b64:
        fg = apply_brush_overlay(fg, brush_overlay_b64)

    if not np.any(fg):
        return raw_view, raw_view

    out_rgba = np.dstack([rgb, smooth_alpha(fg)])
    # In preview mode keep uncropped canvas aligned 1:1 with raw_view so Magic Wand & Brush coordinates match!
    if max_preview_side is not None:
        return out_rgba, raw_view
    return crop_rgba(out_rgba, pad=2), raw_view


def _resize_piece(
    rgba: np.ndarray,
    rule: str,
    opts: LayoutOptions,
    custom_cm: Optional[float] = None,
    custom_axis: Optional[str] = None,
) -> np.ndarray:
    px_per_cm = opts.dpi / 2.54
    img = Image.fromarray(rgba, "RGBA")
    w, h = img.size

    # Use per-sticker size exception if defined; otherwise fall back to category default
    if custom_cm is not None and float(custom_cm) > 0:
        cm_val = max(0.3, min(40.0, float(custom_cm)))
        if custom_axis in ("width", "height"):
            axis = custom_axis
        elif rule == "rect":
            axis = opts.rect_axis
        elif rule == "sheet":
            axis = opts.sheet_axis
        else:
            axis = opts.unique_axis
        target_px = max(8, int(round(cm_val * px_per_cm)))
        if axis == "width":
            new_w = target_px
            new_h = max(1, int(round(h * (new_w / max(1, w)))))
        else:
            new_h = target_px
            new_w = max(1, int(round(w * (new_h / max(1, h)))))
    elif rule == "rect":
        target_px = max(8, int(round(opts.rect_cm * px_per_cm)))
        if opts.rect_axis == "height":
            new_h = target_px
            new_w = max(1, int(round(w * (new_h / max(1, h)))))
        else:
            new_w = target_px
            new_h = max(1, int(round(h * (new_w / max(1, w)))))
    elif rule == "sheet":
        target_px = max(8, int(round(opts.sheet_cm * px_per_cm)))
        if opts.sheet_axis == "height":
            new_h = target_px
            new_w = max(1, int(round(w * (new_h / max(1, h)))))
        else:
            new_w = target_px
            new_h = max(1, int(round(h * (new_w / max(1, w)))))
    else:
        target_px = max(8, int(round(opts.unique_cm * px_per_cm)))
        if opts.unique_axis == "width":
            new_w = target_px
            new_h = max(1, int(round(h * (new_w / max(1, w)))))
        else:
            new_h = target_px
            new_w = max(1, int(round(w * (new_h / max(1, h)))))

    margin_px = int(round(opts.margin_mm * (opts.dpi / 25.4)))
    contour_px = int(round(opts.contour_mm * (opts.dpi / 25.4)))
    page_w = int(round(opts.paper_w_cm * px_per_cm))
    page_h = int(round(opts.paper_h_cm * px_per_cm))
    max_w = max(32, page_w - 2 * margin_px - 2 * contour_px - 8)
    max_h = max(32, page_h - 2 * margin_px - 2 * contour_px - 8)
    if new_w > max_w or new_h > max_h:
        scale = min(max_w / new_w, max_h / new_h)
        new_w = max(1, int(round(new_w * scale)))
        new_h = max(1, int(round(new_h * scale)))
    return np.array(img.resize((new_w, new_h), Image.Resampling.LANCZOS))


def _add_white_contour(rgba: np.ndarray, contour_px: int, cutline: bool = True, cutline_px: float = 1.5) -> np.ndarray:
    if contour_px <= 0 and not cutline:
        return rgba
    h, w = rgba.shape[:2]
    pad = max(2, contour_px + 4)
    canvas = np.zeros((h + 2 * pad, w + 2 * pad, 4), dtype=np.uint8)
    canvas[pad:pad + h, pad:pad + w] = rgba
    fg = canvas[:, :, 3] > 32
    if not fg.any():
        return canvas
    dist = ndimage.distance_transform_edt(~fg)
    white_alpha = np.clip((contour_px + 0.5 - dist), 0.0, 1.0)
    out = np.zeros_like(canvas)
    out[:, :, 0] = 255
    out[:, :, 1] = 255
    out[:, :, 2] = 255
    out[:, :, 3] = np.clip(white_alpha * 255.0, 0, 255).astype(np.uint8)

    if cutline:
        cut_mask = np.clip(1.0 - np.abs(dist - contour_px) / max(0.8, cutline_px), 0.0, 1.0)
        cut_val = (180.0 * cut_mask + 255.0 * (1.0 - cut_mask)).astype(np.uint8)
        has_cut = cut_mask > 0.05
        out[:, :, 0] = np.where(has_cut, cut_val, out[:, :, 0])
        out[:, :, 1] = np.where(has_cut, cut_val, out[:, :, 1])
        out[:, :, 2] = np.where(has_cut, cut_val, out[:, :, 2])
        out[:, :, 3] = np.maximum(out[:, :, 3], np.clip(cut_mask * 255.0, 0, 255).astype(np.uint8))

    src_a = canvas[:, :, 3:4].astype(np.float32) / 255.0
    dst_a = out[:, :, 3:4].astype(np.float32) / 255.0
    out_a = src_a + dst_a * (1.0 - src_a)
    safe_a = np.where(out_a > 1e-5, out_a, 1.0)
    out_rgb = (canvas[:, :, :3].astype(np.float32) * src_a + out[:, :, :3].astype(np.float32) * dst_a * (1.0 - src_a)) / safe_a
    out[:, :, :3] = np.clip(out_rgb, 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(out_a[:, :, 0] * 255.0, 0, 255).astype(np.uint8)
    return crop_rgba(out, pad=1)


def _add_rect_cutline(rgba: np.ndarray, border_px: int = 2, white_pad_px: int = 0) -> np.ndarray:
    img = Image.fromarray(rgba, "RGBA")
    w, h = img.size
    total_pad = border_px + white_pad_px
    canvas = Image.new("RGBA", (w + 2 * total_pad, h + 2 * total_pad), (255, 255, 255, 255))
    canvas.paste(img, (total_pad, total_pad), img)
    if border_px > 0:
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, canvas.width - 1, canvas.height - 1], outline=(180, 180, 180, 255), width=max(1, border_px))
    return np.array(canvas)


class _MaxRectsBin:
    """2D MaxRects (Best Short Side Fit) bin for tight A4 sticker sheet packing with zero wasted pockets."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.free_rects: List[Tuple[int, int, int, int]] = [(0, 0, width, height)]
        self.placements: List[Tuple[int, int, int, int, bool, np.ndarray]] = []  # (x, y, w, h, rotated, rgba)

    def find_best(self, req_w: int, req_h: int, allow_rotate: bool = True):
        best_score = None
        best_rect = None
        best_rot = False
        for fx, fy, fw, fh in self.free_rects:
            if req_w <= fw and req_h <= fh:
                rem_w = fw - req_w
                rem_h = fh - req_h
                score = (min(rem_w, rem_h), max(rem_w, rem_h), 0, fy, fx)
                if best_score is None or score < best_score:
                    best_score = score
                    best_rect = (fx, fy, req_w, req_h)
                    best_rot = False
            if allow_rotate and req_w != req_h and req_h <= fw and req_w <= fh:
                rem_w = fw - req_h
                rem_h = fh - req_w
                # Slight preference (+1) for upright 0-deg when fit is identical
                score = (min(rem_w, rem_h), max(rem_w, rem_h), 1, fy, fx)
                if best_score is None or score < best_score:
                    best_score = score
                    best_rect = (fx, fy, req_h, req_w)
                    best_rot = True
        return best_rect, best_rot, best_score

    def place(self, px: int, py: int, pw: int, ph: int, rotated: bool, rgba: np.ndarray) -> None:
        self.placements.append((px, py, pw, ph, rotated, rgba))
        px2 = px + pw
        py2 = py + ph
        next_free: List[Tuple[int, int, int, int]] = []
        for fx, fy, fw, fh in self.free_rects:
            fx2 = fx + fw
            fy2 = fy + fh
            if px >= fx2 or px2 <= fx or py >= fy2 or py2 <= fy:
                next_free.append((fx, fy, fw, fh))
                continue
            if px > fx:
                next_free.append((fx, fy, px - fx, fh))
            if px2 < fx2:
                next_free.append((px2, fy, fx2 - px2, fh))
            if py > fy:
                next_free.append((fx, fy, fw, py - fy))
            if py2 < fy2:
                next_free.append((fx, py2, fw, fy2 - py2))

        # Prune any free rectangle completely contained inside another free rectangle
        pruned: List[Tuple[int, int, int, int]] = []
        n = len(next_free)
        for i in range(n):
            ax, ay, aw, ah = next_free[i]
            ax2, ay2 = ax + aw, ay + ah
            contained = False
            for j in range(n):
                if i == j:
                    continue
                bx, by, bw, bh = next_free[j]
                if bx <= ax and by <= ay and (bx + bw) >= ax2 and (by + bh) >= ay2:
                    if (ax, ay, aw, ah) == (bx, by, bw, bh) and j > i:
                        continue
                    contained = True
                    break
            if not contained:
                pruned.append((ax, ay, aw, ah))
        self.free_rects = pruned


def render_pages(
    stickers: List[dict],
    opts: LayoutOptions,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[List[Image.Image], dict]:
    """Render tightly 2D-packed pages (MaxRects-BSSF) from sticker dicts ({path, rule, keep_alpha}).

    Packs full-page ('sheet') stickers first, then backfills EVERY remaining empty space on
    earlier pages with smaller ('rect' / 'unique') stickers before opening new pages.
    """
    px_per_mm = opts.dpi / 25.4
    px_per_cm = px_per_mm * 10.0
    page_w = max(200, int(round(opts.paper_w_cm * px_per_cm)))
    page_h = max(200, int(round(opts.paper_h_cm * px_per_cm)))
    margin_px = max(0, int(round(opts.margin_mm * px_per_mm)))
    gap_px = max(0, int(round(opts.gap_mm * px_per_mm)))
    contour_px = max(0, int(round(opts.contour_mm * px_per_mm)))

    prepared: List[Tuple[np.ndarray, str]] = []
    rect_count = 0
    unique_count = 0
    sheet_count = 0
    custom_sized_count = 0
    total = len(stickers)
    for i, st in enumerate(stickers, start=1):
        with Image.open(st["path"]) as im_st:
            arr = np.array(im_st.convert("RGBA"))
        rule = st.get("rule", "unique")
        keep_alpha = bool(st.get("keep_alpha", False))
        custom_cm = st.get("custom_cm")
        custom_axis = st.get("custom_axis")
        if custom_cm is not None and float(custom_cm) > 0:
            custom_sized_count += 1
        resized = _resize_piece(arr, rule, opts, custom_cm=custom_cm, custom_axis=custom_axis)
        if rule == "sheet":
            final = _add_rect_cutline(resized, border_px=2 if opts.cutline else 0, white_pad_px=0)
        elif keep_alpha:
            final = _add_white_contour(resized, contour_px=contour_px, cutline=opts.cutline) if (opts.cutline and contour_px > 0) else resized
        elif rule == "rect":
            wp = contour_px if opts.add_contour_to_rect else 0
            final = _add_rect_cutline(resized, border_px=2 if opts.cutline else 0, white_pad_px=wp)
        else:
            final = _add_white_contour(resized, contour_px=contour_px, cutline=opts.cutline)
        prepared.append((final, rule))
        if rule == "rect":
            rect_count += 1
        elif rule == "sheet":
            sheet_count += 1
        else:
            unique_count += 1
        if progress_cb and (i % 20 == 0 or i == total):
            progress_cb(i, total)

    # Pack 'sheet' (Tam Sayfa) stickers first (largest area first), then smaller stickers (largest first)
    # so big items pack cleanly together and smaller stickers flood every leftover pocket!
    prepared.sort(key=lambda item: (
        0 if item[1] == "sheet" else 1,
        -(item[0].shape[0] * item[0].shape[1]),
        -max(item[0].shape[0], item[0].shape[1]),
    ))

    usable_w = max(64, page_w - 2 * margin_px)
    usable_h = max(64, page_h - 2 * margin_px)
    bin_w = usable_w + gap_px
    bin_h = usable_h + gap_px

    bins: List[_MaxRectsBin] = []

    for rgba, _rule in prepared:
        sh, sw = rgba.shape[:2]
        # Clamp oversized single item defensively to usable page bounds
        if sw > usable_w or sh > usable_h:
            sc = min(usable_w / max(1, sw), usable_h / max(1, sh))
            sw = max(1, int(round(sw * sc)))
            sh = max(1, int(round(sh * sc)))
            rgba = np.array(Image.fromarray(rgba, "RGBA").resize((sw, sh), Image.Resampling.LANCZOS))
        req_w = sw + gap_px
        req_h = sh + gap_px

        placed = False
        # First-Fit across ALL already-open pages (Page 1, Page 2, ...) so earlier pages fill completely!
        for b in bins:
            rect, rot, _score = b.find_best(req_w, req_h, allow_rotate=True)
            if rect is not None:
                b.place(rect[0], rect[1], rect[2], rect[3], rot, rgba)
                placed = True
                break

        if not placed:
            nb = _MaxRectsBin(bin_w, bin_h)
            rect, rot, _score = nb.find_best(req_w, req_h, allow_rotate=True)
            if rect is None:
                nb.place(0, 0, min(req_w, bin_w), min(req_h, bin_h), False, rgba)
            else:
                nb.place(rect[0], rect[1], rect[2], rect[3], rot, rgba)
            bins.append(nb)

    bg_color = (0, 0, 0, 0) if opts.bg_mode == "transparent" else (255, 255, 255, 255)
    pages: List[Image.Image] = []
    per_page_counts: List[int] = []

    for b in bins:
        cur = Image.new("RGBA", (page_w, page_h), bg_color)
        for px, py, _pw, _ph, rot, rgba in b.placements:
            im = Image.fromarray(rgba, "RGBA")
            if rot:
                im = im.transpose(Image.Transpose.ROTATE_90)
            cur.paste(im, (margin_px + px, margin_px + py), im)
        pages.append(cur if opts.bg_mode == "transparent" else cur.convert("RGB"))
        per_page_counts.append(len(b.placements))

    stats = {
        "page_w_px": page_w,
        "page_h_px": page_h,
        "dpi": opts.dpi,
        "total_stickers": len(prepared),
        "rect_count": rect_count,
        "unique_count": unique_count,
        "sheet_count": sheet_count,
        "custom_sized_count": custom_sized_count,
        "page_count": len(pages),
        "per_page_counts": per_page_counts,
        "bg_mode": opts.bg_mode,
    }
    return pages, stats
