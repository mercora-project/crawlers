import logging
import time
from curl_cffi import requests
from scrapy.http import HtmlResponse

logger = logging.getLogger("CurlCffiDownloaderMiddleware")


class CurlCffiDownloaderMiddleware:
    def __init__(self, impersonate: str = "chrome120", timeout: int = 15, proxy: str = None):
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy = proxy
        self.session = requests.Session()

    @classmethod
    def from_crawler(cls, crawler):
        settings = crawler.settings
        impersonate = settings.get("CURL_CFFI_IMPERSONATE", "chrome120")
        timeout = settings.getint("DOWNLOAD_TIMEOUT", 15)
        proxy = settings.get("CURL_CFFI_PROXY", None)
        return cls(impersonate=impersonate, timeout=timeout, proxy=proxy)

    def process_request(self, request, spider):
        headers = {}
        for k, v in request.headers.items():
            key = k.decode("utf-8") if isinstance(k, bytes) else k
            val = v[0].decode("utf-8") if isinstance(v, list) and v and isinstance(v[0], bytes) else (v.decode("utf-8") if isinstance(v, bytes) else str(v))
            headers[key] = val

        if "User-Agent" not in headers:
            headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

        proxies = {"all": self.proxy} if self.proxy else {"all": None}

        for attempt in range(1, 4):
            try:
                res = self.session.get(
                    request.url,
                    headers=headers,
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=self.timeout,
                )

                return HtmlResponse(
                    url=request.url,
                    status=res.status_code,
                    headers=dict(res.headers),
                    body=res.content,
                    encoding="utf-8",
                    request=request,
                )
            except Exception as e:
                logger.warning("Attempt %d CurlCffi failed for %s: %s", attempt, request.url, e)
                # Re-create session on connection or stream error
                self.session = requests.Session()
                time.sleep(attempt * 1.0)

        return None
