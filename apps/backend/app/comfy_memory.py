"""Shared helper: release ComfyUI idle model cache when Windows commit headroom is low.

Root cause of prior TTS/H3 failures was commit exhaustion (OSError 1455 /
CUDA access violation), not a model bug. Both quick_test and local_avatar call
this before submitting a ComfyUI workflow.
"""
import json
import time
import urllib.request


def commit_headroom_bytes() -> int | None:
    """Windows commit headroom (RAM + pagefile still committable) in bytes."""
    try:
        import ctypes
        from ctypes import wintypes

        class _MSX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        m = _MSX()
        m.dwLength = ctypes.sizeof(_MSX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return int(m.ullAvailPageFile)
    except Exception:
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def release_comfy_models_if_commit_low(comfy_url: str, min_headroom_gb: float = 6.0) -> None:
    """If commit headroom is below the threshold and ComfyUI queue is idle, POST /free.

    Never disturbs an active queue; any failure is ignored so generation can still
    proceed and let the workflow itself report the real error.
    """
    head = commit_headroom_bytes()
    if head is None or head >= min_headroom_gb * 1024**3:
        return
    base = comfy_url.rstrip("/")
    try:
        with _opener().open(base + "/queue", timeout=8) as r:
            queue = json.loads(r.read(4096))
        if queue.get("queue_running") or queue.get("queue_pending"):
            return
        body = json.dumps({"unload_models": True, "free_memory": True}).encode()
        req = urllib.request.Request(base + "/free", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with _opener().open(req, timeout=20) as r:
            r.read(4096)  # /free returns an empty body
        for _ in range(15):
            time.sleep(1)
            head = commit_headroom_bytes()
            if head is None or head >= min_headroom_gb * 1024**3:
                return
    except Exception:
        return
