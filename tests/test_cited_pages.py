import pymupdf
from fastapi.testclient import TestClient

from mechanic import app as service


def test_viewer_serves_only_the_cited_page(tmp_path, monkeypatch):
    path = tmp_path / "fixture.pdf"
    with pymupdf.open() as document:
        document.new_page()
        document.new_page()
        document.save(path)
    class Library:
        def path_for(self, manual):
            assert manual == "Руководство"
            return path
    monkeypatch.setattr(service, "library", Library)
    with TestClient(service.app) as client:
        query = {"manual": "Руководство", "page": 1}
        assert client.get("/manual/file", params=query).status_code == 404
        assert client.get("/manual/page", params=query).status_code == 404
        query["key"] = service.page_key("Руководство", 1)
        assert client.get("/manual/page", params=query).content.startswith(b"\x89PNG")
        assert client.get("/manual/page", params={**query, "page": 2}).status_code == 404
