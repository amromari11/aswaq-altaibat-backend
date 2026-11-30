"""Finding a picture for many products at once, for the admin to review before anything is saved.

For each product, in order:
  1. Open Food Facts by barcode (the product's SKU is the POS barcode);
  2. Open Food Facts by name (Arabic, then English) - kept only when the found product's name really
     matches ours (``utils.product_images.name_score``), so a random photo is never proposed;
  3. Web image search for products Open Food Facts doesn't know (typically local Jordanian brands):
     Google Custom Search when its key is configured, otherwise keyless DuckDuckGo images.

Open Food Facts asks clients to identify themselves and limits name searches to about 10 a minute,
so name searches are capped per batch (``MAX_NAME_SEARCHES``); barcode lookups are not.
Nothing here saves anything: it only proposes picture links.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

from utils.product_images import name_score
from utils.web_images import keyless_search_images, search_images, search_query

OFF_PRODUCT = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
OFF_SEARCH = "https://world.openfoodfacts.org/cgi/search.pl"
USER_AGENT = "AswaqAltaibatAdmin/1.0 (product images)"
TIMEOUT_SECONDS = 10
MAX_NAME_SEARCHES = 8  # per batch: Open Food Facts allows ~10 name searches a minute
NAME_MATCH_MIN = 0.55  # how close a found product's name must be to ours
WORKERS = 6

SOURCE_LABELS_AR = {
    "off_barcode": "Open Food Facts (باركود)",
    "off_name": "Open Food Facts (الاسم)",
    "web": "بحث الصور",
    "web_keyless": "بحث الويب (منتج محلي)",
}


@dataclass
class Proposal:
    product: dict
    url: str | None = None
    source: str | None = None  # a key of SOURCE_LABELS_AR

    @property
    def found(self) -> bool:
        return bool(self.url)


def _https(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    return url if url.startswith("https://") else None


def _barcode(product: dict) -> str | None:
    sku = (product.get("sku") or "").strip()
    return sku if sku.isdigit() and 8 <= len(sku) <= 14 else None


def off_by_barcode(code: str, *, http=requests) -> str | None:
    """The front picture Open Food Facts has for this barcode, if any."""
    try:
        res = http.get(
            OFF_PRODUCT.format(code=code),
            params={"fields": "image_front_url,image_url"},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
        if res.status_code != 200:
            return None
        body = res.json()
    except Exception:
        return None
    if body.get("status") != 1:
        return None
    p = body.get("product") or {}
    return _https(p.get("image_front_url") or p.get("image_url"))


def off_by_name(product: dict, *, http=requests) -> str | None:
    """A picture of the best-matching Open Food Facts product found by our product's name."""
    for name in (product.get("name_ar"), product.get("name")):
        name = (name or "").strip()
        if len(name) < 3:
            continue
        try:
            res = http.get(
                OFF_SEARCH,
                params={
                    "search_terms": name,
                    "search_simple": 1,
                    "action": "process",
                    "json": 1,
                    "page_size": 5,
                    "fields": "product_name,product_name_ar,product_name_en,image_front_url",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_SECONDS,
            )
            if res.status_code != 200:
                continue
            hits = res.json().get("products") or []
        except Exception:
            continue
        best, best_score = None, 0.0
        for hit in hits:
            url = _https(hit.get("image_front_url"))
            if not url:
                continue
            names = [hit.get(k) for k in ("product_name_ar", "product_name", "product_name_en") if hit.get(k)]
            score = max((name_score(n, product) for n in names), default=0.0)
            if score > best_score:
                best, best_score = url, score
        if best and best_score >= NAME_MATCH_MIN:
            return best
    return None


def fetch_batch(
    products: list[dict],
    *,
    http=requests,
    cse_key: str = "",
    cse_cx: str = "",
    max_name_searches: int = MAX_NAME_SEARCHES,
    workers: int = WORKERS,
    web_fallback: bool = True,
) -> list[Proposal]:
    """One proposal per product, in the order given (``url`` None when nothing was found)."""
    proposals = [Proposal(p) for p in products]

    # 1. Barcodes, in parallel (Open Food Facts allows plenty of these).
    def by_code(prop: Proposal) -> None:
        code = _barcode(prop.product)
        if code and (url := off_by_barcode(code, http=http)):
            prop.url, prop.source = url, "off_barcode"

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(by_code, proposals))

    # 2. Names, one at a time and capped (Open Food Facts' search limit).
    searches = 0
    for prop in proposals:
        if prop.found or searches >= max_name_searches:
            continue
        searches += 1
        if url := off_by_name(prop.product, http=http):
            prop.url, prop.source = url, "off_name"

    # 3. Web image search for whatever Open Food Facts had nothing for (local brands). Each result is
    #    only a proposal: the admin approves it in the grid before anything is saved.
    def by_web(prop: Proposal) -> None:
        if prop.found:
            return
        if cse_key and cse_cx:
            try:
                results = search_images(search_query(prop.product), cse_key, cse_cx, num=3, http=http)
            except Exception:
                results = []
            if results:
                prop.url, prop.source = results[0]["url"], "web"
                return
        if web_fallback:
            name = (prop.product.get("name_ar") or prop.product.get("name") or "").strip()
            for query in (search_query(prop.product), f"{name} الأردن"):
                results = keyless_search_images(query, num=3, http=http)
                if results:
                    prop.url, prop.source = results[0]["url"], "web_keyless"
                    return

    for prop in proposals:  # sequential: keyless search is rate-limited
        by_web(prop)
    return proposals
