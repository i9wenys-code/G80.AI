"""本机 API 边界：CORS 之外仍需拒绝非受信 Host、来源和代理头。"""
from urllib.parse import urlsplit

from starlette.responses import JSONResponse


LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "80era.local"})
LOCAL_ORIGINS = frozenset({
    "http://127.0.0.1:5173", "http://localhost:5173",
    "https://80era.local", "http://80era.local",
    "http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000",
})


def _local_host(value: str) -> bool:
    try:
        parsed = urlsplit("//" + value)
        parsed.port
        return bool(value and parsed.hostname in LOCAL_HOSTS and
                    parsed.username is None and parsed.password is None and
                    not (parsed.path or parsed.query or parsed.fragment))
    except ValueError:
        return False


class LocalRequestGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = [(k.decode("latin-1").lower(), v.decode("latin-1"))
                   for k, v in scope.get("headers", [])]
        hosts = [v for k, v in headers if k == "host"]
        origins = [v for k, v in headers if k == "origin"]
        proxy = any(k == "forwarded" or k.startswith("x-forwarded") or
                    k in {"x-real-ip", "x-client-ip", "true-client-ip",
                          "cf-connecting-ip", "fastly-client-ip", "via"}
                    for k, _ in headers)
        if (len(hosts) != 1 or not _local_host(hosts[0]) or proxy or
                len(origins) > 1 or
                (origins and origins[0] not in LOCAL_ORIGINS)):
            response = JSONResponse({"detail": "拒绝非本机来源、非法 Host 或代理请求"}, status_code=403)
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)
