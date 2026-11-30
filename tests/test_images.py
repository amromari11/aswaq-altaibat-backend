"""utils.images: validation and re-encoding of uploaded category pictures."""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from utils.images import PRODUCT_MARGIN, ImageRejected, MAX_UPLOAD_BYTES, prepare_category_image


def encode(image: Image.Image, fmt: str = "PNG", **kw) -> bytes:
    buf = BytesIO()
    image.save(buf, fmt, **kw)
    return buf.getvalue()


def decode(data: bytes) -> Image.Image:
    img = Image.open(BytesIO(data))
    img.load()
    return img


def test_output_is_a_square_600_webp():
    out = prepare_category_image(encode(Image.new("RGB", (1200, 800), (200, 30, 30)), "JPEG"))
    assert out.content_type == "image/webp" and out.size == 600
    img = decode(out.data)
    assert img.format == "WEBP" and img.size == (600, 600)


def test_never_upscales_a_small_source():
    img = decode(prepare_category_image(encode(Image.new("RGB", (300, 300), "blue"))).data)
    assert img.size == (300, 300)


def test_wide_picture_is_contained_on_white_never_cropped():
    wide = Image.new("RGB", (900, 300), (255, 0, 0))
    wide.paste((0, 0, 255), (300, 0, 600, 300))  # blue middle third
    img = decode(prepare_category_image(encode(wide)).data).convert("RGB")
    assert img.size == (600, 600)
    r, g, b = img.getpixel((10, 300))  # the red left edge survived
    assert r > 200 and g < 60 and b < 60
    assert min(img.getpixel((300, 10))) > 240  # white bands above and below
    assert min(img.getpixel((300, 590))) > 240


def test_cutout_with_transparent_surround_lands_on_white():
    cutout = Image.new("RGBA", (800, 800), (0, 0, 0, 0))
    cutout.paste((200, 30, 30, 255), (300, 300, 500, 500))
    img = decode(prepare_category_image(encode(cutout)).data).convert("RGB")
    assert min(img.getpixel((20, 20))) > 240
    assert img.getpixel((300, 300))[0] > 180


def test_exif_rotation_is_applied():
    src = Image.new("RGB", (400, 300), (255, 0, 0))
    src.paste((0, 0, 255), (0, 0, 400, 150))  # blue top half
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90 CW to display"
    img = decode(prepare_category_image(encode(src, "JPEG", exif=exif)).data).convert("RGB")
    # after rotating, the blue half is on the right
    assert img.getpixel((img.width - 20, img.height // 2))[2] > 180
    assert img.getpixel((20, img.height // 2))[0] > 180


def test_transparency_becomes_white_not_black():
    clear = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    out = decode(prepare_category_image(encode(clear)).data).convert("RGB")
    assert min(out.getpixel((200, 200))) > 240


def test_palette_png_with_transparency_is_flattened_too():
    pal = Image.new("RGBA", (300, 300), (0, 0, 0, 0)).convert("P")
    pal.info["transparency"] = 0
    out = decode(prepare_category_image(encode(pal, transparency=0)).data).convert("RGB")
    assert min(out.getpixel((10, 10))) > 240


def test_animated_image_uses_first_frame():
    a = Image.new("RGB", (300, 300), (255, 0, 0))
    b = Image.new("RGB", (300, 300), (0, 0, 255))
    out = decode(prepare_category_image(encode(a, "WEBP", save_all=True, append_images=[b])).data).convert("RGB")
    assert out.getpixel((100, 100))[0] > 200


@pytest.mark.parametrize(
    "raw, fragment",
    [
        (b"", "فارغ"),
        (b"not an image at all", "ليس صورة"),
        (b"\x89PNG\r\n\x1a\n" + b"garbage", "ليس صورة"),
    ],
)
def test_garbage_is_rejected_with_an_arabic_message(raw, fragment):
    with pytest.raises(ImageRejected) as e:
        prepare_category_image(raw)
    assert fragment in e.value.message


def test_a_real_image_of_another_format_is_refused():
    with pytest.raises(ImageRejected) as e:
        prepare_category_image(encode(Image.new("RGB", (300, 300)), "GIF"))
    assert "غير مدعوم" in e.value.message


def test_too_big_a_file_is_refused_before_decoding():
    with pytest.raises(ImageRejected) as e:
        prepare_category_image(b"0" * (MAX_UPLOAD_BYTES + 1))
    assert "كبير" in e.value.message


def test_too_many_pixels_is_refused(monkeypatch):
    monkeypatch.setattr("utils.images.MAX_PIXELS", 10_000)
    with pytest.raises(ImageRejected) as e:
        prepare_category_image(encode(Image.new("RGB", (300, 300))))
    assert "كبيرة" in e.value.message


def test_too_small_is_refused():
    with pytest.raises(ImageRejected) as e:
        prepare_category_image(encode(Image.new("RGB", (150, 400))))
    assert "صغيرة" in e.value.message


def test_truncated_file_is_refused():
    full = encode(Image.new("RGB", (800, 800), (10, 200, 10)), "JPEG")
    with pytest.raises(ImageRejected):
        prepare_category_image(full[: len(full) // 2])


def test_metadata_is_not_carried_into_the_output():
    src = Image.new("RGB", (400, 400), "green")
    exif = Image.Exif()
    exif[0x010F] = "SecretCamera"
    out = decode(prepare_category_image(encode(src, "JPEG", exif=exif)).data)
    assert b"SecretCamera" not in out.info.get("exif", b"")


# --- banners ------------------------------------------------------------------

from utils.images import prepare_banner_image  # noqa: E402


def test_banner_is_cropped_to_1200_by_520_webp():
    out = prepare_banner_image(encode(Image.new("RGB", (3000, 2000), (10, 120, 200)), "JPEG"))
    img = decode(out.data)
    assert img.format == "WEBP" and img.size == (1200, 520) and (out.size, out.height) == (1200, 520)


def test_banner_never_upscales_but_keeps_the_aspect():
    out = prepare_banner_image(encode(Image.new("RGB", (900, 900), "red")))
    assert decode(out.data).size == (900, round(900 / (1200 / 520)))


def test_banner_crops_from_the_centre():
    src = Image.new("RGB", (1200, 1200), (255, 0, 0))
    src.paste((0, 0, 255), (0, 400, 1200, 800))  # blue band in the middle third
    img = decode(prepare_banner_image(encode(src)).data).convert("RGB")
    assert img.getpixel((600, img.height // 2))[2] > 200
    assert img.getpixel((600, 5))[2] < 80 or img.getpixel((600, 5))[2] > 200  # edges come from the same band: no red stretch


def test_banner_too_narrow_is_refused():
    with pytest.raises(ImageRejected) as e:
        prepare_banner_image(encode(Image.new("RGB", (500, 900))))
    assert "صغيرة" in e.value.message


def test_banner_shares_the_upload_rules():
    for raw in (b"", b"junk"):
        with pytest.raises(ImageRejected):
            prepare_banner_image(raw)


# --- product pictures: contained on white, never cropped ----------------------

from utils.images import prepare_product_image  # noqa: E402


def test_product_picture_keeps_the_whole_product_on_white():
    wide = Image.new("RGB", (1000, 400), (255, 255, 255))
    wide.paste((255, 0, 0), (0, 150, 100, 250))      # red mark at the far left edge
    wide.paste((0, 0, 255), (900, 150, 1000, 250))   # blue mark at the far right edge
    out = prepare_product_image(encode(wide))
    img = decode(out.data).convert("RGB")
    assert img.size == (600, 600) and (out.size, out.height) == (600, None)
    mid = img.height // 2
    edge = round(600 * PRODUCT_MARGIN)  # the even margin around the product
    assert min(img.getpixel((edge // 2, mid))) > 240, "white margin outside the product"
    assert img.getpixel((edge + 8, mid))[0] > 200 and img.getpixel((edge + 8, mid))[2] < 120       # red survived at the edge
    assert img.getpixel((img.width - edge - 8, mid))[2] > 200 and img.getpixel((img.width - edge - 8, mid))[0] < 120
    assert min(img.getpixel((300, 5))) > 240 and min(img.getpixel((300, img.height - 5))) > 240  # white bars top and bottom


def test_product_picture_trims_wide_white_margins_and_centres_the_product():
    shot = Image.new("RGB", (1000, 1000), (255, 255, 255))
    shot.paste((20, 120, 20), (700, 700, 900, 900))  # a small product in the bottom-right corner
    img = decode(prepare_product_image(encode(shot)).data).convert("RGB")
    assert img.size == (600, 600)
    assert img.getpixel((300, 300))[1] > 90 and img.getpixel((300, 300))[0] < 60, "the product now fills the middle"
    assert min(img.getpixel((10, 10))) > 240 and min(img.getpixel((590, 590))) > 240, "even white margin all round"


def test_an_all_white_picture_is_left_alone():
    out = prepare_product_image(encode(Image.new("RGB", (400, 400), (255, 255, 255))))
    assert decode(out.data).size == (400, 400)


def test_product_picture_is_not_upscaled():
    out = prepare_product_image(encode(Image.new("RGB", (300, 220), "red")))
    assert decode(out.data).size == (300, 300)


def test_product_picture_transparency_becomes_white():
    img = decode(prepare_product_image(encode(Image.new("RGBA", (400, 400), (0, 0, 0, 0)))).data).convert("RGB")
    assert min(img.getpixel((200, 200))) > 240


def test_product_picture_shares_the_upload_rules():
    for raw in (b"", b"junk", encode(Image.new("RGB", (150, 150)))):
        with pytest.raises(ImageRejected):
            prepare_product_image(raw)
