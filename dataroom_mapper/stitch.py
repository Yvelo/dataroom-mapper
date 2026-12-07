"""Rebuilds one long, scrollable image of a document from its overlapping page views.

The views were taken while scrolling, so view n+1 repeats the bottom of view n. For each pair,
we look for the vertical shift where the two views line up best and append only the new rows.
Bands that are identical in every view (viewer toolbars at the top or bottom) are kept once
at the top or dropped at the bottom. Views that don't overlap at all (e.g. slides) are simply
stacked with a thin separator.
"""
from __future__ import annotations

import re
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


TILE = re.compile(r"view-s(\d+)-r(\d+)-c(\d+)\.(jpg|jpeg|png)$", re.I)


def stitch_views(files: list[Path], out_base: Path) -> list[Path]:
    """Writes out_base.jpg (or out_base-1.jpg, -2.jpg… for very long documents). Spreadsheet views
    (view-sXX-rYYY-cZZZ.jpg) give one 2-D image per sheet: out_base - sheet N.jpg."""
    if not files:
        return []
    if all(TILE.search(f.name) for f in files):
        out = []
        sheets: dict[int, dict[tuple[int, int], Path]] = {}
        for f in files:
            m = TILE.search(f.name)
            sheets.setdefault(int(m.group(1)), {})[(int(m.group(2)) - 1, int(m.group(3)) - 1)] = f
        for sheet in sorted(sheets):
            path = out_base.with_name(f"{out_base.name} - sheet {sheet}.jpg")
            stitch_grid(sheets[sheet], path)
            out.append(path)
        return out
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


# ---------- spreadsheets: 2-D mosaic ----------

def _rows_same(arrs: list[np.ndarray], r: int) -> bool:
    return all(_row_same(arrs[i][r, ::4], arrs[i + 1][r, ::4]) for i in range(len(arrs) - 1))


def _cols_same(arrs: list[np.ndarray], c: int, r0: int, r1: int) -> bool:
    return all(_row_same(arrs[i][r0:r1:4, c], arrs[i + 1][r0:r1:4, c]) for i in range(len(arrs) - 1))


def stitch_grid(tiles: dict[tuple[int, int], Path], out_path: Path, scrollbar: int = 18) -> Path:
    """One image of a sheet from its screen tiles (row band, column band).

    Bands that are identical in every tile (toolbars at the top, sheet tabs at the bottom) are
    kept once at the top or dropped; the column letters (identical down a column of tiles) and
    the row numbers (identical along a row of tiles) are kept once, along the edges of the image.
    """
    imgs = {k: Image.open(p).convert("RGB") for k, p in tiles.items()}
    w, h = next(iter(imgs.values())).size
    imgs = {k: (im if im.size == (w, h) else im.resize((w, h))) for k, im in imgs.items()}
    arr = {k: np.asarray(im, dtype=np.int16) for k, im in imgs.items()}
    nr = max(r for r, _ in imgs) + 1
    nc = max(c for _, c in imgs) + 1
    if len(imgs) == 1:
        next(iter(imgs.values())).save(out_path, "JPEG", quality=85)
        return out_path
    all_a = list(arr.values())

    # Top (toolbars) and bottom (sheet tabs) bands identical in every tile.
    T = 0
    while T < h * 0.4 and _rows_same(all_a, T):
        T += 1
    B = 0
    while B < h * 0.25 and _rows_same(all_a, h - 1 - B):
        B += 1
    # Column letters: rows below T identical down each column of tiles.
    Hs = []
    for c in range(nc):
        col = [arr[(r, c)] for r in range(nr) if (r, c) in arr]
        if len(col) >= 2:
            k = 0
            while T + k < h - B and k < h * 0.2 and _rows_same(col, T + k):
                k += 1
            Hs.append(k)
    H = min(Hs) if Hs else 0
    # Row numbers: columns identical along each row of tiles.
    Ls = []
    for r in range(nr):
        row = [arr[(r, c)] for c in range(nc) if (r, c) in arr]
        if len(row) >= 2:
            k = 0
            while k < w * 0.2 and _cols_same(row, k, T + H, h - B):
                k += 1
            Ls.append(k)
    L = min(Ls) if Ls else 0
    if L:
        # The row-number strip ends on a vertical line (its border): snap to it, so that cell
        # text that happens to start alike in every tile is not taken for part of the strip.
        ref = arr.get((0, 0), all_a[0])[T + H:h - B]
        line = ((ref.max(axis=-1) <= 242) & (np.ptp(ref, axis=-1) < 20)).mean(axis=0)
        snaps = [x for x in range(max(1, L - 40), L + 1) if line[x] > 0.6]
        if snaps:
            L = snaps[0] + 1
    R = scrollbar if nc > 1 else 0
    y0, y1 = T + H, h - B          # body rows
    x0, x1 = L, w - R              # body columns
    bh, bw = y1 - y0, x1 - x0

    # Excel moves one screen right (Alt+Page Down) or down (Page Down) by the number of FULLY
    # visible columns or rows, so the partly visible last column or row of a tile is the first
    # one of the next tile: cut each tile at its last grid line. Sheets without grid lines fall
    # back to matching the overlap between neighbouring tiles.
    def last_line(a, vertical: bool):
        body = a[y0:y1, x0:x1]
        light = (body.min(axis=-1) >= 185) & (body.max(axis=-1) <= 242) & (np.ptp(body, axis=-1) < 14)
        frac = light.mean(axis=0 if vertical else 1)
        n = frac.shape[0]
        # A grid line is thin: light along the whole body, but not its neighbours 3 px away
        # (which rules out scrollbar tracks and light-grey filled areas).
        cand = [i for i in range(int(n * 0.5), n - 4)
                if frac[i] > 0.55 and frac[i - 3] < 0.3 and frac[i + 3] < 0.3]
        return cand[-1] if cand else None

    def h_overlap(c):
        a, b = arr.get((0, c - 1)), arr.get((0, c))
        if a is None or b is None:
            return 0
        at = a[y0:y1:4, x0:x1].transpose(1, 0, 2)
        bt = b[y0:y1:4, x0:x1].transpose(1, 0, 2)
        return _confident(_scores(at, bt, min_rows=4)) or 0

    def v_overlap(r):
        a, b = arr.get((r - 1, 0)), arr.get((r, 0))
        if a is None or b is None:
            return 0
        return _confident(_scores(a[y0:y1, x0:x1:4], b[y0:y1, x0:x1:4], min_rows=4)) or 0

    # Width kept from each column of tiles, and height from each row of tiles.
    xe = [bw] * nc   # right edge (relative to x0) of the part kept
    ovh = [0] * nc   # columns skipped at the left (overlap fallback)
    for c in range(nc - 1):
        cut = last_line(arr[(0, c)], True) if (0, c) in arr else None
        if cut:
            xe[c] = cut
        else:
            ovh[c + 1] = h_overlap(c + 1)
    ye = [bh] * nr
    ovv = [0] * nr
    for r in range(nr - 1):
        cut = last_line(arr[(r, 0)], False) if (r, 0) in arr else None
        if cut:
            ye[r] = cut
        else:
            ovv[r + 1] = v_overlap(r + 1)
    xs, x = [], L
    for c in range(nc):
        xs.append(x)
        x += xe[c] - ovh[c]
    ys, y = [], T + H
    for r in range(nr):
        ys.append(y)
        y += ye[r] - ovv[r]
    canvas = Image.new("RGB", (x, y), (255, 255, 255))
    first = imgs.get((0, 0)) or next(iter(imgs.values()))
    if T:
        canvas.paste(first.crop((0, 0, w, T)), (0, 0))
    if H and L:
        canvas.paste(first.crop((0, T, L, T + H)), (0, T))
    for c in range(nc):
        if H and (0, c) in imgs:
            canvas.paste(imgs[(0, c)].crop((x0 + ovh[c], T, x0 + xe[c], T + H)), (xs[c], T))
    for r in range(nr):
        if L and (r, 0) in imgs:
            canvas.paste(imgs[(r, 0)].crop((0, y0 + ovv[r], L, y0 + ye[r])), (0, ys[r]))
        for c in range(nc):
            if (r, c) in imgs:
                canvas.paste(imgs[(r, c)].crop((x0 + ovh[c], y0 + ovv[r], x0 + xe[c], y0 + ye[r])), (xs[c], ys[r]))
    if max(canvas.size) > MAX_JPEG_HEIGHT:
        f = MAX_JPEG_HEIGHT / max(canvas.size)
        canvas = canvas.resize((int(canvas.width * f), int(canvas.height * f)))
    canvas.save(out_path, "JPEG", quality=85, optimize=True)
    return out_path
