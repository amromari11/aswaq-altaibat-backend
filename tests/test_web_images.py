"""Fetching product pictures from the web safely (fake HTTP client, fake DNS)."""

from __future__ import annotations

import pytest

from utils.web_images import DownloadRejected, MAX_DOWNLOAD_BYTES, download_image, search_images, search_links, search_query

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


class Resp:
    def __init__(self, status=200, headers=None, body=b"img", json_data=None):
        self.status_code, self.headers, self._body, self._json = status, headers or {"Content-Type": "image/jpeg"}, body, json_data

    def iter_content(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i : i + n]

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Http:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.responses.pop(0)


def test_downloads_a_public_https_picture():
    http = Http(Resp(body=b"x" * 10))
    assert download_image("https://cdn.example.com/a.jpg", http=http, resolve=PUBLIC) == b"x" * 10
    assert http.calls[0][1]["allow_redirects"] is False and http.calls[0][1]["timeout"] > 0


@pytest.mark.parametrize("url", ["http://example.com/a.jpg", "ftp://x/y", "javascript:alert(1)", "", "https://"])
def test_only_https_links(url):
    with pytest.raises(DownloadRejected):
        download_image(url, http=Http(), resolve=PUBLIC)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"])
def test_never_reaches_private_or_internal_addresses(ip):
    with pytest.raises(DownloadRejected):
        download_image("https://internal.example/a.jpg", http=Http(Resp()), resolve=lambda h: [ip])


def test_a_redirect_to_an_internal_address_is_refused():
    calls = {"n": 0}

    def resolve(host):
        calls["n"] += 1
        return ["93.184.216.34"] if host == "cdn.example.com" else ["10.0.0.1"]

    http = Http(Resp(status=302, headers={"Location": "https://metadata.internal/latest"}))
    with pytest.raises(DownloadRejected):
        download_image("https://cdn.example.com/a.jpg", http=http, resolve=resolve)
    assert calls["n"] == 2


def test_a_web_page_is_not_a_picture():
    with pytest.raises(DownloadRejected, match="لا يشير إلى صورة"):
        download_image("https://example.com/p", http=Http(Resp(headers={"Content-Type": "text/html"})), resolve=PUBLIC)


def test_too_big_is_refused_even_without_a_length_header():
    big = Resp(body=b"x" * (MAX_DOWNLOAD_BYTES + 1))
    with pytest.raises(DownloadRejected, match="كبيرة"):
        download_image("https://example.com/a.jpg", http=Http(big), resolve=PUBLIC)


def test_search_links_and_query_use_the_arabic_name_and_barcode():
    product = {"name_ar": "حليب المراعي", "name": "Milk", "sku": "6281001234567"}
    assert search_query(product) == "حليب المراعي 6281001234567"
    links = search_links(product)
    assert set(links) == {"Google", "Bing"} and all(u.startswith("https://") for u in links.values())
    assert search_query({"name": "Milk", "sku": "12"}) == "Milk", "short codes are not barcodes"


def test_in_page_search_keeps_https_results_only():
    http = Http(Resp(json_data={"items": [
        {"link": "https://a.com/1.jpg", "image": {"thumbnailLink": "https://t/1"}, "title": "one"},
        {"link": "http://b.com/2.jpg", "title": "insecure"},
    ]}))
    results = search_images("حليب", "KEY", "CX", http=http)
    assert results == [{"url": "https://a.com/1.jpg", "thumb": "https://t/1", "title": "one"}]
    assert http.calls[0][1]["params"]["searchType"] == "image"
    assert search_images("حليب", "", "CX", http=Http()) == [], "no key: no call"
