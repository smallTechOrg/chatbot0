from whatsapp import client


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, ""

    def json(self):
        return self._body


def scopes(*target_ids):
    return {"data": {"granular_scopes": [{"scope": "whatsapp_business_management", "target_ids": list(target_ids)}]}}


def fake_graph(monkeypatch, routes):
    calls = []

    def fake_request(method, url, **kwargs):
        path = url.split("/", 4)[4]
        calls.append((path, kwargs.get("params")))
        status, body = routes.get(path, (400, {"error": {"code": 100, "message": "nope"}}))
        return FakeResponse(status, body)

    monkeypatch.setattr(client.requests, "request", fake_request)
    return calls


def test_a_single_target_id_is_the_waba(monkeypatch):
    calls = fake_graph(monkeypatch, {"debug_token": (200, scopes("777"))})
    assert client.discover_waba("111", "tok") == "777"
    assert calls == [("debug_token", {"input_token": "tok"})]


def test_with_several_targets_the_one_owning_the_number_wins(monkeypatch):
    fake_graph(
        monkeypatch,
        {
            "debug_token": (200, scopes("1", "2")),
            "1/phone_numbers": (200, {"data": [{"id": "900"}]}),
            "2/phone_numbers": (200, {"data": [{"id": "111"}]}),
        },
    )
    assert client.discover_waba("111", "tok") == "2"


def test_no_target_ids_or_a_failed_call_gives_none(monkeypatch):
    fake_graph(monkeypatch, {"debug_token": (200, {"data": {"granular_scopes": []}})})
    assert client.discover_waba("111", "tok") is None
    fake_graph(monkeypatch, {})
    assert client.discover_waba("111", "tok") is None
