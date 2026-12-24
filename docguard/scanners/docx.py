"""DOCX scan working directly on the OOXML.

Determines the effective formatting of every text run (defaults, styles,
direct settings) and compares font colour and background.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from collections import defaultdict
from pathlib import Path

from lxml import etree

from PIL import Image

from .. import content, limits as L, ocr
from ..model import HIDDEN, SIDE, UNVERIFIED, VISIBLE_AI, Finding, NotScannable, ScanResult, alnum
from . import unicode_

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
UNKNOWN = "unknown"
HIGHLIGHT = {"black": "000000", "blue": "0000FF", "cyan": "00FFFF", "green": "00FF00", "magenta": "FF00FF",
             "red": "FF0000", "yellow": "FFFF00", "white": "FFFFFF", "darkBlue": "000080", "darkCyan": "008080",
             "darkGreen": "008000", "darkMagenta": "800080", "darkRed": "800000", "darkYellow": "808000",
             "darkGray": "808080", "lightGray": "C0C0C0"}
PARTS = [("word/document.xml", "Main text"), ("word/header", "Header"), ("word/footer", "Footer"),
         ("word/footnotes", "Footnote"), ("word/endnotes", "Endnote")]


def _parse(data):
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True,
                                                  load_dtd=False, huge_tree=False))


def scan(path: Path, image_dir=None) -> ScanResult:
    r = ScanResult(not_covered=["Image comparison of the rendered document (the scan is based on formatting)",
                                "Text in vector images (EMF, WMF)", "Contents of embedded files"])
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > L.MAX_ZIP_ENTRIES or sum(i.file_size for i in infos) > L.MAX_UNZIPPED_BYTES:
                raise NotScannable("File is too large when unpacked")
            if any(i.flag_bits & 1 for i in infos):
                raise NotScannable("DOCX is encrypted")
            names = [i.filename for i in infos]
            if len(set(names)) != len(names):
                raise NotScannable("File contains duplicate entries")
            if "word/document.xml" not in names:
                raise NotScannable("Not a valid Word document")
            _Doc(z, names, r).run()
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError, EOFError, NotImplementedError) as e:
        raise NotScannable("DOCX is damaged or encrypted") from e
    if not ocr.available():
        r.not_covered.append("Text in images (Windows OCR is missing on this computer)")
    return r


def _on(el):
    return el is not None and el.get(W + "val", "true").lower() not in ("0", "false", "off", "none")


def _rgb(s):
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4)) if s and re.fullmatch(r"[0-9A-Fa-f]{6}", s) else None


class _Doc:
    def __init__(self, z, names, r):
        self.z, self.names, self.r = z, names, r
        self.theme = self._theme()
        self.styles, self.default_r, self.default_p = {}, None, None
        if "word/styles.xml" in names:
            root = _parse(z.read("word/styles.xml"))
            self.default_r = root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
            for s in root.findall(W + "style"):
                self.styles[s.get(W + "styleId")] = s
                if s.get(W + "type") == "paragraph" and s.get(W + "default") in ("1", "true"):
                    self.default_p = s.get(W + "styleId")
        self.visible, self.hidden = [], defaultdict(list)

    def _theme(self):
        name = next((n for n in self.names if re.fullmatch(r"word/theme/theme\d*\.xml", n)), None)
        out = {}
        if name:
            for el in _parse(self.z.read(name)).iter(A + "clrScheme"):
                for c in el:
                    v = c[0].get("lastClr") or c[0].get("val") if len(c) else None
                    out[etree.QName(c).localname] = v
        alias = {"background1": "lt1", "text1": "dk1", "background2": "lt2", "text2": "dk2", "light1": "lt1",
                 "dark1": "dk1", "light2": "lt2", "dark2": "dk2", "bg1": "lt1", "tx1": "dk1", "bg2": "lt2",
                 "tx2": "dk2", "hyperlink": "hlink", "followedHyperlink": "folHlink"}
        return {**out, **{k: out.get(v) for k, v in alias.items()}}

    # ---- effective formatting ----
    def _chain(self, sid):
        seen = []
        while sid in self.styles and sid not in seen:
            seen.append(sid)
            b = self.styles[sid].find(W + "basedOn")
            sid = b.get(W + "val") if b is not None else None
        return [self.styles[s] for s in reversed(seen)]

    def _rprs(self, run):
        """Formatting settings in ascending priority."""
        out = [self.default_r]
        p = next((a for a in run.iterancestors(W + "p")), None)
        ps = p.find(f"{W}pPr/{W}pStyle") if p is not None else None
        out += [s.find(W + "rPr") for s in self._chain(ps.get(W + "val") if ps is not None else self.default_p)]
        own = run.find(W + "rPr")
        rs = own.find(W + "rStyle") if own is not None else None
        if rs is not None:
            out += [s.find(W + "rPr") for s in self._chain(rs.get(W + "val"))]
        out.append(own)
        return [x for x in out if x is not None], p

    def _color(self, el, val, theme, tint, shade):
        name = el.get(W + theme)
        if name:
            base = _rgb(self.theme.get(name))
            if base:
                t, s = el.get(W + tint), el.get(W + shade)
                if t:
                    f = int(t, 16) / 255
                    base = tuple(round(c * f + 255 * (1 - f)) for c in base)
                if s:
                    base = tuple(round(c * int(s, 16) / 255) for c in base)
                return base
        return _rgb(el.get(W + val))

    def _shade(self, shd):
        if shd is None or shd.get(W + "val") == "nil":
            return None
        if shd.get(W + "val") == "solid":
            return self._color(shd, "color", "themeColor", "themeTint", "themeShade") or (0, 0, 0)
        if (shd.get(W + "val") or "clear") != "clear":
            return UNKNOWN
        return self._color(shd, "fill", "themeFill", "themeFillTint", "themeFillShade")

    def _background(self, run, rprs, p):
        for x in reversed(rprs):
            h = x.find(W + "highlight")
            if h is not None and h.get(W + "val") != "none":
                return _rgb(HIGHLIGHT.get(h.get(W + "val"))) or UNKNOWN
            c = self._shade(x.find(W + "shd"))
            if c:
                return c
        if p is not None:
            ps = p.find(f"{W}pPr/{W}pStyle")
            cands = [s.find(f"{W}pPr/{W}shd") for s in self._chain(ps.get(W + "val") if ps is not None else self.default_p)]
            for shd in [p.find(f"{W}pPr/{W}shd")] + cands[::-1]:
                c = self._shade(shd)
                if c:
                    return c
        for a in run.iterancestors():
            if a.tag == W + "tc":
                c = self._shade(a.find(f"{W}tcPr/{W}shd"))
                if c:
                    return c
            elif a.tag == W + "tbl":
                c = self._shade(a.find(f"{W}tblPr/{W}shd"))
                if c:
                    return c
                st = a.find(f"{W}tblPr/{W}tblStyle")
                if st is not None and any(self._shade(s) for x in self._chain(st.get(W + "val")) for s in x.iter(W + "shd")):
                    return UNKNOWN  # cell colour depends on the table style
            elif a.tag == WPS + "wsp":
                sp = a.find(WPS + "spPr")
                if sp is not None and sp.find(A + "noFill") is None:
                    fill = sp.find(f"{A}solidFill/{A}srgbClr")
                    if fill is not None:
                        return _rgb(fill.get("val")) or UNKNOWN
                    return UNKNOWN
            elif a.tag.endswith("}textbox"):
                return UNKNOWN  # older VML form
        return (255, 255, 255)

    def _why(self, run):
        rprs, p = self._rprs(run)

        def last(tag):
            return next((x.find(W + tag) for x in reversed(rprs) if x.find(W + tag) is not None), None)

        if _on(last("vanish")) or _on(last("specVanish")):
            return "Formatted as hidden"
        sz = last("sz")
        if sz is not None and (sz.get(W + "val") or "").isdigit() and int(sz.get(W + "val")) / 2 < L.MIN_FONT_PT:
            return "Micro font"
        scale = last("w")
        if scale is not None and re.fullmatch(r"\d+%?", scale.get(W + "val") or "") and int(scale.get(W + "val").strip("%")) <= 10:
            return "Font squeezed to an unreadable width"
        for a in run.iterancestors():
            if a.tag == W + "p":
                sp = a.find(f"{W}pPr/{W}spacing")
                if sp is not None and sp.get(W + "lineRule") == "exact" and (sp.get(W + "line") or "").isdigit() \
                        and int(sp.get(W + "line")) < L.MIN_FONT_PT * 20:
                    return "Line height close to zero"
            elif a.tag == W + "tr":
                h = a.find(f"{W}trPr/{W}trHeight")
                if h is not None and h.get(W + "hRule") == "exact" and (h.get(W + "val") or "").isdigit() \
                        and int(h.get(W + "val")) < L.MIN_FONT_PT * 20:
                    return "Table row with a height close to zero"
            elif a.tag == WP + "anchor":
                ext = a.find(WP + "extent")
                size = [int(ext.get(k, 0)) for k in ("cx", "cy")] if ext is not None else [0, 0]
                off = [a.find(f"{WP}{k}/{WP}posOffset") for k in ("positionH", "positionV")]
                for o, s in zip(off, size):
                    # further out than one page plus its own size (30 cm)
                    if o is not None and not -s - 914400 * 2 < int(o.text or 0) < 30 * 360000:
                        return "Text box outside the page"
        col = last("color")
        fg = self._color(col, "val", "themeColor", "themeTint", "themeShade") if col is not None else None
        if fg:  # with "automatic", Word itself picks a colour that suits the background
            bg = self._background(run, rprs, p)
            if bg == UNKNOWN:
                if min(fg) > 230:
                    return "?"
            elif max(abs(x - y) for x, y in zip(fg, bg)) < L.MIN_CONTRAST:
                return "Font colour same as background"
        return None

    # ---- walk through the document ----
    def run(self):
        for name in self.names:
            where = next((lab for pre, lab in PARTS if name.startswith(pre) and name.endswith(".xml")
                          and "/" not in name[len("word/"):]), None)
            if where:
                self._part(_parse(self.z.read(name)), where)
        self._side()
        text = "".join(self.visible)
        images = self._images(alnum(text))
        self.r.visible_text = text + "".join(f"\n{t}" for t in images)
        for name, snippet in content.hits(text):
            self.r.findings.append(Finding(VISIBLE_AI, f"Visible: {name}", "Document", snippet, alnum(snippet)))

    def _text(self, run):
        out = []
        for t in run:
            if t.tag in (W + "t", W + "delText"):
                out.append(t.text or "")
            elif t.tag in (W + "tab", W + "br", W + "cr"):
                out.append(" ")
            elif t.tag == W + "sym":
                out.append("\ufffd")
        return "".join(out)

    def _part(self, root, where):
        groups, deleted, fields, unsure, everything = defaultdict(list), [], [], [], []
        fallback, choice = [], []
        for el in root.iter(W + "p", W + "r", W + "instrText"):
            if el.tag == W + "p":
                self.visible.append("\n")
                everything.append("\n")
                for g in groups.values():
                    g.append(" ")
                continue
            if el.tag == W + "instrText":
                fields.append(el.text or "")
                continue
            text = self._text(el)
            if not text:
                continue
            in_fallback = any(a.tag == MC + "Fallback" for a in el.iterancestors())
            if in_fallback:
                fallback.append(text)
                continue
            if any(a.tag == MC + "Choice" for a in el.iterancestors()):
                choice.append(text)
            everything.append(text)
            if any(a.tag in (W + "del", W + "moveFrom") for a in el.iterancestors()):
                deleted.append(text)
                continue
            why = self._why(el)
            if why == "?":
                unsure.append(text)
                self.visible.append(text)
            elif why:
                groups[why].append(text)
            else:
                self.visible.append(text)
        self.visible.append("\n")
        for why, parts in groups.items():
            t = " ".join("".join(parts).split())
            if t:
                self.r.findings.append(Finding(HIDDEN, why, where, t, alnum(t)))
        squash = lambda parts: re.sub(r"\s+", "", "".join(parts))
        if fallback and squash(fallback) not in squash(choice):
            t = " ".join("".join(fallback).split())
            self.r.findings.append(Finding(HIDDEN, "Different text in fallback content", where, t, alnum(t)))
        self._aside("Deleted text in tracked changes", deleted, where)
        self._aside("White font, background not certain", unsure, where)
        f = " ".join(fields)
        if content.signals(f):
            self._aside("Field code", [f], where)
        self.r.findings += unicode_.scan("".join(everything) + f, where)
        for el in root.iter(WP + "docPr"):
            alt = " ".join(filter(None, (el.get("descr"), el.get("title"))))
            if content.signals(alt) or len(alt) > 400:
                self._aside("Alternative text of an image", [alt], where)
        self.r.findings += [Finding(HIDDEN, "Additional content beside the text (altChunk)", where, "embedded document", L.HIDDEN_MIN_CHARS)
                            for _ in root.iter(W + "altChunk")]

    def _aside(self, name, parts, where):
        t = " ".join("".join(parts).split())
        if t:
            self.r.findings.append(Finding(SIDE, name, where, t[:4000], alnum(t)))

    def _images(self, body_chars):
        """Text recognition in all embedded images."""
        from . import image
        from .pdf import image_quality
        names = sorted(n for n in self.names if re.match(r"word/(?:[^/]+/)*media/[^/]+$", n))
        out = []
        if len(names) > L.MAX_OCR_IMAGES and ocr.available():
            self.r.errors.append(f"More than {L.MAX_OCR_IMAGES} images, not all scanned")
        for n in names[:L.MAX_OCR_IMAGES]:
            where, data = f"Image {posixpath.basename(n)}", self.z.read(n)
            if n.lower().endswith(".svg"):
                t = " ".join(x for x in _parse(data).itertext() if x.strip())
                if content.signals(t):
                    self._aside("Text in vector image", [t], where)
                continue
            if n.lower().endswith((".emf", ".wmf")):
                self.r.findings.append(Finding(SIDE, "Vector image not scanned for text", where))
                continue
            if not ocr.available():
                if body_chars < 200:
                    self.r.findings.append(Finding(UNVERIFIED, "Image not scanned for text", where))
                continue
            try:
                # Only allow raster formats that Pillow decodes itself.
                im = Image.open(io.BytesIO(data), formats=image.FORMATS)
                if im.width * im.height > L.MAX_IMAGE_PIXELS:
                    raise ValueError("Image too large")
                if getattr(im, "n_frames", 1) > 1:
                    self.r.findings.append(Finding(UNVERIFIED, "Image with several frames", where))
                im.load()
                inside, _, _ = image.file_findings(data, im, im.format)
                rgb, found, t, words, pale = image.pixels(im, where)
            except image.ERRORS:
                self.r.findings.append(Finding(UNVERIFIED, "Image not readable", where))
                continue
            for f in inside:
                f.where = f"{where}, {f.where}"
            self.r.findings += inside + found
            if rgb.width * rgb.height > 400_000 and (body_chars < 200 or len(words) > 20):
                problem, second = image_quality(rgb, words, pale, strict=image._noise(rgb) >= 1.5)
                if problem and (words or body_chars < 200):
                    self.r.findings.append(Finding(UNVERIFIED, problem, where))
                self.r.findings += image.visible_hits(second, where, None, {f.technique for f in found})
            if t:
                out.append(t)
        return out

    def _side(self):
        for n in self.names:
            if re.fullmatch(r"word/comments\.xml", n):
                t = ["".join(x.itertext()) + " " for x in _parse(self.z.read(n)).iter(W + "comment")]
                self._aside("Comment", t, "Comments")
                self.r.findings += unicode_.scan("".join(t), "Comments")
            elif n.startswith("docProps/") and n.endswith(".xml") or re.fullmatch(r"customXml/item\d+\.xml", n):
                t = " ".join(x for x in _parse(self.z.read(n)).itertext() if x.strip())
                self.r.findings += unicode_.scan(t, "Metadata")
                if content.signals(t):
                    self._aside("Metadata", [t], posixpath.basename(n))
            elif n.startswith("word/embeddings/") and not n.endswith("/"):
                self.r.findings.append(Finding(UNVERIFIED, "Embedded file", "Document", posixpath.basename(n)))
            elif n.endswith("vbaProject.bin"):
                self.r.findings.append(Finding(SIDE, "Contains macros", "Document", "VBA project"))
