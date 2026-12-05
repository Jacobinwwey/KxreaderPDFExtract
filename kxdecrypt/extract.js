// 注入到 KXReader 渲染进程里的一段 JS：把 Foxit WebPDF 引擎的解密结果交给本地 sink。
// __SINK__ 会被 Python 替换成 http://127.0.0.1:PORT/
(() => {
  const SINK = "__SINK__";
  const aw = async (x) => (x && typeof x.then === 'function') ? await x : x;

  async function getDoc() {
    const w = window.__kx_frame;
    if (!w) throw new Error('frame lost');
    let v = w.pdfui.getPDFViewer();
    v = await aw(v);
    return await aw(v.getCurrentPDFDoc());
  }

  async function getPage(d, i) {
    return await aw(d.getPageByIndex(i));
  }

  async function post(path, body) {
    const r = await fetch(SINK + path, { method: 'POST', body: body });
    return r.status;
  }

  function ucs2hex(str) {
    let out = '';
    for (const ch of str) {
      const cp = ch.codePointAt(0);
      if (cp > 0xFFFF) { out += '003F'; continue; } // 超出 BMP，用 '?' 占位
      out += cp.toString(16).toUpperCase().padStart(4, '0');
    }
    return out;
  }

  const KX = {
    // 取第 i 页：位图（二值化或 JPEG）+ 文字矩形
    async page(i, scale, thresh, wantText) {
      const d = await getDoc();
      const res = { ok: false, i: i, texts: 0 };
      const now = () => performance.now();
      let t = now();
      try {
        const page = await getPage(d, i);
        let pw = 0, ph = 0;
        try {
          pw = await aw(page.getWidth());
          ph = await aw(page.getHeight());
        } catch (e) { /* 老版本没有这两个方法，退回用像素/scale 换算 */ }

        const b = await aw(d.getPageBitmapByPageIndex(i, scale));
        res.render_ms = now() - t; t = now();
        if (!b || !b.buffer) return { ok: false, i: i, err: 'no bitmap' };
        const bw = b.width, bh = b.height;
        const src = new Uint8Array(b.buffer);
        // 用 32 位视图一次读一个像素：比逐通道取字节快 2~3 倍
        const words = new Uint32Array(b.buffer);
        const npx = bw * bh;
        if (!pw || !ph) { pw = bw / scale; ph = bh / scale; }

        // 灰度带占比：用来区分"扫描文字页"和"照片/彩页"
        let gray = 0;
        for (let p = 0; p < npx; p++) {
          const w32 = words[p];
          const l = (((w32 & 0xff) * 77 + ((w32 >> 8) & 0xff) * 151 + ((w32 >> 16) & 0xff) * 28) >> 8);
          if (l > 40 && l < 215) gray++;
        }
        const grayFrac = gray / npx;
        res.pack_ms = now() - t; t = now();
        const q = '?i=' + i + '&w=' + bw + '&h=' + bh +
                  '&ptw=' + pw.toFixed(3) + '&pth=' + ph.toFixed(3);

        if (grayFrac > 0.25) {
          const cv = document.createElement('canvas');
          cv.width = bw; cv.height = bh;
          cv.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(b.buffer.slice(0)), bw, bh), 0, 0);
          const blob = await new Promise(r => cv.toBlob(r, 'image/jpeg', 0.88));
          res.compress_ms = now() - t; t = now();
          await post('page' + q + '&kind=gray', blob);
          res.post_ms = now() - t; t = now();
          res.kind = 'gray';
        } else {
          const bpr = (bw + 7) >> 3;
          const bits = new Uint8Array(bpr * bh);
          for (let y = 0; y < bh; y++) {
            const ro = y * bpr, so = y * bw;
            for (let x = 0; x < bw; x++) {
              const w32 = words[so + x];
              const l = (((w32 & 0xff) * 77 + ((w32 >> 8) & 0xff) * 151 + ((w32 >> 16) & 0xff) * 28) >> 8);
              if (l >= thresh) bits[ro + (x >> 3)] |= (0x80 >> (x & 7));
            }
          }
          res.pack_ms2 = now() - t; t = now();
          // 原始位图直接发走，压缩交给 Python 的 zlib（C 实现，比浏览器压缩快一个数量级）
          await post('page' + q + '&kind=bw', new Blob([bits]));
          res.post_ms = now() - t; t = now();
          res.kind = 'bw';
        }
        res.w = bw; res.h = bh; res.pw = pw; res.ph = ph; res.gray = grayFrac;

        if (wantText) {
          t = now();
          const cnt = await aw(page.getTextRectCount());
          const items = [];
          for (let k = 0; k < cnt; k++) {
            const it = await aw(page.getTextByRectIndex(k));
            if (it && it.text && it.rect) {
              items.push({
                t: it.text,
                r: [it.rect.left, it.rect.bottom, it.rect.right, it.rect.top],
              });
            }
          }
          await post('text?i=' + i, JSON.stringify(items));
          res.text_ms = now() - t;
          res.texts = items.length;
        }
        res.ok = true;
      } catch (e) {
        res.err = String(e);
      }
      return res;
    },

    // 目录（书签）树，节点里带 0 基页号
    async toc() {
      const d = await getDoc();
      try {
        const bm = await aw(d.getBookmarksJson());
        await post('toc', JSON.stringify(bm));
        return { ok: true, count: 1 };
      } catch (e) {
        return { ok: false, err: String(e) };
      }
    },

    ucs2hex: ucs2hex,
  };

  window.__kx = KX;
  return 'ok';
})();
