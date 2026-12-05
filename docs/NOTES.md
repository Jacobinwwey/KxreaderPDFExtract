# 逆向笔记：科学文库 / KXReader 的 PDF 到底怎么被"锁"住

这份笔记记录的是**事实与证据**，方便以后平台升级时快速定位该改哪里。

## 1. 文件结构

拿一本 25 MB 的书做样本：

```
offset 0            %PDF-1.5  … 正常的 PDF 对象（2750+ 个对象，761 页）
offset 25 394 789   %PDF-1.5  ← 第二份完整 PDF 的头部（"壳"，21 个对象）
offset EOF          trailer << /Root 5 0 R /Wrapper << /Type /FoxitConnectedPDFDRM
                              /Application (Foxit GSDK)
                              /Description (This is a Foxit ConnectedPDF DRM wrapper PDF file,
                                            created by Foxit GSDK) >>
                    /WrapperOffset 25394789 >>
```

关键点：

- 末尾这段是**增量更新（incremental update）**，它重新定义了 1~20 号对象和文档根。
  普通阅读器按最后的 xref 找 `/Root`，于是只看到壳里那**一页** 3438×1854 的提示图。
- 真正的书在 `/WrapperOffset` 之前，文件名、页数、目录全都在里面，只是正文流是密文。
- 想验证：把文件截断到 `/WrapperOffset`，再用任意 PDF 工具打开——能打开，但内容乱码。

## 2. 加密字典（正文里的 /Encrypt）

```
2755 0 obj
<< /P -4 /R 1 /EncryptMetadata true /V 4
   /Filter /FoxitConnectedPDFDRM
   /ConnectedPDF <<
       /cVersionID <</Type /cVersionID /URI(https://cws-wkreader.sciencereading.cn/cVersionID/…)>>
       /cDocID     <</Type /cDocID     /URI(https://cws-wkreader.sciencereading.cn/cDocID/…)>>
   >> >>
```

- 只有 `/P /R /V` 三个"看起来像 Standard"的键，**没有 `/O` `/U` `/OE` `/UE` `/Perms`**，
  也就是说**密钥材料完全不在文件里**。这不是忘了写，是设计如此。
- `/R 1` 是假值（真 Standard handler 的 R 不会配合 V4 出现），实际解密由 Foxit 的
  私有 handler 做，实现在 `resources/app.asar/lib/jr-engine/gsdk/gsdk.wasm`。
- 顺带一个可用的判据：正文里每个 stream 都 `inflate` 失败、每个字符串都是乱码，
  但字典结构（`/Type /Page`、`/Kids`、`/MediaBox`）完全可读——这正是"结构明文、内容密文"。

## 3. 密钥从哪来（cpdfapi）

KXReader 的前端 JS（`js/pdf-viewer-init.js`）在打开文档失败（`openFileFailed`，error=32）时：

```js
POST {api}/cpdfapi/server/client-id   {"access-token":"","productName":"Web_Client"}
  → {"ret":0,"data":[{"appId":"…","deviceCheck":"…","appCheck":"…"}]}

GET  {api}/cpdfapi/v1/documents/drm?cDocID={docUri}&cAppID={appId}&access-token=
  → {"ret":0,"data":[{"contentKey":"<约 700 字符 base64>","secured":1,"encryptConfig":1}]}

GET  {api}/cpdfapi/v1/documents/drm/permission?cDocID={docUri}&access-token=
  → {"data":[{"onlineDuration":"2026-12-19 14:02:05","permission":0,"printAccess":[]…}]}

GET  {api}/cpdfapi/v2/documents/science-server-info
  → {"data":{"serverTime":1796394547}}
```

拿到 `contentKey` 之后，前端只是把它塞进引擎：

```js
pdfui.reopenPDFDoc(doc, { cdrm: { appID, userToken, contentKey, encrptType: 1, hasPermission: true } })
```

**注意**：`contentKey` 长度在 500+ 字节量级，不是 16/32 字节的对称密钥，也不是能直接
喂给 AES 的东西——它是被应用公钥封装过的密文块，解包在 wasm 里。所以
「拿 contentKey + 标准 AES 解密」这条路不存在，`--info` 里显示的 contentKey 长度
就是这个事实的证据。

## 4. 于是我们换了个思路：让引擎自己吐内容

KXReader 是 Electron 应用 → 自带 Chromium → 可以用标准 CDP 接管渲染进程。
里面跑的是 Foxit WebPDF（`gsdk.wasm` + `UIExtension.full.js` + `WebPDFJRWorker.js`）。

用到的引擎 API（都在 `v.getCurrentPDFDoc()` 返回的 PDFDoc 上）：

| API | 用途 | 备注 |
| --- | --- | --- |
| `getPageCount()` | 页数 | |
| `getPageBitmapByPageIndex(i, scale)` | 渲染页面位图 | 返回 `{buffer: ArrayBuffer(RGBA), width, height}`，`scale=300/72` 得 300dpi |
| `getPageByIndex(i)` | 页面对象 | |
| `page.getWidth() / getHeight()` | 页面尺寸（pt） | 文字坐标与它同一坐标系 |
| `page.getTextRectCount()` | 文字块数量 | |
| `page.getTextByRectIndex(k)` | `{text, rect:{left,right,top,bottom}}` | 每块是一行/一段，坐标是 PDF 用户坐标（y 向上） |
| `getBookmarksJson()` | 书签树 | 节点里 `page` 是 **0 基**页号（实测：`前言` → 3，而 `getPureTexts(3)` 正是前言） |
| `getPureTexts()` | 整页纯文本 | 无坐标，做搜索层不够用 |

坑：

- `pdfui` 在 **iframe** 里，顶层 `window.pdfui` 是 `undefined`。
- `pdfDoc.getStream()` / `saveAs` 在 WebPDF 里是**空实现**（`return Promise.resolve(0)`），
  所以"直接导出 PDF"走不通，只能自己重排。
- `doc.GetUnprotectedPDFDoc()` 会抛 `initMIP is not a function`（需要 MIP 组件）。

## 5. 启动 KXReader 的两个坑

```powershell
# 坑 1：环境里有 ELECTRON_RUN_AS_NODE=1 时，exe 退化成 node
#       表现：无窗口、退出码 0/9；把 PDF 当 JS 跑会报
#       SyntaxError: Unexpected token '%'
Remove-Item Env:ELECTRON_RUN_AS_NODE

# 坑 2：单实例锁。已有实例在跑 → 新进程直接退出
taskkill /IM KXReader.exe /F
```

另外 CDP 新版拒绝带 `Origin` 的 WebSocket 握手（`Rejected an incoming WebSocket
connection from the http://127.0.0.1:port origin`），本项目自带的 ws 客户端**不发 Origin**，
因此不用加 `--remote-allow-origins`。

## 6. 输出为什么是位图

正文的内容流是密文，页面里的图像是 JBIG2 编码的密文流，引擎解出来就是像素。
没有"原始对象"可以拿，所以输出必然是"重排的位图页 + 可选隐形文字层"。
想再进一步（还原成矢量/原始 JBIG2 流），需要拿到引擎内部的解密后 stream，
那要改 wasm 或者 hook `getBitmapsByPageIndex` 的底层 —— 收益不高，没做。

## 7. 性能：试过的和放弃的

单页 300dpi 的耗时构成：渲染 ~120ms、二值化 ~23ms、传输 ~14ms、文字矩形 ~44ms。
渲染是 wasm 里的 C++ 光栅化，切不动，所以优化都围绕"少渲染/多并行/少搬运"。

**有效的：**

1. **压缩搬到 Python**。浏览器里 `CompressionStream('deflate')` 压一页 440KB 二值位图要
   ~55ms；同一份数据交给 Python 的 zlib（C 实现）只要 4ms。页面里改成发原始位图，
   440KB 走 localhost 传输 ~10ms。净赚 ~40ms/页。
2. **二值化用 Uint32Array 视图**。原来按 `RGBA` 逐通道取字节，改成一次读 32 位再移位，
   3.5M 像素的循环从 ~26ms 降到 ~18ms。
3. **多实例并行**。单实例锁是按 user-data-dir 算的，给每个实例一个独立
   `--user-data-dir` 就能同时跑 N 个 KXReader，各自解密同一本书、各抽一段页号。
   实测 1→4 个实例：4.35 → 9.25 页/秒（单页窗口）；整本 761 页 225s → 167s。
   再往上加收益衰减（4 物理核已吃满），所以默认封顶 4。
4. **DPI**。这是最直接的旋钮：150dpi 比 300dpi 快 2.4 倍，代价是小字发糊。

**试过但走不通的：**

- `doc.exportToImage({format:'tiff', imageColorSpace:…})`
  想让引擎自己吐 1bit TIFF（CCITT 压缩，比 zlib 小 30~50%）。
  六种配置全部 15 秒超时无回调——这个 API 在 WebPDF 里依赖 worker 侧的
  `ExportMgr` 回调链，`doc` 包装层拿不到，删了。
- `doc.getStream({writeStream})` / `saveAs`
  WebPDF 里是空实现（`return Promise.resolve(0)`），拿不到整份文档。
- `doc.GetUnprotectedPDFDoc()`
  抛 `initMIP is not a function`（依赖 MIP 组件）。
- `page.getGraphicsObjects*` 拿原始 JBIG2 流
  只暴露 `getGraphicsObjectsInRect/ByRect`，没有"列出本页所有图像对象并导出原始
  stream"的接口；`exportImageObjectToImage` 同样是"重新编码"，不是透传。

**如果还要更快，只剩两条路：**

1. 逆向 `gsdk.wasm` 里 `FoxitConnectedPDFDRM` 的私有密码流，拿到密钥后直接解 PDF
   —— 一次性投入大，之后导出可以做到"零渲染秒级"，且能还原原始 JBIG2 流（体积回到 24MB）。
2. Hook 引擎的 `getBitmapsByPageIndex`，在 wasm 内存里直接截 1bpp 缓冲，
   省掉 RGBA 转换和 JS 循环 —— 大约能再省 20~30ms/页，收益有限。
