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
        assert r["summary"]["inspection_kind"] == "timing_marks"
        assert not r["summary"]["can_draft"]
        sources = r["summary"]["evidence"]
        assert any(i["pdf_page"] == 53 for i in sources)
        ref = next(i for i in sources if 255 <= i["pdf_page"] <= 257)
        page = client.get("/manual/page",params={"manual":ref["manual"],"page":ref["pdf_page"],"key":ref["page_key"]})
        assert page.content.startswith(b"\x89PNG")
        assert client.post("/api/draft", json=turn).status_code == 409
        state = call(client,"inspection",{**turn,"finding":"abnormal"})
        assert state["inspection"]["finding"] == "abnormal" and state["draft_available"]
        preview = call(client,"draft",turn)
        assert preview["payload"]["spare_parts"] == [] and preview["payload"]["operations"]
        assert len(preview["payload"]["operations"]) == 1
        assert preview["payload"]["operations"][0].startswith("Отрегулировать угол опережения впрыска топлива по п. 5.12.1")
        assert "метки не совпали" in preview["payload"]["conclusion"].casefold()
        assert preview["recommended_urgency"] == preview["payload"]["urgency"] == "medium"
        assert client.post("/api/draft",json={**turn,"urgency":"urgent"}).status_code == 422
        reviewed = call(client,"draft",{**turn,"urgency":"low"})
        assert reviewed["recommended_urgency"] == "medium"
        assert reviewed["payload"]["urgency"] == "low"
        assert reviewed["draft_id"] != preview["draft_id"]
        assert client.post("/api/confirm",json={**turn,"draft_id":preview["draft_id"]}).status_code == 409
        req = {**turn, "draft_id":reviewed["draft_id"]}
        assert client.post("/api/confirm",json={**req,"urgency":"high"}).status_code == 422
        assert client.get("/api/receipts").json() == []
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


def test_part_request_requires_eligible_inspection_and_new_confirmation():
    with httpx.Client(base_url=BASE, timeout=90) as client:
        client.get("/api/fleet").raise_for_status()
        gen = choose(client, "C991PH47", "S-0148")
        turn = {"generation":gen}
        diagnosis = call(client, "diagnose", turn)
        assert diagnosis["summary"]["inspection_kind"] == "spark_insulator"
        assert not diagnosis["summary"]["can_draft"]
        assert client.post("/api/draft",json=turn).status_code == 409
        saved = call(client,"inspection",{**turn,"finding":"insulator_damaged"})
        assert saved["inspection"]["finding"] == "insulator_damaged" and saved["draft_available"]
        changed = call(client,"draft",turn)
        assert "А11Р" in str(changed["payload"]["spare_parts"])
        assert {9,65} <= {s["pdf_page"] for s in changed["payload"]["references"]}
        assert changed["payload"]["operations"] == ["Заменить свечу с подтверждённым повреждением изолятора."]
        assert "подтвердил повреждение изолятора" in changed["payload"]["conclusion"].casefold()
        normal = call(client,"inspection",{**turn,"finding":"normal"})
        assert not normal["draft_available"]
        assert client.post("/api/confirm",json={**turn,"draft_id":changed["draft_id"]}).status_code == 409
        saved = call(client,"inspection",{**turn,"finding":"insulator_damaged"})
        assert saved["draft_available"]
        replacement = call(client,"draft",turn)
        assert replacement["draft_id"] != changed["draft_id"]
        assert client.get("/api/receipts").json() == []
        assert call(client,"confirm",{**turn,"draft_id":replacement["draft_id"]})["ticket_id"].startswith("TKT-")
        gen = choose(client,"M333YK47","S-0005")
        call(client,"diagnose",{"generation":gen})
        assert client.post("/api/draft",json={"generation":gen}).status_code == 409
