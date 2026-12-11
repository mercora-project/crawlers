import logging
import os
import uuid
from typing import Optional

from curl_cffi.requests import AsyncSession
from scrapy import signals
from scrapy.http import HtmlResponse

logger = logging.getLogger("CurlCffiDownloaderMiddleware")

STRIP_RESPONSE_HEADERS = {b"content-encoding", b"content-length", b"transfer-encoding"}
ROTATE_STATUS_CODES = {403, 429, 503}


class CurlCffiDownloaderMiddleware:
    def __init__(
        self,
        impersonate: str = "chrome",
        timeout: int = 15,
        proxy_template: Optional[str] = None,
        rotate_every: int = 50,
    ):
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy_template = proxy_template
        self.rotate_every = rotate_every
        self.session: Optional[AsyncSession] = None
        self.session_id = self._new_session_id()
        self.request_count = 0

    @classmethod
    def from_crawler(cls, crawler):
        settings = crawler.settings
        impersonate = settings.get("CURL_CFFI_IMPERSONATE", "chrome")
        timeout = settings.getint("DOWNLOAD_TIMEOUT", 15)
        proxy_env_var = settings.get("PROXY_ENV_VAR", "MERCORA_PROXY_AE")
        proxy_template = os.environ.get(proxy_env_var) or settings.get("CURL_CFFI_PROXY")
        rotate_every = settings.getint("PROXY_ROTATE_EVERY", 50)

        mw = cls(
            impersonate=impersonate,
            timeout=timeout,
            proxy_template=proxy_template,
            rotate_every=rotate_every,
        )
        crawler.signals.connect(mw.spider_closed, signal=signals.spider_closed)
        return mw

    @staticmethod
    def _new_session_id() -> str:
        return uuid.uuid4().hex[:12]

    def _resolve_proxy(self, override_template: Optional[str] = None) -> Optional[str]:
        template = override_template or self.proxy_template
        if not template:
            return None
        if "{session_id}" in template:
            return template.replace("{session_id}", self.session_id)
        return template

    def _ensure_session(self) -> AsyncSession:
        if self.session is None:
            self.session = AsyncSession(impersonate=self.impersonate)
        return self.session

    async def _rotate_session(self) -> None:
        if self.session is not None:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None
        self.session_id = self._new_session_id()
        self.request_count = 0

    async def spider_closed(self, spider) -> None:
        if self.session is not None:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None

    async def process_request(self, request, spider):
        if request.meta.get("rotate_session") or (self.rotate_every > 0 and self.request_count >= self.rotate_every):
            await self._rotate_session()

        session = self._ensure_session()
        self.request_count += 1

        headers = {}
        for k, v in request.headers.items():
            key = k.decode("utf-8") if isinstance(k, bytes) else str(k)
            if isinstance(v, list) and v:
                val = v[0].decode("utf-8") if isinstance(v[0], bytes) else str(v[0])
            elif isinstance(v, bytes):
                val = v.decode("utf-8")
            else:
                val = str(v)
            headers[key] = val

        if not any(k.lower() == "accept-encoding" for k in headers):
            headers["Accept-Encoding"] = "gzip, deflate, br"

        proxy = self._resolve_proxy(request.meta.get("proxy"))
        proxies = {"http": proxy, "https": proxy} if proxy else None
        timeout = request.meta.get("download_timeout", self.timeout)

        try:
            res = await session.request(
                method=request.method,
                url=request.url,
                headers=headers,
                data=request.body or None,
                impersonate=self.impersonate,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=not request.meta.get("dont_redirect", False),
            )
        except Exception as exc:
            logger.warning("CurlCffi request failed for %s: %s", request.url, exc)
            await self._rotate_session()
            raise IOError(f"CurlCffi request error for {request.url}: {exc}") from exc

        if res.status_code in ROTATE_STATUS_CODES:
            logger.warning("Received status %d for %s; rotating proxy session", res.status_code, request.url)
            await self._rotate_session()

        clean_headers = {
            k: v
            for k, v in dict(res.headers).items()
            if (k.encode("utf-8") if isinstance(k, str) else k).lower() not in STRIP_RESPONSE_HEADERS
        }

        return HtmlResponse(
            url=str(res.url or request.url),
            status=res.status_code,
            headers=clean_headers,
            body=res.content,
            encoding="utf-8",
            request=request,
        )
