"""Real Hub issues characters' per-audience tokens from CHARACTERS_HUB_SECRET_FILE (grants registered for real)."""
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'rpg-hub'))
pytest.importorskip('rpg_hub')
pytest.importorskip('argon2')
pytest.importorskip('alembic')

from rpg_hub.api.app import create_app as create_hub
from rpg_hub.config import Settings as HubSettings
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway, DependencyUnavailable
from rpg_characters.core.media import PortraitMedia
from rpg_characters.core.media_jobs import CharacterPortraitMedia

ORIGIN = 'https://hub.test'
GRANTS = {'rpg-hub': ['hub:membership', 'hub:read'], 'rpg-codex': ['codex:read'],
          'rpg-media': ['media:read', 'media:generate']}


def claims(authorization):
    return jwt.decode(authorization.removeprefix('Bearer '), options={'verify_signature': False})


def world(tmp_path, grants):
    password = 'A-private-long-password'
    hub = create_hub(HubSettings(tmp_path / 'hub', 'sqlite:///' + str(tmp_path / 'hub.sqlite'), origin=ORIGIN))
    accounts, issuer = hub.state.accounts, hub.state.issuer
    admin = accounts.bootstrap('admin', password)
    alice = accounts.register('alice', password, accounts.invite(admin.id))
    issuer.rotate()
    _, cookie = accounts.login('admin', password, 'integration')
    gm = {'sub': admin.id, 'token_use': 'user', 'scope': ['hub:read', 'hub:write'], 'campaigns': {}}
    campaign = hub.state.campaigns.create(gm, {'en': 'Tokens'}, 'codex:universe/test', 'dnd5e-srd-5.2.1', 'human')
    hub.state.campaigns.accept({**gm, 'sub': alice.id}, hub.state.campaigns.invite(gm, campaign.id))
    secret = issuer.register_service(admin.id, cookie, 'characters', grants, {campaign.id: 'gm'}, True)
    secret_file = tmp_path / 'characters-hub.secret'
    secret_file.write_text(secret + '\n')
    secret_file.chmod(0o600)
    return hub, campaign, alice, secret, secret_file


def test_real_hub_issues_exact_audiences_and_scopes_and_accepts_them(tmp_path):
    hub, campaign, alice, secret, secret_file = world(tmp_path, GRANTS)
    settings = Settings(tmp_path / 'c', issuer=ORIGIN, hub_origin=ORIGIN, codex_origin='https://codex.test',
                        media_origin='https://media.test', hub_secret_file=secret_file)
    seen = {}
    asset = 'media:asset/' + str(uuid4())
    with TestClient(hub, base_url=ORIGIN) as hub_client:
        def other(request):
            seen[request.url.host + request.url.path] = request.headers['authorization']
            if request.url.host == 'codex.test':
                return httpx.Response(200, json={'id': 'universe/test', 'edition_id': 'dnd5e-srd-5.2.1'})
            if request.url.path.endswith('/verify-character-portrait'):
                return httpx.Response(200, json={'asset_ref': asset, 'valid': True})
            return httpx.Response(202, json={'id': 'job/' + str(uuid4()), 'status': 'queued', 'asset_ids': []})

        def wire(request):
            if request.url.host != 'hub.test':
                return other(request)
            if request.url.path != '/api/v1/auth/service-token':
                seen[request.url.host + request.url.path] = request.headers['authorization']
            response = hub_client.request(request.method, str(request.url), content=request.content,
                                          headers=dict(request.headers), follow_redirects=False)
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        transport = httpx.MockTransport(wire)
        gateway = AccessGateway(settings, transport=transport)
        rid = str(uuid4())
        assert gateway.check({'sub': alice.id}, None, rid) == 'active'
        assert gateway.check({'sub': alice.id}, campaign.id, rid) == 'player'
        assert gateway.campaign_players(campaign.id, rid) == {alice.id}
        assert gateway.character_engagement(campaign.id, 'character/' + str(uuid4()), rid) is False
        gateway.universe('codex:universe/test', 'dnd5e-srd-5.2.1', rid)
        PortraitMedia(settings, transport=transport, tokens=gateway.tokens).verify(asset, alice.id, campaign.id, rid)
        jobs = CharacterPortraitMedia(settings, transport=transport, tokens=gateway.tokens)
        jobs.create(alice.id, campaign.id, 'a hero', 'en', rid)
    tokens = {key: claims(value) for key, value in seen.items()}
    codex = tokens['codex.test/api/v1/universes/test']
    assert (codex['aud'], codex['scope'], codex['sub'], codex['token_use']) == (
        'rpg-codex', ['codex:read'], 'service/characters', 'service')
    verify = tokens['media.test/api/v1/assets/' + asset.split('/')[-1] + '/verify-character-portrait']
    assert (verify['aud'], verify['scope']) == ('rpg-media', ['media:read'])
    create = tokens['media.test/api/v1/character-portraits/jobs']
    assert (create['aud'], create['scope']) == ('rpg-media', ['media:generate'])
    check, members = tokens['hub.test/api/v1/identity/check'], tokens['hub.test/api/v1/campaigns/%s/members' % campaign.id.split('/')[-1]]
    assert (check['aud'], check['scope']) == ('rpg-hub', ['hub:membership'])
    assert (members['aud'], members['scope']) == ('rpg-hub', ['hub:read'])


def test_real_hub_refuses_missing_grant_and_wrong_secret_fail_closed(tmp_path):
    hub, campaign, alice, secret, secret_file = world(tmp_path, {k: v for k, v in GRANTS.items() if k != 'rpg-media'})
    settings = Settings(tmp_path / 'c', issuer=ORIGIN, hub_origin=ORIGIN, media_origin='https://media.test',
                        hub_secret_file=secret_file)
    with TestClient(hub, base_url=ORIGIN) as hub_client:
        def wire(request):
            if request.url.host != 'hub.test':
                pytest.fail('media must not be reached without a media token')
            response = hub_client.request(request.method, str(request.url), content=request.content,
                                          headers=dict(request.headers), follow_redirects=False)
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        transport = httpx.MockTransport(wire)
        gateway = AccessGateway(settings, transport=transport)
        rid = str(uuid4())
        assert gateway.check({'sub': alice.id}, campaign.id, rid) == 'player'   # hub grants still work
        with pytest.raises(DependencyUnavailable):
            PortraitMedia(settings, transport=transport, tokens=gateway.tokens).verify(
                'media:asset/' + str(uuid4()), alice.id, None, rid)
        wrong = tmp_path / 'wrong.secret'
        wrong.write_text('W' * 48 + '\n')
        wrong.chmod(0o600)
        bad = AccessGateway(Settings(tmp_path / 'c', issuer=ORIGIN, hub_origin=ORIGIN, hub_secret_file=wrong),
                            transport=transport)
        with pytest.raises(DependencyUnavailable):
            bad.check({'sub': alice.id}, None, rid)
