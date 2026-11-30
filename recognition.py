"""Offline chess board piece recognition from cropped board screenshots.

Uses Fenshot's ONNX classifier by default, with local theme templates as alternatives:
1. Separable 1D gradient-profile grid alignment to handle slightly imprecise crops
   (small margins or offsets).
2. Background-color estimation per cell and alpha-composited template matching
   (RGB similarity + luminance/gradient NCC + foreground IoU).
3. Confidence/margin scoring via `scan(image)` to flag uncertain squares.

No network requests are made at runtime.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
from PIL import Image

_TEMPLATE_SIZE = 48
_axis = (np.arange(_TEMPLATE_SIZE) + 0.5) / _TEMPLATE_SIZE - 0.5
_radius = np.hypot(_axis[:, None], _axis[None, :])
_CORE = _radius < 0.34
_INTERIOR = _radius < 0.43
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FENSHOT = "Fenshot (auto)"
_TEMPLATE_FOLDERS = {"Chess.com Neo": "chesscom-neo", "Lichess cburnett": "cburnett"}
# Chess.com's piece art is not redistributable; that theme appears only if supplied locally.
THEMES = (FENSHOT, *(name for name, folder in _TEMPLATE_FOLDERS.items() if (_ASSETS_DIR / folder).is_dir()))
_FEN_SYMBOLS = np.array(list(".KQRBNPkqrbnp"))
_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)
_CONFIDENCE_FLOOR = 0.70

_PIECE_MAP: Dict[str, str] = {
    "wK": "K",
    "wQ": "Q",
    "wR": "R",
    "wB": "B",
    "wN": "N",
    "wP": "P",
    "bK": "k",
    "bQ": "q",
    "bR": "r",
    "bB": "b",
    "bN": "n",
    "bP": "p",
}


def _grad_magnitude(gray: np.ndarray) -> np.ndarray:
    """Compute simple Sobel-like gradient magnitude for a 2D float32 array."""
    gx = np.zeros_like(gray)
    gy = np.zeros_like(gray)
    gx[:, 1:-1] = gray[:, 2:] - gray[:, :-2]
    gy[1:-1, :] = gray[2:, :] - gray[:-2, :]
    return np.hypot(gx, gy)


@lru_cache(maxsize=len(_TEMPLATE_FOLDERS))
def _load_templates(theme) -> List[Tuple[str, np.ndarray, np.ndarray, np.ndarray]]:
    """Load and precompute RGBA templates from local PNG assets."""
    templates: List[Tuple[str, np.ndarray, np.ndarray, np.ndarray]] = []
    folder = _TEMPLATE_FOLDERS[theme]
    for key, symbol in _PIECE_MAP.items():
        filename = key.lower() if folder == "chesscom-neo" else key
        path = _ASSETS_DIR / folder / f"{filename}.png"
        if not path.is_file():
            raise FileNotFoundError(f"Missing piece template asset: {path}")
        with Image.open(path) as image:
            im = image.convert("RGBA").resize(
                (_TEMPLATE_SIZE, _TEMPLATE_SIZE), Image.Resampling.BILINEAR
            )
        arr = np.asarray(im, dtype=np.float32) / 255.0
        rgb = arr[:, :, :3]
        alpha = arr[:, :, 3]
        mask = alpha > 0.20
        templates.append((symbol, rgb, alpha, mask))
    return templates



def _find_best_span(profile: np.ndarray, length: int, max_margin: int) -> Tuple[int, int]:
    """Find (start, end) along one axis maximizing internal 8-grid edge energy."""
    if max_margin < 2 or length < 64:
        return 0, length

    # Weight the exact boundary most strongly. An adjacent pixel can support
    # an anti-aliased boundary without tying a correctly aligned candidate.
    padded = np.pad(profile, 1, mode="edge")
    edge_strength = 0.75 * profile + 0.25 * np.maximum(padded[:-2], padded[2:])
    margins = np.arange(max_margin + 1)
    first, last = np.meshgrid(margins, length - margins, indexing="ij")
    steps = np.arange(1, 8) / 8
    grid = np.rint(first[..., None] + (last - first)[..., None] * steps).astype(int)
    prior = 1.0 - 0.05 * (first + length - last) / (2 * max_margin)
    scores = edge_strength[grid].sum(axis=-1) * prior
    best = np.unravel_index(np.argmax(scores), scores.shape)
    best_span = (int(first[best]), int(last[best])) if scores[best] > scores[0, 0] * 1.01 else (0, length)

    return best_span


def _fit_board_bounds(arr_rgb: np.ndarray) -> Tuple[int, int, int, int]:
    """Estimate tight (x0, y0, x1, y1) bounds of the 8x8 board within arr_rgb."""
    h, w, _ = arr_rgb.shape
    # 1D edge profiles across x and y
    gx = np.abs(arr_rgb[:, 1:, :] - arr_rgb[:, :-1, :]).mean(axis=(0, 2))
    gy = np.abs(arr_rgb[1:, :, :] - arr_rgb[:-1, :, :]).mean(axis=(1, 2))
    gx = np.pad(gx, (1, 0), mode="edge")
    gy = np.pad(gy, (1, 0), mode="edge")

    max_mx = min(int(w * 0.08), 48)
    max_my = min(int(h * 0.08), 48)
    x0, x1 = _find_best_span(gx, w, max_mx)
    y0, y1 = _find_best_span(gy, h, max_my)
    return x0, y0, x1, y1


def _estimate_background_rgb(cell_rgb: np.ndarray) -> np.ndarray:
    """Estimate square background color from outer border pixels, ignoring corners."""
    c = max(4, _TEMPLATE_SIZE // 6)
    top = cell_rgb[1:3, c:-c].reshape(-1, 3)
    bottom = cell_rgb[-3:-1, c:-c].reshape(-1, 3)
    left = cell_rgb[c:-c, 1:3].reshape(-1, 3)
    right = cell_rgb[c:-c, -3:-1].reshape(-1, 3)
    border = np.concatenate([top, bottom, left, right], axis=0)
    return np.median(border, axis=0)


def _score_cell(
    cell_rgb: np.ndarray, bg_rgb: np.ndarray, fg_mask: np.ndarray, templates
) -> Tuple[str, float, float, float]:
    """Return the best symbol, both leading scores, and the best silhouette overlap."""
    cell_lum = 0.299 * cell_rgb[:, :, 0] + 0.587 * cell_rgb[:, :, 1] + 0.114 * cell_rgb[:, :, 2]
    cell_grad = _grad_magnitude(cell_lum)

    best_symbol = "."
    best_score = -1e9
    second_score = -1e9
    best_overlap = 0.0

    for symbol, tmpl_rgb, tmpl_alpha, mask in templates:
        # Capture hints and coordinates can cover a square's perimeter.
        comparable = _INTERIOR | mask
        observed = fg_mask & comparable
        # Composite template over estimated cell background
        comp_rgb = tmpl_rgb * tmpl_alpha[:, :, None] + bg_rgb[None, None, :] * (
            1.0 - tmpl_alpha[:, :, None]
        )

        # 1. Direct RGB similarity over the union of template and foreground
        region = mask | observed
        if region.any():
            rgb_mae = float(np.abs(cell_rgb[region] - comp_rgb[region]).mean())
            rgb_sim = max(0.0, 1.0 - rgb_mae * 2.5)
        else:
            rgb_sim = 0.0

        # 2. Luminance NCC over template mask
        c_lum = cell_lum[mask]
        comp_lum = (
            0.299 * comp_rgb[:, :, 0] + 0.587 * comp_rgb[:, :, 1] + 0.114 * comp_rgb[:, :, 2]
        )[mask]
        c_lum_c = c_lum - c_lum.mean()
        t_lum_c = comp_lum - comp_lum.mean()
        c_std = float(np.linalg.norm(c_lum_c))
        t_std = float(np.linalg.norm(t_lum_c))
        if c_std > 1e-3 and t_std > 1e-3:
            lum_ncc = float(np.dot(c_lum_c / c_std, t_lum_c / t_std))
        else:
            lum_ncc = 1.0 - min(1.0, abs(float(c_lum.mean() - comp_lum.mean())) * 2.0)

        # 3. Gradient NCC over template mask
        comp_grad = _grad_magnitude(
            0.299 * comp_rgb[:, :, 0] + 0.587 * comp_rgb[:, :, 1] + 0.114 * comp_rgb[:, :, 2]
        )
        c_grad = cell_grad[mask]
        t_grad = comp_grad[mask]
        c_grad_c = c_grad - c_grad.mean()
        t_grad_c = t_grad - t_grad.mean()
        cg_std = float(np.linalg.norm(c_grad_c))
        tg_std = float(np.linalg.norm(t_grad_c))
        grad_ncc = (
            float(np.dot(c_grad_c / cg_std, t_grad_c / tg_std))
            if cg_std > 1e-4 and tg_std > 1e-4
            else 0.0
        )

        # 4. Foreground mask IoU
        visible = _foreground(comp_rgb, bg_rgb) & comparable
        inter = float(np.logical_and(observed, visible).sum())
        union = float(np.logical_or(observed, visible).sum()) or 1.0
        iou = inter / union

        score = 0.45 * rgb_sim + 0.25 * lum_ncc + 0.15 * grad_ncc + 0.15 * iou
        if score > best_score:
            second_score = best_score
            best_score = score
            best_symbol = symbol
            best_overlap = iou
        elif score > second_score:
            second_score = score

    return best_symbol, best_score, second_score, best_overlap


def _aligned_board(image):
    image = image.convert("RGB")
    if min(image.size) < 96:
        raise ValueError("Select the full board at a width of at least 96 pixels.")
    rgb = np.asarray(image, dtype=np.float32) / 255.0
    return image.crop(_fit_board_bounds(rgb))


def _cells(image):
    cols = np.rint(np.linspace(0, image.width, 9)).astype(int)
    rows = np.rint(np.linspace(0, image.height, 9)).astype(int)
    for a, b in zip(rows, rows[1:]):
        for c, d in zip(cols, cols[1:]):
            tile = image.crop((int(c), int(a), int(d), int(b)))
            yield np.asarray(tile.resize((_TEMPLATE_SIZE, _TEMPLATE_SIZE),
                                         Image.Resampling.BILINEAR), dtype=np.float32) / 255.0


def _foreground(cell, background):
    return np.linalg.norm(cell - background, axis=-1) > 0.14


def _center_dot(cell, foreground):
    region = foreground & _INTERIOR
    pixels = cell[region]
    return (
        len(pixels) > 0
        and (region & (_radius > 0.23)).sum() <= max(2, len(pixels) // 25)
        and float(np.median(np.abs(pixels - np.median(pixels, axis=0)))) < 0.04
    )


def _scan_templates(image, theme):
    templates = _load_templates(theme)
    cells = list(_cells(image))
    backgrounds = np.array([_estimate_background_rgb(cell) for cell in cells])
    parity = np.array([(index // 8 + index % 8) % 2 for index in range(64)])
    regular_bg = [np.median(backgrounds[parity == value], axis=0) for value in (0, 1)]
    squares = []
    uncertain = []
    for index, (cell, background) in enumerate(zip(cells, backgrounds)):
        foreground = _foreground(cell, background)
        alternative = regular_bg[parity[index]]
        if np.linalg.norm(background - alternative) > 0.10:
            plain_foreground = _foreground(cell, alternative)
            if plain_foreground[_CORE].mean() < 0.035:
                squares.append(".")
                continue
        symbol = "."
        if foreground[_CORE].mean() >= 0.09 and not _center_dot(cell, foreground):
            result = _score_cell(cell, background, foreground, templates)
            if result[1] < 0.83 and np.linalg.norm(background - alternative) > 0.10:
                plain = _score_cell(cell, alternative, _foreground(cell, alternative), templates)
                if plain[1] > result[1]:
                    result = plain
            guess, score, second, overlap = result
            if score >= 0.72 and score - second >= 0.055 and overlap >= 0.52:
                symbol = guess
            else:
                uncertain.append(index)
        squares.append(symbol)
    return squares, uncertain


@lru_cache(maxsize=1)
def _fenshot_session():
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    model = _ASSETS_DIR / "fenshot" / "chess-tiles-v2.onnx"
    return onnxruntime.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])


def _scan_fenshot(board):
    # Fenshot expects a batch of grayscale 32 by 32 squares in the 0-1 range.
    rgb = np.asarray(board, dtype=np.float32) / 255
    gray = Image.fromarray(rgb @ _LUMA).transform(
        (256, 256), Image.Transform.EXTENT, (0, 0, board.width, board.height),
        resample=Image.Resampling.BILINEAR,
    )
    pixels = np.asarray(gray, dtype=np.float32)
    tiles = np.ascontiguousarray(pixels.reshape(8, 32, 8, 32).transpose(0, 2, 1, 3).reshape(64, 1024))
    probabilities, = _fenshot_session().run(["probs"], {"tiles": tiles})
    pieces = _FEN_SYMBOLS[probabilities.argmax(axis=1)].tolist()
    uncertain = np.flatnonzero(probabilities.max(axis=1) < _CONFIDENCE_FLOOR).tolist()
    return pieces, uncertain


def scan_for_review(image, theme=FENSHOT):
    """Return pieces, uncertain square indices, and the aligned capture for review."""
    board = _aligned_board(image)
    pieces, uncertain = _scan_fenshot(board) if theme == FENSHOT else _scan_templates(board, theme)
    return pieces, uncertain, board


def scan(image, theme=FENSHOT):
    """Return 64 piece symbols and screenshot-order indices for uncertain squares."""
    pieces, uncertain, _ = scan_for_review(image, theme)
    return pieces, uncertain


def recognize(image: Image.Image) -> List[str]:
    """Read 64 squares in screenshot order."""
    return scan(image)[0]
