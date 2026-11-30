"""Pure rules for bulk product pictures: which uploaded file belongs to which product.

A file is matched, in order, by: its name being the product's SKU (the POS barcode); a barcode
(6+ digits) anywhere in its name, e.g. ``IMG_6281001234567 (2).jpg``; or, failing both, its name
compared with product names in Arabic or English ("fuzzy" matches, which need the admin's approval).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PurePath
from typing import Callable

# status -> (Arabic label, will it be saved?)
STATUS_LABELS: dict[str, str] = {
    "save": "جديدة — ستُحفظ",
    "replace": "ستستبدل الصورة الحالية",
    "skip_has_image": "للمنتج صورة بالفعل — تُركت",
    "unknown_sku": "لا يوجد منتج بهذا الرمز",
    "duplicate": "الرمز مكرر في الملفات — تُركت",
    "fuzzy_review": "مطابقة بالاسم — فعّل «قبول المطابقة بالاسم» لحفظها",
    "no_match": "لم يُعثر على منتج مطابق",
}
SAVED_STATUSES = frozenset({"save", "replace"})

# Below this a name match is not shown at all; at or above it, it is offered for approval.
FUZZY_MIN_SCORE = 0.6


@dataclass(frozen=True)
class PlanRow:
    filename: str
    sku: str
    status: str
    product: dict | None = None
    # How the product was found: "sku", "barcode" or "name"; and the name score (0-1) for "name".
    matched_by: str = "sku"
    score: float = 1.0

    @property
    def will_save(self) -> bool:
        return self.status in SAVED_STATUSES

    @property
    def label(self) -> str:
        text = STATUS_LABELS[self.status]
        if self.matched_by == "name" and self.status in SAVED_STATUSES:
            text = f"بالاسم ({round(self.score * 100)}٪) — " + text
        return text


def sku_from_filename(filename: str) -> str:
    """``6281001234567.jpg`` -> ``6281001234567`` (the file name without its extension, trimmed)."""
    return PurePath(filename or "").stem.strip()


def barcodes_in_filename(filename: str) -> list[str]:
    """Digit runs of 6+ in the file name, longest first: ``IMG_6281001234567 (2).jpg`` -> ``['6281001234567']``."""
    runs = re.findall(r"\d{6,}", PurePath(filename or "").stem)
    return sorted(set(runs), key=len, reverse=True)


_ARABIC_MARKS = re.compile(r"[\u064B-\u065F\u0670\u0640]")  # harakat, superscript alef, tatweel
_SPLIT = re.compile(r"[^\w]+|_")


def normalize_name(text: str) -> str:
    """Lower-case, strip Arabic diacritics, unify alef/ya/ta-marbuta spellings and punctuation, so
    ``"حليب_المراعي-كامل الدسم.jpg"`` and ``"حَليب المراعى كامل الدسم"`` compare equal."""
    t = PurePath(text or "").stem if "." in (text or "") else (text or "")
    t = _ARABIC_MARKS.sub("", t.lower())
    t = t.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}))
    return " ".join(w for w in _SPLIT.split(t) if w)


def name_score(filename: str, product: dict) -> float:
    """0-1: how well the file name matches the product's Arabic or English name (best of the two)."""
    a = normalize_name(filename)
    if not a:
        return 0.0
    best = 0.0
    for name in (product.get("name_ar"), product.get("name")):
        b = normalize_name(name or "")
        if not b:
            continue
        ratio = SequenceMatcher(None, a, b).ratio()
        wa, wb = set(a.split()), set(b.split())
        overlap = len(wa & wb) / max(len(wa), len(wb)) if wa and wb else 0.0
        best = max(best, ratio, overlap)
    return best


def search_term_for(filename: str) -> str:
    """The longest word of the normalized file name: what to look products up by on the server."""
    words = [w for w in normalize_name(filename).split() if not w.isdigit()]
    return max(words, key=len) if words else ""


def plan_uploads(
    filenames: list[str],
    products_by_sku: dict[str, dict],
    *,
    replace_existing: bool,
    name_lookup: Callable[[str], list[dict]] | None = None,
    accept_name_matches: bool = False,
) -> list[PlanRow]:
    """Decide what to do with each uploaded file, in the order given.

    Matched by SKU (the whole file name), else a barcode inside the name, else - when ``name_lookup``
    is given (term -> candidate products) - the best name match. A product matched twice in one batch
    keeps its first file; one that already has a picture is left alone unless ``replace_existing``;
    a name match is only saved when ``accept_name_matches``.
    """
    seen: set[str] = set()
    rows: list[PlanRow] = []
    for name in filenames:
        sku = sku_from_filename(name)
        product, matched_by, score = products_by_sku.get(sku), "sku", 1.0
        if product is None:
            for code in barcodes_in_filename(name):
                if code in products_by_sku:
                    product, matched_by, sku = products_by_sku[code], "barcode", code
                    break
        if product is None and name_lookup is not None:
            term = search_term_for(name)
            candidates = name_lookup(term) if len(term) >= 2 else []
            scored = sorted(((name_score(name, p), p) for p in candidates), key=lambda sp: sp[0], reverse=True)
            if scored and scored[0][0] >= FUZZY_MIN_SCORE:
                score, product = scored[0]
                matched_by = "name"
                sku = product.get("sku") or product["id"]
        if product is None:
            looks_like_code = bool(barcodes_in_filename(name)) or sku.isdigit()
            rows.append(PlanRow(name, sku, "unknown_sku" if looks_like_code or name_lookup is None else "no_match"))
            continue
        key = product["id"]
        if key in seen:
            rows.append(PlanRow(name, sku, "duplicate", product, matched_by, score))
            continue
        seen.add(key)
        if matched_by == "name" and not accept_name_matches:
            rows.append(PlanRow(name, sku, "fuzzy_review", product, matched_by, score))
        elif product.get("image_url") and not replace_existing:
            rows.append(PlanRow(name, sku, "skip_has_image", product, matched_by, score))
        else:
            rows.append(PlanRow(name, sku, "replace" if product.get("image_url") else "save", product, matched_by, score))
    return rows
