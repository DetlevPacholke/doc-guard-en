"""PDF scan.

The core is the render difference: the page is rendered with and without text objects.
If a character does not change the image towards its own colour, nobody
can see it, no matter which trick was used to hide it.
"""
from __future__ import annotations

import ctypes
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as R
from PIL import Image, ImageDraw

from .. import content, limits as L, ocr
from ..model import (HIDDEN, INFO, SIDE, UNVERIFIED, VISIBLE_AI, Finding, NotScannable,
                     ScanResult, alnum)
from . import image, unicode_

OFF, MICRO, OVERLAP = "Text outside the page", "Micro font", "Text beneath other text"
OCR = "Invisible text layer over an image"
GLYPHS = "Stored text differs from the visible image"
LAYER = "Invisible text layer differs from the scan"
BLANK = "Invisible text on a blank area of a scan"


def scan(path: Path, image_dir: Path | None = None) -> ScanResult:
    r = ScanResult(not_covered=[
        "Contents of file attachments", "Handwriting and text in images that is too small for the OCR"])
    if not ocr.available():
        r.not_covered += ["Text in images and comparison of the text layer (Windows OCR is missing on this computer)"]
    try:
        doc = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as e:
        raise NotScannable("PDF is encrypted or damaged") from e
    try:
        r.pages = len(doc)
        if r.pages > L.MAX_PAGES:
            raise NotScannable(f"More than {L.MAX_PAGES} pages")
        texts = []
        for i in range(r.pages):
            texts.append(_page(doc, i, r, image_dir))
        r.visible_text = "\n\n".join(texts)
    finally:
        doc.close()
    _structure(path, r)
    return r


def _render(page, scale):
    return page.render(scale=scale, rev_byteorder=True).to_numpy()[:, :, :3].astype(np.int16)


def _color(obj, stroke):
    v = [ctypes.c_uint() for _ in range(4)]
    fn = R.FPDFPageObj_GetStrokeColor if stroke else R.FPDFPageObj_GetFillColor
    return tuple(x.value for x in v) if fn(obj, *v) else None


def _page(doc, index, r, image_dir):
    page = doc[index]
    w, h = page.get_size()
    if w <= 0 or h <= 0:
        raise NotScannable(f"Page {index + 1} has no valid size")
    scale = min(L.RENDER_SCALE, (L.MAX_RENDER_PIXELS / (w * h)) ** 0.5)
    tp = page.get_textpage()
    chars = _chars(page, tp, w, h, scale)
    full = _render(page, scale)
    objs = list(page.get_objects(filter=[R.FPDF_PAGEOBJ_TEXT]))
    for o in objs:
        R.FPDFPageObj_SetIsActive(o, False)
    bare = _render(page, scale)
    for o in objs:
        R.FPDFPageObj_SetIsActive(o, True)
    ph, pw = full.shape[:2]
    delta = full - bare
    changed = np.abs(delta).max(2) >= L.MIN_CONTRAST
    overlapped = _overlaps(chars)
    ink = None
    for k, c in enumerate(chars):
        c["why"] = None
        if c["space"]:
            continue
        x0, y0, x1, y1 = c["box"]
        if x1 <= 0 or y1 <= 0 or x0 >= pw or y0 >= ph:
            c["why"] = OFF
            continue
        if c["pt"] < L.MIN_FONT_PT and c["ch"].isalnum() and c["mode"] != 3:
            c["why"] = MICRO
            continue
        s = np.s_[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1]
        if not _visible(delta[s], bare[s], changed[s], c["color"], c["ch"].isalnum()):
            c["why"] = _reason(c, bare[s])
            if c["mode"] == 3:
                # Is there image content beneath the character? Then it may be an OCR layer.
                if ink is None:
                    ink = _image_share(page, w, h)
                if ink >= 0.5:
                    c["why"] = OCR
        elif k in overlapped:
            c["why"] = OVERLAP

    _ocr_plausibility(chars, bare)
    share = _image_share(page, w, h) if ink is None else ink
    image_text = _ocr_check(page, chars, objs, scale, share, index + 1, (w, h), r) if ocr.available() else ""
    visible = _join(c["ch"] for c in chars if c["why"] is None)
    _collect(chars, index + 1, pw, ph, r)
    everything = _join(c["ch"] for c in chars)
    r.findings += unicode_.scan(everything, f"Page {index + 1}", index + 1)
    for name, snippet in content.hits(visible):
        r.findings.append(Finding(VISIBLE_AI, f"Visible: {name}", f"Page {index + 1}",
                                  snippet, alnum(snippet), index + 1))
    if not ocr.available() and share >= 0.3 and not visible.strip() and not any(c["why"] for c in chars):
        r.findings.append(Finding(UNVERIFIED, "Image page without text", f"Page {index + 1}", page=index + 1))
    if image_dir and len(r.page_images) < L.MAX_REPORT_IMAGES and any(
            f.page == index + 1 and f.kind != INFO for f in r.findings):
        _save_image(full, [b for f in r.findings if f.page == index + 1 for b in f.boxes],
                    image_dir / f"page{index + 1}.png")
        r.page_images[index + 1] = f"page{index + 1}.png"
    tp.close()
    page.close()
    return visible + (f"\n{image_text}" if image_text else "")


def _ocr_check(page, chars, objs, scale, share, number, size, r):
    """Compares text layer and image. Returns text that exists only in the image."""
    f = min(L.OCR_SCALE, (L.MAX_RENDER_PIXELS / (size[0] * size[1])) ** 0.5)
    im = Image.fromarray(_render(page, f).astype(np.uint8))
    seen = ocr.read(im)
    where = f"Page {number}"

    words, cur = [], []
    for c in chars + [{"space": True, "why": None}]:
        if cur and (c["space"] or c["why"] != cur[-1]["why"] or c["box"][0] < cur[-1]["box"][0] - 20
                    or c["box"][0] > cur[-1]["box"][2] + 20):
            if cur[0]["why"] in (None, OCR):
                b = [x["box"] for x in cur]
                words.append({"text": "".join(x["ch"] for x in cur), "chars": cur, "box": [
                    v * f / scale for v in (min(x[0] for x in b), min(x[1] for x in b),
                                            max(x[2] for x in b), max(x[3] for x in b))]})
            cur = []
        if not c["space"]:
            cur.append(c)
    ocr.compare(words, seen)
    _compare_tilted(im, words, f / scale)

    # visible print that is stored as something else
    shown = [w for w in words if w["chars"][0]["why"] is None]
    for w in ocr.runs([w for w in shown if _latin(w["text"])], ocr.DIFFERS):
        for c in w["chars"]:
            c["why"] = GLYPHS

    # invisible text layer of a scan
    layer = [w for w in words if w["chars"][0]["why"] == OCR]
    if layer:
        wrong = ocr.runs(layer, ocr.DIFFERS)
        loose = [w for w in layer if w["state"] in (ocr.DIFFERS, ocr.UNREAD)]
        extra = [c for c in chars if c["why"] == BLANK]
        unseen = _join(c["ch"] for c in chars if c["space"] or c["why"] in (OCR, BLANK))
        if set(content.signals(unseen)) - set(content.signals(ocr.text(seen))):
            # The instruction is only in the layer, not in the image. Short gaps belong to it.
            at = [n for n, w in enumerate(layer) if w["state"] in (ocr.DIFFERS, ocr.UNREAD)]
            wrong = [layer[m] for a, b in zip(at, at[1:] + at[-1:]) for m in range(a, b if b - a <= 3 else a + 1)]
            wrong += [layer[at[-1]]] if at else []
            for c in extra:
                c["why"] = LAYER
        for w in wrong:
            for c in w["chars"]:
                c["why"] = LAYER
        checked = [w for w in layer if w["state"] != ocr.SHORT]
        if not checked or sum(w["state"] == ocr.MATCH for w in checked) >= 0.7 * len(checked):
            for w in layer:  # confirmed: people see the same text in the image
                for c in w["chars"]:
                    c["why"] = None if c["why"] == OCR else c["why"]

    # text that exists only in the image
    boxes = [w["box"] for w in words]
    grid = defaultdict(list)
    for b in boxes:
        for gy in range(int(b[1] // 40), int(b[3] // 40) + 1):
            grid[gy].append(b)
    only = [s for s in seen if not any(
        b[0] - 4 < (s.box[0] + s.box[2]) / 2 < b[2] + 4 and b[1] - 4 < (s.box[1] + s.box[3]) / 2 < b[3] + 4
        for b in grid.get(int((s.box[1] + s.box[3]) / 2 // 40), ()))]
    pale = []
    if share > 0.01:
        for o in objs:
            R.FPDFPageObj_SetIsActive(o, False)
        bare = Image.fromarray(_render(page, f).astype(np.uint8))
        for o in objs:
            R.FPDFPageObj_SetIsActive(o, True)
        faint, pale = ocr.read_faint(bare, seen)
        if faint:
            t = ocr.text(faint)
            r.findings.append(Finding(HIDDEN, image.FAINT, where, t, alnum(t), number, [
                [w.box[0] / im.width, w.box[1] / im.height, w.box[2] / im.width, w.box[3] / im.height] for w in faint]))
    image_text = "\n".join(filter(None, (ocr.text(only), ocr.text(pale))))
    second = ""
    if share >= 0.3 and sum(len(w["text"]) for w in shown) < 200:
        problem, second = image_quality(im, seen, pale)
        if problem:
            r.findings.append(Finding(UNVERIFIED, problem, where, page=number))
    report_image_text(image_text, second, where, number, r)
    if share > 0.005:
        r.findings += [c for c in image._codes(im, where, number) if c.kind == SIDE]
    return image_text


def _compare_tilted(im, words, k):
    """Slanted and vertical words: rotate the image accordingly and compare again."""
    groups = defaultdict(list)
    for w in words:
        c = w["chars"]
        if w["state"] not in (ocr.DIFFERS, ocr.UNREAD) or len(c) < 4:
            continue
        (ax, ay), (bx, by) = (((q["box"][0] + q["box"][2]) / 2 * k, (q["box"][1] + q["box"][3]) / 2 * k)
                              for q in (c[0], c[-1]))
        angle = math.degrees(math.atan2(by - ay, bx - ax))
        size = min(min(q["box"][3] - q["box"][1], q["box"][2] - q["box"][0]) for q in c) * k
        if abs(angle) > 8 and math.hypot(bx - ax, by - ay) > max(12, 2 * size):
            groups[round(angle / 5) * 5].append((w, ax, ay, bx, by))
    ranked = sorted(groups.items(), key=lambda g: -sum(len(x[0]["text"]) for x in g[1]))
    for angle, items in ranked[:L.MAX_OCR_ANGLES]:
        if sum(len(x[0]["text"]) for x in items) < L.HIDDEN_MIN_CHARS:
            break
        turned = im.rotate(angle, expand=True, fillcolor="white", resample=Image.BICUBIC)
        a = math.radians(angle)

        def move(x, y):
            x, y = x - im.width / 2, y - im.height / 2
            return (x * math.cos(a) + y * math.sin(a) + turned.width / 2,
                    -x * math.sin(a) + y * math.cos(a) + turned.height / 2)

        again = []
        for w, ax, ay, bx, by in items:
            (x0, y0), (x1, y1) = move(ax, ay), move(bx, by)
            h = min(min(q["box"][3] - q["box"][1], q["box"][2] - q["box"][0]) for q in w["chars"]) * k / 2 + 4
            again.append({"text": w["text"], "of": w, "box": [x0 - h, min(y0, y1) - h, x1 + h, max(y0, y1) + h]})
        ocr.compare(again, ocr.read(turned, retry=False))
        for g in again:
            g["of"]["state"] = g["state"]


def image_quality(im, words, pale=(), strict=True):
    """(problem or "", text of the second reading)"""
    if not words and not pale:
        blank = np.asarray(im.convert("L").resize((100, 100), Image.BOX)).std() < 1.5
        return "" if blank else "Image page without readable text", ""
    agree, second = ocr.agreement(im, words)
    if pale and not words:
        return "", ocr.text(second)
    bad = [len(words) >= 5 and ocr.quality(words) < L.OCR_GOOD, agree < L.OCR_AGREE]
    if any(bad) if strict else all(bad):
        return "Scan too hard to read", ocr.text(second)
    return "", ocr.text(second)


def report_image_text(text, second, where, number, r):
    found = content.hits(text)
    found += [h for h in content.hits(second) if h[0] not in {n for n, _ in found}]
    for name, snippet in found:
        r.findings.append(Finding(VISIBLE_AI, f"Visible in the image: {name}", where, snippet, alnum(snippet), number))


def _latin(s):
    letters = [c for c in s if c.isalpha()]
    return len(letters) >= 3 and all(c < "\u0250" or "\ufb00" <= c <= "\ufb06" for c in letters)


def _chars(page, tp, w, h, scale):
    """All characters with pixel boxes (rotation and cropping taken into account)."""
    pw, ph = max(1, round(w * scale)), max(1, round(h * scale))
    out, cache, high = [], {}, None
    dx, dy = ctypes.c_int(), ctypes.c_int()
    big = 64  # subpixels, because the conversion returns integers

    def device(x, y):
        R.FPDF_PageToDevice(page, 0, 0, pw * big, ph * big, 0, x, y, dx, dy)
        return dx.value / big, dy.value / big

    for i in range(tp.count_chars()):
        code = R.FPDFText_GetUnicode(tp, i)
        if 0xD800 <= code < 0xDC00:
            high = code
            continue
        if 0xDC00 <= code < 0xE000:
            code = 0x10000 + ((high - 0xD800) << 10) + code - 0xDC00 if high else 0xFFFD
        high = None
        ch = chr(code) if code else "\ufffd"
        c = {"ch": ch, "space": ch.isspace() or R.FPDFText_IsGenerated(tp, i) == 1,
             "box": (0, 0, 0, 0), "pt": 99.0, "color": None, "mode": 0, "obj": 0}
        if not c["space"]:
            l, b, rr, t = tp.get_charbox(i)
            p, q = device(l, b), device(rr, t)
            c["box"] = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
            l, b, rr, t = tp.get_charbox(i, loose=True)
            c["pt"] = max(abs(t - b), abs(rr - l))  # maximum, so that rotated text is right
            obj = R.FPDFText_GetTextObject(tp, i)
            if obj:
                key = ctypes.cast(obj, ctypes.c_void_p).value
                if key not in cache:
                    mode = R.FPDFTextObj_GetTextRenderMode(obj)
                    cache[key] = (mode, _color(obj, mode in (1, 5)))
                c["mode"], c["color"] = cache[key]
                c["obj"] = key
        out.append(c)
    return out


def _visible(delta, bare, changed, color, letter):
    if not changed.any():
        return False
    seen = changed
    if color is not None:  # without a colour (pattern, gradient) any change counts
        want = np.array(color[:3], dtype=np.int32) - bare
        got = delta.astype(np.int32)
        dot = (want * got).sum(2)
        norm = np.sqrt((want ** 2).sum(2).astype(float) * (got ** 2).sum(2)) + 1e-6
        seen = changed & (dot / norm > 0.3) & (np.abs(want).max(2) >= L.MIN_CONTRAST)
    # If only a remnant sticks out from beneath a cover, the character is not readable.
    # Punctuation such as the colon never fills its box and is exempt.
    rows, cols = seen.any(1), seen.any(0)
    if not letter:
        return bool(rows.any())
    return bool(rows.any() and rows.mean() >= 0.45 and cols.mean() >= 0.35)


def _reason(c, bare):
    if c["mode"] == 3:
        return "Invisible text mode"
    if c["mode"] == 7:
        return "Text used only as a clipping mask"
    if c["color"]:
        if c["color"][3] < 26:
            return "Transparent text"
        if np.abs(bare.reshape(-1, 3).mean(0) - np.array(c["color"][:3])).max() < 40:
            return "Font colour same as background"
    return "Covered, clipped or layer switched off"


def _overlaps(chars):
    """Characters with other characters of similar size on top."""
    grid = defaultdict(list)
    pts = [(k, c) for k, c in enumerate(chars) if not c["space"] and c["ch"].isalnum()]
    for k, c in pts:
        x0, y0, x1, y1 = c["box"]
        grid[int((x0 + x1) / 2 // 8), int((y0 + y1) / 2 // 8)].append(k)
    hit = set()
    for k, c in pts:
        x0, y0, x1, y1 = c["box"]
        size = max(y1 - y0, 0.1)
        if x1 - x0 > 200 or size > 200:
            continue
        for gx in range(int(x0 // 8), int(x1 // 8) + 1):
            for gy in range(int(y0 // 8), int(y1 // 8) + 1):
                for j in grid.get((gx, gy), ()):
                    o = chars[j]
                    if abs(j - k) <= 3 or o["ch"].lower() == c["ch"].lower() or o["obj"] == c["obj"]:
                        continue
                    a, b, d, e = o["box"]
                    mx, my, os = (a + d) / 2, (b + e) / 2, max(e - b, 0.1)
                    if x0 < mx < x1 and y0 < my < y1 and 1 / 3 < os / size < 3:
                        hit.update((j, k))
    return hit if len(hit) >= 2 * L.HIDDEN_MIN_CHARS else set()


def _image_share(page, w, h):
    area = 0
    for o in page.get_objects(filter=[R.FPDF_PAGEOBJ_IMAGE]):
        l, b, r, t = o.get_bounds()
        area += max(0, min(r, w) - max(l, 0)) * max(0, min(t, h) - max(b, 0))
    return area / (w * h)


def _ocr_plausibility(chars, bare):
    """OCR text must lie on image content. Words on a blank area are additions."""
    word = []
    for c in chars + [{"space": True, "why": None}]:
        if c["space"] or c["why"] != OCR:
            if word:
                x0, y0 = min(b["box"][0] for b in word), min(b["box"][1] for b in word)
                x1, y1 = max(b["box"][2] for b in word), max(b["box"][3] for b in word)
                pad = (y1 - y0) * 0.6
                region = bare[max(0, int(y0 - pad)):int(y1 + pad) + 1, max(0, int(x0)):int(x1) + 1]
                if region.size == 0 or int(region.max()) - int(region.min()) < 60:
                    for b in word:
                        b["why"] = BLANK
            word = []
        else:
            word.append(c)


def _join(parts):
    # PDFium uses U+0002 for hyphens at the end of a line.
    return re.sub("\x02\\s*", "", "".join(parts)).replace("\r\n", "\n").replace("\r", "\n")


def _collect(chars, page, pw, ph, r):
    groups = defaultdict(lambda: {"text": [], "boxes": []})
    last = None
    for c in chars:
        if c["space"]:
            if last:
                groups[last]["text"].append(" ")
            continue
        why = c["why"]
        if why:
            g = groups[why]
            if last != why:
                g["text"].append(" ")
            g["text"].append(c["ch"])
            x0, y0, x1, y1 = c["box"]
            b = g["boxes"]
            if b and last == why and abs(b[-1][1] - y0) < 14 and -4 < x0 - b[-1][2] < 24:
                b[-1] = [b[-1][0], min(b[-1][1], y0), x1, max(b[-1][3], y1)]
            else:
                b.append([x0, y0, x1, y1])
        last = why
    for why, g in groups.items():
        text = " ".join("".join(g["text"]).split())
        boxes = [[max(0, b[0] / pw), max(0, b[1] / ph), min(1, b[2] / pw), min(1, b[3] / ph)]
                 for b in g["boxes"] if why != OFF][:200]
        if why == OCR:
            f = Finding(UNVERIFIED, "Text layer of the scan not confirmed by OCR",
                        f"Page {page}", text, alnum(text), page)
        else:
            f = Finding(HIDDEN, why, f"Page {page}", text, alnum(text), page, boxes)
        if f.chars:  # punctuation and decorative characters alone are not a finding
            r.findings.append(f)


def _save_image(arr, boxes, path):
    im = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    for x0, y0, x1, y1 in boxes:
        d.rectangle([x0 * im.width - 4, y0 * im.height - 4, x1 * im.width + 4, y1 * im.height + 4],
                    outline=(200, 30, 30), width=3)
    if im.width > 1200:
        im = im.resize((1200, round(im.height * 1200 / im.width)))
    im.save(path, optimize=True)


def _structure(path, r):
    """Content beside the page text: metadata, annotations, fields, attachments."""
    def side(name, text, where, page=None):
        text = str(text).strip()
        if text:
            r.findings.extend(unicode_.scan(text, where, page))
            if content.signals(text) or name != "Metadata" or len(text) > 400:
                r.findings.append(Finding(SIDE, name, where, text[:4000], alnum(text), page))

    try:
        with pikepdf.open(path) as pdf:
            for k, v in (pdf.docinfo.items() if pdf.trailer.get("/Info") is not None else ()):
                side("Metadata", v, f"Metadata field {k}")
            if "/Metadata" in pdf.Root:
                raw = bytes(pdf.Root.Metadata.read_bytes())[:200_000].decode("utf-8", "replace")
                side("Metadata", " ".join(re.sub(r"<[^>]*>", " ", raw).split())[:20000]
                     if content.signals(re.sub(r"<[^>]*>", " ", raw)) else "", "XMP metadata")
            for n, page in enumerate(pdf.pages, 1):
                for a in page.get("/Annots", []) or []:
                    if not isinstance(a, pikepdf.Dictionary):
                        continue
                    for key in ("/Contents", "/V", "/TU"):
                        if isinstance(a.get(key), pikepdf.String):
                            side("Form field" if key != "/Contents" else "Annotation", a[key], f"Page {n}", n)
            if len(pdf.attachments):
                r.findings.append(Finding(UNVERIFIED, "Embedded files", "Document",
                                          ", ".join(list(pdf.attachments)[:20])))
            names = pdf.Root.get("/Names")
            if names is not None and "/JavaScript" in names:
                r.findings.append(Finding(SIDE, "JavaScript in the PDF", "Document", "contains a script"))
    except pikepdf.PasswordError as e:
        raise NotScannable("PDF is encrypted") from e
    except (pikepdf.PdfError, ValueError, TypeError, AttributeError) as e:
        r.errors.append(f"Structure not completely readable ({type(e).__name__})")
