"""端到端流水线：KXReader 解密 → 抽页 → 重建 PDF（图像版 / 可搜索版）。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import traceback

from . import drm, kxreader
from .pdfwriter import PDFWriter, Page, flatten_outline, normalize_levels
from .sink import SinkServer

HERE = os.path.dirname(os.path.abspath(__file__))


def auto_workers() -> int:
    """默认并行数。

    实测（8 逻辑核 / 4 物理核）：1 → 4.4 页/秒，2 → 7.2，4 → 9.2（单页窗口），
    整本 761 页下来 1 个实例 225s、4 个实例 167s。继续往上加收益迅速衰减，
    所以封顶 4，且不超过逻辑核数的一半。
    """
    return max(1, min(4, (os.cpu_count() or 2) // 2))


class Options:
    def __init__(self, **kw):
        self.dpi = 300
        self.threshold = 170
        self.with_text = True
        self.with_toc = True
        self.kxreader_path = None
        self.keep_open = False
        self.keep_workdir = False
        self.user_data_dir = None
        self.retries = 3
        self.resume = False
        self.workers = 0          # 0 = 自动
        self.zlib_level = 6
        self.__dict__.update(kw)


def _log_factory(cb):
    def log(msg):
        if cb:
            cb(msg)
        else:
            print(msg, flush=True)
    return log


def run(pdf_path: str, out_dir: str | None = None, opts: Options | None = None,
        on_log=None, on_progress=None) -> dict:
    opts = opts or Options()
    log = _log_factory(on_log)
    t_start = time.time()

    pdf_path = os.path.abspath(pdf_path)
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(pdf_path)
    out_dir = os.path.abspath(out_dir or os.path.dirname(pdf_path))
    os.makedirs(out_dir, exist_ok=True)

    # ---- 0. 先看一眼这文件到底是什么形态 ----------------------------
    info = drm.inspect(pdf_path)
    log("[1/6] 输入文件：%s" % os.path.basename(pdf_path))
    log("      %s" % info.describe())

    workdir = opts.workdir if getattr(opts, "workdir", None) else tempfile.mkdtemp(prefix="kxdecrypt_")
    os.makedirs(workdir, exist_ok=True)
    log("[2/6] 临时目录：%s" % workdir)

    sink = SinkServer(workdir, zlib_level=opts.zlib_level)
    port = sink.start()
    sessions: list = []
    errors: list = []
    outline: list = []
    reused = bool(getattr(opts, "resume", False)) and bool(sink.load_pages())

    if reused:
        # 只重排、不再开 KXReader：调试 PDF 生成器时省掉几分钟
        total = max(r["i"] for r in sink.load_pages()) + 1
        log("[3/6] --resume：复用已抽取的 %d 页，跳过 KXReader" % total)
        tree = sink.load_toc()
        if opts.with_toc and tree is not None:
            outline = normalize_levels(flatten_outline(tree))
        sink.stop()
    else:
        try:
            exe = kxreader.find_kxreader(opts.kxreader_path)
            log("[3/6] KXReader：%s" % exe)
            killed = kxreader.kill_running()
            if killed:
                log("      已关闭 %d 个正在运行的 KXReader 实例（单实例锁）" % killed)

            workers = opts.workers or auto_workers()
            t_launch = time.time()
            sessions = _spawn_sessions(exe, pdf_path, workdir, opts, workers, log)
            total = sessions[0].total_pages
            log("      %d 个实例就绪（启动 %.1fs），文档 %d 页"
                % (len(sessions), time.time() - t_launch, total))

            script = open(os.path.join(HERE, "extract.js"), encoding="utf-8").read()
            script = script.replace("__SINK__", sink.base_url)
            for s in sessions:
                s.inject(script)

            # ---- 4. 多实例并行抽取 -------------------------------------
            scale = max(1.0, opts.dpi / 72.0)
            log("[4/6] 抽取页面位图（%.0f dpi，scale=%.4f，阈值 %d，%d 实例）"
                % (opts.dpi, scale, opts.threshold, len(sessions)))
            errors = _extract_all(sessions, total, scale, opts, log, on_progress)

            # ---- 5. 目录 -----------------------------------------------
            if opts.with_toc:
                log("[5/6] 抽取书签目录")
                try:
                    sessions[0].call_page("toc")
                    tree = sink.load_toc()
                    outline = normalize_levels(flatten_outline(tree))
                    log("      %d 条书签" % len(outline))
                except Exception as exc:
                    log("      书签抽取失败（忽略）：%s" % exc)
            else:
                log("[5/6] 跳过书签")
        finally:
            for s in sessions:
                try:
                    s.close()
                except Exception:
                    pass
            sink.stop()
            kxreader.kill_running()

    # ---- 6. 组装 PDF -------------------------------------------------
    log("[6/6] 组装 PDF")
    try:
        pages = _load_pages(sink, opts.with_text)
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        outputs = {}

        image_only = os.path.join(out_dir, "%s_图像版.pdf" % base)
        w = PDFWriter(title=base)
        w.build(pages, outline, include_text=False, path=image_only)
        outputs["image"] = image_only
        log("      图像版（不可搜索）：%s  %.1f MB"
            % (image_only, os.path.getsize(image_only) / 1048576.0))

        if opts.with_text:
            searchable = os.path.join(out_dir, "%s_可搜索版.pdf" % base)
            w2 = PDFWriter(title=base)
            w2.build(pages, outline, include_text=True, path=searchable)
            outputs["text"] = searchable
            log("      可搜索版：%s  %.1f MB"
                % (searchable, os.path.getsize(searchable) / 1048576.0))
    except Exception:
        log("      组装失败，临时目录已保留，可用 --resume %s 重试" % workdir)
        raise

    if not opts.keep_workdir and not reused:
        shutil.rmtree(workdir, ignore_errors=True)

    summary = {
        "input": pdf_path,
        "outputs": outputs,
        "pages": len(pages),
        "outline": len(outline),
        "seconds": round(time.time() - t_start, 1),
        "errors": errors,
    }
    log("完成，用时 %.1fs" % summary["seconds"])
    return summary


def _spawn_sessions(exe: str, pdf_path: str, workdir: str, opts: Options,
                    workers: int, log) -> list:
    """并行拉起 N 个 KXReader 实例。

    单实例锁是按 user-data-dir 算的，所以每个实例给一个独立目录就能共存；
    每个实例自己会去 DRM 服务器取一次密钥，互不影响。
    """
    sessions: list = []
    lock = threading.Lock()

    def boot(k: int):
        try:
            udd = opts.user_data_dir if (opts.user_data_dir and workers == 1) \
                else os.path.join(workdir, "profile%d" % k)
            s = kxreader.KXSession(exe, pdf_path, user_data_dir=udd,
                                   keep_open=opts.keep_open)
            s.start()
            with lock:
                s._worker_index = k
                sessions.append(s)
        except Exception as exc:
            log("      实例 %d 启动失败：%s" % (k, exc))

    threads = [threading.Thread(target=boot, args=(k,), daemon=True) for k in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if not sessions:
        raise kxreader.KXReaderError("所有 KXReader 实例都没能启动")
    sessions.sort(key=lambda s: getattr(s, "_worker_index", 0))
    return sessions


def _extract_all(sessions: list, total: int, scale: float, opts: Options,
                 log, on_progress) -> list:
    """页号队列 + 多线程，每个线程独占一个实例。"""
    lock = threading.Lock()
    state = {"next": 0, "done": 0}
    errors: list = []
    t0 = time.time()
    chunk = 2  # 一次领 2 页，减少锁竞争

    def worker(sess):
        while True:
            with lock:
                start = state["next"]
                state["next"] = min(total, start + chunk)
            if start >= total:
                return
            for i in range(start, min(start + chunk, total)):
                last = None
                ok = False
                for attempt in range(opts.retries):
                    try:
                        r = sess.call_page("page", i, scale, opts.threshold,
                                           bool(opts.with_text))
                        if r and r.get("ok"):
                            ok = True
                            break
                        last = (r or {}).get("err")
                    except Exception as exc:
                        last = str(exc)
                    time.sleep(0.4 * (attempt + 1))
                with lock:
                    state["done"] += 1
                    done = state["done"]
                    if not ok:
                        errors.append((i, last))
                    if on_progress:
                        on_progress(done, total, "page")
                    if done % 50 == 0 or done == total:
                        rate = done / max(time.time() - t0, 1e-6)
                        eta = (total - done) / rate if rate > 0 else 0
                        log("      页 %d/%d  %.1f 页/秒  剩余约 %.0fs%s"
                            % (done, total, rate, eta,
                               ("  失败 %d 页" % len(errors)) if errors else ""))

    threads = [threading.Thread(target=worker, args=(s,), daemon=True) for s in sessions]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if errors:
        log("      警告：%d 页抽取失败（将以空白页占位）：%s"
            % (len(errors), errors[:5]))
    return errors


def _load_pages(sink: SinkServer, with_text: bool) -> list[Page]:
    meta = sink.load_pages()
    if not meta:
        raise RuntimeError("没有抽到任何页面")
    total = max(r["i"] for r in meta) + 1
    by_index = {r["i"]: r for r in meta}
    pages: list[Page] = []
    for i in range(total):
        rec = by_index.get(i)
        if rec is None:
            pages.append(None)  # type: ignore[arg-type]
            continue
        ext = "bw" if rec["kind"] == "bw" else "jpg"
        path = os.path.join(sink.pages_dir, "%05d.%s" % (i, ext))
        data = open(path, "rb").read()
        texts = []
        if with_text:
            tp = os.path.join(sink.text_dir, "%05d.json" % i)
            if os.path.exists(tp):
                try:
                    texts = [(it["t"], tuple(it["r"])) for it in json.load(open(tp, encoding="utf-8"))]
                except Exception:
                    traceback.print_exc()
        pw = rec.get("ptw") or rec["w"] * 72.0 / 300.0
        ph = rec.get("pth") or rec["h"] * 72.0 / 300.0
        pages.append(Page(pw, ph, rec["kind"], rec["w"], rec["h"], data, texts))
    return pages
