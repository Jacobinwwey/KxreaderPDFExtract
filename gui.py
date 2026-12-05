#!/usr/bin/env python3
"""图形界面（tkinter，无第三方依赖）。

启动：python gui.py
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from kxdecrypt import Options, run
from kxdecrypt.drm import inspect
from kxdecrypt.kxreader import KXReaderError, find_kxreader

APP_TITLE = "KXDecrypt — 科学文库加密 PDF 转普通 PDF"
FONT = ("Microsoft YaHei UI", 9)


class App(ttk.Frame):
    def __init__(self, master: tk.Tk):
        super().__init__(master, padding=12)
        self.pack(fill="both", expand=True)
        self.master.title(APP_TITLE)
        self.master.geometry("820x620")
        self.master.minsize(760, 560)

        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.cancel = threading.Event()
        self.outputs: dict = {}

        self.var_src = tk.StringVar()
        self.var_out = tk.StringVar()
        self.var_exe = tk.StringVar()
        self.var_dpi = tk.StringVar(value="300")
        self.var_thresh = tk.IntVar(value=170)
        self.var_workers = tk.IntVar(value=0)
        self.var_text = tk.BooleanVar(value=True)
        self.var_toc = tk.BooleanVar(value=True)
        self.var_status = tk.StringVar(value="就绪")

        self._build()
        self._autodetect()

    # ---- UI --------------------------------------------------------
    def _build(self):
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        row = 0
        ttk.Label(self, text="加密 PDF").grid(row=row, column=0, sticky="w")
        ttk.Entry(self, textvariable=self.var_src, font=FONT).grid(
            row=row, column=1, columnspan=3, sticky="ew", padx=(8, 8))
        ttk.Button(self, text="浏览…", width=8, command=self._pick_src).grid(row=row, column=4)

        row += 1
        ttk.Label(self, text="输出目录").grid(row=row, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(self, textvariable=self.var_out, font=FONT).grid(
            row=row, column=1, columnspan=3, sticky="ew", padx=(8, 8), pady=(6, 0))
        ttk.Button(self, text="浏览…", width=8, command=self._pick_out).grid(row=row, column=4, pady=(6, 0))

        row += 1
        ttk.Label(self, text="KXReader").grid(row=row, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(self, textvariable=self.var_exe, font=FONT).grid(
            row=row, column=1, columnspan=3, sticky="ew", padx=(8, 8), pady=(6, 0))
        ttk.Button(self, text="浏览…", width=8, command=self._pick_exe).grid(row=row, column=4, pady=(6, 0))

        # 参数区
        row += 1
        box = ttk.LabelFrame(self, text="参数", padding=10)
        box.grid(row=row, column=0, columnspan=5, sticky="ew", pady=(10, 0))

        ttk.Label(box, text="渲染 DPI").grid(row=0, column=0, sticky="w")
        ttk.Combobox(box, textvariable=self.var_dpi, values=("120", "150", "200", "300", "400"),
                     width=6, state="readonly").grid(row=0, column=1, padx=(6, 12))
        ttk.Label(box, text="二值化阈值").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(box, from_=0, to=255, textvariable=self.var_thresh, width=6).grid(
            row=0, column=3, padx=(6, 12))
        ttk.Label(box, text="并行实例").grid(row=0, column=4, sticky="w")
        ttk.Spinbox(box, from_=0, to=8, textvariable=self.var_workers, width=4).grid(
            row=0, column=5, padx=(6, 12))
        ttk.Checkbutton(box, text="可搜索版", variable=self.var_text).grid(row=0, column=6, padx=(0, 12))
        ttk.Checkbutton(box, text="保留书签", variable=self.var_toc).grid(row=0, column=7)
        ttk.Label(box, text="150dpi 约快 2.5 倍；300dpi = 原扫描精度；并行 0 = 自动（≤4）",
                  foreground="#777").grid(row=1, column=0, columnspan=8, sticky="w", pady=(6, 0))

        # 操作区
        row += 1
        bar = ttk.Frame(self)
        bar.grid(row=row, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        self.btn_start = ttk.Button(bar, text="开始转换", command=self._start)
        self.btn_start.pack(side="left")
        self.btn_open = ttk.Button(bar, text="打开输出目录", command=self._open_out, state="disabled")
        self.btn_open.pack(side="left", padx=(8, 0))
        ttk.Label(bar, textvariable=self.var_status, foreground="#555").pack(side="left", padx=(16, 0))

        row += 1
        self.pb = ttk.Progressbar(self, mode="determinate", maximum=100)
        self.pb.grid(row=row, column=0, columnspan=5, sticky="ew", pady=(8, 0))

        # 日志
        row += 1
        self.log = tk.Text(self, height=16, wrap="none", font=("Consolas", 9),
                           background="#111418", foreground="#d6deeb", insertbackground="#fff")
        self.log.grid(row=row, column=0, columnspan=5, sticky="nsew", pady=(10, 0))
        sb = ttk.Scrollbar(self, command=self.log.yview)
        sb.grid(row=row, column=5, sticky="ns", pady=(10, 0))
        self.log.configure(yscrollcommand=sb.set, state="disabled")

        self.columnconfigure(1, weight=1)
        self.columnconfigure(2, weight=1)
        self.columnconfigure(3, weight=1)
        self.rowconfigure(row, weight=1)

    # ---- 小工具 -----------------------------------------------------
    def _autodetect(self):
        try:
            self.var_exe.set(find_kxreader())
        except KXReaderError:
            self.var_exe.set("")

    def _pick_src(self):
        path = filedialog.askopenfilename(title="选择加密 PDF",
                                          filetypes=[("PDF", "*.pdf"), ("全部文件", "*.*")])
        if path:
            self.var_src.set(path)
            if not self.var_out.get():
                self.var_out.set(os.path.dirname(path))
            self._write_log("[信息] 文件形态：%s" % inspect(path).describe())

    def _pick_out(self):
        path = filedialog.askdirectory(title="选择输出目录")
        if path:
            self.var_out.set(path)

    def _pick_exe(self):
        path = filedialog.askopenfilename(title="选择 KXReader.exe",
                                          filetypes=[("可执行文件", "*.exe")])
        if path:
            self.var_exe.set(path)

    def _open_out(self):
        d = self.var_out.get() or os.path.dirname(self.var_src.get())
        if d and os.path.isdir(d):
            os.startfile(d)  # type: ignore[attr-defined]

    def _write_log(self, line: str):
        self.log.configure(state="normal")
        self.log.insert("end", line.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---- 运行 -------------------------------------------------------
    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        src = self.var_src.get().strip()
        if not src or not os.path.isfile(src):
            messagebox.showwarning(APP_TITLE, "请先选择一个存在的 PDF 文件")
            return
        self.outputs = {}
        self.pb.configure(value=0)
        self.btn_start.configure(state="disabled")
        self.btn_open.configure(state="disabled")
        self.cancel.clear()
        self.worker = threading.Thread(target=self._run, args=(src,), daemon=True)
        self.worker.start()
        self.after(80, self._drain)

    def _run(self, src: str):
        opts = Options(
            dpi=int(self.var_dpi.get() or 300),
            threshold=int(self.var_thresh.get()),
            with_text=bool(self.var_text.get()),
            with_toc=bool(self.var_toc.get()),
            workers=max(0, int(self.var_workers.get() or 0)),
            kxreader_path=self.var_exe.get().strip() or None,
            keep_open=True,
        )
        try:
            summary = run(
                src,
                self.var_out.get().strip() or os.path.dirname(src),
                opts,
                on_log=lambda m: self.queue.put(("log", m)),
                on_progress=lambda done, total, _: self.queue.put(("progress", (done, total))),
            )
            self.queue.put(("done", summary))
        except Exception as exc:
            import traceback
            self.queue.put(("fail", "%s\n%s" % (exc, traceback.format_exc())))

    def _drain(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "log":
                    self._write_log(payload)
                elif kind == "progress":
                    done, total = payload
                    self.pb.configure(value=done * 100.0 / max(total, 1))
                    self.var_status.set("抽取页面 %d/%d" % (done, total))
                elif kind == "done":
                    self.pb.configure(value=100)
                    self.var_status.set("完成，用时 %.0fs" % payload["seconds"])
                    self.outputs = payload["outputs"]
                    self.btn_start.configure(state="normal")
                    self.btn_open.configure(state="normal")
                    self._write_log("")
                    for path in self.outputs.values():
                        self._write_log("[输出] %s" % path)
                    if messagebox.askyesno(APP_TITLE, "转换完成，是否打开输出目录？"):
                        self._open_out()
                    return
                elif kind == "fail":
                    self.var_status.set("失败")
                    self.btn_start.configure(state="normal")
                    self._write_log("[错误] " + payload)
                    messagebox.showerror(APP_TITLE, payload.splitlines()[0])
                    return
        except queue.Empty:
            pass
        if self.worker and self.worker.is_alive():
            self.after(120, self._drain)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    sys.exit(main())
