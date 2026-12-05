# KXDecrypt

> 语言：[English](README.md) · **简体中文**

把**科学文库（book.sciencereading.cn）/ KXReader** 下载的加密 PDF，转成任何阅读器都能正常打开的普通 PDF。

输出两份：

| 文件 | 内容 |
| --- | --- |
| `书名_图像版.pdf` | 纯页面位图，**不含**文字层，不可搜索 |
| `书名_可搜索版.pdf` | 同样的位图 + 隐形文字层（原文 OCR 文字），**可搜索、可复制、可选中** |

两份都保留原书的**书签目录**（章 / 节 / 小节）。

---

## 这份 PDF 到底被做了什么

用 KXReader 下载的书，文件其实是**两个 PDF 拼接**的：

```
[0            .. WrapperOffset)   真正的书：/Filter /FoxitConnectedPDFDRM 私有加密
[WrapperOffset .. EOF)            一个 Foxit GSDK 追加的"壳"：重新定义 1~20 号对象
                                   和文档根，于是普通阅读器只看到一页"请用专用阅读器"的图
```

正文的加密字典里**没有任何密钥材料**：

```
<< /P -4 /R 1 /V 4 /Filter /FoxitConnectedPDFDRM
   /ConnectedPDF << /cDocID <</URI(https://cws-wkreader.sciencereading.cn/cDocID/xxxx)>>
                     /cVersionID <</URI(https://cws-wkreader.sciencereading.cn/cVersionID/yyyy)>> >> >>
```

密钥要向 `cws-wkreader.sciencereading.cn` 的 `cpdfapi` 现取，解密逻辑在 KXReader 自带的
`resources/app.asar/lib/jr-engine/gsdk/gsdk.wasm` 里。所以：

- ❌ 直接改 `/Encrypt` 字典、或拿 `contentKey` 走标准 AES 解密 —— 都不成立（不是 Standard handler，密钥是喂给 wasm 的密文块）。
- ✅ 把 KXReader 当成**解密服务**：用 `--remote-debugging-port` 打开 CDP，在渲染进程里调 Foxit WebPDF 引擎 API，把**已解密**的页面位图和文字取出来，重新拼一份干净的 PDF。

## 它是怎么做的

1. `drm.py` 识别文件形态（是否包装、哪本书、授权到什么时候）。
2. `kxreader.py` 启动 KXReader（清掉 `ELECTRON_RUN_AS_NODE`、处理单实例锁），连上 CDP。
3. `extract.js` 注入渲染进程：
   - `getPageBitmapByPageIndex(i, scale)` → 页面位图（按 DPI 渲染）→ 阈值二值化 → zlib → POST 给本地 sink；
   - 灰度占比 > 25% 的页（照片/彩页）走 JPEG，不二值化；
   - `getTextByRectIndex(k)` → 逐行文字 + 行框（PDF 用户坐标），一并 POST。
   - `getBookmarksJson()` → 书签树。
4. `sink.py` 起一个只监听 127.0.0.1 的 HTTP 接收端，把大块数据直接落盘（不走 CDP 的 base64，快且不超时）。
5. `pdfwriter.py` 用自己的 PDF 生成器重排：位图页（1bit 灰度 + Flate / JPEG）、书签树、可选隐形文字层（`3 Tr` + `UniGB-UCS2-H`，不嵌入字体）。

## 安装

只需要 **Python 3.8+**，**无第三方依赖**（WebSocket 客户端、HTTP 服务、PDF 生成器都是本仓库自带的标准库实现）。

```bash
git clone <this repo>
cd KXDecrypt
python decrypt.py --help
```

另外需要本机装有 **KXReader**（否则没有能解密的引擎），并且这本书在该机器上能正常打开、未过期。

## 用法

两种模式，同一个入口（`-i/-o` 的用法与 ScienceDecrypting 一致，方便直接替换）。

### 模式一：命令行（全自动）

```bash
# 最简：一个参数，默认 300dpi、出两份、保留书签、结束自动关 KXReader
python decrypt.py -i "固体中的电运输.pdf"

# Windows 上也可以直接把 PDF 拖到 decrypt.py / 打包后的 exe 上
python decrypt.py "固体中的电运输.pdf"

# 批量
python decrypt.py -i a.pdf b.pdf c.pdf --outdir D:\out

# 只要图像版 / 换参数
python decrypt.py -i book.pdf --no-text --dpi 400 --threshold 190

# 先看这文件是什么形态、授权到什么时候（不转换）
python decrypt.py -i book.pdf --info

# 给脚本/批处理用：结果走 stdout 的 JSON，日志走 stderr
python decrypt.py -i book.pdf --json
```

命令行模式无任何交互：自动找 KXReader、自动清理旧实例、自动命名输出、失败逐页重试、
结束自动退出。退出码：`0` 成功 / `1` 转换失败 / `2` 输入有问题 / `3` 找不到 KXReader / `130` 中断。

| 参数 | 说明 |
| --- | --- |
| `-i, --input` | 输入 PDF，可多个 |
| `-o, --output` | 可搜索版另存路径（单个输入时有效） |
| `--outdir` | 输出目录，默认与输入同目录 |
| `--dpi` | 渲染 DPI，默认 300（原书扫描件多为 300dpi） |
| `--threshold` | 二值化阈值，默认 170 |
| `--no-text` | 只出图像版 |
| `--no-toc` | 不保留书签 |
| `--kxreader` | 指定 KXReader.exe |
| `--keep-open` | 结束后不关 KXReader |
| `--keep-workdir` | 保留临时目录（排查问题） |
| `--resume DIR` | 复用某次工作目录里已抽取的页，只重新拼 PDF（不启动 KXReader） |
| `--info` | 只打印 DRM 元信息 |
| `--json` / `--quiet` | 机器可读输出 / 只报错 |
| `--gui` | 从同一入口拉起图形界面 |

### 模式二：图形界面

```bash
python gui.py
# 或者
python decrypt.py --gui
```

选文件 → 选输出目录 → 开始转换。KXReader 路径自动探测（注册表 + 常见安装路径），
参数（DPI / 阈值 / 是否出可搜索版 / 是否保留书签）都在界面上，进度条实时显示页数，
日志面板可回看。

打包成单文件 exe（可选）：

```bash
pip install pyinstaller
pyinstaller --noconfirm --onefile --windowed --name KXDecrypt gui.py
```

## 目录结构

```
KXDecrypt/
├── decrypt.py            命令行入口（全自动 / 批量 / --json）
├── gui.py                tkinter 图形界面
├── docs/NOTES.md         逆向笔记：包装结构、DRM 接口、引擎 API、踩过的坑
├── tests/smoke_test.py   只抽 3 页跑通整条链路（验证环境）
├── tests/verify.py       成品自检（页数/加密/书签/文字层）
└── kxdecrypt/
    ├── ws.py             极简 WebSocket 客户端（RFC6455）
    ├── cdp.py            Chrome DevTools Protocol 客户端
    ├── kxreader.py       查找/启动 KXReader、建立调试会话
    ├── extract.js        注入渲染进程的抽取脚本
    ├── sink.py           本地 HTTP 接收端（大块数据落盘）
    ├── pdfwriter.py      PDF 生成器（位图页/书签/隐形文字层）
    ├── drm.py            DRM 形态识别与元信息
    └── pipeline.py       串起全流程
```

## 实测

一本 761 页、300dpi 扫描的样书（原始文件 24.4 MB，Foxit ConnectedPDF 包装）：

| | 页数 | 书签 | 体积 | 耗时 |
| --- | --- | --- | --- | --- |
| 图像版 | 761 | 144 | 44.1 MB | — |
| 可搜索版 | 761 | 144 | 48.6 MB | 约 4 分 20 秒（约 3 页/秒） |

两版逐页墨量一致（文字层是 `3 Tr` 不可见，不改变外观）；可搜索版里搜"热电子"能命中，
剪贴板复制出来是中文而不是乱码。

## 性能

瓶颈很明确：**页面渲染（wasm 里的 C++ 光栅化）**，实测 300dpi 单页约 120ms，
其余环节都在几十毫秒级。所以能调的就是"渲染多少像素"和"同时渲染几页"。

单页耗时拆解（300dpi，761 页样书，单实例）：

| 阶段 | 耗时 | 备注 |
| --- | --- | --- |
| 渲染（引擎） | ~120 ms | 大头，只能用 DPI 调 |
| 二值化（JS） | ~23 ms | 已改成 Uint32 视图一次读一像素 |
| 传输 | ~14 ms | 原始 1bit 位图直传，压缩挪到 Python |
| 文字矩形 | ~44 ms | `--no-text` 可省掉 |

整本 761 页的实测（同一台机器：4 物理核 / 8 逻辑核 / 32G）：

| 配置 | 耗时 | 吞吐 | 输出体积（图像版 / 可搜索版） |
| --- | --- | --- | --- |
| 300dpi × 1 实例 | 225 s | 3.4 页/秒 | 43.5 / 48.1 MB |
| 300dpi × 4 实例（默认） | 167 s | 5.2 页/秒 | 43.5 / 48.1 MB |
| 200dpi × 4 实例 | **91 s** | 10.5 页/秒 | 25.1 / 28.5 MB |
| 150dpi × 4 实例 | **70 s** | 13.9 页/秒 | 16.1 / 20.7 MB |

单页窗口（第 100~123 页）测并行扩展性：1 实例 4.35 页/秒 → 2 实例 7.21 → 4 实例 9.25。
再往上加实例收益迅速衰减（渲染已经把物理核吃满），所以默认封顶 4。

怎么选：

- **要快**：`--dpi 150 --workers 4 --no-text`，一本 700 页的书 1 分钟内出图像版。150dpi 对
  正文还能看，但脚注和公式下标会糊。
- **要准**：`--dpi 300`（原书扫描件就是 300dpi，属于"一比一"），速度约 5 页/秒。
- **中间**：`--dpi 200 --workers 4`，91 秒、25 MB，正文清晰、体积只有 300dpi 的 57%——日常最划算。

## 已知限制

- **输出是位图重排**，不是对象级还原：原文件的内容流是加密的，不可能无损重写出原始矢量/字体。
- 文字层沿用原书的 OCR 结果。科学文库这类扫描书的 OCR 本身带错字（例如"本书"被识别成"木书"），所以搜索能用，但不要指望 100% 准确。
- 速度约 2 页/秒（300dpi 下渲染是主要开销），一本 700 页的书约 5~7 分钟。
- 体积会变大：原文件用 JBIG2 压缩，这里用 Flate 1bit，一般 +30%~80%。
- 依赖"本机能用 KXReader 打开这本书"。如果书已过期、不是该机器授权的，KXReader 自己也打不开，本项目同样无能为力。

## 常见问题

**启动 KXReader 后立刻退出？**
环境里有 `ELECTRON_RUN_AS_NODE=1`（很多 Electron 工具会设）。本项目启动前会清掉它；如果你是手动启的，注意这一点，否则程序会退化成 Node，报 `SyntaxError: Unexpected token '%'`（把 PDF 当成 JS 来解析）。

**提示单实例锁 / 打开的不是我指定那本？**
KXReader 有单实例锁。转换前本项目会 `taskkill` 掉已在运行的实例，请先保存好手上正在看的东西。

**页面全白 / 全是噪点？**
调 `--threshold`。扫描件背景偏灰时用 190~200，图文混排偏淡时用 140~150。彩色/照片页会自动走 JPEG，不受阈值影响。

**legal**
仅用于处理你自己有权访问的文档。工具做的事情是"用官方阅读器打开并导出页面"，不做密钥破解，也不绕过服务端授权（`--info` 能看到的授权到期时间就是服务端给的）。
