"""Real Hub tokens, roster and revocation govern character ability removal."""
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

from rpg_hub.api.app import create_app as create_hub
from rpg_hub.config import Settings as HubSettings
from rpg_characters.api.app import create_app as create_characters
from rpg_characters.config import Settings as CharacterSettings
from rpg_characters.core.access import AccessGateway
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, create


def test_real_hub_grant_scope_owner_consent_and_revocation(tmp_path, game_snapshot):
    origin = 'https://hub.test'
    password = 'A-private-long-password'
    hub = create_hub(HubSettings(tmp_path / 'hub', 'sqlite:///' + str(tmp_path / 'hub.sqlite'), origin=origin))
    accounts, issuer = hub.state.accounts, hub.state.issuer
    gm_user = accounts.bootstrap('admin', password)
    owner_user = accounts.register('alice', password, accounts.invite(gm_user.id))
    other_user = accounts.register('bob', password, accounts.invite(gm_user.id))
    issuer.rotate()
    _, gm_cookie = accounts.login('admin', password, 'integration')
    _, owner_cookie = accounts.login('alice', password, 'integration')
    gm_hub = {'sub': gm_user.id, 'token_use': 'user', 'scope': ['hub:read', 'hub:write'], 'campaigns': {}}
    campaign = hub.state.campaigns.create(gm_hub, {'en': 'Abilities'},
        'codex:universe/test', 'dnd5e-srd-5.2.1', 'human')
    for user in (owner_user, other_user):
        hub.state.campaigns.accept({**gm_hub, 'sub': user.id},
                                   hub.state.campaigns.invite(gm_hub, campaign.id))

    secret = issuer.register_service(gm_user.id, gm_cookie, 'characters',
        {'rpg-hub': ['hub:membership', 'hub:read']}, {campaign.id: 'gm'}, True)
    token_file = tmp_path / 'characters-hub.token'
    token_file.write_text(issuer.service_token('characters', secret, 'rpg-hub',
                                               ['hub:membership', 'hub:read'])['access_token'])
    token_file.chmod(0o600)
    settings = CharacterSettings(data_dir=tmp_path / 'characters', issuer=origin,
        jwks_url=origin + '/.well-known/jwks.json', hub_origin=origin,
        hub_token_file=token_file, mechanics_version=game_snapshot['data']['version'])
    with TestClient(hub, base_url=origin) as hub_client:
        def wire(request):
            response = hub_client.request(request.method, str(request.url), content=request.content,
                                          headers=dict(request.headers), follow_redirects=False)
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)

        transport = httpx.MockTransport(wire)
        access = AccessGateway(settings, transport=transport)
        with TestClient(create_characters(settings, identity_transport=transport,
                                         rules_transport=CatalogTransport(game_snapshot),
                                         access_gateway=access)) as characters:
            owner_token = issuer.user_token(owner_cookie, 'rpg-characters')['access_token']
            gm_token = issuer.user_token(gm_cookie, 'rpg-characters')['access_token']
            owner = {'Authorization': 'Bearer ' + owner_token}
            gm = {'Authorization': 'Bearer ' + gm_token}
            created, _ = create(characters, lambda **_: owner_token, game_snapshot)
            ident = created['id']
            path = '/api/v1/characters/' + ident.split('/')[-1]
            initialized = characters.post(path + '/state', headers=owner, json={
                'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
            assert initialized.status_code == 200, initialized.text
            with Session(characters.app.state.characters.engine) as session:
                row = session.get(Character, ident)
                row.campaign_ref = campaign.id
                session.add(row)
                session.commit()
            ref = 'rules:feat/alert'
            grant = {'kind': 'grant_ability', 'ref': ref, 'reason': 'Quest reward',
                     'expected_version': 2, 'operation_id': str(uuid4())}
            assert characters.post(path + '/abilities/operations', headers=owner,
                                   json=grant).status_code in (403, 404)
            granted = characters.post(path + '/abilities/operations', headers=gm, json=grant)
            assert granted.status_code == 200, granted.text
            removal = {'kind': 'remove_ability', 'ref': ref, 'reason': 'Story change',
                       'expected_version': 3, 'operation_id': str(uuid4())}
            assert characters.post(path + '/abilities/operations', headers=gm,
                                   json=removal).status_code == 403
            approval = {key: removal[key] for key in ('ref', 'expected_version', 'operation_id')}
            assert characters.post(path + '/abilities/removal-approvals', headers=owner,
                                   json=approval).status_code == 200
            removed = characters.post(path + '/abilities/operations', headers=gm, json=removal)
            assert removed.status_code == 200, removed.text
            assert removed.json()['state']['abilities'] == []
            hub.state.campaigns.remove(gm_hub, campaign.id, owner_user.id)
            assert characters.post(path + '/abilities/operations', headers=gm,
                                   json=removal).status_code in (403, 404)
    accounts.close()
