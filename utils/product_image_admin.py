"""The "صور المنتجات" page: add pictures to products one by one or in bulk.

Products without a picture show their category's picture in the app, so this is about filling in the
products that matter most first: the page lists best sellers that still have none, then every product
still missing one, lets you search any product by name or SKU, fetch a picture from the web in one click
(searched for you, then downloaded, cleaned up and stored in our bucket), and takes a whole folder of
pictures matched by SKU, a barcode in the file name, or the product's name.
"""

from __future__ import annotations

import streamlit as st

import utils.db as db
from utils.images import MAX_UPLOAD_BYTES, MIN_SIDE, ImageRejected, prepare_product_image
from utils.insights import PERIOD_LABELS_AR, period_range
from utils.product_images import barcodes_in_filename, plan_uploads, sku_from_filename
from utils.auto_fetch import SOURCE_LABELS_AR, fetch_batch
from utils.web_images import DownloadRejected, download_image, search_images, search_links, search_query

BULK_LIMIT = 50  # files handled per click: each is processed and uploaded one by one
MISSING_PAGE = 25  # products per page in the "بلا صور" list
MATCHED_BY_AR = {"sku": "الرمز", "barcode": "باركود في الاسم", "name": "اسم المنتج"}


def _label(product: dict) -> str:
    name = product.get("name_ar") or product.get("name") or "—"
    return f"{name} — {product['sku']}" if product.get("sku") else name


def _status(product: dict) -> str:
    if product.get("image_path"):
        return "صورة مرفوعة من لوحة التحكم"
    if product.get("image_url"):
        return "صورة من رابط"
    return "بلا صورة — يظهر في التطبيق بصورة قسمه"


def render_product_image_panel(product: dict, key: str) -> None:
    """Upload / link / remove for one product."""
    pid, old_path, image_url = product["id"], product.get("image_path"), product.get("image_url")
    version_key = f"{key}_version"
    version = st.session_state.get(version_key, 0)

    st.markdown(f"**{_label(product)}**")
    preview_col, controls_col = st.columns([1, 2])
    with preview_col:
        if image_url:
            st.image(image_url, width=150)
        st.caption(_status(product))
    with controls_col:
        uploaded = st.file_uploader(
            f"رفع صورة (PNG أو JPG أو WebP، حتى {MAX_UPLOAD_BYTES // (1024 * 1024)} ميغابايت)",
            type=["png", "jpg", "jpeg", "webp"],
            key=f"{key}_upload_{version}",
            help=f"تظهر الصورة كاملة على خلفية بيضاء دون قص، بحجم أقصاه 600×600. الحد الأدنى {MIN_SIDE} بكسل.",
        )
        if uploaded is not None:
            try:
                prepared = prepare_product_image(uploaded.getvalue())
            except ImageRejected as exc:
                st.error(exc.message)
            else:
                st.image(prepared.data, width=150, caption=f"هكذا ستظهر ({prepared.size}×{prepared.size})")
                if st.button("حفظ الصورة", type="primary", icon=":material/cloud_upload:", key=f"{key}_save"):
                    try:
                        db.upload_product_image(pid, prepared.data, prepared.content_type, old_path)
                    except Exception as exc:
                        st.error(f"تعذر رفع الصورة: {exc}")
                    else:
                        st.session_state[version_key] = version + 1
                        st.toast("تم حفظ صورة المنتج.", icon=":material/check_circle:")
                        st.rerun()

        _render_web_picture(product, key, old_path, version_key, version)

        with st.expander("أو استخدم رابط صورة كما هو (دون تنزيل)"):
            link = st.text_input("رابط الصورة (https)", placeholder="https://…", key=f"{key}_link", label_visibility="collapsed")
            if st.button("استخدام الرابط", icon=":material/link:", key=f"{key}_use_link"):
                if not db.is_valid_image_link(link):
                    st.error("الرابط غير صالح — يجب أن يبدأ بـ https:// ويشير إلى صورة.")
                else:
                    try:
                        db.set_product_image_link(pid, link, old_path)
                    except Exception as exc:
                        st.error(f"تعذر حفظ الرابط: {exc}")
                    else:
                        st.toast("تم تحديث صورة المنتج.", icon=":material/check_circle:")
                        st.rerun()

        if image_url and st.button("حذف الصورة", icon=":material/delete:", key=f"{key}_remove"):
            try:
                db.remove_product_image(pid, old_path)
            except Exception as exc:
                st.error(f"تعذر حذف الصورة: {exc}")
            else:
                st.toast("تم حذف صورة المنتج.", icon=":material/check_circle:")
                st.rerun()


def _secret(name: str) -> str:
    try:
        return str(st.secrets.get(name, "") or "")
    except Exception:
        return ""


def _save_from_web(product: dict, url: str, old_path: str | None, version_key: str, version: int) -> None:
    """Download, clean up (trim, pad, white square WebP) and store one picture from the web."""
    try:
        prepared = prepare_product_image(download_image(url))
        db.upload_product_image(product["id"], prepared.data, prepared.content_type, old_path)
    except DownloadRejected as exc:
        st.error(exc.message)
    except ImageRejected as exc:
        st.error(exc.message)
    except Exception as exc:
        st.error(f"تعذر حفظ الصورة: {exc}")
    else:
        st.session_state[version_key] = version + 1
        st.toast("تم تنزيل الصورة وتحسينها وحفظها.", icon=":material/check_circle:")
        st.rerun()


def _render_web_picture(product: dict, key: str, old_path: str | None, version_key: str, version: int) -> None:
    """Find a picture on the web and keep it with one click."""
    with st.expander("🌐 صورة من الإنترنت", expanded=not product.get("image_url")):
        st.caption(
            "ابحث عن صورة واضحة للمنتج على خلفية فاتحة، ثم انسخ رابط الصورة نفسها والصقه هنا. "
            "تُنزَّل الصورة وتُقصّ حوافها البيضاء وتُوسَّط بهامش متساوٍ وتُحفظ WebP في مخزننا. "
            "استخدم صوراً يُسمح باستخدامها (صور الشركة المصنّعة مثلاً)."
        )
        links = search_links(product)
        with st.container(horizontal=True):
            for label, url in links.items():
                st.link_button(f"بحث في {label}", url, icon=":material/image_search:")
        key_, cx = _secret("GOOGLE_CSE_KEY"), _secret("GOOGLE_CSE_CX")
        if key_ and cx and st.button("عرض نتائج هنا", icon=":material/search:", key=f"{key}_cse"):
            try:
                st.session_state[f"{key}_cse_results"] = search_images(search_query(product), key_, cx)
            except Exception as exc:
                st.error(f"تعذر البحث: {exc}")
        results = st.session_state.get(f"{key}_cse_results") or []
        if results:
            cols = st.columns(4)
            for n, item in enumerate(results):
                with cols[n % 4]:
                    st.image(item["thumb"], width=110)
                    if st.button("استخدام", key=f"{key}_cse_use_{n}"):
                        _save_from_web(product, item["url"], old_path, version_key, version)
        url = st.text_input("رابط الصورة من الإنترنت", placeholder="https://…/image.jpg", key=f"{key}_web_url")
        if st.button("تنزيل وتحسين وحفظ", type="primary", icon=":material/download:", key=f"{key}_web_save", disabled=not (url or "").strip()):
            _save_from_web(product, url, old_path, version_key, version)


def _pick_and_edit(products: list[dict], key: str) -> None:
    if not products:
        return
    by_id = {p["id"]: p for p in products}
    chosen = st.selectbox("اختر المنتج", list(by_id), format_func=lambda i: _label(by_id[i]), key=f"{key}_pick")
    with st.container(border=True):
        render_product_image_panel(by_id[chosen], key=f"{key}_{chosen}")


def _tab_top_sellers() -> None:
    labels = {k: v for k, v in PERIOD_LABELS_AR.items() if k != "custom"}
    chosen = st.segmented_control("الفترة", list(labels.values()), default=labels["month"], key="pimg_period")
    period = next((k for k, v in labels.items() if v == chosen), "month")
    start, end = period_range(period)
    top = db.fetch_top_products(start.isoformat(), end.isoformat(), 100)
    if not top:
        st.info("لا توجد مبيعات في هذه الفترة بعد — استخدم تبويب «بحث» لاختيار المنتجات التي تريدها.")
        return
    products = {p["id"]: p for p in db.fetch_products_by_ids([t["product_id"] for t in top])}
    missing = [(t, products[t["product_id"]]) for t in top if t["product_id"] in products and not products[t["product_id"]].get("image_url")]
    st.caption(f"{len(missing)} من أصل {len(top)} منتجاً من الأكثر مبيعاً بلا صورة (الأكثر مبيعاً أولاً).")
    if not missing:
        st.success("كل المنتجات الأكثر مبيعاً لها صور.")
        return
    st.dataframe(
        [{"المنتج": _label(p), "الوحدات المباعة": int(t["units_sold"]), "عدد الطلبات": int(t["orders_count"])} for t, p in missing],
        hide_index=True,
    )
    _pick_and_edit([p for _, p in missing], "pimg_top")


def _tab_missing() -> None:
    """Every active product still without a picture, a page at a time, with an optional search."""
    term = st.text_input("تصفية بالاسم أو الرمز", key="pimg_missing_term", placeholder="مثال: حليب")
    page = st.session_state.get("pimg_missing_page", 0)
    rows, total = db.fetch_products_missing_images(page * MISSING_PAGE, MISSING_PAGE, term or "")
    st.caption(f"{total:,} منتجاً بلا صورة" + (" يطابق البحث" if (term or "").strip() else "") + " — ابدأ بتبويب «الأكثر مبيعاً بلا صور».")
    if not rows:
        st.success("لا توجد منتجات بلا صور هنا.")
        return
    pages = max(1, -(-total // MISSING_PAGE))
    with st.container(horizontal=True):
        if st.button("السابق", disabled=page == 0, key="pimg_missing_prev"):
            st.session_state["pimg_missing_page"] = page - 1
            st.rerun()
        st.markdown(f"صفحة **{page + 1}** من {pages}")
        if st.button("التالي", disabled=page + 1 >= pages, key="pimg_missing_next"):
            st.session_state["pimg_missing_page"] = page + 1
            st.rerun()
    _pick_and_edit(rows, "pimg_missing")


def _tab_search() -> None:
    term = st.text_input("ابحث بالاسم أو برمز المنتج (SKU)", key="pimg_search")
    missing_only = st.toggle("بلا صورة فقط", key="pimg_search_missing_only")
    if len((term or "").strip()) < 2:
        st.caption("اكتب حرفين على الأقل.")
        return
    results = db.find_products(term)
    if missing_only:
        results = [p for p in results if not p.get("image_url")]
    if not results:
        st.info("لا توجد نتائج.")
        return
    st.caption(f"{len(results)} نتيجة" + (" (أول 30)" if len(results) >= 30 else ""))
    _pick_and_edit(results, "pimg_search_res")


def _tab_auto_fetch() -> None:
    """Find pictures for a batch of products automatically, review them in a grid, save the approved."""
    st.markdown(
        "اختر قسماً وعدد المنتجات، ثم اضغط «جلب الصور تلقائياً». نبحث لكل منتج في **Open Food Facts** بالباركود ثم بالاسم"
        + (" ثم في بحث الصور" if _secret("GOOGLE_CSE_KEY") and _secret("GOOGLE_CSE_CX") else "")
        + "، وتظهر النتائج للمراجعة — **لا يُحفظ شيء قبل الاعتماد**."
    )
    categories = [c for c in db.fetch_categories() if c.get("is_active", True)]
    names = {c["id"]: c.get("name_ar") or c.get("name") or "—" for c in categories}
    left, right = st.columns([3, 1])
    with left:
        category = st.selectbox("القسم", [None, *names], format_func=lambda i: "كل الأقسام" if i is None else names[i], key="auto_category")
    with right:
        size = st.segmented_control("عدد المنتجات", [25, 50], default=25, key="auto_size") or 25

    if st.button("جلب الصور تلقائياً لهذه المجموعة", type="primary", icon=":material/auto_awesome:", key="auto_fetch"):
        products, total = db.fetch_products_missing_images(0, int(size), "", category)
        if not products:
            st.session_state["auto_proposals"] = []
            st.success("لا توجد منتجات بلا صور في هذا القسم.")
        else:
            with st.spinner(f"نبحث عن صور {len(products)} منتجاً…"):
                proposals = fetch_batch(products, cse_key=_secret("GOOGLE_CSE_KEY"), cse_cx=_secret("GOOGLE_CSE_CX"))
            st.session_state["auto_proposals"] = [{"product": p.product, "url": p.url, "source": p.source} for p in proposals]
            st.session_state["auto_round"] = st.session_state.get("auto_round", 0) + 1

    result = st.session_state.pop("auto_result", None)
    if result:
        saved, failed = result
        if saved:
            st.success(f"تم حفظ {saved} صورة في المخزن.")
        for name, why in failed:
            st.error(f"{name}: {why}")

    proposals = st.session_state.get("auto_proposals") or []
    if not proposals:
        return
    found = sum(1 for p in proposals if p["url"])
    st.caption(f"وُجدت صور لـ {found} من {len(proposals)} منتجاً. أزل علامة «اعتماد» عن أي صورة غير مناسبة.")
    rnd = st.session_state.get("auto_round", 0)

    def approved() -> list[dict]:
        return [p for p in proposals if p["url"] and st.session_state.get(f"auto_ok_{rnd}_{p['product']['id']}", True)]

    save_top = st.button(
        f"اعتماد وحفظ الكل في المخزن ({len(approved())})", type="primary", icon=":material/cloud_upload:", key="auto_save_top"
    )
    for start in range(0, len(proposals), 4):
        cols = st.columns(4)
        for col, prop in zip(cols, proposals[start : start + 4]):
            product = prop["product"]
            with col, st.container(border=True):
                st.markdown(f"**{product.get('name_ar') or product.get('name') or '—'}**")
                st.caption(f"الباركود: {product.get('sku') or '—'}")
                if prop["url"]:
                    st.image(prop["url"], width=160)
                    st.caption(SOURCE_LABELS_AR.get(prop["source"] or "", ""))
                else:
                    st.info("لم يُعثر على صورة")
                st.checkbox("اعتماد", value=bool(prop["url"]), disabled=not prop["url"], key=f"auto_ok_{rnd}_{product['id']}")
    save_bottom = st.button(
        f"اعتماد وحفظ الكل في المخزن ({len(approved())})", type="primary", icon=":material/cloud_upload:", key="auto_save_bottom"
    )
    if not (save_top or save_bottom):
        return

    chosen = approved()
    saved, failed, saved_ids = 0, [], set()
    progress = st.progress(0.0)
    for n, prop in enumerate(chosen, start=1):
        product = prop["product"]
        try:
            prepared = prepare_product_image(download_image(prop["url"]))
            db.upload_product_image(product["id"], prepared.data, prepared.content_type, product.get("image_path"))
            saved += 1
            saved_ids.add(product["id"])
        except (DownloadRejected, ImageRejected) as exc:
            failed.append((product.get("name_ar") or product.get("name") or product["id"], exc.message))
        except Exception as exc:
            failed.append((product.get("name_ar") or product.get("name") or product["id"], f"تعذر الحفظ: {exc}"))
        progress.progress(n / max(len(chosen), 1))
    # Saved products leave the grid; failed ones stay so they can be retried or unticked.
    st.session_state["auto_proposals"] = [p for p in proposals if p["product"]["id"] not in saved_ids]
    st.session_state["auto_result"] = (saved, failed)
    st.rerun()


def _tab_bulk() -> None:
    st.markdown(
        "اسحب عدة صور وأفلتها دفعة واحدة. يُطابَق كل ملف بمنتجه تلقائياً: **برمز المنتج (SKU)** أو **باركود داخل اسم الملف** "
        "(مثل `IMG_6281001234567.jpg`)، وإلا **باسم المنتج** (مثل `حليب المراعي كامل الدسم.jpg`). "
        f"تُعالَج حتى {BULK_LIMIT} صورة في كل مرة."
    )
    version = st.session_state.get("pimg_bulk_version", 0)
    files = st.file_uploader(
        "الصور", type=["png", "jpg", "jpeg", "webp"], accept_multiple_files=True, key=f"pimg_bulk_upload_{version}"
    )
    replace = st.checkbox("استبدال صور المنتجات التي لها صورة بالفعل", key="pimg_bulk_replace")
    accept_names = st.checkbox(
        "قبول المطابقة بالاسم", key="pimg_bulk_accept_names",
        help="راجع عمود «المنتج» أولاً: المطابقة بالاسم تقريبية.",
    )
    if not files:
        return

    batch = files[:BULK_LIMIT]
    if len(files) > BULK_LIMIT:
        st.warning(f"اخترت {len(files)} ملفاً — سيُعالَج أول {BULK_LIMIT} فقط الآن، ثم ارفع الباقي.")
    codes = {sku_from_filename(f.name) for f in batch} | {c for f in batch for c in barcodes_in_filename(f.name)}
    products_by_sku = {p["sku"]: p for p in db.fetch_products_by_skus(sorted(codes - {""})) if p.get("sku")}
    plan = plan_uploads(
        [f.name for f in batch],
        products_by_sku,
        replace_existing=replace,
        name_lookup=lambda term: db.find_products(term, limit=30),
        accept_name_matches=accept_names,
    )
    data_by_name = {f.name: f for f in batch}

    st.dataframe(
        [
            {
                "الملف": r.filename,
                "المنتج": _label(r.product) if r.product else "—",
                "طريقة المطابقة": MATCHED_BY_AR.get(r.matched_by, "—") if r.product else "—",
                "الحالة": r.label,
            }
            for r in plan
        ],
        hide_index=True,
    )
    to_save = [r for r in plan if r.will_save]
    st.caption(f"{len(to_save)} صورة ستُحفظ، و{len(plan) - len(to_save)} ستُترك.")
    if not to_save or not st.button(f"حفظ {len(to_save)} صورة", type="primary", icon=":material/cloud_upload:", key="pimg_bulk_save"):
        return

    saved, failed = 0, []
    progress = st.progress(0.0)
    for n, row in enumerate(to_save, start=1):
        try:
            prepared = prepare_product_image(data_by_name[row.filename].getvalue())
            db.upload_product_image(row.product["id"], prepared.data, prepared.content_type, row.product.get("image_path"))
            saved += 1
        except ImageRejected as exc:
            failed.append((row.filename, exc.message))
        except Exception as exc:
            failed.append((row.filename, f"تعذر الرفع: {exc}"))
        progress.progress(n / len(to_save))
    st.session_state["pimg_bulk_version"] = version + 1
    st.session_state["pimg_bulk_result"] = (saved, failed)
    st.rerun()


def render_product_images_page() -> None:
    st.caption("المنتجات التي لا صورة لها تظهر في التطبيق بصورة قسمها. أضف صوراً للمنتجات الأكثر مبيعاً أولاً.")

    total, with_image = db.count_products(), db.count_products_with_image()
    with st.container(horizontal=True):
        st.metric("المنتجات", f"{total:,}", border=True)
        st.metric("لها صورة", f"{with_image:,}", f"{(with_image / total * 100 if total else 0):.1f}%", border=True)
        st.metric("بلا صورة", f"{max(total - with_image, 0):,}", border=True)

    result = st.session_state.pop("pimg_bulk_result", None)
    if result:
        saved, failed = result
        if saved:
            st.success(f"تم حفظ {saved} صورة.")
        for name, why in failed:
            st.error(f"{name}: {why}")

    top, auto, missing, search, bulk = st.tabs(
        ["الأكثر مبيعاً بلا صور", "جلب تلقائي ومراجعة", "كل المنتجات بلا صور", "بحث ورفع", "رفع جماعي"]
    )
    with top:
        _tab_top_sellers()
    with auto:
        _tab_auto_fetch()
    with missing:
        _tab_missing()
    with search:
        _tab_search()
    with bulk:
        _tab_bulk()
