import json
from time import time
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.rules import CachedRules, McpTransport, RestTransport, RulesClient, RulesError

EDITION = 'dnd5e-srd-5.2.1'


def payload(lang='en', edition=EDITION):
    return {'data': {'id': 'spell/fireball', 'edition_id': edition, 'name': 'Fireball'},
            'lang': lang, 'license': 'CC BY 4.0', 'attribution': 'SRD fixture attribution'}


@pytest.fixture
def identity(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid='test-key', alg='RS256', use='sig')
    path = tmp_path / 'jwks-public.json'
    path.write_text(json.dumps({'keys': [jwk]}))
    settings = Settings(tmp_path, True, 'urn:rpg:dev:local', path)

    def token(**changes):
        now = int(time())
        claims = {'iss': settings.issuer, 'aud': 'rpg-characters', 'sub': 'user/alice',
                  'iat': now, 'nbf': now, 'exp': now+300, 'jti': str(uuid4()), 'roles': ['user'],
                  'campaigns': {}, 'scope': ['characters:read'], 'token_use': 'user'}
        claims.update(changes)
        return jwt.encode(claims, key, algorithm='RS256', headers={'typ': 'at+jwt', 'kid': 'test-key'})
    return settings, token


class Fake:
    def __init__(self):
        self.calls = []

    def fetch(self, edition, lang, kind, typ, slug, request_id):
        self.calls.append((edition, lang, kind, request_id))
        result = payload(lang, edition)
        if kind == 'types':
            result['data'] = [{'edition_id': edition, 'key': 'spell'}]
        return result


def test_health_auth_and_correlation(identity):
    settings, token = identity
    fake = Fake()
    app = create_app(settings, rules_transport=fake)
    path = f'/api/v1/reference/editions/{EDITION}/entities/spell/fireball'
    with TestClient(app) as client:
        health = client.get('/healthz').json()
        assert {key: health[key] for key in ('status', 'service')} == {'status': 'ok', 'service': 'rpg-characters'}
        assert health['dependencies']['database']['status'] == 'ok'
        assert not fake.calls
        assert client.get(path).status_code == 401
        assert client.get(path, headers={'Authorization': 'Bearer '+token(scope=[])}).status_code == 403
        for changes in [{'aud': 'rpg-media', 'scope': ['media:read']}, {'exp': int(time())-1},
                        {'token_use': 'service', 'sub': 'service/media'}, {'scope': ['media:read']}]:
            response = client.get(path, headers={'Authorization': 'Bearer '+token(**changes)})
            assert response.status_code == 401
            assert response.headers['WWW-Authenticate'] == 'Bearer'
        rid = str(uuid4())
        response = client.get(path, headers={'Authorization': 'Bearer '+token(), 'X-Request-ID': rid})
        assert response.json() == payload()
        assert fake.calls[0][3] == rid
        assert response.headers['X-Request-ID'] == rid
        assert response.headers['Cache-Control'] == 'no-store'
        assert client.get(path+'?lang=de', headers={'Authorization': 'Bearer '+token()}).status_code == 422
        schema = client.get('/api/openapi.json').json()
        assert schema['paths'][path.replace(EDITION, '{edition}').replace('spell/fireball', '{typ}/{slug}')]['get']['security'] == [{'HTTPBearer': []}]


def test_cache_edition_language_integrity_and_expiry(tmp_path):
    fake = Fake()
    client = RulesClient(Settings(tmp_path), fake)
    try:
        assert client.get(EDITION, typ='spell', slug='fireball') == payload()
        client.get(EDITION, typ='spell', slug='fireball')
        assert len(fake.calls) == 1
        client.get(EDITION, 'fr', typ='spell', slug='fireball')
        client.get('another-edition', typ='spell', slug='fireball')
        assert len(fake.calls) == 3
        with Session(client.engine) as session:
            record = session.exec(select(CachedRules).where(CachedRules.lang == 'en', CachedRules.edition_id == EDITION)).one()
            record.payload = '{}'
            session.add(record)
            session.commit()
        client.get(EDITION, typ='spell', slug='fireball')
        assert len(fake.calls) == 4
        with Session(client.engine) as session:
            record = session.exec(select(CachedRules).where(CachedRules.lang == 'en', CachedRules.edition_id == EDITION)).one()
            record.expires = 0
            session.add(record)
            session.commit()
        def unavailable(*args):
            raise RulesError()
        fake.fetch = unavailable
        with pytest.raises(RulesError):
            client.get(EDITION, typ='spell', slug='fireball')
    finally:
        client.close()


@pytest.mark.parametrize('change', [{'lang': 'fr'}, {'license': ''}, {'attribution': ''},
                                    {'data': {'id': 'spell/other', 'edition_id': EDITION}},
                                    {'data': {'id': 'spell/fireball', 'edition_id': 'wrong'}}])
def test_rejects_invalid_upstream(tmp_path, change):
    class Bad(Fake):
        def fetch(self, *args):
            return payload() | change
    client = RulesClient(Settings(tmp_path), Bad())
    try:
        with pytest.raises(RulesError):
            client.get(EDITION, typ='spell', slug='fireball')
        with Session(client.engine) as session:
            assert not session.exec(select(CachedRules)).all()
    finally:
        client.close()


def test_rest_limits_paths_and_safe_errors(tmp_path):
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=payload())
    settings = Settings(tmp_path)
    client = RulesClient(settings, RestTransport(settings, httpx.MockTransport(handler)))
    try:
        client.get(EDITION, typ='spell', slug='fireball')
        assert seen[0].url.path == f'/api/v1/editions/{EDITION}/entities/spell/fireball'
        assert seen[0].url.params['lang'] == 'en'
        for edition in ['../secrets', 'https://evil.example', 'other?lang=fr']:
            with pytest.raises(ValueError):
                client.get(edition)
        assert len(seen) == 1
        for response in [httpx.Response(302, headers={'Location': 'https://evil.example/secret'}),
                         httpx.Response(200, content=b'x'*262145),
                         httpx.Response(500, text='SECRET'), httpx.Response(200, content=b'{')]:
            transport = RestTransport(settings, httpx.MockTransport(lambda request: response))
            with pytest.raises(RulesError) as exc:
                transport.fetch(EDITION, 'en', 'entity', 'spell', 'fireball', str(uuid4()))
            assert 'SECRET' not in str(exc.value)
    finally:
        client.close()


def test_safe_errors_and_logs(identity, capsys):
    settings, token = identity
    class Bad(Fake):
        def fetch(self, *args):
            raise RulesError()
    with TestClient(create_app(settings, rules_transport=Bad())) as client:
        path = f'/api/v1/reference/editions/{EDITION}/entities/spell/fireball'
        response = client.get(path, headers={'Authorization': 'Bearer '+token()})
        assert response.status_code == 503
        assert response.json()['error']['code'] == 'service_unavailable'
        assert response.json()['request_id'] == response.headers['X-Request-ID']
        assert client.get('/PRIVATE_SECRET_SENTINEL').status_code == 404
    lines = capsys.readouterr().err.splitlines()
    assert lines and 'PRIVATE_SECRET_SENTINEL' not in '\n'.join(lines)
    for line in lines:
        event = json.loads(line)
        assert event['timestamp'].endswith('Z') and event['service'] == 'rpg-characters'


def test_configuration_and_mcp_selection(tmp_path, monkeypatch):
    for changes in [{'rules_origin': 'http://public.example'}, {'rules_origin': 'https://u:p@rules.example'},
                    {'issuer': 'urn:rpg:dev:local'}, {'jwks_file': tmp_path/'key'},
                    {'rules_transport': 'bad'}, {'cache_ttl': -1}]:
        with pytest.raises(ValueError):
            Settings(tmp_path, **changes)
    settings = Settings(tmp_path, development=True, rules_origin='http://127.0.0.1:8765', rules_transport='mcp')
    client = RulesClient(settings)
    assert isinstance(client.transport.inner, McpTransport)  # the autouse fixture wraps the transport
    client.close()
    monkeypatch.setenv('CHARACTERS_DEVELOPMENT', 'yes')
    with pytest.raises(ValueError):
        Settings.from_env()
