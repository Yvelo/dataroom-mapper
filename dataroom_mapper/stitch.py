"""Rebuilds one long, scrollable image of a document from its overlapping page views.

The views were taken while scrolling, so view n+1 repeats the bottom of view n. For each pair,
we look for the vertical shift where the two views line up best and append only the new rows.
Bands that are identical in every view (viewer toolbars at the top or bottom) are kept once
at the top or dropped at the bottom. Views that don't overlap at all (e.g. slides) are simply
stacked with a thin separator.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

MAX_JPEG_HEIGHT = 60000  # JPEG cannot exceed 65,535 px; longer documents are split in parts
SEPARATOR = 6


def _gray(img: Image.Image) -> np.ndarray:
    """Matching image: colour kept (pastel slides can share the same grey level), not blurred
    (blur makes text lines look alike); JPEG noise is handled by the threshold in _mismatch."""
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    # Ignore the edges, where scrollbars move from one view to the next; every 4th column is plenty.
    return a[:, 8:a.shape[1] - 28:4, :]


def _mismatch(a: np.ndarray, b: np.ndarray) -> float:
    """Share of pixels that clearly differ in any colour channel (robust to compression noise)."""
    return float((np.abs(a - b).max(axis=-1) > 32).mean())


def _row_same(a: np.ndarray, b: np.ndarray) -> bool:
    """Strict test for toolbar rows: same position, same content, so nearly identical pixels."""
    return float(np.abs(a - b).max(axis=-1).mean()) < 3.0


def _static_band(grays: list[np.ndarray], from_top: bool, limit: int) -> int:
    """Number of rows at the top (or bottom) that are identical in every view."""
    if len(grays) < 3:  # with 2 views, plain areas can look "static" by chance
        return 0
    h = grays[0].shape[0]
    n = 0
    for k in range(min(limit, h)):
        r = k if from_top else h - 1 - k
        if all(_row_same(grays[i][r], grays[i + 1][r]) for i in range(len(grays) - 1)):
            n += 1
        else:
            break
    if n:
        band = grays[0][:n] if from_top else grays[0][h - n:]
        if band.std() < 6:  # plain band = page margin or background, not a toolbar
            return 0
        # Compression smears the toolbar edge over a few rows: extend over nearly-static rows.
        for _ in range(10):
            r = n if from_top else h - 1 - n
            if all(_mismatch(grays[i][r], grays[i + 1][r]) < 0.25 for i in range(len(grays) - 1)):
                n += 1
            else:
                break
    return n


def _scores(a: np.ndarray, b: np.ndarray, min_rows: int = 20) -> dict[int, float]:
    """Mismatch for every possible overlap (rows at the top of b repeating the bottom of a)."""
    h = a.shape[0]
    return {ov: _mismatch(a[h - ov:], b[:ov]) for ov in range(min_rows, h)}


def _confident(scores: dict[int, float]) -> int | None:
    """The overlap when one shift clearly wins (text or lines inside the overlap), else None."""
    best_ov = min(scores, key=scores.get)
    best = scores[best_ov]
    if best > 0.01:
        return None
    others = [sc for ov, sc in scores.items() if abs(ov - best_ov) > 6]
    return best_ov if others and min(others) > 3 * best + 0.003 else None


def _choose(scores: dict[int, float], prior: int | None, last: bool, max_score: float = 0.01) -> int:
    """Overlap to use: 0 if nothing matches; among equally good shifts (plain areas match at many
    shifts), the one closest to the scroll step seen elsewhere in the document; for the last view,
    the largest (the viewer stops scrolling at the end, so the last step is usually shorter)."""
    best = min(scores.values())
    if best > max_score:
        return 0
    good = [ov for ov, sc in scores.items() if sc <= best + 0.002]
    if prior is not None and not last:
        return min(good, key=lambda ov: abs(ov - prior))
    return max(good)


def stitch_views(files: list[Path], out_base: Path) -> list[Path]:
    """Writes out_base.jpg (or out_base-1.jpg, -2.jpg… for very long documents)."""
    if not files:
        return []
    imgs = [Image.open(f).convert("RGB") for f in files]
    w, h = imgs[0].size
    imgs = [im if im.size == (w, h) else im.resize((w, h)) for im in imgs]
    grays = [_gray(im) for im in imgs]
    top = _static_band(grays, True, int(h * 0.3))
    bottom = _static_band(grays, False, int(h * 0.3))
    body_h = h - top - bottom
    if body_h < 60:  # nothing sensible to stitch: stack the views as they are
        top = bottom = 0
        body_h = h

    pieces: list[Image.Image] = []
    if top:
        pieces.append(imgs[0].crop((0, 0, w, top)))
    pieces.append(imgs[0].crop((0, top, w, top + body_h)))
    all_scores = [_scores(grays[i - 1][top:top + body_h], grays[i][top:top + body_h]) for i in range(1, len(imgs))]
    # Typical scroll step, from the pairs that match unambiguously (not the last one, often shorter).
    sure = sorted(ov for ov in (_confident(sc) for sc in all_scores[:-1]) if ov)
    # Without any, assume Chrome's usual Page Down step (about 7/8 of the view, so ~12 % overlap).
    prior = sure[len(sure) // 2] if sure else round(body_h * 0.12)
    for i in range(1, len(imgs)):
        ov = _choose(all_scores[i - 1], prior, last=(i == len(imgs) - 1))
        if ov >= body_h - 2:
            continue  # identical view
        if ov == 0:
            pieces.append(Image.new("RGB", (w, SEPARATOR), (200, 200, 200)))
        pieces.append(imgs[i].crop((0, top + ov, w, top + body_h)))

    # Assemble, splitting into parts that a JPEG can hold.
    parts: list[list[Image.Image]] = [[]]
    height = 0
    for p in pieces:
        if height + p.height > MAX_JPEG_HEIGHT and parts[-1]:
            parts.append([])
            height = 0
        parts[-1].append(p)
        height += p.height
    out = []
    for k, group in enumerate(parts, 1):
        canvas = Image.new("RGB", (w, sum(p.height for p in group)), (255, 255, 255))
        y = 0
        for p in group:
            canvas.paste(p, (0, y))
            y += p.height
        name = out_base.name + (f"-{k}" if len(parts) > 1 else "") + ".jpg"
        path = out_base.with_name(name)
        canvas.save(path, "JPEG", quality=85, optimize=True)
        out.append(path)
    return out
