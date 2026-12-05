"""识别文件形态，并读出这层 DRM 的元信息。

科学文库（book.sciencereading.cn）下载的 PDF 通常长这样：
  [0 .. /WrapperOffset)  真正的书（用 /Filter /FoxitConnectedPDFDRM 私有加密）
  [/WrapperOffset .. EOF) 一个 Foxit GSDK 追加的"壳"PDF：它重新定义了
                          1~20 号对象和文档根，于是普通阅读器只看到一页提示图。

解密密钥不在文件里：文档里只有 cDocID / cVersionID 两个 URI，密钥要问
cws-wkreader.sciencereading.cn 的 cpdfapi 要。所以"用 Python 直接解"这条路
走不通（私有密码流在 gsdk.wasm 里），本项目因此改为让 KXReader 自己解密再抽页。
但元信息很有用：能看出这份文件是哪本书、授权到什么时候、能不能打印。
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

DRM_FILTER = b"/FoxitConnectedPDFDRM"


class DRMInfo:
    def __init__(self):
        self.wrapped = False
        self.wrapper_offset = None
        self.doc_uri = None
        self.version_uri = None
        self.encrypted = False
        self.encryption_filter = None
        self.api_domain = "https://cws-wkreader.sciencereading.cn"
        self.permission = None
        self.online_until = None
        self.content_key_len = 0

    def describe(self) -> str:
        bits = []
        if self.wrapped:
            bits.append("Foxit ConnectedPDF 包装（真正内容在 %s 之前，普通阅读器只能看到提示页）"
                        % _fmt_bytes(self.wrapper_offset))
        if self.encrypted:
            bits.append("正文加密方式 /Filter %s（私有 handler，密钥在服务端）" % self.encryption_filter)
        if self.doc_uri:
            bits.append("文档 ID %s" % self.doc_uri.rsplit("/", 1)[-1])
        if self.online_until:
            bits.append("授权到期 %s" % self.online_until)
        if self.permission is not None:
            bits.append("服务器权限位 permission=%s" % self.permission)
        return "；".join(bits) if bits else "未发现 DRM 包装/加密（可能是普通 PDF）"


def _fmt_bytes(n):
    return "%.1f MB" % (n / 1048576.0)


def inspect(path: str) -> DRMInfo:
    info = DRMInfo()
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        tail_len = min(size, 4096)
        f.seek(size - tail_len)
        tail = f.read()

        m = re.search(rb"/WrapperOffset\s+(\d+)", tail)
        if m:
            info.wrapped = True
            info.wrapper_offset = int(m.group(1))

        # 加密字典：去上面那段真身里找
        scan_len = info.wrapper_offset or size
        f.seek(0)
        chunk = f.read(min(scan_len, 64 * 1024 * 1024))
        pos = chunk.find(DRM_FILTER)
        if pos >= 0:
            info.encrypted = True
            info.encryption_filter = "FoxitConnectedPDFDRM"
            seg = chunk[max(0, pos - 600): pos + 900].decode("latin-1", "replace")
            m = re.search(r"cDocID/URI\(([^)]+)\)", seg)
            if m:
                info.doc_uri = m.group(1)
            m = re.search(r"cVersionID/URI\(([^)]+)\)", seg)
            if m:
                info.version_uri = m.group(1)
    if info.doc_uri:
        try:
            info.api_domain = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(info.doc_uri))
        except Exception:
            pass
    return info


def _get_json(url: str, payload: dict | None = None, timeout: float = 20.0):
    if payload is None:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    else:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def fetch_metadata(info: DRMInfo, timeout: float = 20.0) -> DRMInfo:
    """问 DRM 服务器要文档元信息（授权期限 / 权限 / 密钥长度）。

    注意：这里不登录也能拿到元信息与 contentKey，但拿到的 contentKey 仍然只是
    喂给 gsdk.wasm 的密文块，Python 侧无法直接用它解密 PDF —— 所以本项目不用它
    走"本地解密"，只用它展示信息。
    """
    if not info.doc_uri:
        return info
    base = info.api_domain
    app_id = None
    try:
        r = _get_json(base + "/cpdfapi/server/client-id",
                      {"access-token": "", "productName": "Web_Client"}, timeout)
        if r.get("ret") == 0:
            app_id = r["data"][0]["appId"]
    except Exception:
        return info

    try:
        q = urllib.parse.urlencode({"cDocID": info.doc_uri, "access-token": ""})
        r = _get_json(base + "/cpdfapi/v1/documents/drm/permission?" + q, timeout=timeout)
        if r.get("ret") == 0 and r.get("data"):
            d = r["data"][0]
            info.permission = d.get("permission")
            info.online_until = d.get("onlineDuration")
    except Exception:
        pass

    if app_id:
        try:
            q = urllib.parse.urlencode({"cDocID": info.doc_uri, "cAppID": app_id, "access-token": ""})
            r = _get_json(base + "/cpdfapi/v1/documents/drm?" + q, timeout=timeout)
            if r.get("ret") == 0 and r.get("data"):
                info.content_key_len = len(r["data"][0].get("contentKey") or "")
        except Exception:
            pass
    return info
