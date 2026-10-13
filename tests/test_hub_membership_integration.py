"""Workspace integration with real hub JWKS, current account and membership."""
from dataclasses import replace
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'rpg-hub'))
pytest.importorskip('rpg_hub')
pytest.importorskip('argon2')
pytest.importorskip('alembic')
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings
from rpg_hub.core.accounts import User
from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway
from test_api_characters import CatalogTransport
from test_creation_complete import valid_choices


def test_real_hub_account_exclusion_and_service_revocation(tmp_path, progression_snapshot):
    origin = 'https://hub.test'
    password = 'A-private-long-password'
    hub = hub_app(HubSettings(tmp_path / 'hub', 'sqlite:///' + str(tmp_path / 'hub.sqlite'), origin=origin))
    admin = hub.state.accounts.bootstrap('admin', password)
    alice = hub.state.accounts.register('alice', password, hub.state.accounts.invite(admin.id))
    issuer = hub.state.issuer
    issuer.rotate()
    _, cookie = hub.state.accounts.login('admin', password, 'integration')
    _, alice_cookie = hub.state.accounts.login('alice', password, 'integration')
    gm = {'sub': admin.id, 'token_use': 'user', 'scope': ['hub:read', 'hub:write'], 'campaigns': {}}
    player = {**gm, 'sub': alice.id}
    campaign = hub.state.campaigns.create(gm, {'en': 'Integration'}, 'codex:universe/test', 'dnd5e-srd-5.2.1', 'human')
    hub.state.campaigns.accept(player, hub.state.campaigns.invite(gm, campaign.id))
    secret = issuer.register_service(admin.id, cookie, 'characters', {'rpg-hub': ['hub:membership']}, {campaign.id: 'gm'}, True)
    membership_token = issuer.service_token('characters', secret, 'rpg-hub', ['hub:membership'])['access_token']
    token_file = tmp_path / 'membership-token'
    token_file.write_text(membership_token)
    token_file.chmod(0o600)
    settings = Settings(data_dir=tmp_path / 'characters', issuer=origin,
                        jwks_url=origin + '/.well-known/jwks.json', hub_origin=origin, hub_token_file=token_file)
    with TestClient(hub, base_url=origin) as hub_client:
        def wire(request):
            assert request.url.host == 'hub.test'
            response = hub_client.request(request.method, str(request.url), content=request.content,
                                           headers=dict(request.headers), follow_redirects=False)
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        transport = httpx.MockTransport(wire)
        gateway = AccessGateway(settings, transport=transport)
        principal = {'sub': alice.id}
        assert gateway.check(principal, campaign.id, str(uuid4())) == 'player'
        hub.state.campaigns.remove(gm, campaign.id, alice.id)
        assert gateway.check(principal, campaign.id, str(uuid4())) is None
        assert gateway.check(principal, None, str(uuid4())) == 'active'
        # Universe fake is explicit: codex has no reviewed universe endpoint yet.
        gateway.universe = lambda *args: None
        app = create_app(settings, identity_transport=transport, rules_transport=CatalogTransport(progression_snapshot), access_gateway=gateway)
        token = issuer.user_token(alice_cookie, 'rpg-characters')['access_token']
        headers = {'Authorization': 'Bearer ' + token}
        value = {'name': 'Integration', 'universe_ref': 'codex:universe/test', 'expected_version': 0,
                 'operation_id': str(uuid4()), 'choices': valid_choices(progression_snapshot)}
        with TestClient(app) as client:
            accepted = client.post('/api/v1/characters', headers=headers, json=value)
            assert accepted.status_code == 201, accepted.text
            from rpg_characters.core.character import Character
            from rpg_characters.core.state_history import StateEvent
            from sqlmodel import select
            character_id = accepted.json()['id']
            path = '/api/v1/characters/' + character_id.split('/')[-1]
            initialized = client.post(path + '/state', headers=headers, json={
                'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
            assert initialized.status_code == 200, initialized.text
            with Session(app.state.characters.engine) as session:
                row = session.get(Character, character_id)
                row.campaign_ref = campaign.id
                session.add(row)
                session.commit()
            # Alice is excluded, even though she owns this character.
            assert client.post(path + '/state', headers=headers, json={
                'kind': 'damage', 'amount': 1, 'expected_version': 2,
                'operation_id': str(uuid4())}).status_code == 404
            gm_headers = {'Authorization': 'Bearer ' + issuer.user_token(cookie, 'rpg-characters')['access_token']}
            gm_request = {'kind': 'damage', 'amount': 1, 'expected_version': 2, 'operation_id': str(uuid4())}
            gm_result = client.post(path + '/state', headers=gm_headers, json=gm_request)
            assert gm_result.status_code == 200, gm_result.text
            table_secret = issuer.register_service(admin.id, cookie, 'table',
                {'rpg-characters': ['characters:read', 'characters:state']}, {campaign.id: 'gm'})
            table_token = issuer.service_token('table', table_secret, 'rpg-characters', ['characters:read', 'characters:state'])['access_token']
            table_headers = {'Authorization': 'Bearer ' + table_token}
            table_request = {'kind': 'damage', 'amount': 1, 'expected_version': 3, 'operation_id': str(uuid4())}
            table_result = client.post(path + '/state', headers=table_headers, json=table_request)
            assert table_result.status_code == 200, table_result.text
            assert client.post(path + '/state', headers=table_headers, json=table_request).json() == table_result.json()
            with Session(app.state.characters.engine) as session:
                sources = [(event.actor_sub, event.actor_source) for event in session.exec(
                    select(StateEvent).where(StateEvent.character_id == character_id).order_by(StateEvent.version))]
            assert sources == [(alice.id, 'player'), (admin.id, 'human_gm'), ('service/table', 'agent')]
            issuer.revoke_service(admin.id, cookie, 'table')
            assert client.post(path + '/state', headers=table_headers, json=table_request).status_code == 403
            with Session(hub.state.accounts.engine) as session:
                user = session.get(User, admin.id)
                user.active = False
                session.add(user)
                session.commit()
            assert client.post(path + '/state', headers=gm_headers, json=gm_request).status_code == 403
            with Session(hub.state.accounts.engine) as session:
                user = session.get(User, admin.id)
                user.active = True
                session.add(user)
                session.commit()
            with Session(hub.state.accounts.engine) as session:
                user = session.get(User, alice.id)
                user.active = False
                session.add(user)
                session.commit()
            assert client.post('/api/v1/characters', headers=headers, json=value).status_code == 403
            with Session(hub.state.accounts.engine) as session:
                user = session.get(User, alice.id)
                user.active = True
                session.add(user)
                session.commit()
            issuer.revoke_service(admin.id, cookie, 'characters')
            assert client.post('/api/v1/characters', headers=headers, json=value).status_code == 503
