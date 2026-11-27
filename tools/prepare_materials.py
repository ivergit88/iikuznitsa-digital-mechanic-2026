"""Verify official manuals and unpack the official mock services."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib import request
import zipfile


MATERIALS_URL_ENV = "OFFICIAL_MATERIALS_URL"
DISK_API = "https://cloud-api.yandex.net/v1/disk"
PUBLIC_FOLDER_HOSTS = {"disk.yandex.ru", "disk.yandex.com", "yadi.sk"}


def load_expected():
    return json.loads(Path(__file__).with_name("materials.json").read_text(encoding="utf-8"))


def _validate_public_folder_url(folder_url):
    parts = urlsplit(folder_url)
    if (parts.scheme != "https" or parts.hostname not in PUBLIC_FOLDER_HOSTS
            or parts.username or parts.password):
        raise SystemExit("OFFICIAL_MATERIALS_URL должен быть публичной HTTPS-ссылкой на папку Яндекс Диска")
    return folder_url


def _read_api_json(url, failure):
    try:
        with request.urlopen(url, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        raise SystemExit(f"{failure} (HTTP {exc.code})") from None
    except (URLError, OSError, TimeoutError, json.JSONDecodeError):
        raise SystemExit(failure) from None


def list_public_files(folder_url):
    """Return names in a public Yandex folder without downloading its files."""
    folder_url = _validate_public_folder_url(folder_url)
    query = urlencode({"public_key": folder_url, "limit": 1000})
    result = _read_api_json(
        f"{DISK_API}/public/resources?{query}",
        "Не удалось прочитать список файлов публичной папки Яндекс Диска",
    )
    items = result.get("_embedded", {}).get("items") if isinstance(result, dict) else None
    if not isinstance(items, list):
        raise SystemExit("Яндекс Диск не вернул список файлов публичной папки")
    return {item["name"] for item in items if isinstance(item, dict) and item.get("type") == "file"
            and isinstance(item.get("name"), str)}


def _download_missing_file(folder_url, name, wanted_hash, root):
    query = urlencode({"public_key": folder_url, "path": "/" + name})
    result = _read_api_json(
        f"{DISK_API}/public/resources/download?{query}",
        f"Не удалось получить ссылку для загрузки файла {name} из публичной папки",
    )
    href = result.get("href") if isinstance(result, dict) else None
    if not isinstance(href, str):
        raise SystemExit(f"Яндекс Диск не вернул ссылку для файла {name}")
    download = urlsplit(href)
    host = (download.hostname or "").lower()
    if download.scheme != "https" or not (host.endswith(".yandex.ru") or host.endswith(".yandex.net")
                                           or host.endswith(".yandex.com")):
        raise SystemExit(f"Яндекс Диск вернул недопустимую ссылку для файла {name}")

    temporary = None
    try:
        fd, temporary_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".part", dir=root)
        os.close(fd)
        temporary = Path(temporary_name)
        digest = hashlib.sha256()
        with request.urlopen(href, timeout=120) as response, temporary.open("wb") as destination:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                destination.write(chunk)
        if digest.hexdigest() != wanted_hash:
            raise SystemExit(f"Контрольная сумма загруженного файла {name} отличается от ожидаемой")
        temporary.replace(root / name)
        temporary = None
    except HTTPError as exc:
        raise SystemExit(f"Не удалось скачать файл {name} (HTTP {exc.code})") from None
    except (URLError, OSError, TimeoutError):
        raise SystemExit(f"Не удалось скачать файл {name} из публичной папки") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare(root, folder_url=None):
    root = Path(root)
    expected = load_expected()
    missing = [name for name in expected if not (root / name).is_file()]
    if missing:
        source = folder_url if folder_url is not None else os.environ.get(MATERIALS_URL_ENV)
        if source:
            source = _validate_public_folder_url(source)
            root.mkdir(parents=True, exist_ok=True)
            for name in missing:
                _download_missing_file(source, name, expected[name], root)

    for name, wanted in expected.items():
        path = root / name
        if not path.is_file():
            raise SystemExit(f"Отсутствует файл {path}. Поместите оригинал или укажите {MATERIALS_URL_ENV}.")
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
    print(f"Проверены официальные материалы. Сервисы находятся в {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=Path("materials"))
    prepare(parser.parse_args().directory)
