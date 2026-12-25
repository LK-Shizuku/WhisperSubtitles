#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Google Translate (free web endpoint) client for Japanese → Chinese.

This uses the public ``translate.googleapis.com`` endpoint that the Google
Translate web widget calls. It needs no API key, but it is an unofficial
interface: Google may rate-limit it, and the recognized text is sent to Google.
"""
from __future__ import annotations

import sys
import time
from typing import Optional

import requests

ENDPOINT = "https://translate.googleapis.com/translate_a/single"

_TARGETS = {
    "zho_hans": "zh-CN",
    "zho_hant": "zh-TW",
    "zh-cn": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hans": "zh-CN",
    "zh-hant": "zh-TW",
    "zh": "zh-CN",
}


def map_target_lang(code: str) -> str:
    """Map NLLB-style or common Chinese codes to a Google target language."""
    key = (code or "").strip().lower()
    target = _TARGETS.get(key)
    if target is None:
        raise RuntimeError(
            f"Google 翻译不支持的目标语言：{code!r}；"
            "可用 zho_Hans / zho_Hant / zh-CN / zh-TW"
        )
    return target


class GoogleTranslateClient:
    """Small synchronous client. One instance can be reused for many requests."""

    RETRYABLE_STATUS = {429, 500, 502, 503, 504}

    def __init__(
        self,
        target_lang: str,
        source_lang: str = "ja",
        proxy: Optional[str] = None,
        timeout: tuple[float, float] = (6.0, 18.0),
        max_attempts: int = 3,
    ):
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.endpoint = ENDPOINT
        self.max_attempts = max(1, max_attempts)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"
                ),
                "Accept": "*/*",
            }
        )
        # Respect system/environment proxy settings by default.
        self.session.trust_env = True
        if proxy:
            if "://" not in proxy:
                proxy = "http://" + proxy
            self.session.proxies.update({"http": proxy, "https": proxy})

    def translate(self, text: str) -> str:
        source = " ".join((text or "").splitlines()).strip()
        if not source:
            return ""

        data = {
            "client": "gtx",
            "sl": self.source_lang,
            "tl": self.target_lang,
            "dt": "t",
            "q": source,
        }
        last_error = "未知错误"
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.session.post(self.endpoint, data=data, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                        chunks = payload[0] if isinstance(payload, list) and payload else []
                        translated = "".join(
                            part[0]
                            for part in chunks
                            if isinstance(part, list) and part and isinstance(part[0], str)
                        ).strip()
                    except (ValueError, TypeError, IndexError) as exc:
                        last_error = f"无法解析返回内容：{exc}"
                    else:
                        if translated:
                            return translated
                        last_error = "返回了空译文"
                elif resp.status_code in self.RETRYABLE_STATUS:
                    last_error = f"HTTP {resp.status_code}"
                else:
                    snippet = (resp.text or "").strip().replace("\n", " ")[:160]
                    raise RuntimeError(
                        f"Google 翻译返回 HTTP {resp.status_code}"
                        + (f"：{snippet}" if snippet else "")
                    )

            if attempt < self.max_attempts:
                time.sleep(float(attempt))

        raise RuntimeError(
            f"Google 翻译失败（{last_error}）。请检查网络或使用 --proxy；"
            "也可以改用本地 --translator opus。"
        )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("用法：python google_translate.py 日本語のテキスト")
    client = GoogleTranslateClient(map_target_lang("zho_Hans"))
    print(client.translate(" ".join(sys.argv[1:])))
