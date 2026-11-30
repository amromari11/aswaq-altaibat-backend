"""Batch picture finding: Open Food Facts by barcode, then by a matching name, then image search."""

from __future__ import annotations

from utils.auto_fetch import fetch_batch, off_by_barcode, off_by_name


class Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class Http:
    """Routes by URL: barcode lookups, name searches and Google image search."""

    def __init__(self, barcodes=None, searches=None, google=None):
        self.barcodes, self.searches, self.google = barcodes or {}, searches or {}, google or []
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        self.calls.append(url)
        assert timeout, "every call has a timeout"
        if "googleapis" in url:
            return Resp({"items": self.google})
        assert "AswaqAltaibat" in headers["User-Agent"], "Open Food Facts wants a named client"
        if "/api/v2/product/" in url:
            code = url.rsplit("/", 1)[-1].removesuffix(".json")
            hit = self.barcodes.get(code)
            return Resp({"status": 1, "product": hit} if hit else {"status": 0})
        return Resp({"products": self.searches.get(params["search_terms"], [])})


MILK = {"id": "m1", "name_ar": "حليب المراعي كامل الدسم", "name": "Almarai full cream milk", "sku": "6281007012345"}
SOAP = {"id": "s1", "name_ar": "صابون لوكس", "name": "Lux soap", "sku": "99"}


def test_barcode_lookup_returns_the_front_picture_over_https():
    http = Http(barcodes={"6281007012345": {"image_front_url": "http://images.openfoodfacts.org/m.jpg"}})
    assert off_by_barcode("6281007012345", http=http) == "https://images.openfoodfacts.org/m.jpg"
    assert off_by_barcode("0000000000000", http=http) is None


def test_name_search_only_accepts_a_real_name_match():
    good = Http(searches={"صابون لوكس": [{"product_name": "صابون لوكس", "image_front_url": "https://i/lux.jpg"}]})
    assert off_by_name(SOAP, http=good) == "https://i/lux.jpg"
    unrelated = Http(searches={"صابون لوكس": [{"product_name": "Chocolate wafer", "image_front_url": "https://i/x.jpg"}],
                               "Lux soap": [{"product_name": "Tomato paste", "image_front_url": "https://i/y.jpg"}]})
    assert off_by_name(SOAP, http=unrelated) is None, "a random product's photo is never proposed"


def test_batch_tries_barcode_then_name_then_image_search():
    other = {"id": "o1", "name_ar": "منتج مجهول", "name": "", "sku": "12"}
    http = Http(
        barcodes={"6281007012345": {"image_front_url": "https://i/milk.jpg"}},
        searches={"صابون لوكس": [{"product_name": "صابون لوكس", "image_front_url": "https://i/lux.jpg"}]},
        google=[{"link": "https://web/unknown.jpg", "image": {"thumbnailLink": "https://t"}}],
    )
    out = fetch_batch([MILK, SOAP, other], http=http, cse_key="K", cse_cx="C", workers=2)
    assert [(p.product["id"], p.url, p.source) for p in out] == [
        ("m1", "https://i/milk.jpg", "off_barcode"),
        ("s1", "https://i/lux.jpg", "off_name"),
        ("o1", "https://web/unknown.jpg", "web"),
    ]


def test_without_a_search_key_unmatched_products_stay_empty():
    out = fetch_batch([SOAP], http=Http(), workers=1)
    assert not out[0].found and out[0].source is None


def test_name_searches_are_capped_per_batch():
    many = [{"id": f"p{i}", "name_ar": f"منتج رقم {i}", "name": "", "sku": ""} for i in range(20)]
    http = Http()
    fetch_batch(many, http=http, max_name_searches=3, workers=1)
    searches = [u for u in http.calls if "search.pl" in u]
    assert len(searches) <= 3 * 2, "at most 3 products searched by name (Arabic and English each)"


class DdgHttp:
    """Open Food Facts knows nothing; DuckDuckGo images does."""

    def __init__(self, results):
        self.results, self.queries = results, []

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        assert timeout
        if "/api/v2/product/" in url:
            return Resp({"status": 0})
        if "duckduckgo.com/i.js" in url:
            self.queries.append(params["q"])
            return Resp({"results": self.results})
        if "duckduckgo.com" in url:
            r = Resp({})
            r.text = "...vqd=\"4-123456789\"..."
            return r
        return Resp({"products": []})


def test_local_brand_falls_back_to_keyless_web_search():
    local = {"id": "j1", "name_ar": "جبنة الجبل", "name": "", "sku": "6291234567890"}
    http = DdgHttp([
        {"image": "http://insecure/x.jpg", "width": 800, "height": 800},
        {"image": "https://i/tiny.jpg", "width": 80, "height": 80},
        {"image": "https://i/jabal.jpg", "thumbnail": "https://t/j.jpg", "width": 600, "height": 700},
    ])
    (prop,) = fetch_batch([local], http=http, max_name_searches=0)
    assert prop.url == "https://i/jabal.jpg" and prop.source == "web_keyless"
    assert prop.url and "جبنة الجبل" in http.queries[0]


def test_keyless_fallback_can_be_off_and_never_raises():
    local = {"id": "j1", "name_ar": "جبنة الجبل", "name": "", "sku": "62"}
    assert fetch_batch([local], http=DdgHttp([]), max_name_searches=0)[0].url is None
    assert fetch_batch([local], http=DdgHttp([{"image": "https://i/a.jpg"}]), max_name_searches=0, web_fallback=False)[0].url is None
