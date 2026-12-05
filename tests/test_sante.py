"""Page santé, lot 1 : /healthz enrichi, métriques sous jeton, journaux relevables (SA-5, SA-8 à SA-11)."""
import json
import re
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings

TOKEN = "jeton-sante-de-test"
SENTINEL = "SENTINEL-c0ffee-4242-secret-value"
HEADERS = {"X-Sante-Token": TOKEN}


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    clients = []

    def make(version=None, token=TOKEN):
        for name, value in (("RPG_VERSION", version), ("RPG_SANTE_TOKEN", token)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        client = TestClient(create_app(Settings(tmp_path)))
        clients.append(client.__enter__())
        return client
    yield make
    for client in clients:
        client.__exit__(None, None, None)


def test_health_body_shape_and_version(make_client):
    body = make_client(version="3f2c9ab").get("/healthz").json()
    assert set(body) == {"status", "service", "version", "started_at", "dependencies"}
    assert body["status"] == "ok" and body["service"] == "rpg-characters" and body["version"] == "3f2c9ab"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", body["started_at"])
    database = body["dependencies"]["database"]
    assert set(body["dependencies"]) == {"database"}
    assert database["status"] == "ok" and isinstance(database["latency_ms"], int)


@pytest.mark.parametrize("version", [None, ""])
def test_version_is_null_without_env(make_client, version):
    assert make_client(version=version).get("/healthz").json()["version"] is None


def test_database_down_is_degraded_without_error_text(make_client, monkeypatch):
    client = make_client()
    engine = client.app.state.characters.engine

    def broken():
        raise RuntimeError("SENTINEL-db-failure at /var/lib/characters/characters.sqlite")
    monkeypatch.setattr(engine, "connect", broken)
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["dependencies"]["database"]["status"] == "down"
    assert isinstance(body["dependencies"]["database"]["latency_ms"], int)
    assert "SENTINEL" not in response.text and "sqlite" not in response.text


def test_database_check_is_cached_ten_seconds(make_client, monkeypatch):
    client = make_client()
    engine = client.app.state.characters.engine
    calls = []
    original = engine.connect
    monkeypatch.setattr(engine, "connect", lambda: calls.append(1) or original())
    client.get("/healthz")
    client.get("/healthz")
    assert len(calls) == 1
    import rpg_characters.api.app as module
    now = module.monotonic()
    monkeypatch.setattr(module, "monotonic", lambda: now + 11)
    client.get("/healthz")
    assert len(calls) == 2


@pytest.mark.parametrize("token,header", [(TOKEN, None), (TOKEN, "mauvais"), ("", ""), (None, "")])
def test_no_metrics_without_the_right_token(make_client, token, header):
    client = make_client(token=token)
    headers = {} if header is None else {"X-Sante-Token": header}
    assert "metrics" not in client.get("/healthz", headers=headers).json()
    response = client.get("/healthz/journaux", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found" and "journaux" not in response.text


def test_metrics_with_token_hold_no_key_amount_name_or_text(make_client):
    body = make_client().get("/healthz", headers=HEADERS).json()
    assert body["metrics"] == {}
    text = json.dumps(body["metrics"]).lower()
    assert not [word for word in ("cost", "eur", "price", "key", "name", TOKEN) if word in text]


def cursor(client):
    """Dernier `seq` de l'anneau : `limit=5000` (sa taille), car il garde aussi les lignes des tests précédents et la
    limite par défaut s'arrêterait aux 1 000 plus anciennes."""
    return client.get("/healthz/journaux?limit=5000", headers=HEADERS).json()["next"]


def test_journal_returns_request_line_with_request_id(make_client):
    client = make_client()
    after = cursor(client)
    rid = str(uuid4())
    client.get("/api/v1/characters", headers={"X-Request-ID": rid, "Authorization": "Bearer " + SENTINEL})
    client.get("/healthz")
    response = client.get(f"/healthz/journaux?after={after}", headers=HEADERS)
    assert response.status_code == 200 and response.headers["content-type"] == "application/json"
    body = json.loads(response.text)
    assert body["lines"] and all(isinstance(line["seq"], int) for line in body["lines"])
    assert UUID(body["instance"]) and isinstance(body["lost"], int)
    lines = body["lines"]
    http = [line for line in lines if line.get("event") == "http_request" and line.get("request_id") == rid]
    assert len(http) == 1 and http[0]["route"] == "/api/v1/characters"
    assert not [line for line in lines if str(line.get("route", "")).startswith("/healthz")]
    assert SENTINEL not in response.text
    seqs = [line["seq"] for line in lines]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs) and body["next"] == seqs[-1]


def test_journal_after_and_limit(make_client):
    client = make_client()
    after = cursor(client)
    # Seul le client de test (httpx) journalise ses appels : aucune ligne de requête /healthz n'entre dans l'anneau.
    again = client.get(f"/healthz/journaux?after={after}", headers=HEADERS).json()
    assert [line for line in again["lines"] if line["event"] != "library_event"] == []
    after = again["next"]
    assert client.get(f"/healthz/journaux?after={after + 1000}", headers=HEADERS).json()["next"] == after + 1000
    rids = [str(uuid4()) for _ in range(3)]
    for rid in rids:
        client.get("/api/v1/characters", headers={"X-Request-ID": rid})
    body = client.get(f"/healthz/journaux?after={after}&limit=2", headers=HEADERS).json()
    assert len(body["lines"]) == 2 and all(line["seq"] > after for line in body["lines"])
    rest = client.get(f"/healthz/journaux?after={body['next']}", headers=HEADERS).json()
    seen = {line.get("request_id") for line in body["lines"] + rest["lines"]}
    assert set(rids) <= seen and rest["lost"] == 0
    for query in ("limit=0", "limit=5001", "limit=abc", "after=x"):
        assert client.get(f"/healthz/journaux?{query}", headers=HEADERS).status_code == 422


def test_journal_counts_lines_lost_from_the_ring():
    from rpg_characters.core.observability import Journal
    journal = Journal(size=3)
    for index in range(5):
        journal.add(json.dumps({"n": index}))
    body = json.loads(journal.read(0, 10))
    assert body["lost"] == 2 and [line["n"] for line in body["lines"]] == [2, 3, 4] and body["next"] == 5
    assert [line["seq"] for line in body["lines"]] == [3, 4, 5]
    assert json.loads(journal.read(5, 10)) == {"instance": journal.instance, "next": 5, "lost": 0, "lines": []}


def test_journal_routes_stay_out_of_openapi(make_client):
    paths = make_client().get("/api/openapi.json").json()["paths"]
    assert not [path for path in paths if path.startswith("/healthz")]
