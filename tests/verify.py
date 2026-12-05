"""成品自检（只用标准库）。

    python tests/verify.py 输出.pdf [另一个.pdf ...]

检查：页数、是否还有加密字典、书签条数、文字层是否存在。
"""

from __future__ import annotations

import os
import re
import sys


def verify(path: str) -> int:
    if not os.path.isfile(path):
        print("  [FAIL] 文件不存在")
        return 1
    data = open(path, "rb").read()
    problems = []

    if not data.startswith(b"%PDF-"):
        problems.append("文件头不是 %PDF-")
    if b"/Encrypt" in data:
        problems.append("仍带 /Encrypt（应该已经解掉）")
    if b"/FoxitConnectedPDFDRM" in data:
        problems.append("仍带 FoxitConnectedPDFDRM 包装")

    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    # 每条书签都带一个 /Dest 数组；Info 里的 /Title 不算
    titles = len(re.findall(rb"/Dest\s*\[", data))
    has_font = b"/UniGB-UCS2-H" in data
    has_text_ops = b"3 Tr" in data
    size_mb = os.path.getsize(path) / 1048576.0

    print("  %s" % os.path.basename(path))
    print("    页数 %d ｜ 书签 %d ｜ 文字层 %s ｜ %.1f MB"
          % (pages, titles, "有" if (has_font and has_text_ops) else "无", size_mb))
    for p in problems:
        print("    [FAIL] %s" % p)
    if pages == 0:
        problems.append("没有页面")
    return 1 if problems else 0


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    bad = 0
    for path in args:
        bad |= verify(path)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
