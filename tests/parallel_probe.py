"""验证：多个 KXReader 实例能否同时为同一本书解密（用于 --workers 并行）。

    python tests/parallel_probe.py "book.pdf" [实例数]
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kxdecrypt import kxreader                    # noqa: E402
from kxdecrypt.sink import SinkServer             # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    pdf = os.path.abspath(sys.argv[1])
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 2

    workdir = tempfile.mkdtemp(prefix="kx_par_")
    sink = SinkServer(workdir)
    sink.start()
    exe = kxreader.find_kxreader()
    kxreader.kill_running()

    sessions = []
    try:
        for k in range(workers):
            udd = os.path.join(workdir, "udd%d" % k)
            s = kxreader.KXSession(exe, pdf, user_data_dir=udd, keep_open=True)
            t0 = time.time()
            s.start()
            print("worker %d: port %d 页数 %d 启动 %.1fs"
                  % (k, s.port, s.total_pages, time.time() - t0))
            script = open(os.path.join(HERE, "kxdecrypt", "extract.js"), encoding="utf-8").read()
            s.inject(script.replace("__SINK__", sink.base_url))
            sessions.append(s)

        # 每个实例各抽 5 页，比较单实例与并发的实际吞吐
        for s in sessions:
            t0 = time.time()
            for i in range(5):
                r = s.call_page("page", i, 300 / 72.0, 170, True)
                assert r.get("ok"), r
            print("串行 5 页/实例：%.2fs" % (time.time() - t0))
            break

        import threading
        results = {}

        def worker(k, s):
            t0 = time.time()
            ok = 0
            for i in range(5):
                r = s.call_page("page", 100 + k * 10 + i, 300 / 72.0, 170, True)
                ok += 1 if r.get("ok") else 0
            results[k] = (ok, time.time() - t0)

        t0 = time.time()
        threads = [threading.Thread(target=worker, args=(k, s)) for k, s in enumerate(sessions)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = time.time() - t0
        total = sum(v[0] for v in results.values())
        print("并发 %d 实例 × 5 页：%.2fs → %.2f 页/秒（总 %d 页）"
              % (len(sessions), wall, total / wall, total))
    finally:
        for s in sessions:
            s.close()
        sink.stop()
        kxreader.kill_running()
    return 0


if __name__ == "__main__":
    sys.exit(main())
