"""Verify the organizers' six original PDFs and unpack the two official services."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile


def prepare(root):
    expected = json.loads(Path(__file__).with_name("materials.json").read_text(encoding="utf-8"))
    for name, wanted in expected.items():
        path = root / name
        if not path.is_file():
            raise SystemExit(f"Отсутствует файл {path}. Поместите оригинальные файлы заказчика в указанную папку.")
        with path.open("rb") as src:
            actual = hashlib.file_digest(src, "sha256").hexdigest()
        if actual != wanted:
            raise SystemExit(f"Проверьте версию файла {name}: контрольная сумма отличается")
    archive = next(name for name in expected if name.endswith(".zip"))
    output = root / "verified-mocks"
    with zipfile.ZipFile(root / archive) as z:
        for name in z.namelist():
            if not (output / name).resolve().is_relative_to(output.resolve()):
                raise ValueError("Некорректное имя в архиве")
        z.extractall(output)
    print(f"Проверены шесть руководств и архив. Сервисы находятся в {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=Path("materials"))
    prepare(parser.parse_args().directory)
