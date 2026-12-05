#!/usr/bin/env python3
"""命令行入口 —— 全自动模式。

三种用法：

    # 1) 全自动：拖进来的路径也行（Windows 上可以直接把 PDF 拖到 exe/py 上）
    python decrypt.py -i "固体中的电运输.pdf"
    python decrypt.py "固体中的电运输.pdf"

    # 2) 批量：一次给多个文件，逐个转换
    python decrypt.py -i a.pdf b.pdf c.pdf --outdir D:\\out

    # 3) 图形界面（同一入口）
    python decrypt.py --gui

其它：--info 只看文件形态与授权期限；--json 输出机器可读结果，便于脚本调用。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import traceback

from kxdecrypt import Options, run
from kxdecrypt.drm import fetch_metadata, inspect
from kxdecrypt.kxreader import KXReaderError, find_kxreader

EPILOG = """\
说明：密钥在 Foxit gsdk.wasm 里，本项目不重写密码算法，而是驱动 KXReader 把解密后的
页面取出来重排。所以需要本机装有 KXReader，且这本书在本机能正常打开（未过期）。

退出码：0 成功；1 转换失败；2 输入有问题；3 找不到 KXReader；130 用户中断。
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="decrypt.py",
        description="科学文库 / KXReader（Foxit ConnectedPDF DRM）加密 PDF → 普通 PDF，"
                    "输出「图像版（不可搜索）」与「可搜索版」两份。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EPILOG,
    )
    p.add_argument("inputs", nargs="*", metavar="PDF",
                   help="输入 PDF（也可用 -i；支持通配符与多个文件）")
    p.add_argument("-i", "--input", dest="src", nargs="+", metavar="FILE", help="输入 PDF，可多个")
    p.add_argument("-o", "--output", dest="dst", metavar="FILE",
                   help="可搜索版另存路径（仅单个输入时有效）")
    p.add_argument("--outdir", metavar="DIR", help="输出目录，默认与输入同目录")
    p.add_argument("--dpi", type=int, default=300, help="页面渲染 DPI，默认 300")
    p.add_argument("--threshold", type=int, default=170, help="二值化阈值 0-255，默认 170")
    p.add_argument("--workers", type=int, default=0,
                   help="并行 KXReader 实例数，0=自动（逻辑核一半，最多 4）")
    p.add_argument("--zlib-level", type=int, default=6,
                   help="位图压缩级别 1-9，默认 6（1 更快但文件更大）")
    p.add_argument("--no-text", action="store_true", help="不生成可搜索版（只出图像版）")
    p.add_argument("--no-toc", action="store_true", help="不保留书签目录")
    p.add_argument("--kxreader", metavar="EXE", help="KXReader.exe 路径（默认自动查找）")
    p.add_argument("--keep-open", action="store_true", help="结束后不关闭 KXReader")
    p.add_argument("--keep-workdir", action="store_true", help="保留临时目录（排查问题用）")
    p.add_argument("--workdir", metavar="DIR", help="指定临时工作目录")
    p.add_argument("--resume", metavar="DIR",
                   help="复用某次工作目录里已抽取的页，只重新拼 PDF（不再启动 KXReader）")
    p.add_argument("--info", action="store_true", help="只显示文件形态和 DRM 元信息，不转换")
    p.add_argument("--json", action="store_true", help="以 JSON 输出结果（日志走 stderr）")
    p.add_argument("--quiet", "-q", action="store_true", help="只输出错误和最终路径")
    p.add_argument("--gui", action="store_true", help="启动图形界面")
    return p


def expand_inputs(raw: list[str]) -> list[str]:
    out: list[str] = []
    for item in raw:
        if any(ch in item for ch in "*?"):
            out.extend(sorted(glob.glob(item)))
        else:
            out.append(item)
    seen, uniq = set(), []
    for p in out:
        ap = os.path.abspath(p)
        if ap not in seen:
            seen.add(ap)
            uniq.append(ap)
    return uniq


def cmd_info(path: str) -> int:
    info = inspect(path)
    print("[形态] %s" % info.describe())
    try:
        fetch_metadata(info)
        print("[元信] 授权到期: %s" % info.online_until)
        print("[元信] 权限位: %s" % info.permission)
        print("[元信] contentKey 长度: %d 字节（只能喂给 gsdk.wasm，Python 侧无法直接解密）"
              % info.content_key_len)
    except Exception as exc:
        print("[元信] 读取失败: %s" % exc)
    return 0


def convert_one(src: str, args, log) -> dict | None:
    opts = Options(
        dpi=max(72, args.dpi),
        threshold=max(0, min(255, args.threshold)),
        with_text=not args.no_text,
        with_toc=not args.no_toc,
        workers=max(0, args.workers),
        zlib_level=max(1, min(9, args.zlib_level)),
        kxreader_path=args.kxreader,
        keep_open=args.keep_open,
        keep_workdir=args.keep_workdir or bool(args.resume),
        workdir=args.resume or args.workdir,
        resume=bool(args.resume),
    )
    try:
        return run(src, args.outdir, opts, on_log=log)
    except Exception as exc:
        log("[错误] %s 转换失败：%s" % (os.path.basename(src), exc))
        if not args.quiet:
            traceback.print_exc()
        return None


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.gui:
        import gui
        return gui.main() or 0

    raw = (args.src or []) + (args.inputs or [])
    if not raw:
        parser.print_help()
        return 0

    inputs = expand_inputs(raw)
    missing = [p for p in inputs if not os.path.isfile(p)]
    if missing:
        print("[错误] 文件不存在: %s" % ", ".join(missing))
        return 2

    if args.info:
        rc = 0
        for path in inputs:
            rc |= cmd_info(path)
        return rc

    try:
        exe = find_kxreader(args.kxreader)
    except KXReaderError as exc:
        print("[错误] %s" % exc)
        return 3

    def log(msg):
        if args.json:
            print(msg, file=sys.stderr, flush=True)
        elif not args.quiet or msg.startswith("[错误]"):
            print(msg, flush=True)

    log("[环境] KXReader: %s" % exe)
    results, failed = [], []
    stopped = False
    for idx, path in enumerate(inputs, start=1):
        if len(inputs) > 1:
            log("\n===== [%d/%d] %s =====" % (idx, len(inputs), os.path.basename(path)))
        try:
            summary = convert_one(path, args, log)
        except KeyboardInterrupt:
            stopped = True
            break
        if summary:
            results.append(summary)
        else:
            failed.append(path)

    if args.dst and results and "text" in results[0]["outputs"]:
        dst = os.path.abspath(args.dst)
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        shutil.copyfile(results[0]["outputs"]["text"], dst)
        results[0]["outputs"]["text"] = dst
        log("[输出] 可搜索版已另存为 %s" % dst)

    if args.json:
        print(json.dumps({"results": results, "failed": failed}, ensure_ascii=False, indent=1))
    else:
        if results:
            print("\n输出文件：")
            for r in results:
                base = os.path.splitext(os.path.basename(r["input"]))[0]
                print("  %s（%d 页，%d 条书签，%.0fs）"
                      % (base, r["pages"], r["outline"], r["seconds"]))
                for label, p in r["outputs"].items():
                    print("    %-7s %s" % ("图像版" if label == "image" else "可搜索版", p))
        if failed:
            print("\n失败 %d 个：%s" % (len(failed), ", ".join(os.path.basename(p) for p in failed)))

    if stopped:
        print("\n[中断] 用户取消")
        return 130
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
