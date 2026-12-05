"""基准测试：不同 DPI / 不同并行实例数下的吞吐。

    python tests/bench.py "book.pdf" [总页数, 默认 16] [并行实例数, 默认 1]

打印每档的分阶段耗时（render / pack / compress / post / text）和端到端 页/秒。
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kxdecrypt import kxreader                    # noqa: E402
from kxdecrypt.sink import SinkServer             # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAGES = ("render_ms", "pack_ms", "post_ms", "text_ms")


def run_round(sessions, pages, scale, thresh, want_text=True, offset=0):
    lock = threading.Lock()
    state = {"next": 0, "done": 0}
    acc = {k: 0.0 for k in STAGES}
    errors = []
    count = [0]

    def worker(sess):
        while True:
            with lock:
                i = state["next"]
                state["next"] += 1
            if i >= pages:
                return
            err = None
            try:
                r = sess.call_page("page", (i + offset) % 761, scale, thresh, want_text) or {}
            except Exception as exc:
                r, err = {}, "EXC %s" % exc
            with lock:
                state["done"] += 1
                if err or not r.get("ok"):
                    if len(errors) < 3:
                        errors.append(err or r.get("err"))
                if r.get("ok"):
                    count[0] += 1
                    for k in STAGES:
                        acc[k] += float(r.get(k) or 0)

    t0 = time.time()
    threads = [threading.Thread(target=worker, args=(s,), daemon=True) for s in sessions]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - t0
    n = max(count[0], 1)
    if errors:
        print("      失败样本：", errors)
    return wall, count[0], {k: v / n for k, v in acc.items()}


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    pdf = os.path.abspath(sys.argv[1])
    pages = int(sys.argv[2]) if len(sys.argv) > 2 else 16
    workers = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    offset = int(sys.argv[4]) if len(sys.argv) > 4 else 0  # 从第几页开始，避开封面等特殊页

    workdir = tempfile.mkdtemp(prefix="kx_bench_")
    sink = SinkServer(workdir)
    sink.start()
    exe = kxreader.find_kxreader()
    kxreader.kill_running()

    sessions = []
    try:
        for k in range(workers):
            s = kxreader.KXSession(exe, pdf, keep_open=True,
                                   user_data_dir=os.path.join(workdir, "p%d" % k))
            s.start()
            script = open(os.path.join(HERE, "kxdecrypt", "extract.js"), encoding="utf-8").read()
            s.inject(script.replace("__SINK__", sink.base_url))
            sessions.append(s)
        print("pages=%d workers=%d offset=%d" % (pages, workers, offset))
        print("%-6s %8s %8s %8s %8s %9s %9s"
              % ("dpi", "render", "pack", "post", "text", "总耗时/页", "页/秒"))
        for dpi in (150, 200, 300, 400):
            scale = dpi / 72.0
            wall, ok, acc = run_round(sessions, pages, scale, 170, offset=offset)
            print("%-6d %7.0fms %7.0fms %7.0fms %7.0fms %8.0fms %9.2f"
                  % (dpi, acc["render_ms"], acc["pack_ms"], acc["post_ms"], acc["text_ms"],
                     wall / max(ok, 1) * 1000, ok / wall))
    finally:
        for s in sessions:
            s.close()
        sink.stop()
        kxreader.kill_running()
    return 0


if __name__ == "__main__":
    sys.exit(main())
