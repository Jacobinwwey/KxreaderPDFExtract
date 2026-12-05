"""KXDecrypt —— 科学文库 / KXReader 加密 PDF 转普通 PDF。

模块划分：
    ws       极简 WebSocket 客户端（零依赖，只服务 CDP）
    cdp      Chrome DevTools Protocol 客户端
    kxreader 找 / 启 KXReader，建立会话，注入 extract.js
    extract.js  跑在渲染进程里，调 Foxit WebPDF 引擎取解密后的页与文字
    sink     本地 HTTP 接收端，把渲染进程里的大块数据落盘
    pdfwriter 自己写的 PDF 生成器（位图页 / 书签 / 隐形文字层）
    drm      文件形态识别 + DRM 元信息（授权期限等）
    pipeline 串起来
"""

__version__ = "1.0.0"

from .pipeline import Options, run  # noqa: F401
