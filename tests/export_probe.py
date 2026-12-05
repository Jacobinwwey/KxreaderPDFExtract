"""探针：引擎自带 exportToImage 能否直接吐 1bit TIFF/PNG（绕过 JS 二值化）。

只用来判断可行性：能跑通就说明可以换成"引擎侧编码"，跑不通就放弃。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kxdecrypt import kxreader  # noqa: E402

JS = r"""
(async () => {
  const w = window.__kx_frame;
  const aw = async (x) => (x && typeof x.then === 'function') ? await x : x;
  let v = aw(w.pdfui.getPDFViewer());
  v = await v;
  const d = await aw(v.getCurrentPDFDoc());
  const out = [];
  const tryOnce = async (cfg, fn) => {
    let buffers = [];
    const cb = (r) => { if (r && r.buffer && r.buffer.byteLength) buffers.push(r); };
    const t0 = performance.now();
    try {
      const p = d.exportToImage(cfg, fn, { string: '5' }, cb);
      await Promise.race([aw(p), new Promise((_, rej) => setTimeout(() => rej(new Error('timeout 15s')), 15000))]);
      const b = buffers.length ? new Uint8Array(buffers[buffers.length - 1].buffer) : null;
      out.push({
        cfg: JSON.stringify(cfg),
        ok: true,
        n: buffers.length,
        size: b ? b.length : 0,
        head: b ? Array.from(b.slice(0, 8)).map(x => x.toString(16).padStart(2, '0')).join(' ') : null,
        ms: Math.round(performance.now() - t0),
      });
    } catch (e) {
      out.push({ cfg: JSON.stringify(cfg), ok: false, err: String(e).slice(0, 120), ms: Math.round(performance.now() - t0) });
    }
  };

  const base = { format: 'tiff', imageResolution: 300, type: 'pageToImage',
                 monochromeCompressType: 4, grayscaleCompressType: 1, colorCompressType: 1,
                 imageConvertType: 1 };
  for (const cs of [0, 1, 2, 3]) {
    await tryOnce(Object.assign({}, base, { imageColorSpace: cs }), 'page.tif');
  }
  await tryOnce({ format: 'png', imageResolution: 300, type: 'pageToImage', imageColorSpace: 2, pngInterlace: false }, 'page.png');
  await tryOnce({ format: 'png', imageResolution: 300, type: 'imageObjsOfPage', imageColorSpace: 2, pngInterlace: false, imageMinInch: 0 }, 'page.png');
  return JSON.stringify(out);
})()
"""


def main():
    pdf = os.path.abspath(sys.argv[1])
    workdir = tempfile.mkdtemp(prefix="kx_exp_")
    kxreader.kill_running()
    s = kxreader.KXSession(kxreader.find_kxreader(), pdf, keep_open=True,
                           user_data_dir=os.path.join(workdir, "p0"))
    s.start()
    try:
        print("pages", s.total_pages)
        res = s.cdp.evaluate(JS, timeout=180)
        data = json.loads(res) if isinstance(res, str) else res
        for r in data:
            print(json.dumps(r, ensure_ascii=False))
    finally:
        s.close()
        kxreader.kill_running()
    return 0


if __name__ == "__main__":
    sys.exit(main())
