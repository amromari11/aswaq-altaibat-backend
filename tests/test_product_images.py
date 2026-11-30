"""Product pictures: bulk matching rules, storage helpers (fake client) and the admin page (AppTest)."""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

import utils.db as db
import utils.product_image_admin as admin
from utils.product_images import barcodes_in_filename, name_score, normalize_name, plan_uploads, sku_from_filename

# --- matching files to products ---------------------------------------------------


@pytest.mark.parametrize(
    "name, sku",
    [("6281001234567.jpg", "6281001234567"), ("  123 .PNG", "123"), ("a.b.webp", "a.b"), ("noext", "noext"), ("", "")],
)
def test_sku_is_the_file_name_without_extension(name, sku):
    assert sku_from_filename(name) == sku


def _p(sku, image=None):
    return {"id": f"id-{sku}", "sku": sku, "image_url": image}


def test_plan_covers_every_case():
    products = {"111": _p("111"), "222": _p("222", "https://old/x.webp")}
    rows = plan_uploads(["111.jpg", "222.jpg", "999.jpg", "111.png"], products, replace_existing=False)
    assert [(r.filename, r.status) for r in rows] == [
        ("111.jpg", "save"),
        ("222.jpg", "skip_has_image"),
        ("999.jpg", "unknown_sku"),
        ("111.png", "duplicate"),
    ]
    assert [r.will_save for r in rows] == [True, False, False, False]
    assert rows[2].product is None and rows[0].product["id"] == "id-111"


def test_replace_existing_overwrites_only_when_asked():
    products = {"222": _p("222", "https://old/x.webp")}
    (row,) = plan_uploads(["222.jpg"], products, replace_existing=True)
    assert row.status == "replace" and row.will_save


def test_first_file_for_a_sku_wins_even_if_it_is_skipped():
    products = {"222": _p("222", "https://old/x.webp")}
    rows = plan_uploads(["222.jpg", "222.png"], products, replace_existing=False)
    assert [r.status for r in rows] == ["skip_has_image", "duplicate"]


# --- storage helpers with a fake Supabase ------------------------------------------


class FakeTable:
    def __init__(self, s):
        self.s = s
        self.filters = []

    def select(self, *a, **k):
        self.op = "select"
        return self

    def update(self, values):
        self.op, self.values = "update", values
        return self

    def eq(self, col, val):
        self.where = (col, val)
        self.filters.append(("eq", col, val))
        return self

    def gt(self, col, val):
        self.filters.append(("gt", col, val))
        return self

    def in_(self, col, vals):
        self.filters.append(("in", col, list(vals)))
        return self

    def or_(self, expr):
        self.filters.append(("or", expr))
        return self

    def order(self, *a, **k):
        return self

    def range(self, a, b):
        return self

    def limit(self, n):
        self.filters.append(("limit", n))
        return self

    @property
    def not_(self):
        return self

    def is_(self, col, val):
        self.filters.append(("not_is", col, val))
        return self

    def execute(self):
        if self.s.fail_row:
            raise RuntimeError("row failed")
        self.s.log.append((self.table_name, self.op, getattr(self, "values", None), getattr(self, "where", None), self.filters))

        class R:
            data = [{"id": "x"}]
            count = 7

        return R()


class FakeBucket:
    def __init__(self, s, name):
        self.s, self.name = s, name

    def upload(self, path, data, opts):
        self.s.log.append(("upload", self.name, path, opts["content-type"], opts["x-upsert"]))

    def get_public_url(self, path):
        return f"https://x.supabase.co/storage/v1/object/public/{self.name}/{path}?"

    def remove(self, paths):
        self.s.log.append(("remove", self.name, tuple(paths)))


class FakeClient:
    def __init__(self):
        self.log, self.fail_row = [], False

    def table(self, name):
        t = FakeTable(self)
        t.table_name = name
        return t

    @property
    def storage(self):
        outer = self

        class _S:
            def from_(self, name):
                return FakeBucket(outer, name)

        return _S()


@pytest.fixture
def sb(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(db, "get_supabase", lambda: client)
    for fn in (db.fetch_products, db.count_products_with_image, db.fetch_categories):
        monkeypatch.setattr(fn, "clear", lambda: client.log.append(("cache_clear",)), raising=False)
    return client


def kinds(sb):
    return [e[0] for e in sb.log if e[0] != "cache_clear"]


def test_upload_uses_the_products_bucket_and_replaces_the_old_file_last(sb):
    url = db.upload_product_image("p1", b"WEBP", "image/webp", old_path="products/p1/old.webp")
    assert kinds(sb) == ["upload", "products", "remove"]
    _, bucket, path, ctype, upsert = sb.log[0]
    assert bucket == "product-images" and path.startswith("products/p1/") and path.endswith(".webp")
    assert (ctype, upsert) == ("image/webp", "false")
    assert url == f"https://x.supabase.co/storage/v1/object/public/product-images/{path}"
    assert sb.log[1][2] == {"image_url": url, "image_path": path} and sb.log[1][3] == ("id", "p1")
    assert sb.log[2] == ("remove", "product-images", ("products/p1/old.webp",))


def test_failed_row_update_removes_the_new_file(sb):
    sb.fail_row = True
    with pytest.raises(RuntimeError):
        db.upload_product_image("p1", b"x", "image/webp", old_path="products/p1/old.webp")
    removed = [e for e in sb.log if e[0] == "remove"]
    assert len(removed) == 1 and removed[0][2][0].startswith("products/p1/") and "old" not in removed[0][2][0]


def test_link_and_remove_clear_the_path_and_delete_the_old_file(sb):
    db.set_product_image_link("p1", " https://e.com/a.jpg ", old_path="products/p1/old.webp")
    assert sb.log[0][2] == {"image_url": "https://e.com/a.jpg", "image_path": None}
    assert ("remove", "product-images", ("products/p1/old.webp",)) in sb.log
    sb.log.clear()
    db.remove_product_image("p1", "products/p1/o2.webp")
    assert sb.log[0][2] == {"image_url": None, "image_path": None}
    with pytest.raises(ValueError):
        db.set_product_image_link("p1", "http://insecure/x.jpg")


def test_search_term_is_cleaned_and_short_terms_never_query(sb):
    assert db.find_products("a") == [] and db.find_products("  ") == [] and sb.log == []
    db.find_products("حليب, (x)%")
    (entry,) = [e for e in sb.log if e[0] == "products"]
    expr = next(f[1] for f in entry[4] if f[0] == "or")
    assert "," not in expr.split("ilike.%", 1)[1].split("%", 1)[0] and "(" not in expr and ")" not in expr
    assert "sku.ilike" in expr and "name_ar.ilike" in expr


def test_lookups_are_chunked(sb):
    db.fetch_products_by_skus([str(i) for i in range(250)])
    ins = [f for e in sb.log for f in e[4] if f[0] == "in"]
    assert [len(f[2]) for f in ins] == [100, 100, 50]


def test_picture_lookups_only_return_active_in_stock_products(sb):
    db.find_products("حليب")
    db.fetch_products_by_skus(["1"])
    db.fetch_products_by_ids(["a"])
    db.fetch_products_missing_images()
    for entry in [e for e in sb.log if e[0] == "products"]:
        assert ("eq", "is_active", True) in entry[4] and ("gt", "stock_quantity", 0) in entry[4]


def test_count_with_image_asks_for_non_null_urls(sb):
    assert db.count_products_with_image() == 7
    assert ("not_is", "image_url", "null") in sb.log[0][4]


# --- the page -------------------------------------------------------------------

SCRIPT = "from utils.product_image_admin import render_product_images_page\nrender_product_images_page()\n"


def jpeg(size=(800, 600)):
    buf = BytesIO()
    Image.new("RGB", size, (200, 60, 60)).save(buf, "JPEG")
    return buf.getvalue()


MILK = {"id": "m1", "name": "Milk", "name_ar": "حليب", "sku": "111", "image_url": None, "image_path": None, "category_id": "c1"}
CHEESE = {"id": "c1p", "name": "Cheese", "name_ar": "جبنة", "sku": "222", "image_url": "https://old/x.webp", "image_path": "products/c1p/o.webp", "category_id": "c1"}


@pytest.fixture
def page(monkeypatch):
    state = {"calls": [], "top": [], "found": [MILK, CHEESE], "missing": [MILK], "missing_args": []}
    monkeypatch.setattr(db, "count_products", lambda **k: 1000)
    monkeypatch.setattr(db, "count_products_with_image", lambda: 250)
    monkeypatch.setattr(db, "fetch_top_products", lambda s, e, n=20: state["top"])
    monkeypatch.setattr(db, "fetch_products_by_ids", lambda ids: [p for p in (MILK, CHEESE) if p["id"] in ids])
    monkeypatch.setattr(db, "fetch_products_by_skus", lambda skus: [p for p in (MILK, CHEESE) if p["sku"] in skus])
    monkeypatch.setattr(db, "find_products", lambda term, limit=30: state["found"])
    monkeypatch.setattr(db, "upload_product_image", lambda *a: state["calls"].append(("upload", a)) or "https://u")
    monkeypatch.setattr(db, "set_product_image_link", lambda *a: state["calls"].append(("link", a)))
    monkeypatch.setattr(db, "remove_product_image", lambda *a: state["calls"].append(("remove", a)))

    def missing(offset=0, limit=25, term="", category_id=None):
        state["missing_args"].append((offset, limit, term) if category_id is None else (offset, limit, term, category_id))
        return state["missing"], 60

    monkeypatch.setattr(db, "fetch_products_missing_images", missing)
    monkeypatch.setattr(db, "fetch_categories", lambda: [{"id": "c1", "name": "Dairy", "name_ar": "ألبان", "is_active": True}])
    # Never reach the web from a test.
    monkeypatch.setattr(admin, "download_image", lambda url: state.setdefault("downloaded", []).append(url) or jpeg())
    return state


def run():
    at = AppTest.from_string(SCRIPT, default_timeout=30).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_shows_how_many_products_have_pictures(page):
    at = run()
    values = {m.label: m.value for m in at.metric}
    assert values["المنتجات"] == "1,000" and values["لها صورة"] == "250" and values["بلا صورة"] == "750"


def test_top_sellers_lists_only_those_without_a_picture(page):
    page["top"] = [
        {"product_id": "m1", "units_sold": 40, "orders_count": 9},
        {"product_id": "c1p", "units_sold": 30, "orders_count": 7},
    ]
    at = run()
    assert any("1 من أصل 2" in c.value for c in at.caption)
    assert any("حليب" in str(d.value) for d in at.dataframe) and not any("جبنة" in str(d.value) for d in at.dataframe)


def test_all_top_sellers_covered_says_so(page):
    page["top"] = [{"product_id": "c1p", "units_sold": 30, "orders_count": 7}]
    assert any("كل المنتجات الأكثر مبيعاً" in s.value for s in run().success)


def test_no_sales_points_to_search(page):
    assert any("لا توجد مبيعات" in i.value for i in run().info)


def test_search_then_upload_saves_a_white_square_with_the_old_path(page):
    at = run()
    at.text_input(key="pimg_search").input("جبنة").run()
    at.selectbox(key="pimg_search_res_pick").select("c1p").run()
    at.file_uploader(key="pimg_search_res_c1p_upload_0").upload("cheese.jpg", jpeg(), "image/jpeg").run()
    assert not at.exception and not at.error
    at.button(key="pimg_search_res_c1p_save").click().run()
    (kind, args), = page["calls"]
    product_id, data, ctype, old_path = args
    assert (kind, product_id, ctype, old_path) == ("upload", "c1p", "image/webp", "products/c1p/o.webp")
    img = Image.open(BytesIO(data))
    assert img.format == "WEBP" and img.size == (600, 600)


def test_search_needs_two_characters(page):
    at = run()
    at.text_input(key="pimg_search").input("ح").run()
    assert any("حرفين" in c.value for c in at.caption)


def test_bad_link_is_refused_and_remove_passes_the_path(page):
    at = run()
    at.text_input(key="pimg_search").input("جبنة").run()
    at.selectbox(key="pimg_search_res_pick").select("c1p").run()
    at.text_input(key="pimg_search_res_c1p_link").input("http://x.example/a.jpg").run()
    at.button(key="pimg_search_res_c1p_use_link").click().run()
    assert page["calls"] == [] and any("https" in e.value for e in at.error)
    at.button(key="pimg_search_res_c1p_remove").click().run()
    assert page["calls"] == [("remove", ("c1p", "products/c1p/o.webp"))]


def test_a_non_image_is_explained(page):
    at = run()
    at.text_input(key="pimg_search").input("حليب").run()
    at.selectbox(key="pimg_search_res_pick").select("m1").run()
    at.file_uploader(key="pimg_search_res_m1_upload_0").upload("x.png", b"not an image", "image/png").run()
    assert any("ليس صورة" in e.value for e in at.error)
    assert not any(b.key == "pimg_search_res_m1_save" for b in at.button)


def test_bulk_saves_a_picture_named_after_the_sku(page):
    at = run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("111.jpg", jpeg(), "image/jpeg").run()
    assert not at.exception and any("111.jpg" in str(d.value) for d in at.dataframe)
    at.button(key="pimg_bulk_save").click().run()
    (kind, args), = page["calls"]
    assert (kind, args[0], args[2]) == ("upload", "m1", "image/webp")


def test_bulk_leaves_a_product_that_already_has_a_picture(page):
    at = run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("222.jpg", jpeg(), "image/jpeg").run()
    assert any("للمنتج صورة بالفعل" in str(d.value) for d in at.dataframe)
    assert not any(b.key == "pimg_bulk_save" for b in at.button)


def test_bulk_replace_checkbox_overwrites_it_with_the_old_path(page):
    at = run()
    at.checkbox(key="pimg_bulk_replace").check().run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("222.jpg", jpeg(), "image/jpeg").run()
    at.button(key="pimg_bulk_save").click().run()
    (kind, args), = page["calls"]
    assert (kind, args[0], args[3]) == ("upload", "c1p", "products/c1p/o.webp")


def test_bulk_unknown_sku_and_bad_file_do_not_stop_the_batch(page, monkeypatch):
    at = run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("999.jpg", jpeg(), "image/jpeg").run()
    assert any("لا يوجد منتج بهذا الرمز" in str(d.value) for d in at.dataframe)
    assert not any(b.key == "pimg_bulk_save" for b in at.button)
    at = run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("111.png", b"not an image", "image/png").run()
    at.button(key="pimg_bulk_save").click().run()
    assert page["calls"] == [] and any("ليس صورة" in e.value for e in at.error)


# --- smart matching -------------------------------------------------------------------


def test_barcodes_inside_messy_file_names():
    assert barcodes_in_filename("IMG_6281001234567 (2).jpg") == ["6281001234567"]
    assert barcodes_in_filename("photo-12345.jpg") == []  # too short to be a barcode
    assert barcodes_in_filename("لبن 6251234567890 1kg.png") == ["6251234567890"]


def test_arabic_spellings_compare_equal():
    assert normalize_name("حَليب_المراعى-كامل الدسم.jpg") == normalize_name("حليب المراعي كامل الدسم")
    assert normalize_name("مياه نقيّة.png") == "مياه نقيه"


def test_name_score_prefers_the_right_product():
    milk = {"name_ar": "حليب المراعي كامل الدسم 1 لتر", "name": "Almarai Full Cream Milk 1L"}
    cheese = {"name_ar": "جبنة بيضاء نابلسية", "name": "White Cheese"}
    assert name_score("حليب المراعي كامل الدسم.jpg", milk) > 0.7
    assert name_score("حليب المراعي كامل الدسم.jpg", cheese) < 0.4
    assert name_score("almarai full cream milk.png", milk) > 0.6


def test_plan_matches_by_barcode_in_the_name():
    plan = plan_uploads(["IMG_111000 copy.jpg"], {"111000": dict(MILK, sku="111000")}, replace_existing=False)
    assert (plan[0].status, plan[0].matched_by) == ("save", "barcode")


def test_plan_name_matches_wait_for_approval():
    milk = dict(MILK, name_ar="حليب المراعي كامل الدسم")
    lookup = lambda term: [milk, CHEESE]  # noqa: E731
    pending = plan_uploads(["حليب المراعي كامل الدسم.jpg"], {}, replace_existing=False, name_lookup=lookup)
    assert (pending[0].status, pending[0].matched_by, pending[0].will_save) == ("fuzzy_review", "name", False)
    accepted = plan_uploads(["حليب المراعي كامل الدسم.jpg"], {}, replace_existing=False, name_lookup=lookup, accept_name_matches=True)
    assert (accepted[0].status, accepted[0].product["id"]) == ("save", "m1")
    assert accepted[0].label.startswith("بالاسم (")


def test_plan_with_no_match_says_so():
    plan = plan_uploads(["زيت زيتون.jpg"], {}, replace_existing=False, name_lookup=lambda term: [CHEESE])
    assert plan[0].status == "no_match" and not plan[0].will_save


# --- new page features ---------------------------------------------------------------


def test_missing_tab_lists_products_without_a_picture_a_page_at_a_time(page):
    at = run()
    assert page["missing_args"][0] == (0, 25, "")
    assert any("60" in c.value and "بلا صورة" in c.value for c in at.caption)
    assert at.selectbox(key="pimg_missing_pick").value == "m1"
    at.button(key="pimg_missing_next").click().run()
    assert page["missing_args"][-1] == (25, 25, "")


def test_search_can_show_only_products_without_a_picture(page):
    at = run()
    at.text_input(key="pimg_search").input("ح").run()
    at.text_input(key="pimg_search").input("حليب").run()
    at.toggle(key="pimg_search_missing_only").set_value(True).run()
    options = at.selectbox(key="pimg_search_res_pick").options
    assert options == ["حليب — 111"], "the cheese (which has a picture) is hidden"


def test_web_picture_is_downloaded_cleaned_and_stored_in_one_click(page):
    at = run()
    panel = "pimg_missing_m1"
    assert any(b.label.startswith("بحث في") for b in at.get("link_button")), "Google / Bing search buttons"
    at.text_input(key=f"{panel}_web_url").input("https://example.com/milk.jpg").run()
    at.button(key=f"{panel}_web_save").click().run()
    assert page["downloaded"] == ["https://example.com/milk.jpg"]
    (kind, args), = page["calls"]
    product_id, data, ctype, old_path = args
    assert (kind, product_id, ctype, old_path) == ("upload", "m1", "image/webp", None)
    assert Image.open(BytesIO(data)).size == (600, 600)


def test_a_rejected_web_link_is_explained(page, monkeypatch):
    from utils.web_images import DownloadRejected

    def refuse(url):
        raise DownloadRejected("الرابط لا يشير إلى صورة — افتح الصورة نفسها وانسخ رابطها.")

    monkeypatch.setattr(admin, "download_image", refuse)
    at = run()
    at.text_input(key="pimg_missing_m1_web_url").input("https://example.com/page").run()
    at.button(key="pimg_missing_m1_web_save").click().run()
    assert any("لا يشير إلى صورة" in e.value for e in at.error)
    assert page["calls"] == []


def test_bulk_matches_by_name_only_after_approval(page):
    page["found"] = [dict(MILK, name_ar="حليب المراعي كامل الدسم")]
    at = run()
    at.file_uploader(key="pimg_bulk_upload_0").upload("حليب المراعي كامل الدسم.jpg", jpeg(), "image/jpeg").run()
    assert at.get("button") and not any(b.key == "pimg_bulk_save" for b in at.button), "nothing to save before approval"
    at.checkbox(key="pimg_bulk_accept_names").check().run()
    at.button(key="pimg_bulk_save").click().run()
    (kind, args), = page["calls"]
    assert (kind, args[0]) == ("upload", "m1")


# --- batch auto-fetch and review grid ----------------------------------------------------


def _fake_batch(monkeypatch, page, found: dict[str, str]):
    from utils.auto_fetch import Proposal

    def fake(products, **kw):
        page["batch_kw"] = kw
        page["batch_ids"] = [p["id"] for p in products]
        return [Proposal(p, found.get(p["id"]), "off_barcode" if p["id"] in found else None) for p in products]

    monkeypatch.setattr(admin, "fetch_batch", fake)


def test_auto_fetch_shows_a_review_grid_and_saves_only_the_approved(page, monkeypatch):
    yogurt = dict(MILK, id="y1", name_ar="لبن", sku="333")
    page["missing"] = [MILK, yogurt, dict(MILK, id="z1", name_ar="زعتر", sku="444")]
    _fake_batch(monkeypatch, page, {"m1": "https://images.openfoodfacts.org/m1.jpg", "y1": "https://images.openfoodfacts.org/y1.jpg"})
    at = run()
    at.selectbox(key="auto_category").select("c1").run()
    at.button(key="auto_fetch").click().run()
    assert (0, 25, "", "c1") in page["missing_args"], "first 25 without a picture, in the chosen category"
    assert page["batch_ids"] == ["m1", "y1", "z1"]
    assert any("وُجدت صور لـ 2 من 3" in c.value for c in at.caption)

    boxes = {c.key.rsplit("_", 1)[-1]: c for c in at.checkbox if c.key.startswith("auto_ok_")}
    assert boxes["m1"].value and boxes["y1"].value
    assert not boxes["z1"].value and boxes["z1"].disabled, "nothing found: unticked and cannot be approved"
    assert any("لم يُعثر على صورة" in i.value for i in at.info)

    boxes["y1"].uncheck().run()  # the admin rejects one picture
    at.button(key="auto_save_bottom").click().run()
    assert page["downloaded"] == ["https://images.openfoodfacts.org/m1.jpg"]
    (kind, args), = page["calls"]
    assert (kind, args[0], args[2]) == ("upload", "m1", "image/webp")
    assert any("تم حفظ 1 صورة" in m.value for m in at.success)
    remaining = {c.key.rsplit("_", 1)[-1] for c in at.checkbox if c.key.startswith("auto_ok_")}
    assert remaining == {"y1", "z1"}, "the saved product leaves the grid"


def test_auto_fetch_keeps_a_failed_picture_for_another_try(page, monkeypatch):
    from utils.web_images import DownloadRejected

    page["missing"] = [MILK]
    _fake_batch(monkeypatch, page, {"m1": "https://x.example/m1.jpg"})

    def refuse(url):
        raise DownloadRejected("الرابط لا يشير إلى صورة — افتح الصورة نفسها وانسخ رابطها.")

    monkeypatch.setattr(admin, "download_image", refuse)
    at = run()
    at.button(key="auto_fetch").click().run()
    at.button(key="auto_save_top").click().run()
    assert any("لا يشير إلى صورة" in e.value for e in at.error)
    assert page["calls"] == []
    assert any(c.key.endswith("_m1") for c in at.checkbox), "still in the grid"


def test_auto_fetch_with_nothing_left_says_so(page, monkeypatch):
    page["missing"] = []
    _fake_batch(monkeypatch, page, {})
    at = run()
    at.button(key="auto_fetch").click().run()
    assert any("لا توجد منتجات بلا صور" in m.value for m in at.success)
