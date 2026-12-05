"""Page santé, lot 0 : contexte d'action dans chaque ligne, filtre de secrets, X-Request-ID propagé (SA-7)."""
import asyncio
import io
import json
import logging
from time import time
from uuid import uuid4

import httpx
import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.observability import CONTEXT, NO_REQUEST_ID, JsonFormatter, begin, bind, propagate_request_id, redact
from rpg_characters.core.rules import RestTransport
from test_skeleton import EDITION, payload

RID = "5f0c3a52-6a43-4c4e-9a43-3c1e1f6b2d10"
JWKS_URL = "https://hub.test/.well-known/jwks.json"
SENTINELS = {
    "jwt": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJTRU5USU5FTCJ9.c2lnbmF0dXJlU0VOVElORUw",
    "anthropic": "sk-ant-api03-SENTINELKEY0123456789",
    "openrouter": "sk-or-v1-SENTINELKEY0123456789",
    "google": "AIzaSENTINELKEY0123456789abcdef",
    "password": "SENTINEL-PASSWORD-42",
    "signature": "SENTINELSIGNATURE42",
    "pem": "MIIEvSENTINELPEMBODY",
}
PRIVATE_NOTE = "SENTINEL-PRIVATE-NOTE-the-heir-is-a-changeling"


def line(**fields):
    record = logging.LogRecord("rpg.characters", logging.INFO, "x", 1, "x", (), None)
    record.__dict__.update(event="http_request", **fields)
    return JsonFormatter().format(record)


def test_redact_masks_known_secret_shapes_and_keeps_ordinary_fields():
    text = (f"Bearer {SENTINELS['jwt']} key={SENTINELS['anthropic']} {SENTINELS['openrouter']} {SENTINELS['google']} "
            f"password={SENTINELS['password']} https://bob:{SENTINELS['password']}@hub/x?a=1&sig={SENTINELS['signature']} "
            f"-----BEGIN PRIVATE KEY-----\n{SENTINELS['pem']}\n-----END PRIVATE KEY----- "
            f'{{"token": "{SENTINELS["password"]}"}}')
    masked = redact(text)
    assert not [name for name, value in SENTINELS.items() if value in masked], masked
    assert "password=[redacted]" in masked and "&sig=[redacted]" in masked and "://[redacted]@hub" in masked
    ordinary = '{"route": "/api/v1/characters/{ident}/notes", "status": 201, "secret_rotated": true}'
    assert redact(ordinary) == ordinary


def test_every_line_carries_action_context_and_is_filtered():
    token = begin(RID)
    try:
        bind(user_id="user/alice", session_id="session/abc", ignored="x")
        own = json.loads(line(route="/x", status=200))
        library = logging.LogRecord("httpx", logging.WARNING, "x", 1, "raw", (), None)
        lib = json.loads(JsonFormatter().format(library))
        leaked = json.loads(line(route="Bearer " + SENTINELS["jwt"]))
    finally:
        CONTEXT.reset(token)
    assert own["request_id"] == lib["request_id"] == RID
    assert own["user_id"] == "user/alice" and own["session_id"] == "session/abc" and "ignored" not in own
    assert lib["event"] == "library_event" and "raw" not in json.dumps(lib)
    assert SENTINELS["jwt"] not in json.dumps(leaked)
    assert "request_id" not in json.loads(line(status=200))


@pytest.mark.parametrize("httpx", [httpx, httpx2], ids=["httpx", "httpx2"])
def test_outgoing_httpx_calls_carry_the_action_request_id(httpx):
    propagate_request_id()
    propagate_request_id()  # idempotent
    seen = []
    transport = httpx.MockTransport(lambda request: seen.append(request.headers.get("x-request-id")) or httpx.Response(204))

    async def async_call():
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("http://media.invalid/x")

    token = begin(RID)
    try:
        httpx.Client(transport=transport).get("http://hub.invalid/x")
        asyncio.run(async_call())
        httpx.Client(transport=transport).get("http://hub.invalid/x", headers={"X-Request-ID": "explicit"})
        httpx.Client(transport=transport).get("https://provider.invalid/x", extensions={NO_REQUEST_ID: True})
    finally:
        CONTEXT.reset(token)
    httpx.Client(transport=transport).get("http://hub.invalid/x")
    assert seen == [RID, RID, "explicit", None, None]


@pytest.fixture
def service(tmp_path):
    """Real app: JWKS fetched over HTTP (no explicit X-Request-ID) and rules over REST, both mocked."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test-key", use="sig", alg="RS256")
    downstream = []

    def jwks(request):
        downstream.append(("hub", request.headers.get("x-request-id")))
        return httpx.Response(200, json={"keys": [jwk]})

    def rules(request):
        downstream.append(("rules", request.headers.get("x-request-id")))
        return httpx.Response(200, json=payload())

    settings = Settings(tmp_path, issuer="https://hub.test", jwks_url=JWKS_URL)
    app = create_app(settings, identity_transport=httpx.MockTransport(jwks),
                     rules_transport=RestTransport(settings, httpx.MockTransport(rules)))

    def token(**changes):
        now = int(time())
        claims = {"iss": "https://hub.test", "aud": "rpg-characters", "sub": "user/alice", "iat": now, "nbf": now,
                  "exp": now + 300, "jti": str(uuid4()), "roles": ["user"], "campaigns": {},
                  "scope": ["characters:read", "characters:write"], "token_use": "user"}
        return jwt.encode(claims | changes, key, algorithm="RS256", headers={"typ": "at+jwt", "kid": "test-key"})

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)
    try:
        with TestClient(app) as client:
            yield client, token, downstream, stream
    finally:
        logging.getLogger().removeHandler(handler)


def test_authenticated_request_logs_user_and_no_sentinel(service):
    client, token, _, stream = service
    response = client.post(f"/api/v1/characters/{uuid4()}/notes?token={SENTINELS['password']}&api_key={SENTINELS['anthropic']}",
        headers={"Authorization": "Bearer " + token(), "X-Request-ID": RID},
        json={"operation_id": str(uuid4()), "title": "password=" + SENTINELS["password"],
              "body": PRIVATE_NOTE + " " + SENTINELS["anthropic"], "visibility": "private"})
    assert response.status_code < 500, response.text
    logs = stream.getvalue()
    assert not [name for name, value in SENTINELS.items() if value in logs] and PRIVATE_NOTE not in logs
    events = [json.loads(row) for row in logs.splitlines() if row.startswith("{")]
    request = next(e for e in events if e["event"] == "http_request" and e["request_id"] == RID)
    assert request["user_id"] == "user/alice"


def test_downstream_calls_carry_the_incoming_request_id(service):
    client, token, downstream, stream = service
    response = client.get(f"/api/v1/reference/editions/{EDITION}/entities/spell/fireball",
                          headers={"Authorization": "Bearer " + token(), "X-Request-ID": RID})
    assert response.status_code == 200, response.text
    assert downstream == [("hub", RID), ("rules", RID)]
    rid = str(uuid4())
    client.get(f"/api/v1/reference/editions/{EDITION}/entity-types",
               headers={"Authorization": "Bearer " + token(), "X-Request-ID": rid})
    assert downstream[2:] == [("rules", rid)]
