"""快速自检：只抓前 N 页，顺便验证 PDF 生成器。

    python tests/smoke_test.py "D:\\path\\book.pdf" [页数]

不打网络、不动 DRM 接口，只验证「启动 KXReader → 注入 → 抽页 → 生成 PDF」这条链路。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kxdecrypt import kxreader                      # noqa: E402
from kxdecrypt.pdfwriter import PDFWriter, Page      # noqa: E402
from kxdecrypt.sink import SinkServer                # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    pdf = os.path.abspath(sys.argv[1])
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 3

    workdir = tempfile.mkdtemp(prefix="kx_smoke_")
    sink = SinkServer(workdir)
    port = sink.start()
    print("sink on", port)

    kxreader.kill_running()
    session = kxreader.KXSession(kxreader.find_kxreader(), pdf, keep_open=True)
    session.start()
    print("pages:", session.total_pages, "sizes:", session.page_sizes[:2])
    try:
        script = open(os.path.join(HERE, "kxdecrypt", "extract.js"), encoding="utf-8").read()
        session.inject(script.replace("__SINK__", sink.base_url))
        scale = 300 / 72.0
        for i in range(min(n, session.total_pages)):
            r = session.call_page("page", i, scale, 170, True)
            print("page", i, json.dumps(r)[:180])
        print("status:", sink.status())
        print("toc:", json.dumps(session.call_page("toc"))[:100])
    finally:
        session.close()
        sink.stop()
        kxreader.kill_running()

    # 用抽到的页生成一份 PDF
    meta = sink.load_pages()
    pages = []
    for rec in meta:
        ext = "bw" if rec["kind"] == "bw" else "jpg"
        data = open(os.path.join(sink.pages_dir, "%05d.%s" % (rec["i"], ext)), "rb").read()
        texts = []
        tp = os.path.join(sink.text_dir, "%05d.json" % rec["i"])
        if os.path.exists(tp):
            texts = [(it["t"], tuple(it["r"])) for it in json.load(open(tp, encoding="utf-8"))]
        pages.append(Page(rec["ptw"] or rec["w"] * 0.24, rec["pth"] or rec["h"] * 0.24,
                          rec["kind"], rec["w"], rec["h"], data, texts))

    out = os.path.join(workdir, "smoke.pdf")
    PDFWriter(title="smoke").build(pages, [], include_text=True, path=out)
    print("built:", out, os.path.getsize(out), "bytes, pages", len(pages))

    try:
        import pymupdf  # 可选，装了才校验

        d = pymupdf.open(out)
        print("mupdf ok, pages", d.page_count,
              "text page0 len", len(d.load_page(0).get_text()))
    except ImportError:
        print("(未安装 pymupdf，跳过渲染校验)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
