"""Per-audience hub service tokens from CHARACTERS_HUB_SECRET_FILE (adapted from media/codex)."""
from dataclasses import replace
import json
import logging
import os
import threading
import time
import traceback
from uuid import uuid4

import httpx
import pytest
from rpg_kit.secrets import PrivateFileError

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway, DependencyUnavailable
from rpg_characters.core.media import PortraitMedia
from rpg_characters.core.media_jobs import CharacterPortraitMedia
from rpg_characters.core.service_token import ServiceTokenError, ServiceTokens

SECRET = "S3CRET-" + "x" * 40
HUB, CODEX, MEDIA = "rpg-hub", "rpg-codex", "rpg-media"
CAMPAIGN = "campaign/" + str(uuid4())


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Hub:
    """Simulated hub: service-token endpoint (JWT name encodes audience and scopes) + the hub reads characters uses."""

    def __init__(self, *, expires_in=300, status=200, headers=None, body=None, refuse=()):
        self.expires_in, self.status, self.headers, self.body, self.refuse = expires_in, status, headers or {}, body, refuse
        self.tokens, self.reads = [], []

    def __call__(self, request):
        if request.url.path == "/api/v1/auth/service-token":
            self.tokens.append(request)
            asked = json.loads(request.content)
            if self.status != 200 or asked["audience"] in self.refuse:
                return httpx.Response(self.status if self.status != 200 else 403, headers=self.headers,
                                      json={"detail": "refused " + SECRET})
            if self.body is not None:
                return httpx.Response(200, content=self.body)
            name = "JWT%d.%s.%s" % (len(self.tokens), asked["audience"], "+".join(asked["scopes"]))
            return httpx.Response(200, json={"access_token": name, "token_type": "Bearer", "expires_in": self.expires_in})
        self.reads.append(request)
        if request.url.path == "/api/v1/identity/check":
            return httpx.Response(200, json={"subject": request.url.params["subject"],
                                             "campaign_ref": request.url.params["campaign_ref"],
                                             "active": True, "role": "gm" if request.url.params["campaign_ref"] else None})
        if request.url.path.endswith("/members"):
            return httpx.Response(200, json={"total": 1, "items": [{"user_id": "user/alice", "role": "player",
                                                                     "character_ref": None}]})
        if request.url.path.endswith("/character-engagement"):
            ref = request.url.params["character_ref"]
            return httpx.Response(200, json={"campaign_ref": CAMPAIGN, "character_ref": ref, "engaged": False})
        if request.url.path.startswith("/api/v1/universes/"):
            return httpx.Response(200, json={"id": "universe/test", "edition_id": "ed"})
        return httpx.Response(200, json={"id": CAMPAIGN, "universe_ref": "codex:universe/test", "edition_id": "ed"})


def secret_file(tmp_path, content=SECRET + "\n", mode=0o600):
    path = tmp_path / "hub.secret"
    path.write_text(content)
    path.chmod(mode)
    return path


def tokens(tmp_path, hub, clock=None, **kw):
    return ServiceTokens("https://hub.test", secret_file(tmp_path, **kw), transport=httpx.MockTransport(hub),
                         clock=clock or Clock())


def asked(request):
    body = json.loads(request.content)
    return body["audience"], body["scopes"]


def test_request_contract_cache_then_renewal(tmp_path):
    hub, clock = Hub(), Clock()
    get = tokens(tmp_path, hub, clock)
    assert get.token(HUB, ["hub:read"]) == "JWT1.rpg-hub.hub:read"
    request = hub.tokens[0]
    assert request.method == "POST" and str(request.url) == "https://hub.test/api/v1/auth/service-token"
    assert json.loads(request.content) == {"service": "characters", "secret": SECRET, "audience": "rpg-hub",
                                           "scopes": ["hub:read"]}
    assert "origin" not in request.headers and "authorization" not in request.headers
    clock.now += 269
    assert get.token(HUB, ["hub:read"]) == "JWT1.rpg-hub.hub:read" and len(hub.tokens) == 1   # 30 s margin
    clock.now += 2
    assert get.token(HUB, ["hub:read"]) == "JWT2.rpg-hub.hub:read" and len(hub.tokens) == 2


def test_short_ttl_still_cached_half_life(tmp_path):
    hub, clock = Hub(expires_in=20), Clock()
    get = tokens(tmp_path, hub, clock)
    first = get.token(HUB, ["hub:read"])
    clock.now += 9
    assert get.token(HUB, ["hub:read"]) == first
    clock.now += 2
    assert get.token(HUB, ["hub:read"]) != first


def test_one_cached_token_per_audience_and_scopes(tmp_path):
    hub = Hub()
    get = tokens(tmp_path, hub)
    wanted = [(HUB, ["hub:read"]), (HUB, ["hub:membership"]), (CODEX, ["codex:read"]),
              (MEDIA, ["media:read"]), (MEDIA, ["media:generate"])]
    first = [get.token(a, s) for a, s in wanted]
    assert len(set(first)) == 5
    assert [asked(r) for r in hub.tokens] == wanted
    assert [get.token(a, s) for a, s in wanted] == first and len(hub.tokens) == 5
    assert [t.split(".")[1:] for t in first] == [[a, "+".join(s)] for a, s in wanted]


def test_concurrent_callers_share_one_issuance_per_key(tmp_path):
    hub = Hub()
    real = hub.__call__

    def slow(request):
        if request.url.path == "/api/v1/auth/service-token":
            time.sleep(0.05)
        return real(request)
    get = ServiceTokens("https://hub.test", secret_file(tmp_path), transport=httpx.MockTransport(slow))
    results = []
    workers = [threading.Thread(target=lambda: results.append(get.token(HUB, ["hub:read"]))) for _ in range(8)]
    other = threading.Thread(target=lambda: results.append(get.token(CODEX, ["codex:read"])))
    for worker in workers + [other]:
        worker.start()
    for worker in workers + [other]:
        worker.join()
    assert len(results) == 9 and len(set(results)) == 2 and len(hub.tokens) == 2


def test_failure_is_clear_secret_free_and_not_retried_in_a_tight_loop(tmp_path, caplog):
    hub, clock = Hub(status=500), Clock()
    get = tokens(tmp_path, hub, clock)
    caplog.set_level(logging.DEBUG)
    for _ in range(5):
        with pytest.raises(ServiceTokenError) as info:
            get.token(HUB, ["hub:read"])
        assert info.value.reason == "hub_unavailable"
        assert SECRET not in str(info.value) and SECRET not in repr(info.value) and info.value.__cause__ is None
    assert len(hub.tokens) == 1
    clock.now += 6
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    assert len(hub.tokens) == 2 and SECRET not in caplog.text


@pytest.mark.parametrize("status,reason", [(401, "hub_unauthorized"), (403, "hub_forbidden")])
def test_auth_refusal_one_request_per_300s_and_secret_free(tmp_path, status, reason, caplog):
    hub, clock = Hub(status=status), Clock()
    get = tokens(tmp_path, hub, clock)
    caplog.set_level(logging.DEBUG)
    for _ in range(60):
        with pytest.raises(ServiceTokenError) as info:
            get.token(HUB, ["hub:read"])
        assert info.value.reason == reason and SECRET not in repr(info.value) and info.value.__cause__ is None
        clock.now += 5
    assert len(hub.tokens) == 1                      # 300 s of traffic, a single request
    clock.now += 1
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    assert len(hub.tokens) == 2 and SECRET not in caplog.text
    assert SECRET not in repr(vars(get)) and SECRET not in repr(get._entries)


def test_refusal_of_one_audience_does_not_block_the_others(tmp_path):
    hub, clock = Hub(refuse=(MEDIA,)), Clock()
    get = tokens(tmp_path, hub, clock)
    with pytest.raises(ServiceTokenError) as info:
        get.token(MEDIA, ["media:read"])
    assert info.value.reason == "hub_forbidden"
    assert get.token(HUB, ["hub:read"]).startswith("JWT") and get.token(CODEX, ["codex:read"]).startswith("JWT")
    with pytest.raises(ServiceTokenError):
        get.token(MEDIA, ["media:read"])
    assert [asked(r)[0] for r in hub.tokens] == [MEDIA, HUB, CODEX]   # the blocked key made no second request
    hub.refuse = ()
    with pytest.raises(ServiceTokenError):
        get.token(MEDIA, ["media:read"])             # still inside its own 300 s window
    assert get.token(MEDIA, ["media:generate"]).startswith("JWT")    # another scope set is another key


@pytest.mark.parametrize("status", [401, 403])
def test_auth_refusal_ends_when_secret_file_changes(tmp_path, status):
    hub, clock = Hub(status=status), Clock()
    get = tokens(tmp_path, hub, clock)
    for _ in range(2):
        with pytest.raises(ServiceTokenError):
            get.token(HUB, ["hub:read"])
    assert len(hub.tokens) == 1
    new = "N3W-" + "y" * 40 + "\n"
    (tmp_path / "hub.secret").write_text(new)         # size/inode differ
    hub.status = 200
    assert get.token(HUB, ["hub:read"]).startswith("JWT2") and len(hub.tokens) == 2
    assert json.loads(hub.tokens[1].content)["secret"] == new.strip()


def test_auth_refusal_detects_same_size_rewrite_via_mtime(tmp_path):
    hub, clock = Hub(status=401), Clock()
    get = tokens(tmp_path, hub, clock)
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    path = tmp_path / "hub.secret"
    st = path.stat()
    path.write_text("Z" * 40 + "\n")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    assert len(hub.tokens) == 2


def test_blocked_calls_raise_fresh_exceptions(tmp_path):
    for status in (401, 500, 429):
        hub, clock = Hub(status=status), Clock()
        get = tokens(tmp_path, hub, clock)
        errors = []
        for _ in range(4):
            with pytest.raises(ServiceTokenError) as info:
                get.token(HUB, ["hub:read"])
            errors.append(info.value)
        assert len({id(e) for e in errors[1:]}) == 3 and errors[1] is not errors[0]
        assert len(hub.tokens) == 1
        assert len({len(traceback.extract_tb(e.__traceback__)) for e in errors[1:]}) == 1
        for e in errors[1:]:
            assert e.reason == errors[0].reason and e.__cause__ is None and e.__suppress_context__


def test_rate_limit_honours_bounded_retry_after_then_recovers(tmp_path):
    hub, clock = Hub(status=429, headers={"Retry-After": "120"}), Clock()
    get = tokens(tmp_path, hub, clock)
    with pytest.raises(ServiceTokenError) as info:
        get.token(HUB, ["hub:read"])
    assert info.value.reason == "hub_rate_limited"
    clock.now += 119
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    assert len(hub.tokens) == 1
    hub.status = 200
    clock.now += 2
    assert get.token(HUB, ["hub:read"]).startswith("JWT2")
    huge, clock = Hub(status=429, headers={"Retry-After": "999999"}), Clock()
    get = tokens(tmp_path, huge, clock)
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    clock.now += 901
    with pytest.raises(ServiceTokenError):
        get.token(HUB, ["hub:read"])
    assert len(huge.tokens) == 2                      # capped at 900 s, not 999999 s


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"access_token":"a b","expires_in":300}',
                                  b'{"access_token":"x","expires_in":301}', b'{"access_token":"x","expires_in":true}',
                                  b'{"access_token":"x"}', b"x" * 20000])
def test_malformed_hub_answer_is_refused(tmp_path, body):
    with pytest.raises(ServiceTokenError) as info:
        tokens(tmp_path, Hub(body=body)).token(HUB, ["hub:read"])
    assert info.value.reason == "invalid_response"


def test_network_error_is_generic(tmp_path):
    def boom(request):
        raise httpx.ConnectError("connect to " + SECRET)
    get = ServiceTokens("https://hub.test", secret_file(tmp_path), transport=httpx.MockTransport(boom))
    with pytest.raises(ServiceTokenError) as info:
        get.token(HUB, ["hub:read"])
    assert info.value.reason == "hub_unavailable" and SECRET not in repr(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_redirect_is_not_followed(tmp_path):
    seen = []

    def redirect(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://evil.test/steal"})
    get = ServiceTokens("https://hub.test", secret_file(tmp_path), transport=httpx.MockTransport(redirect))
    with pytest.raises(ServiceTokenError) as info:
        get.token(HUB, ["hub:read"])
    assert info.value.reason == "hub_unavailable" and seen == ["https://hub.test/api/v1/auth/service-token"]


@pytest.mark.parametrize("content,mode,reason", [
    (None, None, "missing"), ("", 0o600, "invalid"), ("\n", 0o600, "invalid"), ("short", 0o600, "invalid"),
    ("x" * 129, 0o600, "invalid"), ("x" * 40 + " " + "y" * 10, 0o600, "invalid"), (SECRET, 0o644, "insecure"),
    (SECRET, 0o640, "insecure"), ("x" * 300, 0o600, "too_large")])
def test_bad_secret_file_means_no_http_and_no_leak(tmp_path, content, mode, reason):
    def forbidden(request):
        pytest.fail("No HTTP request without a valid secret")
    path = tmp_path / "hub.secret"
    if content is not None:
        path.write_text(content)
        path.chmod(mode)
    get = ServiceTokens("https://hub.test", path, transport=httpx.MockTransport(forbidden))
    with pytest.raises(PrivateFileError) as info:
        get.token(HUB, ["hub:read"])
    assert info.value.reason == reason and SECRET not in str(info.value)


def test_secret_file_must_be_configured():
    with pytest.raises(PrivateFileError):
        ServiceTokens("https://hub.test", None, transport=httpx.MockTransport(Hub())).token(HUB, ["hub:read"])


def test_provider_callable_and_repr_hide_the_secret(tmp_path):
    get = tokens(tmp_path, Hub())
    assert get.provider(HUB, ["hub:membership"])() == "JWT1.rpg-hub.hub:membership"
    assert SECRET not in repr(get) and str(tmp_path) not in repr(get)


# --- wiring: the gateway and the media clients ask the right audience and scopes ----------------------------------

def settings_with(tmp_path, **changes):
    return Settings(tmp_path, False, hub_origin="https://hub.test", codex_origin="https://codex.test",
                    media_origin="https://media.test", **changes)


def token_file(tmp_path, name, value):
    path = tmp_path / name
    path.write_text(value + "\n")
    path.chmod(0o600)
    return path


def test_settings_from_env_reads_secret_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARACTERS_HUB_SECRET_FILE", str(tmp_path / "s"))
    assert Settings.from_env().hub_secret_file == tmp_path / "s"
    monkeypatch.delenv("CHARACTERS_HUB_SECRET_FILE")
    assert Settings.from_env().hub_secret_file is None


def test_gateway_requests_exact_audiences_and_scopes_and_uses_them(tmp_path):
    hub = Hub()
    gateway = AccessGateway(settings_with(tmp_path, hub_secret_file=secret_file(tmp_path)),
                            transport=httpx.MockTransport(hub))
    request_id = str(uuid4())
    assert gateway.check({"sub": "user/alice"}, CAMPAIGN, request_id) == "gm"
    assert gateway.campaign_players(CAMPAIGN, request_id) == {"user/alice"}
    assert gateway.character_engagement(CAMPAIGN, "character/" + str(uuid4()), request_id) is False
    gateway.universe("codex:universe/test", "ed", request_id)
    auth = {r.url.path.rsplit("/", 1)[-1] if "identity" not in r.url.path else "check": r.headers["authorization"]
            for r in hub.reads}
    assert auth["check"] == "Bearer JWT1.rpg-hub.hub:membership"
    assert auth["members"] == "Bearer JWT2.rpg-hub.hub:read"
    assert auth["test"] == "Bearer JWT3.rpg-codex.codex:read"
    assert [asked(r) for r in hub.tokens] == [(HUB, ["hub:membership"]), (HUB, ["hub:read"]), (CODEX, ["codex:read"])]
    gateway.check({"sub": "user/alice"}, CAMPAIGN, request_id)
    assert len(hub.tokens) == 3                       # cached


def test_media_clients_ask_read_or_generate_per_operation(tmp_path):
    hub, calls = Hub(), []
    asset = "media:asset/" + str(uuid4())

    def media(request):
        calls.append((request.url.path, request.headers["authorization"]))
        if request.url.path.endswith("/verify-character-portrait"):
            return httpx.Response(200, json={"asset_ref": asset, "valid": True})
        return httpx.Response(202, json={"id": "job/" + str(uuid4()), "status": "queued", "asset_ids": []})
    settings = settings_with(tmp_path, hub_secret_file=secret_file(tmp_path))
    shared = AccessGateway(settings, transport=httpx.MockTransport(hub)).tokens
    PortraitMedia(settings, transport=httpx.MockTransport(media), tokens=shared).verify(
        asset, "user/alice", None, str(uuid4()))
    jobs = CharacterPortraitMedia(settings, transport=httpx.MockTransport(media), tokens=shared)
    jobs.create("user/alice", None, "a hero", "en", str(uuid4()))
    assert [asked(r) for r in hub.tokens] == [(MEDIA, ["media:read"]), (MEDIA, ["media:generate"])]
    assert calls[0][1] == "Bearer JWT1.rpg-media.media:read"
    assert calls[1][1] == "Bearer JWT2.rpg-media.media:generate"


def test_media_calls_renew_the_media_token_once_per_campaign(tmp_path):
    """YVE-517 : media refuse un jeton sans la campagne ; un jeton media émis avant elle est redemandé une seule fois."""
    hub, auths = Hub(), []
    asset = "media:asset/" + str(uuid4())

    def media(request):
        auths.append(request.headers["authorization"])
        if request.url.path.endswith("/verify-character-portrait"):
            return httpx.Response(200, json={"asset_ref": asset, "valid": True})
        if request.url.path.endswith("/choices"):
            return httpx.Response(200, json={"items": [], "total": 0, "limit": 50, "offset": 0})
        return httpx.Response(202, json={"id": "job/" + str(uuid4()), "status": "queued", "asset_ids": []})
    settings = settings_with(tmp_path, hub_secret_file=secret_file(tmp_path))
    shared = AccessGateway(settings, transport=httpx.MockTransport(hub)).tokens
    jobs = CharacterPortraitMedia(settings, transport=httpx.MockTransport(media), tokens=shared)
    portraits = PortraitMedia(settings, transport=httpx.MockTransport(media), tokens=shared)
    jobs.create("user/alice", None, "a hero", "en", str(uuid4()))          # jeton émis avant la campagne
    for _ in range(3):
        jobs.create("user/alice", CAMPAIGN, "a hero", "en", str(uuid4()))
    assert [asked(r) for r in hub.tokens] == [(MEDIA, ["media:generate"])] * 2
    assert auths[1:] == ["Bearer JWT2.rpg-media.media:generate"] * 3
    portraits.choices("user/alice", CAMPAIGN, str(uuid4()))
    portraits.choices("user/alice", CAMPAIGN, str(uuid4()))
    portraits.verify(asset, "user/alice", CAMPAIGN, str(uuid4()))
    # lecture : le hub simulé n'accorde jamais la campagne, une seule relance puis plus rien
    assert [asked(r) for r in hub.tokens][2:] == [(MEDIA, ["media:read"])] * 2


def test_secret_wins_over_legacy_token_files_and_legacy_works_without_it(tmp_path):
    legacy = token_file(tmp_path, "legacy.token", "LEGACY_TOKEN")
    hub = Hub()
    both = AccessGateway(settings_with(tmp_path, hub_secret_file=secret_file(tmp_path), hub_token_file=legacy,
                                       codex_token_file=legacy), transport=httpx.MockTransport(hub))
    both.check({"sub": "user/alice"}, None, str(uuid4()))
    both.universe("codex:universe/test", "ed", str(uuid4()))
    assert all("LEGACY" not in r.headers["authorization"] for r in hub.reads) and len(hub.tokens) == 2
    hub = Hub()
    old = AccessGateway(settings_with(tmp_path, hub_token_file=legacy, codex_token_file=legacy),
                        transport=httpx.MockTransport(hub))
    old.check({"sub": "user/alice"}, None, str(uuid4()))
    old.universe("codex:universe/test", "ed", str(uuid4()))
    assert hub.tokens == [] and [r.headers["authorization"] for r in hub.reads] == ["Bearer LEGACY_TOKEN"] * 2


def test_unusable_secret_fails_closed_as_dependency_unavailable_even_with_legacy_file(tmp_path, caplog):
    legacy = token_file(tmp_path, "legacy.token", "LEGACY_TOKEN")
    hub = Hub(status=401)
    gateway = AccessGateway(settings_with(tmp_path, hub_secret_file=secret_file(tmp_path), hub_token_file=legacy),
                            transport=httpx.MockTransport(hub))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(DependencyUnavailable) as info:
        gateway.check({"sub": "user/alice"}, None, str(uuid4()))
    assert hub.reads == [] and SECRET not in caplog.text and SECRET not in repr(info.value)
    missing = AccessGateway(settings_with(tmp_path, hub_secret_file=tmp_path / "absent", hub_token_file=legacy),
                            transport=httpx.MockTransport(Hub()))
    with pytest.raises(DependencyUnavailable):
        missing.check({"sub": "user/alice"}, None, str(uuid4()))   # no silent fall back to the legacy file


def test_create_app_shares_one_issuer_through_hub_transport(tmp_path, progression_snapshot):
    from test_api_characters import CatalogTransport
    hub = Hub()
    settings = replace(settings_with(tmp_path / "d", hub_secret_file=secret_file(tmp_path),
                                     jwks_url="https://hub.test/.well-known/jwks.json", issuer="https://hub.test"))
    (tmp_path / "d").mkdir()
    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     hub_transport=httpx.MockTransport(hub))
    assert app.state.media.tokens is not None
    assert app.state.characters.access.tokens is app.state.media.tokens


def _capture_server(handler_body):
    """Tiny real HTTP server on 127.0.0.1 recording every request (method, path, body)."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.command, self.path, self.rfile.read(int(self.headers.get("content-length", 0)))))
            status, payload = handler_body()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, seen


def test_environment_proxies_are_never_used_for_the_secret(tmp_path, monkeypatch):
    """trust_env=False: HTTP(S)_PROXY / ALL_PROXY must not capture the secret-bearing token request."""
    hub, hub_seen = _capture_server(lambda: (200, json.dumps(
        {"access_token": "JWTREAL", "token_type": "Bearer", "expires_in": 300}).encode()))
    proxy, proxy_seen = _capture_server(lambda: (502, b"{}"))
    try:
        proxy_url = "http://127.0.0.1:%d" % proxy.server_address[1]
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, proxy_url)
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "does-not-exist.pem"))
        get = ServiceTokens("http://127.0.0.1:%d" % hub.server_address[1], secret_file(tmp_path))
        assert get.token(HUB, ["hub:read"]) == "JWTREAL"
    finally:
        hub.shutdown()
        proxy.shutdown()
    assert proxy_seen == []                       # the proxy never saw the secret
    assert len(hub_seen) == 1 and hub_seen[0][1] == "/api/v1/auth/service-token"
    assert SECRET.encode() in hub_seen[0][2]      # it reached the hub directly


def test_token_client_is_built_without_trust_env_or_redirects(tmp_path, monkeypatch):
    """Direct lock on the constructed client, whatever the (mock) transport hides."""
    built = []
    real = httpx.Client

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(httpx, "Client", Spy)
    get = ServiceTokens("https://hub.test", secret_file(tmp_path), transport=httpx.MockTransport(Hub()), clock=Clock())
    assert get.token(HUB, ["hub:read"]) == "JWT1.rpg-hub.hub:read"
    assert len(built) == 1
    assert built[0].trust_env is False and built[0].follow_redirects is False


def test_long_proposal_renews_early_and_refuses_short_lifetime(tmp_path):
    hub,clock=Hub(),Clock()
    get=tokens(tmp_path,hub,clock)
    first=get.token('rpg-gm-agents',['gm-agents:run'],min_validity=110)
    clock.now+=170
    renewed=get.token('rpg-gm-agents',['gm-agents:run'],min_validity=110)
    assert first!=renewed and len(hub.tokens)==2
    # Other, short-lived reads retain their normal cache policy.
    assert get.token('rpg-gm-agents',['gm-agents:run'])==renewed
    short=Hub(expires_in=120)
    caller=tokens(tmp_path,short,Clock())
    with pytest.raises(ServiceTokenError):caller.token('rpg-gm-agents',['gm-agents:run'],min_validity=110)


def test_codex_token_issued_before_a_new_campaign_is_renewed(tmp_path):
    """Partie lancée à la volée par le hub (démo en deux clics) : la fiche est créée quelques secondes après la campagne,
    alors que le jeton codex en cache a été émis avant ; le codex ne lit l'univers que pour une campagne du jeton."""
    import base64
    hub, issued = Hub(), []

    def jwt(campaigns):
        payload = base64.urlsafe_b64encode(json.dumps({"campaigns": campaigns}).encode()).rstrip(b"=").decode()
        return "e30." + payload + ".sig"

    def answer(request):
        if request.url.path == "/api/v1/auth/service-token":
            issued.append(request)
            token = jwt({} if len(issued) == 1 else {CAMPAIGN: "gm"})
            return httpx.Response(200, json={"access_token": token, "token_type": "Bearer", "expires_in": 300})
        return hub(request)
    gateway = AccessGateway(settings_with(tmp_path, hub_secret_file=secret_file(tmp_path)),
                            transport=httpx.MockTransport(answer))
    request_id = str(uuid4())
    gateway.universe("codex:universe/test", "ed", request_id)
    gateway.universe("codex:universe/test", "ed", request_id, campaign_ref=CAMPAIGN)
    assert len(issued) == 2 and hub.reads[-1].headers["authorization"] == "Bearer " + jwt({CAMPAIGN: "gm"})
    gateway.universe("codex:universe/test", "ed", request_id, campaign_ref=CAMPAIGN)
    gateway.universe("codex:universe/test", "ed", request_id)
    assert len(issued) == 2                           # le jeton qui porte la campagne reste en cache


def test_forget_without_renews_only_that_audience_and_once_per_campaign(tmp_path):
    """YVE-517 : un jeton sans la campagne n'est redemandé qu'une fois, et seulement pour l'audience qui lit la campagne ;
    les jetons des autres audiences (hub, media) restent en cache même si le hub n'accorde jamais la campagne."""
    hub = Hub()
    caller = tokens(tmp_path, hub)
    for audience, scopes in (("rpg-hub", ["hub:read"]), ("rpg-codex", ["codex:read"]), ("rpg-media", ["media:read"])):
        caller.token(audience, scopes)
    assert len(hub.tokens) == 3
    for _ in range(5):
        caller.forget_without(CAMPAIGN, "rpg-codex")
        caller.token("rpg-hub", ["hub:read"])
        caller.token("rpg-codex", ["codex:read"])
        caller.token("rpg-media", ["media:read"])
    assert [asked(r)[0] for r in hub.tokens] == ["rpg-hub", "rpg-codex", "rpg-media", "rpg-codex"]
    caller.forget_without("campaign/other", "rpg-codex")      # une autre campagne : un nouvel essai, un seul
    caller.token("rpg-codex", ["codex:read"])
    assert len(hub.tokens) == 5
