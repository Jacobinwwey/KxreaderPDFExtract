"""Chrome DevTools Protocol 的最小客户端封装。"""

from __future__ import annotations

import itertools
import json

from .ws import WebSocket


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, ws_url: str, timeout: float = 120.0):
        self.ws = WebSocket(ws_url, timeout=timeout)
        self._ids = itertools.count(1)

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        msg_id = next(self._ids)
        self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        while True:
            raw = self.ws.recv(timeout=timeout)
            if raw is None:
                raise CDPError("websocket closed while waiting for %s" % method)
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("id") != msg_id:
                continue  # 事件通知，忽略
            if "error" in msg:
                raise CDPError("%s -> %s" % (method, msg["error"]))
            return msg.get("result", {})

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float | None = None):
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
                "allowUnsafeEvalBlockedByCSP": True,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            det = result["exceptionDetails"]
            desc = det.get("exception", {}).get("description") or det.get("text")
            raise CDPError("JS exception: %s" % str(desc)[:400])
        return result.get("result", {}).get("value")

    def close(self):
        self.ws.close()
