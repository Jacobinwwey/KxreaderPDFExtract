"""把抽出来的页面位图 / 文字矩形重新拼成一份干净的 PDF。

页面用的是引擎解密后按 300dpi 渲染、再二值化的位图（FlateDecode，1bit 灰度），
照片页走 JPEG。文字层是可选的：把原书 OCR 的文字按行框以"渲染模式 3"（不可见）
写回去，版面仍然只有图，但搜索、复制、选中都正常。
"""

from __future__ import annotations

import hashlib
import time
import zlib


def _pdf_utf16(text: str) -> bytes:
    """PDF 文本串：UTF-16BE + BOM，十六进制写法（必须以 > 收尾）。"""
    raw = text.encode("utf-16-be")
    return b"<FEFF" + raw.hex().upper().encode() + b">"


def _cjk(ch: str) -> bool:
    return ord(ch) > 0x2E7F


def _est_width(text: str, size: float) -> float:
    w = 0.0
    for ch in text:
        w += size * (1.0 if _cjk(ch) else 0.52)
    return w


class Page:
    __slots__ = ("width", "height", "kind", "px_w", "px_h", "data", "texts")

    def __init__(self, width, height, kind, px_w, px_h, data, texts=None):
        self.width = width
        self.height = height
        self.kind = kind          # "bw" | "gray"
        self.px_w = px_w
        self.px_h = px_h
        self.data = data          # 已压缩的位图数据（flate / jpeg）
        self.texts = texts or []  # [(text, (l, b, r, t)), ...]


class PDFWriter:
    def __init__(self, title: str = "", creator: str = "KXDecrypt"):
        self.objects: list[bytes | None] = []
        self.title = title
        self.creator = creator

    # ---- 对象池 ----------------------------------------------------
    def _reserve(self) -> int:
        self.objects.append(None)
        return len(self.objects)

    def _set(self, num: int, body: bytes) -> None:
        self.objects[num - 1] = body

    @staticmethod
    def _stream(dict_body: bytes, data: bytes) -> bytes:
        return b"<< " + dict_body + b" /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"

    # ---- 主流程 ----------------------------------------------------
    def build(self, pages: list[Page], outline: list[tuple[int, str, int]] | None,
              include_text: bool, path: str) -> dict:
        cat = self._reserve()
        pages_num = self._reserve()
        outlines_num = self._reserve() if outline else 0
        font_num = cid_num = fd_num = 0
        if include_text:
            font_num = self._reserve()
            cid_num = self._reserve()
            fd_num = self._reserve()

        kids: list[int] = []
        for idx, page in enumerate(pages):
            if page is None:
                kids.append(self._blank_page(pages_num))
                continue
            img_num = self._reserve()
            content = self._page_content(page, include_text and bool(page.texts))
            content_num = self._reserve()
            page_num = self._reserve()
            kids.append(page_num)

            if page.kind == "bw":
                dict_body = (
                    b"/Type /XObject /Subtype /Image /Width %d /Height %d "
                    b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /FlateDecode "
                    b"/Decode [0 1]" % (page.px_w, page.px_h)
                )
            else:
                dict_body = (
                    b"/Type /XObject /Subtype /Image /Width %d /Height %d "
                    b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"
                    % (page.px_w, page.px_h)
                )
            self._set(img_num, self._stream(dict_body, page.data))
            self._set(content_num, self._stream(b"", content))

            res = b"<< /XObject << /Im0 %d 0 R >> /ProcSet [/PDF /ImageB /ImageC /Text]" % img_num
            if font_num:
                res += b" /Font << /F1 %d 0 R >>" % font_num
            res += b" >>"
            self._set(page_num, (
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.3f %.3f] "
                b"/Resources %s /Contents %d 0 R >>"
                % (pages_num, page.width, page.height, res, content_num)
            ))

        self._set(pages_num, (
            b"<< /Type /Pages /Count %d /Kids [%s] >>"
            % (len(kids), b" ".join(b"%d 0 R" % k for k in kids))
        ))

        if include_text and font_num:
            self._set(font_num, (
                b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light "
                b"/Encoding /UniGB-UCS2-H /DescendantFonts [%d 0 R] >>" % cid_num
            ))
            self._set(cid_num, (
                b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
                b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 2 >> "
                b"/FontDescriptor %d 0 R /DW 1000 /W [32 126 500] >>" % fd_num
            ))
            self._set(fd_num, (
                b"<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 "
                b"/FontBBox [-25 -254 1000 880] /ItalicAngle 0 /Ascent 880 /Descent -120 "
                b"/CapHeight 700 /StemV 80 >>"
            ))

        cat_body = b"<< /Type /Catalog /Pages %d 0 R /Lang (zh-CN)" % pages_num
        if outlines_num:
            cat_body += b" /Outlines %d 0 R" % outlines_num
        cat_body += b" >>"
        self._set(cat, cat_body)

        if outlines_num:
            self._build_outline(outlines_num, outline, kids, pages)

        info_num = self._reserve()
        self._set(info_num, (
            b"<< /Title " + _pdf_utf16(self.title or "untitled") +
            b" /Creator " + _pdf_utf16(self.creator) +
            b" /Producer " + _pdf_utf16("KXDecrypt / Foxit WebPDF raster export") +
            b" /ModDate (D:%s+08'00') >>" % time.strftime("%Y%m%d%H%M%S").encode()
        ))

        self._write(path, cat, info_num)
        return {"pages": len(kids), "objects": len(self.objects), "path": path}

    # ---- 页面内容 --------------------------------------------------
    def _page_content(self, page: Page, with_text: bool) -> bytes:
        out = [
            b"q\n%.3f 0 0 %.3f 0 0 cm\n/Im0 Do\nQ\n"
            % (page.width, page.height)
        ]
        if not with_text:
            return b"".join(out)

        ops = [b"BT\n3 Tr\n"]
        cur_size = None
        for text, rect in page.texts:
            text = (text or "").strip()
            if not text:
                continue
            l, b, r, t = rect
            box_w = max(r - l, 0.1)
            box_h = max(t - b, 0.1)
            lines = [ln for ln in text.replace("\r", "\n").split("\n") if ln.strip()]
            if not lines:
                continue
            line_h = box_h / len(lines)
            size = min(line_h * 0.80, 40.0)
            if size < 0.8:
                size = 0.8
            if cur_size is None or abs(cur_size - size) > 0.05:
                ops.append(b"/F1 %.2f Tf\n" % size)
                cur_size = size
            for k, line in enumerate(lines):
                y = t - (k + 1) * line_h + line_h * 0.22
                est = _est_width(line, size)
                squeeze = 100.0
                if est > box_w > 0:
                    squeeze = max(20.0, 100.0 * box_w / est)
                if squeeze < 99.0:
                    ops.append(b"%.1f Tz\n" % squeeze)
                hexed = line.encode("utf-16-be").hex().upper().encode()
                ops.append(b"1 0 0 1 %.2f %.2f Tm <%s> Tj\n" % (l, y, hexed))
                if squeeze < 99.0:
                    ops.append(b"100 Tz\n")
        ops.append(b"ET\n")
        out.append(b"".join(ops))
        return b"".join(out)

    def _blank_page(self, pages_num: int) -> int:
        content_num = self._reserve()
        page_num = self._reserve()
        self._set(content_num, self._stream(b"", b""))
        self._set(page_num, (
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 367.76 550.8] "
            b"/Resources << >> /Contents %d 0 R >>" % (pages_num, content_num)
        ))
        return page_num

    # ---- 书签 ------------------------------------------------------
    def _build_outline(self, root_num: int, items, kids, pages):
        # (level, title, page_index) -> 树
        root = {"kids": [], "num": root_num, "parent": None}
        stack = [(0, root)]
        for level, title, page_idx in items:
            node = {"title": title, "page": page_idx, "kids": [], "parent": None}
            while len(stack) > 1 and stack[-1][0] >= level:
                stack.pop()
            parent = stack[-1][1]
            node["parent"] = parent
            parent["kids"].append(node)
            stack.append((level, node))
            node["num"] = self._reserve()

        def walk(node):
            for i, kid in enumerate(node["kids"]):
                walk(kid)

        walk(root)

        def fill(node):
            body = [b"<< /Title " + _pdf_utf16(node["title"] or " ")]
            body.append(b" /Parent %d 0 R" % node["parent"]["num"])
            siblings = node["parent"]["kids"]
            idx = siblings.index(node)
            if idx > 0:
                body.append(b" /Prev %d 0 R" % siblings[idx - 1]["num"])
            if idx + 1 < len(siblings):
                body.append(b" /Next %d 0 R" % siblings[idx + 1]["num"])
            if node["kids"]:
                body.append(b" /First %d 0 R /Last %d 0 R" % (node["kids"][0]["num"], node["kids"][-1]["num"]))
                body.append(b" /Count %d" % _descendants(node))
            if node["page"] is not None and 0 <= node["page"] < len(kids):
                top = pages[node["page"]].height if pages[node["page"]] else 550.8
                body.append(b" /Dest [%d 0 R /XYZ 0 %.2f null]" % (kids[node["page"]], top))
            body.append(b" >>")
            self._set(node["num"], b"".join(body))
            for kid in node["kids"]:
                fill(kid)

        def _descendants(node):
            n = len(node["kids"])
            for kid in node["kids"]:
                n += _descendants(kid)
            return n

        for kid in root["kids"]:
            fill(kid)
        body = [b"<< /Type /Outlines"]
        if root["kids"]:
            body.append(b" /First %d 0 R /Last %d 0 R" % (root["kids"][0]["num"], root["kids"][-1]["num"]))
            body.append(b" /Count %d" % _descendants(root))
        body.append(b" >>")
        self._set(root_num, b"".join(body))

    # ---- 落盘 ------------------------------------------------------
    def _write(self, path: str, root_num: int, info_num: int) -> None:
        with open(path, "wb") as f:
            f.write(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
            offsets = [0] * (len(self.objects) + 1)
            for num, body in enumerate(self.objects, start=1):
                if body is None:
                    body = b"null"
                offsets[num] = f.tell()
                f.write(b"%d 0 obj\n" % num)
                f.write(body)
                f.write(b"\nendobj\n")
            xref_at = f.tell()
            f.write(b"xref\n0 %d\n" % (len(self.objects) + 1))
            f.write(b"0000000000 65535 f \n")
            for num in range(1, len(self.objects) + 1):
                f.write(b"%010d 00000 n \n" % offsets[num])
            digest = hashlib.md5(path.encode("utf-8", "replace") + str(time.time()).encode()).hexdigest().upper()
            f.write(
                b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R "
                b"/ID [<%s> <%s>] >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(self.objects) + 1, root_num, info_num,
                   digest.encode(), digest.encode(), xref_at)
            )


def flatten_outline(tree: dict | None, max_depth: int = 6) -> list[tuple[int, str, int]]:
    """把引擎返回的书签 JSON 拍平成 [(level, title, page_index)]。"""
    out: list[tuple[int, str, int]] = []

    def walk(node, level):
        for child in (node or {}).get("children") or []:
            title = (child.get("title") or "").strip()
            page = child.get("page")
            if title and isinstance(page, int) and level <= max_depth:
                out.append((level, title, page))
            walk(child, level + 1)

    walk(tree or {}, 1)
    return out


def normalize_levels(items: list[tuple[int, str, int]]) -> list[tuple[int, str, int]]:
    out = []
    last = 0
    for level, title, page in items:
        level = max(1, min(level, last + 1))
        out.append((level, title, page))
        last = level
    return out


def parse_bw_page(raw: bytes, width: int, height: int, expect_size: int | None = None) -> bytes:
    """校验并原样返回 1bit 位图数据（页面里已用 zlib 压缩）。"""
    data = raw
    # 已经是 zlib 流；万一不是（比如浏览器给了 raw deflate），补一个 zlib 头
    if not data[:1] in (b"\x78",):
        if expect_size:
            data = zlib.compress(zlib.decompress(data, -15), 9)
    return data
