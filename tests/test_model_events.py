import httpx
from mechanic import dialogue


def test_model_event_scope_contains_usage_without_question(tmp_path, monkeypatch):
    events = []
    def post(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "usage":{"prompt_tokens":22,"completion_tokens":3},
            "choices":[{"message":{"content":'{"id":1}'}}]})
    monkeypatch.setattr(dialogue.httpx, "post", post)
    with dialogue.observe_model(lambda event, data: events.append((event, data))):
        _, mode = dialogue.model_json([{"role":"user","content":"private text"}], tmp_path, "chat_tool", 20)
    assert mode == "model"
    assert [key for key,_ in events] == ["model.call_started","model.call_completed"]
    assert events[-1][1]["input_tokens"] == 22 and "private text" not in str(events)
