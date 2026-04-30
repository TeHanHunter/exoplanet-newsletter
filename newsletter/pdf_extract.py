from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

import fitz  # pymupdf
from PIL import Image, ImageChops  # noqa: F401  (ImageChops used for raster trim)


@dataclass
class Figure:
    path: Path
    caption: str
    page: int
    width: int
    height: int


_MIN_DIM = 200          # filter out tiny logos / icons
_MIN_AREA = 80_000      # 200x400 etc
_MAX_FIGS = 4


def extract_text(pdf_path: Path, *, max_chars: int = 40_000) -> str:
    """Extract running text from the PDF (limited to keep prompts bounded)."""
    out: list[str] = []
    total = 0
    with fitz.open(pdf_path) as doc:
        for page in doc:
            t = page.get_text("text")
            out.append(t)
            total += len(t)
            if total >= max_chars:
                break
    return "".join(out)[:max_chars]


_FIGURE_CAPTION_RE = re.compile(
    r"(?:Figure|Fig\.?)\s*(\d+)[.:]\s*([^\n]{10,400})", re.IGNORECASE
)


def _find_caption(page_text: str, fig_num_seen: int) -> str:
    """Return only the caption body — no 'Figure N:' prefix.

    The email gives figures its own sequential numbering ('Fig. 1 — '), so
    keeping the paper's numbering inline would conflict and look random
    (since we rank figures by area, not by appearance order).
    """
    matches = _FIGURE_CAPTION_RE.findall(page_text)
    if not matches:
        return ""
    for num, cap in matches:
        try:
            if int(num) >= fig_num_seen:
                return cap.strip()
        except ValueError:
            continue
    return matches[0][1].strip()


def extract_main_figures(
    pdf_path: Path,
    out_dir: Path,
    *,
    prefix: str,
    max_figures: int = _MAX_FIGS,
) -> list[Figure]:
    """Caption-anchored figure extraction.

    Walks the PDF for blocks whose first line matches `Figure N:` / `Fig. N:`,
    keeps the first occurrence per N (in document order), and rasterizes the
    page rect from the caption's column-top down to the caption's top edge.
    This captures both raster and vector figures, follows the paper's own
    figure ordering, and avoids the duplicate-bitmap problem of get_images()
    based extraction.
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    found: dict[int, tuple[int, tuple, str]] = {}  # n -> (page_idx, bbox, caption_text)
    blocks_by_page: dict[int, list] = {}

    caption_first_line_re = re.compile(
        r"^(?:Figure|Fig\.?)\s*(\d+)[\.\:]", re.IGNORECASE
    )
    caption_strip_re = re.compile(
        r"^(?:Figure|Fig\.?)\s*\d+[\.\:]\s*", re.IGNORECASE
    )

    with fitz.open(pdf_path) as doc:
        # Pass 1: locate caption blocks.
        for page_idx, page in enumerate(doc):
            blocks = page.get_text("dict").get("blocks", []) or []
            blocks_by_page[page_idx] = blocks
            for tb in blocks:
                if tb.get("type") != 0:
                    continue
                lines = tb.get("lines") or []
                if not lines:
                    continue
                first_text = "".join(
                    s.get("text", "") for s in (lines[0].get("spans") or [])
                ).strip()
                m = caption_first_line_re.match(first_text)
                if not m:
                    continue
                try:
                    n = int(m.group(1))
                except ValueError:
                    continue
                if n in found:
                    continue
                full_text = " ".join(
                    s.get("text", "")
                    for line in lines
                    for s in (line.get("spans") or [])
                ).strip()
                full_text = caption_strip_re.sub("", full_text, count=1).strip()
                found[n] = (page_idx, tuple(tb["bbox"]), full_text)

        if not found:
            return []

        # Pass 2: rasterize the figure rect for each caption, in figure-number order.
        results: list[Figure] = []
        for n in sorted(found.keys()):
            if len(results) >= max_figures:
                break
            page_idx, cap_bbox, cap_text = found[n]
            page = doc[page_idx]
            page_w = page.rect.width
            page_h = page.rect.height
            cx0, cy0, cx1, cy1 = cap_bbox
            cap_w = cx1 - cx0

            # Determine the column. If the caption is much narrower than the
            # page, this is a two-column layout — keep the figure rect inside
            # the same column. Otherwise treat as single-column / wide figure.
            if cap_w < 0.55 * page_w:
                col_x0 = max(0.0, cx0 - 6.0)
                col_x1 = min(page_w, cx1 + 6.0)
            else:
                col_x0 = max(0.0, page_w * 0.05)
                col_x1 = min(page_w, page_w * 0.95)

            # Locate the figure body via VECTOR DRAWINGS + RASTER IMAGES on
            # the page. This avoids the failure mode where in-figure text
            # (axis labels, legend entries) gets mistaken for "paragraph text
            # above the caption" and collapses the figure rect to a sliver.
            ink_rects: list[tuple[float, float, float, float]] = []
            try:
                drawings = page.get_drawings() or []
            except Exception:
                drawings = []
            for d in drawings:
                r = d.get("rect")
                if r is None:
                    continue
                if isinstance(r, fitz.Rect):
                    rx0, ry0, rx1, ry1 = r.x0, r.y0, r.x1, r.y1
                else:
                    rx0, ry0, rx1, ry1 = r
                if ry1 >= cy0 - 1:
                    continue
                if rx1 < col_x0 - 4 or rx0 > col_x1 + 4:
                    continue
                # Filter out vanishingly small drawings (rules, single dots).
                if (rx1 - rx0) < 4 and (ry1 - ry0) < 4:
                    continue
                ink_rects.append((rx0, ry0, rx1, ry1))

            try:
                images_on_page = page.get_images(full=True) or []
            except Exception:
                images_on_page = []
            for img in images_on_page:
                try:
                    ibbox = page.get_image_bbox(img)
                except Exception:
                    continue
                rx0, ry0, rx1, ry1 = ibbox.x0, ibbox.y0, ibbox.x1, ibbox.y1
                if ry1 >= cy0 - 1:
                    continue
                if rx1 < col_x0 - 4 or rx0 > col_x1 + 4:
                    continue
                ink_rects.append((rx0, ry0, rx1, ry1))

            if ink_rects:
                # Take the union of ink rects whose y is reasonably close to
                # the caption — a figure typically sits within ~half a page
                # above its caption.
                min_y = max(0.0, cy0 - page_h * 0.7)
                relevant = [r for r in ink_rects if r[3] >= min_y]
                if not relevant:
                    relevant = ink_rects
                fx0 = max(col_x0, min(r[0] for r in relevant))
                fy0 = max(0.0, min(r[1] for r in relevant) - 4)
                fx1 = min(col_x1, max(r[2] for r in relevant))
                fy1 = min(cy0 - 2, max(r[3] for r in relevant) + 4)
                fig_rect = fitz.Rect(fx0, fy0, fx1, fy1)
            else:
                # Fallback: paragraph-block detection, but ignore in-figure
                # labels (short blocks under 30 chars).
                top = page_h * 0.04
                for other in blocks_by_page.get(page_idx, []):
                    if other.get("type") != 0:
                        continue
                    ox0, oy0, ox1, oy1 = other["bbox"]
                    if (abs(ox0 - cx0) < 0.5 and abs(oy0 - cy0) < 0.5
                            and abs(ox1 - cx1) < 0.5 and abs(oy1 - cy1) < 0.5):
                        continue
                    if ox1 < col_x0 - 4 or ox0 > col_x1 + 4:
                        continue
                    if oy1 >= cy0 - 1:
                        continue
                    block_text = "".join(
                        s.get("text", "")
                        for line in (other.get("lines") or [])
                        for s in (line.get("spans") or [])
                    )
                    if len(block_text.strip()) < 30:
                        continue
                    if oy1 > top:
                        top = oy1
                fig_rect = fitz.Rect(col_x0, top + 4, col_x1, max(top + 5, cy0 - 2))
            if fig_rect.height < 50 or fig_rect.width < 80:
                continue

            # PREFER DIRECT IMAGE EXTRACTION: if there is a single embedded
            # raster image whose bbox covers most of fig_rect, pull its
            # original bytes — that gives the author's native resolution
            # instead of a rasterized downsample.
            out_path = out_dir / f"{prefix}-fig{n}.png"
            extracted_directly = False
            try:
                embedded = []
                for img in page.get_images(full=True) or []:
                    try:
                        ibbox = page.get_image_bbox(img)
                    except Exception:
                        continue
                    if not (ibbox.x0 >= fig_rect.x0 - 8
                            and ibbox.y0 >= fig_rect.y0 - 8
                            and ibbox.x1 <= fig_rect.x1 + 8
                            and ibbox.y1 <= fig_rect.y1 + 8):
                        continue
                    embedded.append((img[0], ibbox))
                if len(embedded) == 1:
                    xref, ibbox = embedded[0]
                    rect_area = fig_rect.width * fig_rect.height
                    img_area = (ibbox.x1 - ibbox.x0) * (ibbox.y1 - ibbox.y0)
                    if img_area > 0.5 * rect_area:
                        info = doc.extract_image(xref)
                        if (info.get("width", 0) >= 300
                                and info.get("height", 0) >= 200):
                            with Image.open(io.BytesIO(info["image"])) as im:
                                im = im.convert("RGB")
                                max_side = 1800
                                if max(im.size) > max_side:
                                    im.thumbnail((max_side, max_side), Image.LANCZOS)
                                im.save(out_path, "PNG", optimize=True)
                            extracted_directly = True
            except Exception:
                extracted_directly = False

            if not extracted_directly:
                try:
                    pix = page.get_pixmap(clip=fig_rect, dpi=200, alpha=False)
                except Exception:
                    continue
                pix.save(out_path)

            # Trim outer whitespace (only meaningful for rasterized figures —
            # direct-extracted images are already tightly cropped).
            try:
                with Image.open(out_path) as im:
                    im = im.convert("RGB")
                    if not extracted_directly:
                        bg = Image.new("RGB", im.size, (255, 255, 255))
                        diff = ImageChops.difference(im, bg)
                        bbox = diff.getbbox()
                        if bbox:
                            im = im.crop(bbox)
                    max_side = 1800
                    if max(im.size) > max_side:
                        im.thumbnail((max_side, max_side), Image.LANCZOS)
                    w, h = im.size
                    im.save(out_path, "PNG", optimize=True)
            except Exception:
                w, h = 0, 0

            if w < 160 or h < 100:
                try:
                    out_path.unlink()
                except OSError:
                    pass
                continue

            results.append(Figure(
                path=out_path, caption=cap_text, page=page_idx + 1,
                width=w, height=h,
            ))

    return results


def render_first_figure_page(
    pdf_path: Path,
    out_dir: Path,
    *,
    prefix: str,
    dpi: int = 110,
) -> Figure | None:
    """Fallback: rasterize the first PDF page that contains a 'Figure N' caption.

    Used when bitmap extraction fails (vector-only figures). Returns None if no
    figure-bearing page is found.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    with fitz.open(pdf_path) as doc:
        target_page_idx = None
        target_caption = ""
        for i, page in enumerate(doc):
            text = page.get_text("text")
            m = _FIGURE_CAPTION_RE.search(text)
            if m:
                target_page_idx = i
                target_caption = m.group(2).strip()
                break
        if target_page_idx is None:
            return None
        page = doc[target_page_idx]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        out_path = out_dir / f"{prefix}-page{target_page_idx + 1}.png"
        pix.save(out_path)
    try:
        with Image.open(out_path) as im:
            im = im.convert("RGB")
            max_side = 1400
            if max(im.size) > max_side:
                im.thumbnail((max_side, max_side), Image.LANCZOS)
            w, h = im.size
            im.save(out_path, "PNG", optimize=True)
    except Exception:
        w, h = 0, 0
    return Figure(path=out_path, caption=target_caption,
                  page=target_page_idx + 1, width=w, height=h)


def extract_figures(
    pdf_path: Path,
    out_dir: Path,
    *,
    prefix: str,
    max_figures: int = _MAX_FIGS,
) -> list[Figure]:
    """Pull bitmap figures from a PDF, ranked by area, largest-first."""
    out_dir.mkdir(parents=True, exist_ok=True)
    candidates: list[tuple[int, bytes, str, int, int, int]] = []
    # tuples: (area, bytes, ext, page_num, width, height)

    seen_xrefs: set[int] = set()
    page_texts: dict[int, str] = {}

    with fitz.open(pdf_path) as doc:
        for page_num, page in enumerate(doc, start=1):
            page_texts[page_num] = page.get_text("text")
            for img in page.get_images(full=True):
                xref = img[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                try:
                    info = doc.extract_image(xref)
                except Exception:
                    continue
                w, h = info.get("width", 0), info.get("height", 0)
                if w < _MIN_DIM or h < _MIN_DIM:
                    continue
                if w * h < _MIN_AREA:
                    continue
                candidates.append((w * h, info["image"], info["ext"], page_num, w, h))

    candidates.sort(key=lambda t: t[0], reverse=True)
    candidates = candidates[:max_figures]

    figures: list[Figure] = []
    for i, (_area, img_bytes, ext, page_num, w, h) in enumerate(candidates, start=1):
        # Normalize to PNG via Pillow (handles weird embedded formats).
        try:
            with Image.open(io.BytesIO(img_bytes)) as im:
                im = im.convert("RGB") if im.mode not in ("RGB", "RGBA", "L") else im
                # Downscale very large figures to keep emails small.
                max_side = 1400
                if max(im.size) > max_side:
                    im.thumbnail((max_side, max_side), Image.LANCZOS)
                fig_path = out_dir / f"{prefix}-fig{i}.png"
                im.save(fig_path, "PNG", optimize=True)
                w, h = im.size
        except Exception:
            fig_path = out_dir / f"{prefix}-fig{i}.{ext}"
            fig_path.write_bytes(img_bytes)

        caption = _find_caption(page_texts.get(page_num, ""), i)
        figures.append(Figure(path=fig_path, caption=caption, page=page_num, width=w, height=h))

    return figures
