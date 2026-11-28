from fastapi.testclient import TestClient
from implicity_engine_demo.host import create_app


def test_canned_counts_pass_gate_and_keep_change() -> None:
    client = TestClient(create_app())

    assert client.get("/state?kind=coding").json()["values"]["long_answers"] == "folded"
    assert client.post("/demo/session").json()["status"] == "admitted"
    notice = client.get("/notices").json()[0]
    assert notice["to"] == "open"
    assert client.post(f"/notices/{notice['id']}/shown").status_code == 204
    assert client.post(f"/decisions/{notice['id']}/keep").json()["status"] == "admitted"
    assert client.get("/state?kind=coding").json()["values"]["long_answers"] == "open"
    assert client.post("/demo/session").json()["status"] == "no_change"


def test_keep_before_shown_returns_conflict_and_unknown_kind_is_client_error() -> None:
    client = TestClient(create_app())

    assert client.post("/demo/session").json()["status"] == "admitted"
    notice = client.get("/notices").json()[0]
    keep = client.post(f"/decisions/{notice['id']}/keep")
    assert keep.status_code == 409
    assert "acknowledged" in keep.json()["detail"]
    assert client.get("/state?kind=weird").status_code == 400


def test_undo_blocks_value_after_returning_to_automatic() -> None:
    client = TestClient(create_app())

    assert client.post("/demo/session").json()["status"] == "admitted"
    notice = client.get("/notices").json()[0]
    assert client.post(f"/decisions/{notice['id']}/undo").json()["status"] == "admitted"
    assert client.get("/state?kind=coding").json()["values"]["long_answers"] == "folded"
    assert client.post("/demo/automatic").json()["status"] == "admitted"
    assert client.get("/state?kind=coding").json()["values"]["long_answers"] == "folded"
    assert client.post("/demo/session").json()["status"] == "no_change"


def test_canned_counts_below_gate_do_not_adapt() -> None:
    client = TestClient(create_app(canned_days=4))

    assert client.post("/demo/session").json()["status"] == "no_change"
    assert client.get("/state?kind=coding").json()["values"]["long_answers"] == "folded"
