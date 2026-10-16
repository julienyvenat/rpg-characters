"""Real hub issuer/membership and real rules HTTP catalogue, no combat-field seed.

Only universe existence is an explicit seam: this task verifies hub+rules, not
codex. Campaign association uses the existing administrative repository seam
because characters has no assignment mutation endpoint.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'rpg-hub'))
pytest.importorskip('rpg_hub')
pytest.importorskip('argon2')
pytest.importorskip('alembic')
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings
from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway
from rpg_characters.core.character import Character
from test_combat import choices
from test_mcp_server import tool, payload


def test_real_hub_and_real_rules_combat_snapshot(tmp_path):
    repo = ROOT / 'rpg-rules'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    rules_origin = f'http://127.0.0.1:{port}'
    script = ('from pathlib import Path; import uvicorn; from rpg_rules.api.app import create_app; '
              f'app=create_app(Path({str(repo / "data")!r}),Path({str(tmp_path / "rules.sqlite")!r})); '
              f'uvicorn.run(app,host="127.0.0.1",port={port},log_level="error")')
    with (tmp_path / 'rules.log').open('w') as log:
        process = subprocess.Popen([str(repo / '.venv/bin/python'), '-c', script], cwd=repo,
                                   stdout=log, stderr=log, env=dict(os.environ))
        try:
            deadline = monotonic() + 45
            while monotonic() < deadline:
                try:
                    if httpx.get(rules_origin + '/healthz', timeout=1, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                assert process.poll() is None, (tmp_path / 'rules.log').read_text()[-1500:]
                sleep(.1)
            else:
                pytest.fail('Real rules did not become ready')
            _exercise(tmp_path, rules_origin)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _exercise(tmp_path, rules_origin):
    origin = 'https://hub.test'
    password = 'A-private-long-password'
    hub = hub_app(HubSettings(tmp_path / 'hub', 'sqlite:///' + str(tmp_path / 'hub.sqlite'), origin=origin))
    admin = hub.state.accounts.bootstrap('admin', password)
    alice = hub.state.accounts.register('alice', password, hub.state.accounts.invite(admin.id))
    issuer = hub.state.issuer
    issuer.rotate()
    _, cookie = hub.state.accounts.login('admin', password, 'combat13')
    _, alice_cookie = hub.state.accounts.login('alice', password, 'combat13')
    gm = {'sub': admin.id, 'token_use': 'user', 'scope': ['hub:read', 'hub:write'], 'campaigns': {}}
    player = {**gm, 'sub': alice.id}
    campaign = hub.state.campaigns.create(gm, {'en': 'Combat snapshot'}, 'codex:universe/test', 'dnd5e-srd-5.2.1', 'human')
    hub.state.campaigns.accept(player, hub.state.campaigns.invite(gm, campaign.id))
    secret = issuer.register_service(admin.id, cookie, 'characters', {'rpg-hub': ['hub:membership']}, {campaign.id: 'gm'}, True)
    token_file = tmp_path / 'membership-token'
    token_file.write_text(issuer.service_token('characters', secret, 'rpg-hub', ['hub:membership'])['access_token'])
    token_file.chmod(0o600)
    settings = Settings(data_dir=tmp_path / 'characters', development=True, issuer=origin,
                        jwks_url=origin + '/.well-known/jwks.json', hub_origin=origin,
                        hub_token_file=token_file, rules_origin=rules_origin)
    with TestClient(hub, base_url=origin) as hub_client:
        def wire(request):
            assert request.url.host == 'hub.test'
            response = hub_client.request(request.method, str(request.url), content=request.content, headers=dict(request.headers))
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        transport = httpx.MockTransport(wire)
        access = AccessGateway(settings, transport=transport)
        access.universe = lambda *args: None  # Deliberate codex seam, not a mechanics seam.
        snapshot = httpx.get(rules_origin + '/api/v1/editions/dnd5e-srd-5.2.1/character-mechanics',
                             params={'version': '1.2.0'}, timeout=10, trust_env=False).json()
        app = create_app(settings, identity_transport=transport, access_gateway=access)
        token = issuer.user_token(alice_cookie, 'rpg-characters')['access_token']
        auth = {'Authorization': 'Bearer ' + token}
        with TestClient(app) as client:
            response = client.post('/api/v1/characters', headers=auth, json={
                'name': 'Alert Goliath', 'universe_ref': 'codex:universe/test',
                'expected_version': 0, 'operation_id': str(uuid4()),
                'choices': choices(snapshot, species='goliath', alert=True)})
            assert response.status_code == 201, response.text
            character = response.json()
            # No initiative, speed, ability, choice or derived value is seeded.
            with Session(app.state.characters.engine) as session:
                row = session.get(Character, character['id'])
                row.campaign_ref = campaign.id
                session.add(row)
                session.commit()
            table_secret = issuer.register_service(admin.id, cookie, 'table',
                {'rpg-characters': ['characters:read']}, {campaign.id: 'gm'})
            table_token = issuer.service_token('table', table_secret, 'rpg-characters', ['characters:read'])['access_token']
            machine = {'Authorization': 'Bearer ' + table_token}
            ident = character['id'].split('/')[-1]
            response = client.get('/api/v1/characters/' + ident, headers=machine)
            assert response.status_code == 200, response.text
            combat = response.json()['combat']
            assert combat['initiative_bonus'] == 4  # DEX14 -> +2 and Alert proficiency +2.
            assert combat['walk_speed_ft'] == 35  # Actual SRD Goliath speed.
            assert combat['catalog']['sha256'] == snapshot['data']['sha256']
            assert combat['unavailable'] == {'initiative_bonus': None, 'walk_speed_ft': None}
            assert payload(tool(client, 'get_character', {'ident': ident}, machine))['combat'] == combat
            # Reviewable real DTO is generated from the actual API response.
            (tmp_path / 'combat-example.json').write_text(json.dumps(combat, indent=2))
            hub.state.campaigns.remove(gm, campaign.id, alice.id)
            assert client.get('/api/v1/characters/' + ident, headers=auth).status_code == 404
            issuer.revoke_service(admin.id, cookie, 'table')
            assert client.get('/api/v1/characters/' + ident, headers=machine).status_code == 404
