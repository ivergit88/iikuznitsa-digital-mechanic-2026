import pymupdf
import pytest

from mechanic.plate import read_plate


FLEET = [{"vehicle_id":"M333YK47", "garage_no":"01", "model":"МАЗ-5337"},
         {"vehicle_id":"P456AT178", "garage_no":"02", "model":"МАЗ-5337"}]


def plate_image(number):
    with pymupdf.open() as doc:
        page = doc.new_page(width=440, height=112)
        page.draw_rect(pymupdf.Rect(8, 8, 432, 104), color=(0, 0, 0), width=2)
        page.insert_text((20, 76), number, fontsize=58, fontname="hebo")
        return page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False).tobytes("png")


def test_real_ocr_finds_known_plate_and_never_selects_an_unknown_one():
    result = read_plate(plate_image("M333 YK47"), FLEET)
    assert [row["vehicle_id"] for row in result["matches"]] == ["M333YK47"]
    assert read_plate(plate_image("M338 YK47"), FLEET)["matches"] == []


def test_invalid_plate_upload_is_rejected():
    with pytest.raises(ValueError):
        read_plate(b"not an image", FLEET)
