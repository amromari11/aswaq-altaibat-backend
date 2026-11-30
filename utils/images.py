"""Turn an uploaded picture into a category image (square, 600 px), banner (wide, 1200 px) or product picture (white square, 600 px), as WebP.

Pure (Pillow only; no Streamlit, no network) so it can be unit-tested. Everything
that arrives from the dashboard's file picker is untrusted input, so this refuses
anything that isn't a real, reasonably sized JPEG / PNG / WebP, and re-encodes the
rest: the stored file is always a fresh WebP made here, never the original bytes
(which drops EXIF/GPS metadata and any trailing junk as a side effect).
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # what we accept from the browser
MAX_PIXELS = 40_000_000  # ~ a 6300 x 6300 photo; bigger is a decompression-bomb risk
MIN_SIDE = 200  # below this a category card would look blurry
OUTPUT_SIZE = 600  # px, square: sharp on a 3x phone at card size, ~50 KB
BANNER_SIZE = (1200, 520)  # px, ~2.3:1: the Home carousel's shape, sharp on a 3x phone
BANNER_MIN_WIDTH = 600
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
CONTENT_TYPE = "image/webp"


class ImageRejected(Exception):
    """The upload can't be used; ``message`` is Arabic text for the admin."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class PreparedImage:
    data: bytes
    content_type: str
    size: int  # width in px (for a category image this is also the height: it is square)
    height: int | None = None  # set for non-square (banner) images


def _load(raw: bytes, *, min_side: int) -> Image.Image:
    """Validate ``raw`` and return it upright and flattened to RGB; raises ImageRejected."""
    if not raw:
        raise ImageRejected("الملف فارغ.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImageRejected(f"الملف كبير جداً — الحد الأقصى {MAX_UPLOAD_BYTES // (1024 * 1024)} ميغابايت.")

    try:
        image = Image.open(BytesIO(raw))
        image_format = image.format
        image.verify()  # cheap integrity check; invalidates the object, so reopen below
        image = Image.open(BytesIO(raw))
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise ImageRejected("هذا الملف ليس صورة صالحة.") from None

    if image_format not in ALLOWED_FORMATS:
        raise ImageRejected("نوع الصورة غير مدعوم — استخدم PNG أو JPG أو WebP.")
    if image.width * image.height > MAX_PIXELS:
        raise ImageRejected("أبعاد الصورة كبيرة جداً — صغّرها ثم أعد المحاولة.")

    try:
        image.seek(0)  # animated WebP/PNG: use the first frame
        image = ImageOps.exif_transpose(image)  # phone photos carry their rotation in EXIF
        image.load()
    except (OSError, SyntaxError, ValueError):
        raise ImageRejected("تعذر قراءة الصورة — الملف تالف.") from None

    if min(image.size) < min_side:
        raise ImageRejected(f"الصورة صغيرة جداً — الحد الأدنى {min_side} بكسل لأقصر ضلع.")

    # Transparency becomes white, not black: a PNG logo on a clear background
    # would otherwise turn into a black square after the WebP/RGB conversion.
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image.convert("RGB")


def _encode(image: Image.Image, quality: int) -> bytes:
    out = BytesIO()
    image.save(out, format="WEBP", quality=quality, method=4)
    return out.getvalue()


def prepare_category_image(raw: bytes, *, size: int = OUTPUT_SIZE, quality: int = 85) -> PreparedImage:
    """Validate ``raw`` and return a square WebP of at most ``size`` px, the whole picture on white.

    Category tiles show an isolated product cutout, so the picture is shrunk to fit and centred
    on white, never cropped or stretched. Applies the camera's EXIF rotation, flattens
    transparency (a cutout PNG) onto white, and never upscales past the source.
    """
    return prepare_product_image(raw, size=size, quality=quality, margin=0, trim=False)


def prepare_banner_image(raw: bytes, *, size: tuple[int, int] = BANNER_SIZE, quality: int = 85) -> PreparedImage:
    """Validate ``raw`` and return a wide WebP (aspect of ``size``, at most that big).

    Same rules as ``prepare_category_image`` but centre-cropped to the carousel's
    aspect ratio; never upscaled.
    """
    out_w, out_h = size
    aspect = out_w / out_h
    image = _load(raw, min_side=1)
    w, h = image.size
    crop_w = min(w, h * aspect)  # widest region with the banner's aspect that fits in the source
    if crop_w < BANNER_MIN_WIDTH:
        raise ImageRejected(f"الصورة صغيرة جداً — اختر صورة عرضية بعرض {BANNER_MIN_WIDTH} بكسل على الأقل.")
    width = min(out_w, int(crop_w))
    height = round(width / aspect)
    image = ImageOps.fit(image, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    return PreparedImage(data=_encode(image, quality), content_type=CONTENT_TYPE, size=width, height=height)


PRODUCT_MARGIN = 0.06  # share of the canvas left empty on each side around the product
WHITE_TOLERANCE = 18  # how far from pure white a pixel may be and still count as background


def _trim_background(image: Image.Image) -> Image.Image:
    """Crop away near-white margins (studio shots and web photos often have wide ones), so the product
    itself is what gets centred. A picture with no such margin, or one that is nothing but white, is
    returned unchanged."""
    gray = image.convert("L")
    # Pixels clearly darker than white become foreground.
    mask = gray.point(lambda v: 255 if v < 255 - WHITE_TOLERANCE else 0)
    box = mask.getbbox()
    if not box:
        return image
    left, top, right, bottom = box
    if (right - left) < 8 or (bottom - top) < 8:
        return image  # a few stray pixels: not a product
    return image.crop(box)


def prepare_product_image(
    raw: bytes, *, size: int = OUTPUT_SIZE, quality: int = 85, margin: float = PRODUCT_MARGIN, trim: bool = True
) -> PreparedImage:
    """Validate ``raw`` and return a square WebP with the whole product visible on white.

    Unlike category images this never crops the product: white margins around it are trimmed, then it
    is shrunk to fit with an even margin (``PRODUCT_MARGIN``) and centred on a white square, so a bottle
    and a wide box look equally tidy in the app's cards. Never upscaled past the source; the canvas is
    the larger side of the picture, at most ``size``. Category pictures reuse this with no margin and
    no trimming, so their cutouts fill the tile as before.
    """
    image = _load(raw, min_side=MIN_SIDE)
    side = min(size, max(image.size))
    product = _trim_background(image) if trim else image
    inner = max(1, round(side * (1 - 2 * margin)))
    product = ImageOps.contain(product, (inner, inner), method=Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (side, side), (255, 255, 255))
    canvas.paste(product, ((side - product.width) // 2, (side - product.height) // 2))
    return PreparedImage(data=_encode(canvas, quality), content_type=CONTENT_TYPE, size=side)
