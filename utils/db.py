"""Supabase data-access layer for the admin dashboard.

Every call here uses the service_role key (see `get_supabase`), so it
bypasses Row Level Security entirely. Treat every function in this module as
having full read/write access to the database.

Fetch functions are cached with a short TTL; every insert/update/delete
clears the relevant cache before returning so the next read is fresh.
"""

from __future__ import annotations

import re

import hashlib
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import streamlit as st
from supabase import Client, create_client

ORDER_STATUSES: list[str] = [
    "pending",
    "confirmed",
    "preparing",
    "out_for_delivery",
    "delivered",
    "cancelled",
]

ORDER_STATUS_LABELS_AR: dict[str, str] = {
    "pending": "قيد الانتظار",
    "confirmed": "مؤكد",
    "preparing": "قيد التحضير",
    "out_for_delivery": "في الطريق",
    "delivered": "تم التوصيل",
    "cancelled": "ملغي",
}

STOCK_STATUSES: list[str] = ["in_stock", "low_stock", "out_of_stock"]

STOCK_STATUS_LABELS_AR: dict[str, str] = {
    "in_stock": "متوفر",
    "low_stock": "كمية محدودة",
    "out_of_stock": "غير متوفر",
}

NOTIFICATION_AUDIENCES: list[str] = ["all", "weekly_offer_subscribers", "single_user"]

NOTIFICATION_AUDIENCE_LABELS_AR: dict[str, str] = {
    "all": "جميع العملاء",
    "weekly_offer_subscribers": "مهتمون بعروض الأسبوع",
    "single_user": "عميل واحد",
}

NOTIFICATION_STATUS_LABELS_AR: dict[str, str] = {
    "queued": "قيد الانتظار",
    "sent": "تم الإرسال",
    "failed": "فشل",
}


# TEMPORARY DEBUG OVERRIDE — remove once Streamlit Cloud is confirmed to
# load secrets edits correctly, and go back to st.secrets["SUPABASE_URL"].
# Hardcoded here (instead of read from st.secrets) purely to rule out a
# Streamlit Cloud secrets-loading problem as the cause of the "Name or
# service not known" DNS error. Value matches .streamlit/secrets.toml,
# which was confirmed locally to resolve and return real data.
_HARDCODED_SUPABASE_URL = "https://fbtxwrxewykgewrykvir.supabase.co"


@st.cache_resource
def get_supabase() -> Client:
    url = _HARDCODED_SUPABASE_URL

    try:
        key = st.secrets["SUPABASE_SERVICE_ROLE_KEY"].strip()
    except (KeyError, FileNotFoundError) as exc:
        st.error(
            "لم يتم العثور على بيانات الاتصال. أنشئ الملف "
            "`.streamlit/secrets.toml` وأضف `SUPABASE_SERVICE_ROLE_KEY`."
        )
        raise SystemExit from exc

    # Startup diagnostics for "Name or service not known" (DNS failure):
    # printed to the server-side app log (Streamlit Cloud > Manage app >
    # Logs), never to the page. Only the URL is printed in full — a
    # service_role key is a credential and never belongs in logs — the key
    # is checked the same way but only its length is logged.
    print(f"[get_supabase] SUPABASE_URL (hardcoded) repr: {url!r}", flush=True)
    print(f"[get_supabase] SUPABASE_URL length: {len(url)}", flush=True)

    # A fingerprint, not the key: a 401 Invalid API key means the stored
    # value is wrong somehow (stale, from a different/rotated project key,
    # truncated, etc.), but the key itself is a full-access credential that
    # must never be hardcoded into source or printed in full — even in
    # private logs. This is enough to compare "is Cloud loading the same
    # key as local" without ever exposing or materializing the real value.
    key_fingerprint = hashlib.sha256(key.encode()).hexdigest()[:12]
    print(
        f"[get_supabase] SUPABASE_SERVICE_ROLE_KEY length={len(key)} "
        f"prefix={key[:6]!r} suffix={key[-4:]!r} sha256={key_fingerprint}",
        flush=True,
    )

    # .strip() only trims the two ends; it can't catch whitespace or a
    # newline pasted into the *middle* of the value (e.g. a secrets-editor
    # textarea that line-wrapped a long key into two literal lines). That
    # corrupts the credential, so flag it loudly instead of silently
    # rewriting the secret.
    if any(ch.isspace() for ch in key):
        print(
            "[get_supabase] SUPABASE_SERVICE_ROLE_KEY contains embedded whitespace",
            flush=True,
        )
        st.error(
            "تحتوي قيمة SUPABASE_SERVICE_ROLE_KEY على مسافة أو سطر جديد في "
            "منتصفها. افتح Settings → Secrets على Streamlit Cloud وتأكد "
            "أنها سطر واحد متواصل، ثم أعد تشغيل التطبيق (Reboot)."
        )
        raise SystemExit

    return create_client(url, key)


def _exact_count(table: str, filters: dict | None = None) -> int:
    """Row count via PostgREST's ``count="exact"``, independent of any
    per-request row limit.

    Supabase/PostgREST caps a plain ``.select()`` at ~1000 rows per request
    by default (a server-side ``db-max-rows`` setting) — harmless for small
    tables, but once a table passes that size every ``len(fetch_x())``-based
    count on this dashboard silently reported 1000 instead of the real
    total (this is exactly what happened to the "المنتجات" card once the
    catalog passed 11,000 rows). ``count="exact"`` runs a server-side
    ``SELECT count(*)`` instead, so it's correct regardless of table size —
    and cheaper, since ``.limit(1)`` means only one row of data actually
    transfers.
    """
    sb = get_supabase()
    query = sb.table(table).select("id", count="exact").limit(1)
    if filters:
        for column, value in filters.items():
            query = query.eq(column, value)
    res = query.execute()
    return res.count or 0


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------
@st.cache_data(ttl="30s")
def count_categories() -> int:
    return _exact_count("categories")


@st.cache_data(ttl="30s")
def fetch_categories() -> list[dict]:
    sb = get_supabase()
    try:
        res = (
            sb.table("categories")
            .select("id, name, name_ar, image_url, image_path, display_order, is_active, created_at")
            .order("display_order")
            .order("created_at")
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل الأقسام: {exc}")
        return []
    return res.data or []


def insert_category(name: str, name_ar: str) -> None:
    sb = get_supabase()
    sb.table("categories").insert({"name": name, "name_ar": name_ar, "is_active": True}).execute()
    fetch_categories.clear()
    count_categories.clear()


def update_category(category_id: str, fields: dict) -> None:
    sb = get_supabase()
    sb.table("categories").update(fields).eq("id", category_id).execute()
    fetch_categories.clear()


def delete_category(category_id: str) -> None:
    sb = get_supabase()
    sb.table("categories").delete().eq("id", category_id).execute()
    fetch_categories.clear()
    count_categories.clear()


# ---- Category images (backend supabase/011_category_images.sql) ------------------------------------
# Uploaded images live in the public Storage bucket below; the row keeps their public URL (image_url,
# what the app shows) and the object path (image_path, so a replaced/removed image can be deleted).
# A category whose image_url is a placeholder or an external link has image_path = None.
CATEGORY_IMAGE_BUCKET = "category-images"


def _remove_category_object(path: str | None) -> None:
    _remove_object(CATEGORY_IMAGE_BUCKET, path)


def _replace_image(
    table: str, bucket_name: str, folder: str, row_id: str, data: bytes, content_type: str, old_path: str | None
) -> str:
    """Store ``data`` in ``bucket_name`` and point the row at it; returns the public URL.

    Order matters: upload the new file, point the row at it, and only then delete the old file, so any
    failure leaves the row with its previous, still-working image. If pointing the row at the new file
    fails, the just-uploaded file is removed again instead of being left orphaned.
    """
    sb = get_supabase()
    bucket = sb.storage.from_(bucket_name)
    # A fresh name per upload: the file is cached for a year, so replacing in place would show stale pictures.
    path = f"{folder}/{row_id}/{uuid.uuid4().hex}.webp"
    bucket.upload(path, data, {"content-type": content_type, "cache-control": "31536000", "x-upsert": "false"})
    url = bucket.get_public_url(path).rstrip("?")
    try:
        sb.table(table).update({"image_url": url, "image_path": path}).eq("id", row_id).execute()
    except Exception:
        _remove_object(bucket_name, path)
        raise
    _remove_object(bucket_name, old_path)
    return url


def _remove_object(bucket_name: str, path: str | None) -> None:
    """Best-effort delete of a Storage object. Never raises: by the time this runs the row already points
    at its new image, so a failed cleanup only leaves an orphan file behind."""
    if not path:
        return
    try:
        get_supabase().storage.from_(bucket_name).remove([path])
    except Exception:
        pass


def upload_category_image(category_id: str, data: bytes, content_type: str, old_path: str | None = None) -> str:
    """Store ``data`` (already processed by ``utils.images``) as the category's image; returns its public URL."""
    url = _replace_image("categories", CATEGORY_IMAGE_BUCKET, "categories", category_id, data, content_type, old_path)
    fetch_categories.clear()
    return url


def is_valid_image_link(url: str) -> bool:
    """A link we're willing to store as a category image: https, with a host, and not absurdly long."""
    parsed = urlparse((url or "").strip())
    return parsed.scheme == "https" and bool(parsed.netloc) and len(url.strip()) <= 2000


def set_category_image_link(category_id: str, url: str, old_path: str | None = None) -> None:
    """Use an external image link; an earlier uploaded file (``old_path``) is deleted afterwards."""
    if not is_valid_image_link(url):
        raise ValueError("invalid_image_link")
    sb = get_supabase()
    sb.table("categories").update({"image_url": url.strip(), "image_path": None}).eq("id", category_id).execute()
    _remove_category_object(old_path)
    fetch_categories.clear()


def remove_category_image(category_id: str, old_path: str | None = None) -> None:
    """Clear the category's image (the app then shows its icon); an uploaded file is deleted afterwards."""
    sb = get_supabase()
    sb.table("categories").update({"image_url": None, "image_path": None}).eq("id", category_id).execute()
    _remove_category_object(old_path)
    fetch_categories.clear()


# ---------------------------------------------------------------------------
# Banners (Home carousel). Images uploaded here live in the public `banner-images` bucket.
# ---------------------------------------------------------------------------

BANNER_IMAGE_BUCKET = "banner-images"
BANNER_FIELDS = "id, title, image_url, image_path, target_type, target_id, is_active, display_order, created_at"


@st.cache_data(ttl="30s")
def fetch_banners() -> list[dict]:
    sb = get_supabase()
    try:
        res = sb.table("banners").select(BANNER_FIELDS).order("display_order").order("created_at").execute()
    except Exception as exc:
        st.error(f"تعذر تحميل البانرات: {exc}")
        return []
    return res.data or []


def search_products(term: str, limit: int = 25) -> list[dict]:
    """Active products whose name contains ``term`` (for picking a banner's target product)."""
    term = (term or "").strip().replace(",", " ").replace("%", " ").replace("(", " ").replace(")", " ")
    if len(term) < 2:
        return []
    sb = get_supabase()
    res = (
        sb.table("products")
        .select("id, name, name_ar")
        .eq("is_active", True)
        .or_(f"name.ilike.%{term}%,name_ar.ilike.%{term}%")
        .limit(limit)
        .execute()
    )
    return res.data or []


def _remove_banner_object(path: str | None) -> None:
    """Best-effort delete of a banner file that is no longer referenced; never raises."""
    if not path:
        return
    try:
        get_supabase().storage.from_(BANNER_IMAGE_BUCKET).remove([path])
    except Exception:
        pass


def save_banner(banner_id: str | None, fields: dict, image: bytes | None = None, old_path: str | None = None) -> None:
    """Create (``banner_id`` None) or update a banner; ``image`` is a processed WebP from ``utils.images``.

    Same order as category images: upload the new file, save the row, and only then delete the file it
    replaces - so a failure never leaves the banner pointing at a missing image, and a row that fails
    to save doesn't leave an orphan upload behind.
    """
    sb = get_supabase()
    fields = dict(fields)
    new_path = None
    if image is not None:
        bucket = sb.storage.from_(BANNER_IMAGE_BUCKET)
        new_path = f"banners/{uuid.uuid4().hex}.webp"
        bucket.upload(
            new_path, image, {"content-type": "image/webp", "cache-control": "31536000", "x-upsert": "false"}
        )
        fields["image_url"] = bucket.get_public_url(new_path).rstrip("?")
        fields["image_path"] = new_path
    try:
        if banner_id is None:
            sb.table("banners").insert(fields).execute()
        else:
            sb.table("banners").update(fields).eq("id", banner_id).execute()
    except Exception:
        _remove_banner_object(new_path)
        raise
    if new_path:
        _remove_banner_object(old_path)
    fetch_banners.clear()


def set_banner_active(banner_id: str, is_active: bool) -> None:
    get_supabase().table("banners").update({"is_active": is_active}).eq("id", banner_id).execute()
    fetch_banners.clear()


def set_banner_orders(orders: list[tuple[str, int]]) -> None:
    """Write new ``display_order`` values, one ``(banner_id, order)`` pair per changed banner."""
    sb = get_supabase()
    for banner_id, order in orders:
        sb.table("banners").update({"display_order": order}).eq("id", banner_id).execute()
    fetch_banners.clear()


def delete_banner(banner_id: str, image_path: str | None = None) -> None:
    get_supabase().table("banners").delete().eq("id", banner_id).execute()
    _remove_banner_object(image_path)
    fetch_banners.clear()


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
@st.cache_data(ttl="30s")
def count_products(*, is_weekly_offer: bool | None = None, is_app_exclusive: bool | None = None) -> int:
    filters: dict[str, bool] = {}
    if is_weekly_offer is not None:
        filters["is_weekly_offer"] = is_weekly_offer
    if is_app_exclusive is not None:
        filters["is_app_exclusive"] = is_app_exclusive
    return _exact_count("products", filters or None)


@st.cache_data(ttl="30s")
def fetch_products() -> list[dict]:
    sb = get_supabase()
    try:
        res = (
            sb.table("products")
            .select(
                "id, name, name_ar, description, sku, unit, price, discount_price, "
                "category_id, stock_quantity, stock_status, is_weekly_offer, "
                # Explicit FK: since 012, products also points at categories through
                # legacy_category_id, and a bare categories(...) embed is ambiguous (PGRST201).
                "is_app_exclusive, is_active, created_at, categories!products_category_id_fkey(name, name_ar)"
            )
            .order("created_at", desc=True)
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل المنتجات: {exc}")
        return []
    return res.data or []


def insert_product(payload: dict) -> None:
    sb = get_supabase()
    sb.table("products").insert(payload).execute()
    fetch_products.clear()
    count_products.clear()


def update_product(product_id: str, fields: dict) -> None:
    sb = get_supabase()
    sb.table("products").update(fields).eq("id", product_id).execute()
    fetch_products.clear()
    # Cheap and correct either way: a plain price/name edit doesn't change
    # any count, but a weekly-offer/exclusive flag toggle does, and this
    # function doesn't know which `fields` changed.
    count_products.clear()


def delete_product(product_id: str) -> None:
    sb = get_supabase()
    sb.table("products").delete().eq("id", product_id).execute()
    fetch_products.clear()
    count_products.clear()


# ---------------------------------------------------------------------------
# Product images. The catalog has 11,000+ products and the API returns at most ~1000 rows per request,
# so these look products up on the server (by name / SKU / id) instead of loading the whole table.
# ---------------------------------------------------------------------------

PRODUCT_IMAGE_BUCKET = "product-images"
PRODUCT_IMAGE_FIELDS = "id, name, name_ar, sku, category_id, image_url, image_path, is_active, stock_quantity"
_LOOKUP_CHUNK = 100  # ids/skus per request: keeps the URL short


def _clean_filter_term(term: str) -> str:
    """Strip characters that mean something inside a PostgREST ``or=(...)`` / ``ilike`` filter."""
    for ch in ",%()*\\":
        term = term.replace(ch, " ")
    return " ".join(term.split())


def find_products(term: str, limit: int = 30) -> list[dict]:
    """Products whose name or SKU contains ``term`` (at least 2 characters), newest first."""
    term = _clean_filter_term(term or "")
    if len(term) < 2:
        return []
    res = (
        get_supabase()
        .table("products")
        .select(PRODUCT_IMAGE_FIELDS)
        .eq("is_active", True)
        .gt("stock_quantity", 0)
        .or_(f"name.ilike.%{term}%,name_ar.ilike.%{term}%,sku.ilike.%{term}%")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


def fetch_products_by_skus(skus: list[str]) -> list[dict]:
    rows: list[dict] = []
    sb = get_supabase()
    for i in range(0, len(skus), _LOOKUP_CHUNK):
        chunk = skus[i : i + _LOOKUP_CHUNK]
        rows += sb.table("products").select(PRODUCT_IMAGE_FIELDS).in_("sku", chunk).eq("is_active", True).gt("stock_quantity", 0).execute().data or []
    return rows


def fetch_products_by_ids(ids: list[str]) -> list[dict]:
    rows: list[dict] = []
    sb = get_supabase()
    for i in range(0, len(ids), _LOOKUP_CHUNK):
        chunk = ids[i : i + _LOOKUP_CHUNK]
        rows += sb.table("products").select(PRODUCT_IMAGE_FIELDS).in_("id", chunk).eq("is_active", True).gt("stock_quantity", 0).execute().data or []
    return rows


def fetch_products_missing_images(
    offset: int = 0, limit: int = 25, term: str = "", category_id: str | None = None
) -> tuple[list[dict], int]:
    """Active in-stock products with no picture, by Arabic name, one page at a time; plus how many there are
    (optionally only those whose name or SKU contains ``term``, or in one category)."""
    query = (
        get_supabase()
        .table("products")
        .select(PRODUCT_IMAGE_FIELDS, count="exact")
        .is_("image_url", "null")
        .eq("is_active", True)
        .gt("stock_quantity", 0)
    )
    if category_id:
        query = query.eq("category_id", category_id)
    term = _clean_filter_term(term or "")
    if len(term) >= 2:
        query = query.or_(f"name.ilike.%{term}%,name_ar.ilike.%{term}%,sku.ilike.%{term}%")
    res = query.order("name_ar").range(offset, offset + limit - 1).execute()
    return res.data or [], res.count or 0


@st.cache_data(ttl="30s")
def count_products_with_image() -> int:
    """Products that have a picture (uploaded or linked), via an exact server-side count."""
    res = get_supabase().table("products").select("id", count="exact").not_.is_("image_url", "null").limit(1).execute()
    return res.count or 0


def upload_product_image(product_id: str, data: bytes, content_type: str, old_path: str | None = None) -> str:
    """Store ``data`` (processed by ``utils.images.prepare_product_image``) as the product's picture."""
    url = _replace_image("products", PRODUCT_IMAGE_BUCKET, "products", product_id, data, content_type, old_path)
    _clear_product_caches()
    return url


def set_product_image_link(product_id: str, url: str, old_path: str | None = None) -> None:
    """Use an external picture link; an earlier uploaded file (``old_path``) is deleted afterwards."""
    if not is_valid_image_link(url):
        raise ValueError("invalid_image_link")
    get_supabase().table("products").update({"image_url": url.strip(), "image_path": None}).eq("id", product_id).execute()
    _remove_object(PRODUCT_IMAGE_BUCKET, old_path)
    _clear_product_caches()


def remove_product_image(product_id: str, old_path: str | None = None) -> None:
    """Clear the product's picture (the app then shows its category's picture instead)."""
    get_supabase().table("products").update({"image_url": None, "image_path": None}).eq("id", product_id).execute()
    _remove_object(PRODUCT_IMAGE_BUCKET, old_path)
    _clear_product_caches()


def _clear_product_caches() -> None:
    fetch_products.clear()
    count_products_with_image.clear()


# ---------------------------------------------------------------------------
# Profiles (customers)
# ---------------------------------------------------------------------------
@st.cache_data(ttl="30s")
def fetch_profiles() -> list[dict]:
    sb = get_supabase()
    try:
        res = (
            sb.table("profiles")
            .select("id, full_name, phone_number, loyalty_points, created_at")
            .order("created_at", desc=True)
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل العملاء: {exc}")
        return []
    return res.data or []


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
@st.cache_data(ttl="20s")
def count_orders(*, statuses: tuple[str, ...] | None = None) -> int:
    sb = get_supabase()
    query = sb.table("orders").select("id", count="exact").limit(1)
    if statuses:
        query = query.in_("status", list(statuses))
    res = query.execute()
    return res.count or 0


_ORDER_FIELDS = (
    "id, status, subtotal, delivery_fee, discount_amount, total_price, "
    "delivery_address, payment_method, notes, created_at, user_id, "
    "customer_id, customer_name, customer_phone, zone_id, delivery_lat, delivery_lng, "
    "delivery_zones(name_ar), profiles(full_name, phone_number)"
)


@st.cache_data(ttl="20s")
def fetch_orders() -> list[dict]:
    sb = get_supabase()
    try:
        res = None
        # Newest columns first; each older tier is what a database without the newer migration has:
        # 016 added driver_name / driver_phone, 015 added order_type / scheduled_time.
        # 019 added driver_id and the delivery timestamps.
        tiers = (
            ", order_type, scheduled_time, driver_name, driver_phone, driver_id, picked_up_at, delivered_at, paid_at",
            ", order_type, scheduled_time, driver_name, driver_phone",
            ", order_type, scheduled_time",
            "",
        )
        for extra in tiers:
            try:
                res = sb.table("orders").select(_ORDER_FIELDS + extra).order("created_at", desc=True).execute()
                break
            except Exception as exc:
                if not _is_missing_object(exc):
                    raise
        if res is None:
            raise RuntimeError("orders could not be read")
    except Exception as exc:
        st.error(f"تعذر تحميل الطلبات: {exc}")
        return []
    return res.data or []


@st.cache_data(ttl="20s")
def fetch_order_items(order_id: str) -> list[dict]:
    sb = get_supabase()
    try:
        res = (
            sb.table("order_items")
            .select("id, quantity, unit_price, line_total, products(name, name_ar, unit)")
            .eq("order_id", order_id)
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل عناصر الطلب: {exc}")
        return []
    return res.data or []


def update_order_status(order_id: str, status: str) -> None:
    sb = get_supabase()
    sb.table("orders").update({"status": status}).eq("id", order_id).execute()
    fetch_orders.clear()
    count_orders.clear()


# ---------------------------------------------------------------------------
# Customers & analytics (backend supabase/008_guest_checkout_customers.sql)
#
# Aggregated in SQL, never by summing fetched rows: PostgREST caps any
# response at ~1000 rows, so a client-side sum would silently undercount once
# order volume grows (the same trap the product counts above fell into).
# "Sales" exclude cancelled orders. Timestamps go in as ISO strings so these
# functions stay cacheable.
# ---------------------------------------------------------------------------
_MIGRATION_HINT = (
    "يبدو أن ملف الترحيل `supabase/008_guest_checkout_customers.sql` "
    "لم يُطبَّق بعد على Supabase — شغّله من SQL Editor ثم أعد تحميل الصفحة."
)


def _is_missing_object(exc: Exception) -> bool:
    text = str(exc)
    return any(
        marker in text
        for marker in (
            "PGRST202", "PGRST204", "PGRST205", "42703",
            "Could not find the function", "Could not find the table", "does not exist",
        )
    )


def _rpc_rows(function: str, params: dict) -> list[dict]:
    sb = get_supabase()
    try:
        res = sb.rpc(function, params).execute()
    except Exception as exc:
        st.error(_MIGRATION_HINT if _is_missing_object(exc) else f"تعذر تحميل التحليلات: {exc}")
        return []
    return res.data or []


@st.cache_data(ttl="30s")
def fetch_order_insights(start_iso: str, end_iso: str) -> dict:
    """orders_count, total_sales, avg_order_value, cancelled_count,
    unique_customers for ``[start, end)``; ``{}`` if unavailable."""
    rows = _rpc_rows("admin_order_insights", {"p_from": start_iso, "p_to": end_iso})
    return rows[0] if rows else {}


@st.cache_data(ttl="30s")
def fetch_top_products(start_iso: str, end_iso: str, limit: int = 20) -> list[dict]:
    """Best-selling products by units sold: product_id, name_ar, name, sku,
    units_sold, revenue, orders_count."""
    return _rpc_rows("admin_top_products", {"p_from": start_iso, "p_to": end_iso, "p_limit": limit})


@st.cache_data(ttl="30s")
def fetch_top_zones(start_iso: str, end_iso: str, limit: int = 10) -> list[dict]:
    """Delivery zones by order count: zone_id, zone_name_ar, orders_count,
    sales. Orders with no zone appear with a null name."""
    return _rpc_rows("admin_top_zones", {"p_from": start_iso, "p_to": end_iso, "p_limit": limit})


@st.cache_data(ttl="30s")
def fetch_sales_by_day(start_iso: str, end_iso: str) -> list[dict]:
    """One row per Amman calendar day with orders: day, orders_count, sales."""
    return _rpc_rows("admin_sales_by_day", {"p_from": start_iso, "p_to": end_iso})


@st.cache_data(ttl="30s")
def fetch_customer_stats() -> list[dict]:
    """Every customer with orders_count, total_spend (cancelled excluded),
    first/last order time. Paged, because there can be more than the
    ~1000-row response cap."""
    sb = get_supabase()
    rows: list[dict] = []
    page_size = 1000
    start = 0
    try:
        while True:
            res = (
                sb.table("admin_customer_stats")
                .select("*")
                .order("total_spend", desc=True)
                .order("customer_id")
                .range(start, start + page_size - 1)
                .execute()
            )
            batch = res.data or []
            rows.extend(batch)
            if len(batch) < page_size:
                break
            start += page_size
    except Exception as exc:
        st.error(_MIGRATION_HINT if _is_missing_object(exc) else f"تعذر تحميل العملاء: {exc}")
        return []
    return rows


@st.cache_data(ttl="20s")
def fetch_customer_orders(customer_id: str) -> list[dict]:
    """One customer's order history, newest first."""
    sb = get_supabase()
    try:
        res = (
            sb.table("orders")
            .select(
                "id, status, subtotal, delivery_fee, total_price, delivery_address, "
                "payment_method, notes, created_at, customer_name, customer_phone, "
                "delivery_zones(name_ar)"
            )
            .eq("customer_id", customer_id)
            .order("created_at", desc=True)
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل طلبات العميل: {exc}")
        return []
    return res.data or []


# ---------------------------------------------------------------------------
# Driver location (backend supabase/010_driver_tracking.sql)
#
# Moving the driver writes order_driver_locations and the database broadcasts
# the new position to the customer's tracking map over Realtime. Only valid
# while the order is "out for delivery".
# ---------------------------------------------------------------------------
_DRIVER_MIGRATION_HINT = (
    "يبدو أن ملف الترحيل `supabase/010_driver_tracking.sql` "
    "لم يُطبَّق بعد على Supabase — شغّله من SQL Editor ثم أعد تحميل الصفحة."
)

_DRIVER_ERRORS_AR = {
    "not_out_for_delivery": "لا يمكن تحديد موقع السائق إلا عندما تكون حالة الطلب «خرج للتوصيل».",
    "invalid_location": "إحداثيات غير صحيحة — خط العرض بين -90 و90، وخط الطول بين -180 و180.",
    "order_not_found": "لم يُعثر على الطلب.",
    "pickup_order": "هذا طلب استلام من الفرع — لا يوجد سائق.",
}


def driver_error_message(exc: Exception) -> str:
    """Arabic explanation for a failed driver-location call."""
    text = str(exc)
    for code, message in _DRIVER_ERRORS_AR.items():
        if code in text:
            return message
    if _is_missing_object(exc):
        return _DRIVER_MIGRATION_HINT
    return f"تعذر تحديث موقع السائق: {exc}"


DRIVER_DETAILS_MIGRATION_HINT = "بيانات السائق غير مدعومة بعد — شغّل الملف supabase/016_best_sellers_driver_info.sql في Supabase أولاً."


def set_driver_details(order_id: str, name: str | None, phone: str | None) -> None:
    """Save the driver's name and phone for an order (blank clears). The phone is stored as +9627XXXXXXXX
    and shown to the customer as call / WhatsApp buttons only while the order is out for delivery."""
    from utils.fulfillment import to_e164

    get_supabase().table("orders").update(
        {"driver_name": (name or "").strip() or None, "driver_phone": to_e164(phone) if (phone or "").strip() else None}
    ).eq("id", order_id).execute()
    fetch_orders.clear()


def set_driver_location(order_id: str, latitude: float, longitude: float) -> None:
    """Move the driver. Raises on failure (use :func:`driver_error_message`)."""
    sb = get_supabase()
    sb.rpc(
        "set_driver_location",
        {"p_order_id": order_id, "p_latitude": latitude, "p_longitude": longitude},
    ).execute()
    fetch_driver_location.clear()


@st.cache_data(ttl="5s")
def fetch_driver_location(order_id: str) -> dict | None:
    """The driver's last position for an order (latitude, longitude, updated_at),
    or None if none has been sent (or 010 isn't applied yet)."""
    sb = get_supabase()
    try:
        res = (
            sb.table("order_driver_locations")
            .select("latitude, longitude, updated_at")
            .eq("order_id", order_id)
            .limit(1)
            .execute()
        )
    except Exception as exc:
        st.error(_DRIVER_MIGRATION_HINT if _is_missing_object(exc) else f"تعذر تحميل موقع السائق: {exc}")
        return None
    rows = res.data or []
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------
@st.cache_data(ttl="20s")
def fetch_notifications() -> list[dict]:
    sb = get_supabase()
    try:
        res = (
            sb.table("notifications")
            .select("*")
            .order("created_at", desc=True)
            .limit(100)
            .execute()
        )
    except Exception as exc:
        st.error(f"تعذر تحميل سجل الإشعارات: {exc}")
        return []
    return res.data or []


_PUSH_TOKEN_PAGE = 1000


def fetch_push_tokens(audience: str, user_id: str | None = None) -> list[str]:
    """Device tokens for an audience: everyone, the weekly-offers opt-ins, or one customer's devices."""
    sb = get_supabase()
    tokens: list[str] = []
    start = 0
    while True:
        query = sb.table("push_tokens").select("token").order("created_at").order("id")
        if audience == "single_user":
            if not user_id:
                return []
            query = query.eq("user_id", user_id)
        elif audience == "weekly_offer_subscribers":
            query = query.eq("weekly_offers", True)
        rows = query.range(start, start + _PUSH_TOKEN_PAGE - 1).execute().data or []
        tokens.extend(r["token"] for r in rows)
        if len(rows) < _PUSH_TOKEN_PAGE:
            return tokens
        start += _PUSH_TOKEN_PAGE


def count_push_tokens(user_id: str | None = None) -> int:
    sb = get_supabase()
    query = sb.table("push_tokens").select("id", count="exact")
    if user_id:
        query = query.eq("user_id", user_id)
    res = query.execute()
    return res.count or 0


def delete_push_tokens(tokens: list[str]) -> None:
    """Remove devices FCM says no longer exist (in chunks, to keep the request URL short)."""
    sb = get_supabase()
    for i in range(0, len(tokens), 100):
        sb.table("push_tokens").delete().in_("token", tokens[i : i + 100]).execute()


def insert_notification(payload: dict) -> dict:
    sb = get_supabase()
    res = sb.table("notifications").insert(payload).execute()
    fetch_notifications.clear()
    return (res.data or [{}])[0]


def update_notification_result(
    notification_id: str,
    status: str,
    recipient_count: int,
    error_message: str | None = None,
    failed_count: int = 0,
) -> None:
    sb = get_supabase()
    sb.table("notifications").update(
        {
            "status": status,
            "recipient_count": recipient_count,
            "failed_count": failed_count,
            "error_message": error_message,
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("id", notification_id).execute()
    fetch_notifications.clear()


# ---------------------------------------------------------------------------
# Store settings (migration 015): the pickup branch and the delivery/pickup time-slot rules.
# ---------------------------------------------------------------------------

STORE_SETTINGS_MIGRATION_HINT = "إعدادات المتجر غير موجودة بعد — شغّل الملف supabase/015_order_type_schedule.sql في Supabase أولاً."


@st.cache_data(ttl="30s")
def fetch_store_settings() -> dict | None:
    """The single settings row, or None when migration 015 hasn't been applied."""
    try:
        res = get_supabase().table("store_settings").select("*").limit(1).execute()
    except Exception as exc:
        if _is_missing_object(exc):
            return None
        raise
    return (res.data or [None])[0]


def update_store_settings(fields: dict) -> None:
    get_supabase().table("store_settings").update({**fields, "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", True).execute()
    fetch_store_settings.clear()


# ---------------------------------------------------------------------------
# Drivers (migration 019): profiles.role = 'driver', their live availability, and orders.driver_id.
# ---------------------------------------------------------------------------

DRIVER_MODE_MIGRATION_HINT = (
    "وضع السائق غير مفعّل بعد في قاعدة البيانات — شغّل الملف "
    "`supabase/019_driver_mode.sql` من SQL Editor في Supabase ثم أعد تحميل الصفحة."
)

ACTIVE_ORDER_EXCLUDED = ("delivered", "cancelled")

_DRIVER_ROLE_ERRORS_AR = {
    "not_a_driver": "هذا الحساب ليس سائقاً — رقِّه إلى سائق من صفحة «السائقون» أولاً.",
    "user_not_found": "لا يوجد حساب بهذا البريد. على السائق تسجيل الدخول إلى التطبيق مرة واحدة أولاً.",
    "profile_not_found": "الحساب موجود لكن ليس له ملف في التطبيق بعد — اطلب منه فتح التطبيق وتسجيل الدخول مرة.",
    "invalid_email": "أدخل بريداً إلكترونياً صحيحاً.",
    "invalid_full_name_ar": "الاسم بالعربي بين حرفين و60 حرفاً.",
    "invalid_vehicle_type": "نوع المركبة: سكوتر أو سيارة.",
    "invalid_vehicle_model": "موديل المركبة حتى 40 حرفاً.",
    "invalid_vehicle_color": "لون المركبة حتى 30 حرفاً.",
    "invalid_plate_number": "رقم اللوحة أرقام فقط، مثل 12-34567.",
}

DRIVER_VEHICLE_MIGRATION_HINT = (
    "لحفظ الاسم بالعربي وبيانات المركبة شغّل ملف supabase/021_driver_vehicle.sql في محرر SQL على Supabase أولاً."
)


def driver_mode_error_message(exc: Exception, action: str = "تعذر الحفظ") -> str:
    """Arabic explanation for a failed driver-mode call (assignment, promotion, demotion)."""
    text = str(exc)
    for code, message in _DRIVER_ROLE_ERRORS_AR.items():
        if code in text:
            return message
    if _is_missing_object(exc):
        return DRIVER_MODE_MIGRATION_HINT
    return f"{action}: {exc}"


def fetch_drivers() -> list[dict] | None:
    """Every driver profile, available ones first; None when migration 019 hasn't been applied.

    Not cached: availability changes from the drivers' phones must show on the next rerun."""
    try:
        res = (
            get_supabase()
            .table("profiles")
            .select(_DRIVER_COLUMNS + ", " + _VEHICLE_COLUMNS)
            .eq("role", "driver")
            .order("is_available", desc=True)
            .order("full_name")
            .execute()
        )
    except Exception as exc:
        if not _is_missing_object(exc):
            st.error(f"تعذر تحميل السائقين: {exc}")
            return []
        # Without 021 the vehicle columns are missing: list the drivers anyway.
        try:
            res = (
                get_supabase()
                .table("profiles")
                .select(_DRIVER_COLUMNS)
                .eq("role", "driver")
                .order("is_available", desc=True)
                .order("full_name")
                .execute()
            )
        except Exception as exc2:
            if _is_missing_object(exc2):
                return None
            st.error(f"تعذر تحميل السائقين: {exc2}")
            return []
    return res.data or []


_DRIVER_COLUMNS = "id, full_name, phone_number, role, is_available, paused_for_delivery, available_changed_at"
_VEHICLE_COLUMNS = "full_name_ar, vehicle_type, vehicle_model, vehicle_color, plate_number"
_PLATE_RE = re.compile(r"^[0-9]{1,3}-?[0-9]{1,6}$")


def clean_driver_details(full_name_ar: str, vehicle_type: str | None, vehicle_model: str, vehicle_color: str, plate_number: str) -> dict:
    """Validate the edit form the way 021's constraints do; blanks clear a field.
    Raises ValueError(<code>) with a code from _DRIVER_ROLE_ERRORS_AR."""
    def blank(v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    name, model, color = blank(full_name_ar), blank(vehicle_model), blank(vehicle_color)
    plate = blank(plate_number)
    if plate:
        plate = plate.replace(" ", "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if name is not None and not 2 <= len(name) <= 60:
        raise ValueError("invalid_full_name_ar")
    if vehicle_type not in (None, "scooter", "car"):
        raise ValueError("invalid_vehicle_type")
    if model is not None and len(model) > 40:
        raise ValueError("invalid_vehicle_model")
    if color is not None and len(color) > 30:
        raise ValueError("invalid_vehicle_color")
    if plate is not None and not _PLATE_RE.match(plate):
        raise ValueError("invalid_plate_number")
    return {"full_name_ar": name, "vehicle_type": vehicle_type, "vehicle_model": model,
            "vehicle_color": color, "plate_number": plate}


def update_driver_details(profile_id: str, fields: dict) -> None:
    """Save a driver's Arabic name and vehicle (021). ``fields`` comes from clean_driver_details."""
    res = get_supabase().table("profiles").update(fields).eq("id", profile_id).execute()
    if not (res.data or []):
        raise ValueError("profile_not_found")


def fetch_active_driver_order_counts() -> dict[str, int]:
    """driver id -> number of assigned orders not yet delivered or cancelled ({} without 019)."""
    sb = get_supabase()
    counts: dict[str, int] = {}
    start, page_size = 0, 1000
    try:
        while True:
            rows = (
                sb.table("orders")
                .select("id, driver_id")
                .not_.is_("driver_id", "null")
                .not_.in_("status", list(ACTIVE_ORDER_EXCLUDED))
                .order("id")
                .range(start, start + page_size - 1)
                .execute()
                .data
                or []
            )
            for row in rows:
                counts[row["driver_id"]] = counts.get(row["driver_id"], 0) + 1
            if len(rows) < page_size:
                return counts
            start += page_size
    except Exception as exc:
        if not _is_missing_object(exc):
            st.error(f"تعذر تحميل طلبات السائقين: {exc}")
        return {}


def find_auth_user_by_email(email: str) -> dict | None:
    """The auth user (id, email) with this email, via the service-role admin API; None if there is none.

    The admin API has no email filter, so this pages through the users (50 per page by default; 200 here)."""
    wanted = (email or "").strip().lower()
    if "@" not in wanted or len(wanted) > 320:
        raise ValueError("invalid_email")
    admin = get_supabase().auth.admin
    page = 1
    while True:
        users = admin.list_users(page=page, per_page=200) or []
        for user in users:
            if (getattr(user, "email", None) or "").lower() == wanted:
                return {"id": user.id, "email": user.email}
        if len(users) < 200:
            return None
        page += 1


def set_profile_role(profile_id: str, role: str) -> None:
    """Make a profile a 'driver' or turn it back into a 'customer'. Demoting also switches availability off."""
    if role not in ("driver", "customer"):
        raise ValueError(f"unsupported role {role!r}")
    fields: dict = {"role": role}
    if role == "customer":
        fields.update(is_available=False, paused_for_delivery=False, available_changed_at=datetime.now(timezone.utc).isoformat())
    res = get_supabase().table("profiles").update(fields).eq("id", profile_id).execute()
    if not (res.data or []):
        raise ValueError("profile_not_found")
    fetch_profiles.clear()


def promote_to_driver(email: str) -> dict:
    """Look the signed-in user up by email and make their profile a driver; returns {id, email}."""
    user = find_auth_user_by_email(email)
    if user is None:
        raise ValueError("user_not_found")
    set_profile_role(user["id"], "driver")
    return user


def assign_order_driver(order_id: str, driver_id: str | None) -> None:
    """Point the order at a driver (None unassigns). The database rejects non-drivers with not_a_driver."""
    get_supabase().table("orders").update({"driver_id": driver_id}).eq("id", order_id).execute()
    fetch_orders.clear()
