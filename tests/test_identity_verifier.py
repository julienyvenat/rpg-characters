"""Identity verification over rpg-kit: JWKS cache contract, private token files, hub failures."""
from dataclasses import replace
import json
import os
from time import time
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from rpg_kit.identity import InvalidIdentity

from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway, DependencyUnavailable
from rpg_characters.core.auth import IdentityVerifier
from test_skeleton import EDITION, identity

JWKS_URL = 'https://hub.test/.well-known/jwks.json'


@pytest.fixture
def remote():
    """Verifier on a mocked HTTPS JWKS source with a simulated clock."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid='test-key', use='sig', alg='RS256')
    state = {'calls': 0, 'up': True, 'now': 1000.0}

    def jwks(request):
        assert str(request.url) == JWKS_URL
        state['calls'] += 1
        return httpx.Response(200, json={'keys': [jwk]}) if state['up'] else httpx.Response(503)

    verifier = IdentityVerifier(Settings(issuer='https://hub.test', jwks_url=JWKS_URL),
                                transport=httpx.MockTransport(jwks), clock=lambda: state['now'])

    def token(kid='test-key', **changes):
        now = int(time())
        claims = {'iss': 'https://hub.test', 'aud': 'rpg-characters', 'sub': 'user/alice', 'iat': now,
                  'nbf': now, 'exp': now + 60, 'jti': str(uuid4()), 'token_use': 'user', 'roles': ['user'],
                  'campaigns': {}, 'scope': ['characters:read']}
        claims.update(changes)
        return jwt.encode(claims, key, algorithm='RS256', headers={'kid': kid, 'typ': 'at+jwt'})
    return verifier, token, state


def test_unknown_kid_triggers_a_single_bounded_download(remote):
    verifier, token, state = remote
    assert verifier.verify(token())['sub'] == 'user/alice' and state['calls'] == 1
    assert verifier.verify(token())['sub'] == 'user/alice' and state['calls'] == 1  # cached
    state['now'] += 31
    for _ in range(3):
        with pytest.raises(InvalidIdentity):
            verifier.verify(token(kid='rotated-key'))
    assert state['calls'] == 2  # one refresh, then at most one download per 30 s


def test_expired_wrong_audience_or_bad_signature_never_download(remote):
    verifier, token, state = remote
    verifier.verify(token())
    state['now'] += 31  # the 30 s interval would allow a download
    for bad in (token(exp=int(time()) - 1), token(aud='rpg-media'), token()[:-4] + 'AAAA',
                token(iss='https://other.test'), 'not-a-jwt'):
        with pytest.raises(InvalidIdentity):
            verifier.verify(bad)
    assert state['calls'] == 1


def test_expired_keys_with_source_down_are_refused(remote):
    verifier, token, state = remote
    verifier.verify(token())
    state['up'] = False
    state['now'] += 299
    assert verifier.verify(token())['sub'] == 'user/alice' and state['calls'] == 1
    state['now'] += 1  # strict 300 s TTL: no stale keys while the source is down
    with pytest.raises(InvalidIdentity):
        verifier.verify(token())
    assert state['calls'] == 2
    state['up'] = True
    with pytest.raises(InvalidIdentity):
        verifier.verify(token())  # still within the 30 s download interval
    state['now'] += 30
    assert verifier.verify(token())['sub'] == 'user/alice' and state['calls'] == 3


def test_jwks_source_configuration_fails_closed(tmp_path):
    for url in ('http://hub.test/.well-known/jwks.json', 'https://user:pass@hub.test/jwks', 'https://hub.test/j#x'):
        with pytest.raises(ValueError, match='Invalid JWKS URL'):
            IdentityVerifier(Settings(jwks_url=url))
    with pytest.raises(ValueError, match='File JWKS requires development mode'):
        IdentityVerifier(replace(Settings(), jwks_file=tmp_path / 'jwks.json'))


def private_files(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    good = private / 'token'
    good.write_text('private-hub-credential\n')
    good.chmod(0o600)
    public = private / 'public'
    public.write_text('private-hub-credential')
    public.chmod(0o644)
    link = private / 'link'
    link.symlink_to(good)
    fifo = private / 'fifo'
    os.mkfifo(fifo, 0o600)
    return good, {'644': public, 'symlink': link, 'fifo': fifo, 'missing': private / 'absent', 'unset': None}


def test_token_files_are_read_strictly_before_any_call(identity, tmp_path):
    settings, _ = identity
    good, bad = private_files(tmp_path)
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == '/api/v1/identity/check':
            assert request.headers['Authorization'] == 'Bearer private-hub-credential'
            return httpx.Response(200, json={'subject': 'user/alice', 'campaign_ref': '', 'active': True, 'role': None})
        assert request.headers['Authorization'] == 'Bearer private-hub-credential'
        return httpx.Response(200, json={'data': {'id': 'universe/demo', 'edition_id': EDITION}})
    principal = {'sub': 'user/alice'}
    for name, path in bad.items():
        gateway = AccessGateway(replace(settings, hub_token_file=path, codex_token_file=path),
                                transport=httpx.MockTransport(handler))
        with pytest.raises(DependencyUnavailable):
            gateway.check(principal, None, str(uuid4()))  # a FIFO must not block
        with pytest.raises(DependencyUnavailable):
            gateway.universe('codex:universe/demo', EDITION, str(uuid4()))
    assert requests == []
    gateway = AccessGateway(replace(settings, hub_token_file=good, codex_token_file=good),
                            transport=httpx.MockTransport(handler))
    assert gateway.check(principal, None, str(uuid4())) == 'active'
    gateway.universe('codex:universe/demo', EDITION, str(uuid4()))
    assert len(requests) == 2


@pytest.mark.parametrize('status', [401, 403, 500])
def test_hub_refusal_is_service_unavailable(identity, tmp_path, status):
    settings, token = identity
    good, _ = private_files(tmp_path)
    gateway = AccessGateway(replace(settings, hub_token_file=good),
                            transport=httpx.MockTransport(lambda request: httpx.Response(status)))
    with pytest.raises(DependencyUnavailable):
        gateway.check({'sub': 'user/alice'}, 'campaign/demo', str(uuid4()))


def test_hub_answer_is_validated_strictly(identity, tmp_path):
    settings, _ = identity
    good, _ = private_files(tmp_path)
    answers = []

    def handler(request):
        assert request.url.params['campaign_ref'] == 'campaign/demo'
        return httpx.Response(200, json=answers[-1])
    gateway = AccessGateway(replace(settings, hub_token_file=good), transport=httpx.MockTransport(handler))
    base = {'subject': 'user/alice', 'campaign_ref': 'campaign/demo', 'active': True, 'role': 'gm'}
    answers.append(base)
    assert gateway.check({'sub': 'user/alice'}, 'campaign/demo', str(uuid4())) == 'gm'
    answers.append({**base, 'active': False, 'role': None})
    assert gateway.check({'sub': 'user/alice'}, 'campaign/demo', str(uuid4())) is None
    for broken in ({**base, 'subject': 'user/bob'}, {**base, 'campaign_ref': ''}, {**base, 'active': 1},
                   {**base, 'role': 'admin'}, {**base, 'role': None}, {**base, 'active': False}, []):
        answers.append(broken)
        with pytest.raises(DependencyUnavailable):
            gateway.check({'sub': 'user/alice'}, 'campaign/demo', str(uuid4()))
