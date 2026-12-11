import logging
import time
from typing import Any, Dict, Optional
from curl_cffi import requests

logger = logging.getLogger("BaseHttpClient")


class BaseHttpClient:
    def __init__(
        self,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        impersonate: str = "chrome120",
        timeout: int = 15,
        proxy: Optional[str] = None,
        max_retries: int = 3,
    ):
        self.user_agent = user_agent
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy = proxy
        self.max_retries = max_retries
        self.session = requests.Session()

    def _default_headers(self) -> Dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
            "Sec-Ch-Ua": '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        }

    def reset_session(self):
        try:
            self.session.close()
        except Exception:
            pass
        self.session = requests.Session()

    def get(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[int] = None,
        proxy: Optional[str] = None,
    ) -> Optional[requests.Response]:
        req_headers = self._default_headers()
        if headers:
            req_headers.update(headers)

        effective_proxy = proxy or self.proxy
        proxies = {"all": effective_proxy} if effective_proxy else {"all": None}
        effective_timeout = timeout or self.timeout

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.get(
                    url,
                    headers=req_headers,
                    params=params,
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=effective_timeout,
                )
                return response
            except Exception as e:
                logger.warning("Attempt %d/%d failed for GET %s: %s", attempt, self.max_retries, url, e)
                self.reset_session()
                if attempt < self.max_retries:
                    time.sleep(attempt * 1.5)

        return None

    def post(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        data: Optional[Any] = None,
        json: Optional[Dict[str, Any]] = None,
        timeout: Optional[int] = None,
        proxy: Optional[str] = None,
    ) -> Optional[requests.Response]:
        req_headers = self._default_headers()
        if headers:
            req_headers.update(headers)

        effective_proxy = proxy or self.proxy
        proxies = {"all": effective_proxy} if effective_proxy else {"all": None}
        effective_timeout = timeout or self.timeout

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.post(
                    url,
                    headers=req_headers,
                    data=data,
                    json=json,
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=effective_timeout,
                )
                return response
            except Exception as e:
                logger.warning("Attempt %d/%d failed for POST %s: %s", attempt, self.max_retries, url, e)
                self.reset_session()
                if attempt < self.max_retries:
                    time.sleep(attempt * 1.5)

        return None
