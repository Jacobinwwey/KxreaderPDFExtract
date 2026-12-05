"""定位 / 启动 KXReader（科学文库阅读器），并接管它的 Chromium 调试端口。

思路：这个阅读器本体是一个 Electron 应用，真正的 PDF 引擎是里面的
Foxit WebPDF（gsdk.wasm）。它的 DRM 解密只发生在那个 wasm 里，所以本项目的
做法不是逆向密码算法，而是把 KXReader 当成"解密服务"：用
--remote-debugging-port 打开一个 CDP 口子，在渲染进程里调用引擎 API 把
已解密的页面位图 / 文字取出来。

踩坑记录（都写在这里，免得下次再踩）：
1. Electron 只要看到环境变量 ELECTRON_RUN_AS_NODE 就会退化成纯 Node，
   启动即静默退出（退出码 0 或 9）。启动前必须清掉。
2. 程序有单实例锁：已有实例在跑时，新进程会立刻退出，所以先关掉旧的。
3. 页面里的查看器在 iframe 内，且 window.pdfui 在顶层不可见，必须取
   iframe.contentWindow.pdfui。
4. CDP 新版要求 --remote-allow-origins 或客户端不发 Origin 头；本项目自带的
   WebSocket 客户端不发 Origin，正好绕过。
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request

from .cdp import CDP

DEFAULT_CANDIDATES = [
    r"G:\Program Files (x86)\kx\KXReader\KXReader.exe",
    r"C:\Program Files (x86)\kx\KXReader\KXReader.exe",
    r"C:\Program Files\kx\KXReader\KXReader.exe",
    r"D:\Program Files (x86)\kx\KXReader\KXReader.exe",
]


class KXReaderError(RuntimeError):
    pass


def find_kxreader(explicit: str | None = None) -> str:
    """按 1) 显式参数 2) 注册表 3) 常见安装路径 4) PATH 的顺序查找 exe。"""
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise KXReaderError("指定的 KXReader 路径不存在: %s" % explicit)

    if platform.system() == "Windows":
        try:
            import winreg

            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for sub in (
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\KXReader",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\KXReader",
                ):
                    try:
                        with winreg.OpenKey(root, sub) as key:
                            path, _ = winreg.QueryValueEx(key, "InstallLocation")
                            exe = os.path.join(path, "KXReader.exe")
                            if os.path.isfile(exe):
                                return exe
                    except OSError:
                        continue
        except Exception:
            pass

    for cand in DEFAULT_CANDIDATES:
        if os.path.isfile(cand):
            return cand

    found = shutil.which("KXReader.exe") or shutil.which("KXReader")
    if found:
        return found
    raise KXReaderError(
        "没有找到 KXReader.exe。请用 --kxreader 指定，例如:\n"
        '  --kxreader "G:\\Program Files (x86)\\kx\\KXReader\\KXReader.exe"'
    )


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def kill_running(kill: bool = True) -> int:
    """关掉已在运行的 KXReader（单实例锁会挡住我们的调试实例）。"""
    if platform.system() != "Windows":
        return 0
    n = 0
    try:
        out = subprocess.run(
            ["taskkill", "/IM", "KXReader.exe", "/F"],
            capture_output=True, text=True, timeout=20,
        )
        n = out.stdout.count("SUCCESS") + out.stdout.count("成功")
    except Exception:
        pass
    if kill:
        time.sleep(1.5)
    return n


def _http_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


class KXSession:
    """一次 KXReader 会话：进程 + CDP 连接 + 当前文档信息。"""

    def __init__(self, exe: str, pdf_path: str, debug_port: int | None = None,
                 user_data_dir: str | None = None, keep_open: bool = False):
        self.exe = exe
        self.pdf_path = os.path.abspath(pdf_path)
        self.port = debug_port or _free_port()
        self.user_data_dir = user_data_dir
        self.keep_open = keep_open
        self.proc: subprocess.Popen | None = None
        self.cdp: CDP | None = None
        self.total_pages = 0
        self.page_sizes: list[dict] = []

    # ---- lifecycle -------------------------------------------------
    def start(self, wait: float = 90.0) -> None:
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        env.pop("ELECTRON_NO_ATTACH_CONSOLE", None)
        env["ELECTRON_ENABLE_LOGGING"] = ""

        args = [self.exe, "--remote-debugging-port=%d" % self.port]
        if self.user_data_dir:
            args.append("--user-data-dir=%s" % self.user_data_dir)
        args.append(self.pdf_path)

        self.proc = subprocess.Popen(
            args,
            cwd=os.path.dirname(self.exe),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        deadline = time.time() + wait
        ws_url = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise KXReaderError(
                    "KXReader 启动后立即退出（退出码 %s）。常见原因："
                    "另一个实例还占着单实例锁，或环境变量 ELECTRON_RUN_AS_NODE 未清理。"
                    % self.proc.returncode
                )
            try:
                targets = _http_json("http://127.0.0.1:%d/json/list" % self.port)
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(0.5)
                continue
            for t in targets:
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    ws_url = t["webSocketDebuggerUrl"]
                    break
            if ws_url:
                break
            time.sleep(0.5)

        if not ws_url:
            raise KXReaderError("等待 KXReader 调试端口超时（%ss）" % wait)

        # 文档还在加载，等查看器把 PDF 解析出来
        self.cdp = CDP(ws_url, timeout=180)
        self._wait_for_document(deadline=max(deadline, time.time() + 60))

    def _wait_for_document(self, deadline: float) -> None:
        last_err = None
        while time.time() < deadline:
            try:
                info = self.cdp.evaluate(DOC_PROBE_JS, timeout=30)
                if isinstance(info, str):
                    info = json.loads(info)
                if info and info.get("ok"):
                    self.total_pages = info["pages"]
                    self.page_sizes = info.get("sizes") or []
                    return
                last_err = info
            except Exception as exc:  # 文档解析中，继续等
                last_err = exc
            time.sleep(1.0)
        raise KXReaderError("文档没有在超时内完成解析：%s" % (last_err,))

    def close(self, kill: bool = True) -> None:
        if self.cdp is not None:
            try:
                self.cdp.close()
            except Exception:
                pass
            self.cdp = None
        if kill and self.proc is not None and self.proc.poll() is None and not self.keep_open:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    # ---- js helpers -------------------------------------------------
    def inject(self, script: str) -> None:
        self.cdp.evaluate(script, await_promise=False, timeout=60)

    def call_page(self, method: str, *args, timeout: float | None = None) -> dict:
        # __kx.page/toc 都是 async，必须 await 之后才能 stringify，否则拿到的是 "{}"
        expr = "(async () => JSON.stringify(await window.__kx.%s(%s)))()" % (
            method, ", ".join(json.dumps(a) for a in args))
        raw = self.cdp.evaluate(expr, timeout=timeout or 300)
        return json.loads(raw) if raw else {}


# 探测：找到装着当前文档的那个 iframe，并把引擎 API 挂到 window.__kx 上。
DOC_PROBE_JS = r"""
(async () => {
  const frames = [window, ...Array.from(document.querySelectorAll('iframe')).map(f => {
    try { return f.contentWindow; } catch (e) { return null; }
  }).filter(Boolean)];
  for (const w of frames) {
    try {
      if (!w.pdfui || typeof w.pdfui.getPDFViewer !== 'function') continue;
      let v = w.pdfui.getPDFViewer();
      if (v && typeof v.then === 'function') v = await v;
      if (!v || typeof v.getCurrentPDFDoc !== 'function') continue;
      let d = v.getCurrentPDFDoc();
      if (d && typeof d.then === 'function') d = await d;
      if (!d) continue;
      const pages = await d.getPageCount();
      if (!pages) continue;
      window.__kx_frame = w;
      let sizes = [];
      try {
        const s = await d.getPageSizes();
        sizes = Array.from(s || []).map(x => ({ w: x.width || x.w, h: x.height || x.h }));
      } catch (e) {}
      const name = await d.getFileName();
      return JSON.stringify({ ok: true, pages: pages, sizes: sizes, name: name });
    } catch (e) { /* 换下一个 frame */ }
  }
  return JSON.stringify({ ok: false, reason: 'document not ready' });
})()
"""
