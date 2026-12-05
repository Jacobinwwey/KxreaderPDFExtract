# KXDecrypt

> Languages: **English** · [简体中文](README.zh-CN.md)

Turn PDFs downloaded from **Science Reading (book.sciencereading.cn) / KXReader** — which only
open inside that specific reader — into ordinary PDFs that any viewer can open.

Two files come out of every run:

| File | Content |
| --- | --- |
| `<book>_图像版.pdf` | pure page bitmaps, **no** text layer, not searchable |
| `<book>_可搜索版.pdf` | the same bitmaps plus an invisible text layer, **searchable / selectable / copyable** |

(The suffixes are Chinese on purpose: `图像版` = image-only, `可搜索版` = searchable.)

Both keep the original **outline/bookmarks** (chapter → section → subsection).

---

## What is actually wrong with the file

A book downloaded through KXReader is really **two PDFs concatenated**:

```
[0            .. WrapperOffset)   the real book, encrypted with /Filter /FoxitConnectedPDFDRM
[WrapperOffset .. EOF)            a "shell" appended by Foxit GSDK: it redefines objects 1-20
                                  and the document catalog, so normal viewers only ever see
                                  a single page saying "please use the dedicated reader"
```

The encryption dictionary for the real body carries **no key material at all**:

```
<< /P -4 /R 1 /V 4 /Filter /FoxitConnectedPDFDRM
   /ConnectedPDF << /cDocID     <</URI(https://cws-wkreader.sciencereading.cn/cDocID/xxxx)>>
                     /cVersionID <</URI(https://cws-wkreader.sciencereading.cn/cVersionID/yyyy)>> >> >>
```

No `/O`, no `/U`, no `/OE`/`/UE` — nothing to derive a key from. The key is fetched from
`cws-wkreader.sciencereading.cn/cpdfapi` at open time and unwrapped inside
`resources/app.asar/lib/jr-engine/gsdk/gsdk.wasm`. Which means:

- ❌ Rewriting the `/Encrypt` dictionary, or feeding `contentKey` into standard AES decryption —
  neither works. It is not a Standard security handler, and `contentKey` is an encrypted blob
  handed to the wasm engine, not a key.
- ✅ Treat KXReader itself as a **decryption service**: launch it with `--remote-debugging-port`,
  talk CDP to the renderer, call the Foxit WebPDF engine APIs, pull out the **already decrypted**
  page bitmaps and text, and rebuild a clean PDF.

## How it works

1. `drm.py` identifies the file shape (wrapped or not, which book, when the licence expires).
2. `kxreader.py` starts KXReader (clearing `ELECTRON_RUN_AS_NODE`, handling the single-instance
   lock) and connects to its DevTools endpoint.
3. `extract.js` is injected into the renderer:
   - `getPageBitmapByPageIndex(i, scale)` → page bitmap at the requested DPI → threshold to 1-bit
     → zlib → POST to a local sink;
   - pages with more than 25% mid-grey pixels (photos / colour plates) go through JPEG instead;
   - `getTextByRectIndex(k)` → per-line text plus its bounding box in PDF user space;
   - `getBookmarksJson()` → the outline tree.
4. `sink.py` runs a loopback-only HTTP receiver so large payloads land on disk directly
   (no base64 over CDP — faster and no timeouts).
5. `pdfwriter.py` rebuilds the document with its own PDF writer: 1-bit grayscale pages
   (Flate) or JPEG, the outline tree, and an optional invisible text layer
   (`3 Tr` + `UniGB-UCS2-H`, non-embedded font).

## Requirements

**Python 3.8+**, and **no third-party packages** — the WebSocket client, the HTTP sink and the
PDF writer are all standard-library implementations shipped in this repo.

```bash
git clone https://github.com/Jacobinwwey/KxreaderPDFExtract.git
cd KxreaderPDFExtract
python decrypt.py --help
```

You also need **KXReader installed** on the same machine (otherwise there is no engine that can
decrypt the file), and the book must still be openable there — i.e. not expired, and licensed
for that device.

## Usage

Two modes, one entry point. `-i/-o` follows the same convention as the ScienceDecrypting
projects, so it can be dropped in as a replacement.

### Mode 1 — CLI (fully automatic)

```bash
# minimal: one argument. 300 dpi, both outputs, outline kept, KXReader closed afterwards
python decrypt.py -i book.pdf

# on Windows you can also drag a PDF onto decrypt.py / the packaged exe
python decrypt.py book.pdf

# batch
python decrypt.py -i a.pdf b.pdf c.pdf --outdir D:\out

# image-only, or different parameters
python decrypt.py -i book.pdf --no-text --dpi 400 --threshold 190

# inspect the file and its licence without converting
python decrypt.py -i book.pdf --info

# for scripts: JSON on stdout, logs on stderr
python decrypt.py -i book.pdf --json
```

No interaction at all: it locates KXReader, kills stale instances, names outputs, retries failed
pages, and exits. Exit codes: `0` success / `1` conversion failed / `2` bad input /
`3` KXReader not found / `130` interrupted.

| Option | Meaning |
| --- | --- |
| `-i, --input` | input PDF(s) |
| `-o, --output` | save the searchable output under this path (single input only) |
| `--outdir` | output directory (defaults to the input's directory) |
| `--dpi` | render DPI, default 300 (scanned books are usually 300 dpi) |
| `--threshold` | binarisation threshold, default 170 |
| `--no-text` | image-only output |
| `--no-toc` | drop bookmarks |
| `--workers` | number of parallel KXReader instances, `0` = auto (half the logical cores, max 4) |
| `--zlib-level` | bitmap compression level 1-9, default 6 |
| `--kxreader` | path to KXReader.exe |
| `--keep-open` | leave KXReader running |
| `--keep-workdir` | keep the temporary directory |
| `--resume DIR` | rebuild the PDFs from a previous work directory (no KXReader) |
| `--info` | print DRM metadata only |
| `--json` / `--quiet` | machine-readable output / errors only |
| `--gui` | launch the GUI from the same entry point |

### Mode 2 — GUI

```bash
python gui.py
# or
python decrypt.py --gui
```

Pick a file, pick an output directory, hit start. KXReader is auto-detected (registry plus common
install paths); DPI, threshold, worker count and the two output switches are all in the window;
the progress bar tracks pages and the log pane keeps the history.

Packaging a single-file exe (optional):

```bash
pip install pyinstaller
pyinstaller --noconfirm --onefile --windowed --name KXDecrypt gui.py
```

## Layout

```
KXDecrypt/
├── decrypt.py            CLI entry point (automatic / batch / --json)
├── gui.py                tkinter GUI
├── docs/NOTES.md         reverse-engineering notes (Chinese): wrapper layout, DRM API, engine API, gotchas
├── tests/smoke_test.py   extracts 3 pages end-to-end (environment check)
├── tests/verify.py       output self-check (pages / encryption / outline / text layer)
├── tests/bench.py        per-stage timing and DPI / worker scaling
└── kxdecrypt/
    ├── ws.py             minimal WebSocket client (RFC 6455)
    ├── cdp.py            Chrome DevTools Protocol client
    ├── kxreader.py       locate/launch KXReader, establish the debug session
    ├── extract.js        injected into the renderer to pull pages and text
    ├── sink.py           loopback HTTP receiver for large payloads
    ├── pdfwriter.py      PDF writer (bitmap pages / outline / invisible text layer)
    ├── drm.py            file-shape detection and DRM metadata
    └── pipeline.py       wires it all together
```

## Measured results

A 761-page, 300 dpi scanned book (24.4 MB original, Foxit ConnectedPDF wrapper):

| Output | Pages | Bookmarks | Size | Time |
| --- | --- | --- | --- | --- |
| image-only | 761 | 144 | 44.1 MB | — |
| searchable | 761 | 144 | 48.6 MB | ~4m20s (~3 pages/s) |

Both versions are pixel-identical page by page (the text layer is `3 Tr`, invisible). Searching
works in the searchable version, and copied text is real Chinese, not mojibake.

## Performance

The bottleneck is clear: **page rasterisation inside the wasm engine** (~120 ms per page at
300 dpi). Everything else is in the tens of milliseconds. So the only knobs are "how many pixels
to render" and "how many pages at once".

Per-page breakdown (300 dpi, 761-page book, single instance):

| Stage | Cost | Note |
| --- | --- | --- |
| render (engine) | ~120 ms | dominates; only DPI can change it |
| binarise (JS) | ~23 ms | reads one pixel at a time via a Uint32 view |
| transfer | ~14 ms | raw 1-bit bitmap; compression moved to Python |
| text boxes | ~44 ms | `--no-text` skips this |

Whole 761-page book, same machine (4 physical / 8 logical cores, 32 GB):

| Configuration | Time | Throughput | Size (image / searchable) |
| --- | --- | --- | --- |
| 300 dpi × 1 instance | 225 s | 3.4 pages/s | 43.5 / 48.1 MB |
| 300 dpi × 4 instances (default) | 167 s | 5.2 pages/s | 43.5 / 48.1 MB |
| 200 dpi × 4 instances | **91 s** | 10.5 pages/s | 25.1 / 28.5 MB |
| 150 dpi × 4 instances | **70 s** | 13.9 pages/s | 16.1 / 20.7 MB |

Scaling measured on a 24-page window: 1 instance 4.35 pages/s → 2 instances 7.21 → 4 instances
9.25. Beyond that it flattens out (the renderer already saturates the physical cores), so the
default caps at 4.

How to choose:

- **Fastest**: `--dpi 150 --workers 4 --no-text` — a 700-page book in under a minute. Body text
  stays readable; footnotes and formula subscripts get soft.
- **Faithful**: `--dpi 300` (a 1:1 match for 300 dpi scans), around 5 pages/s.
- **Balanced**: `--dpi 200 --workers 4` — 91 s, 25 MB, 57% of the 300 dpi size. Best value.

## Limitations

- **Output is re-rasterised, not object-level restored.** The original content streams are
  encrypted, so the original vectors/fonts cannot be rewritten losslessly.
- The text layer reuses the book's own OCR. OCR on these scans has errors (e.g. `本书` recognised
  as `木书`), so search works but is not 100% accurate.
- Size grows: the original uses JBIG2, this uses Flate 1-bit, typically +30–80%.
- It depends on KXReader being able to open the book on this machine. If the licence expired or
  belongs to another device, KXReader itself will not open it and this tool cannot help.

## FAQ

**KXReader exits immediately after launch?**
Your environment probably has `ELECTRON_RUN_AS_NODE=1` set (several Electron tools do this).
This project clears it before launching; if you start KXReader by hand, watch out — the binary
degrades into plain Node and reports `SyntaxError: Unexpected token '%'` (it tries to run the PDF
as JavaScript).

**Single-instance lock / the wrong book opens?**
KXReader allows only one instance. The converter `taskkill`s running instances first — save
whatever you were reading.

**Pages come out blank or noisy?**
Adjust `--threshold`. Scans with a grey background: 190–200; faint mixed content: 140–150.
Colour/photo pages go through JPEG and ignore the threshold.

**Legal**
Use it only on documents you are entitled to access. What the tool does is "open the document in
the official reader and export the pages"; it does not break the key derivation and does not
bypass server-side licensing (the expiry date shown by `--info` is what the server returns).
