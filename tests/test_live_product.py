"""Explicit integration test. Start app + official services; set LIVE_MECHANIC_URL."""
import os

import httpx
import pytest

BASE = os.getenv("LIVE_MECHANIC_URL")
pytestmark = pytest.mark.skipif(not BASE, reason="Явно задайте LIVE_MECHANIC_URL для официальных HTTP-сервисов")


def call(client, path, body):
    response = client.post("/api/" + path, json=body)
    response.raise_for_status()
    return response.json()


def choose(client, vehicle, session):
    return call(client,"select",{"vehicle_id":vehicle,"session_id":session})["generation"]


def test_s1_and_s2():
    with httpx.Client(base_url=BASE, timeout=90) as client:
        assert len(client.get("/api/fleet").json()) == 50
        gen = choose(client,"M333YK47","S-0005")
        turn = {"generation":gen}
        r = call(client,"diagnose",turn)
        assert r["diagnostic"]["anomaly_type"] == "F08"
        assert r["summary"]["can_draft"]
        sources = r["summary"]["evidence"]
        assert any(i["pdf_page"] == 53 for i in sources)
        ref = next(i for i in sources if 255 <= i["pdf_page"] <= 257)
        page = client.get("/manual/page",params={"manual":ref["manual"],"page":ref["pdf_page"]})
        assert page.content.startswith(b"\x89PNG")
        preview = call(client,"draft",turn)
        assert preview["payload"]["spare_parts"] == [] and preview["payload"]["operations"]
        req = {**turn, "draft_id":preview["draft_id"]}
        receipt = call(client,"confirm",req)
        assert receipt["ticket_id"].startswith("TKT-")
        repeated = client.post("/api/confirm",json=req)
        assert repeated.status_code == 409 or repeated.json()["ticket_id"] == receipt["ticket_id"]
        answer = call(client,"ask",{**turn,"question":"Можно ли своим ходом перегнать машину на базу?"})
        assert "ОТК" in answer["text"] and "недостаточно" in answer["text"]
        assert receipt["ticket_id"] in str(client.get("/api/receipts").json())


def test_s3_normal_and_source_boundary():
    with httpx.Client(base_url=BASE,timeout=40) as client:
        client.get("/api/fleet").raise_for_status()
        for session,tone in [("S-0001","normal"),("S-0003","failed")]:
            gen = choose(client,"P456AT178",session)
            result = call(client,"diagnose",{"generation":gen})
            assert result["summary"]["tone"] == tone
            assert not result["summary"]["can_draft"]
            assert client.post("/api/draft",json={"generation":gen}).status_code == 409
        assert client.post("/api/select",json={"vehicle_id":"P456AT178","session_id":"S-0005"}).status_code == 409
        assert client.get("/api/receipts").json()==[]
