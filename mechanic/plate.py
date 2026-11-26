"""Local plate OCR. Return candidates only; selecting a vehicle is a separate action."""
import io
import os
from pathlib import Path
import re
import threading

from PIL import Image, ImageOps, UnidentifiedImageError
import pymupdf


TESSDATA = Path(__file__).parent / "data" / "plate"
MAX_UPLOAD = 5 * 1024 * 1024
OCR_SLOT = threading.BoundedSemaphore(1)
LOOKALIKE = str.maketrans("АВЕКМНОРСТУХ", "ABEKMHOPCTYX")
PLATE = re.compile(r"(?<![A-Z0-9])[ABEKMHOPCTYX]\d{3}[ABEKMHOPCTYX]{2}\d{2,3}(?![A-Z0-9])")


def read_plate(data, fleet):
    if not data or len(data) > MAX_UPLOAD:
        raise ValueError("Нужна фотография номера в JPEG или PNG размером до 5 МБ.")
    if not OCR_SLOT.acquire(timeout=1):
        raise RuntimeError("Распознавание занято. Повторите попытку или найдите машину по номеру.")
    try:
        try:
            with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as photo:
                if photo.width * photo.height > 20_000_000:
                    raise ValueError("Уменьшите фотографию до 20 мегапикселей.")
                photo.draft("RGB", (1800, 1800))
                photo.thumbnail((1800, 1800))
                image = ImageOps.autocontrast(ImageOps.exif_transpose(photo).convert("RGB"))
                pix = pymupdf.Pixmap(pymupdf.csRGB, image.width, image.height, image.tobytes(), False)
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
            raise ValueError("Изображение не читается. Выберите JPEG или PNG.") from exc
        pix.set_dpi(180, 180)
        # Tesseract on Windows opens traineddata using narrow paths. A checkout
        # in a Cyrillic parent works when addressed from the repository root.
        tessdata = os.path.relpath(TESSDATA) if TESSDATA.is_relative_to(Path.cwd()) else str(TESSDATA)
        with pymupdf.open("pdf", pix.pdfocr_tobytes(language="eng", tessdata=tessdata)) as result:
            text = result[0].get_text()
    finally:
        OCR_SLOT.release()
    # Accept only complete plates from the supplied garage; no inferred digits.
    recognized = set()
    for line in text.upper().translate(LOOKALIKE).splitlines():
        compact = re.sub(r"[\s-]", "", line)
        recognized.update(PLATE.findall(compact))
    matches = [{"vehicle_id":v["vehicle_id"], "garage":v["garage_no"], "name":v["model"]}
               for v in fleet if v["vehicle_id"] in recognized]
    return {"matches":matches, "text":", ".join(sorted(recognized)),
            "message":"Сверьте номер и подтвердите выбор машины." if matches else
                      "Совпадений в парке нет. Снимите номер крупнее или введите его вручную."}
