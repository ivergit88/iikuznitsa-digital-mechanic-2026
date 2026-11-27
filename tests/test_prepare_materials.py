import hashlib
import io
import json
import os
from pathlib import Path
import urllib.parse
import urllib.request
import zipfile

import pytest

from tools import prepare_materials


ENVIRONMENT_LINK = "OFFICIAL_MATERIALS_URL"


def archive_bytes():
    contents = io.BytesIO()
    with zipfile.ZipFile(contents, "w") as archive:
        archive.writestr("mock-service/README.txt", "local test fixture")
    return contents.getvalue()


def digests(files):
    return {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}


def test_prepare_downloads_only_missing_files_from_yandex_and_verifies_them(monkeypatch, tmp_path):
    local_pdf = b"PDF test fixture; not an issued manual"
    remote_zip = archive_bytes()
    expected = digests({"manual.pdf": local_pdf, "official-mocks.zip": remote_zip})
    monkeypatch.setattr(prepare_materials, "load_expected", lambda: expected, raising=False)
    monkeypatch.setenv(ENVIRONMENT_LINK, "https://disk.yandex.ru/d/test-folder")
    (tmp_path / "manual.pdf").write_bytes(local_pdf)
    requested_paths = []

    def urlopen(url, timeout):
        parsed = urllib.parse.urlsplit(url)
        if parsed.hostname == "cloud-api.yandex.net":
            query = urllib.parse.parse_qs(parsed.query)
            requested_paths.append(query["path"][0])
            return io.BytesIO(json.dumps({"href": "https://downloader.disk.yandex.net/test-file"}).encode())
        assert url == "https://downloader.disk.yandex.net/test-file"
        return io.BytesIO(remote_zip)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    prepare_materials.prepare(tmp_path)

    assert requested_paths == ["/official-mocks.zip"]
    assert (tmp_path / "official-mocks.zip").read_bytes() == remote_zip
    assert (tmp_path / "verified-mocks/mock-service/README.txt").read_text() == "local test fixture"
    assert not list(tmp_path.glob("*.part"))


def test_prepare_works_offline_when_all_verified_files_are_local(monkeypatch, tmp_path):
    files = {"manual.pdf": b"PDF test fixture", "official-mocks.zip": archive_bytes()}
    expected = digests(files)
    monkeypatch.setattr(prepare_materials, "load_expected", lambda: expected, raising=False)
    monkeypatch.delenv(ENVIRONMENT_LINK, raising=False)
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)

    def fail_if_network_is_used(*args, **kwargs):
        raise AssertionError("complete local materials must not access the network")

    monkeypatch.setattr(urllib.request, "urlopen", fail_if_network_is_used)

    prepare_materials.prepare(tmp_path)

    assert (tmp_path / "verified-mocks/mock-service/README.txt").exists()


def test_prepare_discards_downloads_with_unexpected_hash(monkeypatch, tmp_path):
    good_archive = archive_bytes()
    expected = digests({"official-mocks.zip": good_archive})
    monkeypatch.setattr(prepare_materials, "load_expected", lambda: expected, raising=False)
    monkeypatch.setenv(ENVIRONMENT_LINK, "https://disk.yandex.ru/d/test-folder")

    def urlopen(url, timeout):
        if urllib.parse.urlsplit(url).hostname == "cloud-api.yandex.net":
            return io.BytesIO(json.dumps({"href": "https://downloader.disk.yandex.net/test-file"}).encode())
        return io.BytesIO(b"not the verified archive")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(SystemExit, match="Контрольная сумма загруженного файла"):
        prepare_materials.prepare(tmp_path)

    assert not (tmp_path / "official-mocks.zip").exists()
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not os.environ.get(ENVIRONMENT_LINK), reason="Set OFFICIAL_MATERIALS_URL for a read-only Yandex folder smoke test")
def test_optional_real_yandex_folder_listing_contains_expected_files():
    expected = set(prepare_materials.load_expected())

    assert expected <= prepare_materials.list_public_files(os.environ[ENVIRONMENT_LINK])
