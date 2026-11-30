"""Finding a product picture on the web and pulling it into our own storage.

* ``search_links`` - Google / Bing image-search pages for a product, opened in a new tab.
* ``search_images`` - optional in-page results through Google's Custom Search JSON API, when the
  ``GOOGLE_CSE_KEY`` and ``GOOGLE_CSE_CX`` secrets are set (no key: the links above still work).
* ``download_image`` - fetches one picture the admin chose, safely: https only, never a private or
  internal address, at most ``MAX_DOWNLOAD_BYTES``, a short timeout. The bytes then go through
  ``utils.images.prepare_product_image`` like any upload, so what we store is always our own clean WebP.

No Streamlit here, so it can be unit-tested with a fake HTTP client.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Callable
from urllib.parse import quote_plus, urlparse

import requests

from utils.images import MAX_UPLOAD_BYTES

MAX_DOWNLOAD_BYTES = MAX_UPLOAD_BYTES
TIMEOUT_SECONDS = 10
MAX_REDIRECTS = 3
CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"


class DownloadRejected(Exception):
    """The link can't be used; ``message`` is Arabic text for the admin."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def search_query(product: dict) -> str:
    """What to search for: the Arabic name (or English), plus the barcode when there is one."""
    name = (product.get("name_ar") or product.get("name") or "").strip()
    sku = (product.get("sku") or "").strip()
    return f"{name} {sku}".strip() if sku.isdigit() and len(sku) >= 6 else name


def search_links(product: dict) -> dict[str, str]:
    """Image-search pages for the product, label -> URL."""
    q = quote_plus(search_query(product))
    return {
        "Google": f"https://www.google.com/search?tbm=isch&q={q}",
        "Bing": f"https://www.bing.com/images/search?q={q}",
    }


def search_images(query: str, key: str, cx: str, *, num: int = 8, http=requests) -> list[dict]:
    """Image results from Google Custom Search: ``[{"url", "thumb", "title"}]`` (https links only)."""
    if not (query and key and cx):
        return []
    res = http.get(
        CSE_ENDPOINT,
        params={"key": key, "cx": cx, "q": query, "searchType": "image", "num": min(max(num, 1), 10), "safe": "active"},
        timeout=TIMEOUT_SECONDS,
    )
    res.raise_for_status()
    out = []
    for item in res.json().get("items", []):
        link = item.get("link") or ""
        if link.startswith("https://"):
            out.append({"url": link, "thumb": (item.get("image") or {}).get("thumbnailLink") or link, "title": item.get("title") or ""})
    return out


DDG_PAGE = "https://duckduckgo.com/"
DDG_IMAGES = "https://duckduckgo.com/i.js"
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MIN_SIDE = 300  # px: skip thumbnails and icons when the size is known


def keyless_search_images(query: str, *, num: int = 5, http=requests) -> list[dict]:
    """Image results with no API key (DuckDuckGo image search), same shape as ``search_images``.

    Local Jordanian / Levant brands are often missing from Open Food Facts but do show up here.
    Best effort: any failure (blocked, layout change, offline) returns ``[]``, never raises.
    """
    query = (query or "").strip()
    if not query:
        return []
    headers = {"User-Agent": BROWSER_UA, "Referer": DDG_PAGE}
    try:
        page = http.get(DDG_PAGE, params={"q": query, "iax": "images", "ia": "images"}, headers=headers, timeout=TIMEOUT_SECONDS)
        match = re.search(r"vqd=[\"']?([\d-]+)", page.text)
        if not match:
            return []
        res = http.get(
            DDG_IMAGES,
            params={"l": "wt-wt", "o": "json", "q": query, "vqd": match.group(1), "f": ",,,,,", "p": "1"},
            headers=headers,
            timeout=TIMEOUT_SECONDS,
        )
        items = res.json().get("results") or []
    except Exception:
        return []
    out = []
    for item in items:
        link = item.get("image") or ""
        small = min(item.get("width") or MIN_SIDE, item.get("height") or MIN_SIDE) < MIN_SIDE
        if link.startswith("https://") and not small:
            out.append({"url": link, "thumb": item.get("thumbnail") or link, "title": item.get("title") or ""})
        if len(out) >= num:
            break
    return out


def _public_host(host: str, resolve: Callable[[str], list[str]]) -> bool:
    try:
        addresses = resolve(host)
    except OSError:
        return False
    if not addresses:
        return False
    for addr in addresses:
        ip = ipaddress.ip_address(addr)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def _resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, 443)})


def download_image(url: str, *, http=requests, resolve: Callable[[str], list[str]] = _resolve) -> bytes:
    """The picture behind ``url``; raises ``DownloadRejected`` with an Arabic reason otherwise."""
    for _ in range(MAX_REDIRECTS + 1):
        parsed = urlparse((url or "").strip())
        if parsed.scheme != "https" or not parsed.hostname:
            raise DownloadRejected("الرابط غير صالح — يجب أن يبدأ بـ https://")
        if not _public_host(parsed.hostname, resolve):
            raise DownloadRejected("لا يمكن التنزيل من هذا العنوان.")
        try:
            res = http.get(url, stream=True, timeout=TIMEOUT_SECONDS, allow_redirects=False, headers={"User-Agent": "AswaqAltaibatAdmin/1.0"})
        except requests.RequestException:
            raise DownloadRejected("تعذر الوصول إلى الرابط — تحقق منه وحاول مرة أخرى.") from None
        if res.status_code in (301, 302, 303, 307, 308) and res.headers.get("Location"):
            url = requests.compat.urljoin(url, res.headers["Location"])  # re-checked on the next loop
            continue
        break
    else:
        raise DownloadRejected("الرابط يحوّل كثيراً — استخدم رابط الصورة نفسها.")

    if res.status_code != 200:
        raise DownloadRejected(f"لم تُحمَّل الصورة (رمز {res.status_code}).")
    if not (res.headers.get("Content-Type") or "").lower().startswith("image/"):
        raise DownloadRejected("الرابط لا يشير إلى صورة — افتح الصورة نفسها وانسخ رابطها.")
    if int(res.headers.get("Content-Length") or 0) > MAX_DOWNLOAD_BYTES:
        raise DownloadRejected("الصورة كبيرة جداً.")
    data = bytearray()
    for chunk in res.iter_content(64 * 1024):
        data += chunk
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise DownloadRejected("الصورة كبيرة جداً.")
    if not data:
        raise DownloadRejected("الصورة فارغة.")
    return bytes(data)
