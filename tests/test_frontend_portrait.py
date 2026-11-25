"""Session portrait forms preserve media ownership attestation and REST receipts."""
from dataclasses import replace
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from rpg_characters.core.sso import csrf, digest
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_frontend import Forms, login, post
from test_skeleton import identity


@pytest.fixture
def portrait_ui(identity, progression_snapshot, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, media_origin='http://localhost', media_token_file=token_file)
    access = CurrentAccess()
    calls, proof = [], {'valid': True}

    def verify(request):
        assert request.headers['authorization'] == 'Bearer portrait-service-token'
        if request.url.path.endswith('/character-revealed-portrait-status'):
            return httpx.Response(404)
        if request.url.path.endswith('/character-portraits/choices'):
            return httpx.Response(200,json={'items':[],'total':0,'limit':50,'offset':0})
        calls.append(request)
        return httpx.Response(200, json={'asset_ref': 'media:asset/' + request.url.path.split('/')[-2],
                                        'valid': proof['valid']})

    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=access, media_transport=httpx.MockTransport(verify))
    with TestClient(app) as client:
        char, _ = create(client, token, progression_snapshot)
        yield client, token, char, access, calls, proof


def test_portrait_form_attestation_replay_csrf_and_conflict(portrait_ui):
    client, token, char, access, calls, proof = portrait_ui
    cookie, jwt = login(client, token)
    path = '/characters/' + char['id'].split('/')[-1]
    page = client.get(path + '?lang=fr')
    assert 'Associer un portrait' in page.text
    assert jwt not in page.text and '<img' not in page.text
    form = next(f for f in Forms(page.text).forms if '/portrait?' in f['action'])
    form['values']['asset_ref'] = ['media:asset/' + str(uuid4())]
    assert post(client, form['action'], form['values'], origin='https://evil.test').status_code == 403
    assert post(client, form['action'], form['values'] | {'csrf_token': ['bad']}).status_code == 403
    assert post(client, form['action'], form['values'] | {'owner_sub': ['user/alice']}).status_code == 422
    assert post(client, form['action'], form['values'] | {'asset_ref': ['https://evil.test/image']}).status_code == 422
    assert not calls
    first = post(client, form['action'], form['values'])
    assert first.status_code == 303 and first.headers['location'] == path + '?lang=fr'
    assert json.loads(calls[-1].content) == {'owner_sub': 'user/alice', 'campaign_ref': None}
    assert post(client, form['action'], form['values']).status_code == 303
    assert len(calls) == 2
    current = client.get('/api/v1' + path, headers=headers(token)).json()
    assert current['version'] == 2 and current['portrait_asset'] == form['values']['asset_ref'][0]
    assert current['portrait_asset'] in client.get(path).text
    assert post(client, form['action'], form['values'] | {'operation_id': [str(uuid4())]}).status_code == 409
    proof['valid'] = False
    assert post(client, form['action'], form['values']).status_code == 503
    assert client.get('/api/v1' + path, headers=headers(token)).json()['version'] == 2
    access.active = False
    count = len(calls)
    assert post(client, form['action'], form['values']).status_code == 403
    assert len(calls) == count


def test_portrait_form_campaign_permissions_and_read_scope(portrait_ui):
    client, token, char, access, calls, proof = portrait_ui
    path = '/characters/' + char['id'].split('/')[-1]
    campaign = 'campaign/portrait-ui'
    with Session(client.app.state.characters.engine) as session:
        row = session.get(Character, char['id'])
        row.campaign_ref = campaign
        session.add(row)
        session.commit()
    access.roles['user/alice', campaign] = 'player'
    cookie, _ = login(client, token, campaigns={campaign: 'player'})
    form = next(f for f in Forms(client.get(path).text).forms if '/portrait?' in f['action'])
    form['values']['asset_ref'] = ['media:asset/' + str(uuid4())]
    assert post(client, form['action'], form['values']).status_code == 303
    assert json.loads(calls[-1].content)['campaign_ref'] == campaign
    for role, status in [('player', 404), ('gm', 403)]:
        access.roles['user/bob', campaign] = role
        cookie, _ = login(client, token, sub='user/bob', campaigns={campaign: role})
        assert 'id="portrait"' not in client.get(path).text
        assert post(client, form['action'], form['values'] | {'csrf_token': [csrf(cookie)]}).status_code == status
    cookie, _ = login(client, token, campaigns={campaign: 'player'})
    with client.app.state.sso.db() as db:
        db.execute('UPDATE sessions SET token = ? WHERE browser = ?',
                   (token(scope=['characters:read'], campaigns={campaign: 'player'}), digest(cookie)))
    assert 'id="portrait"' not in client.get(path).text
    assert post(client, form['action'], form['values'] | {'csrf_token': [csrf(cookie)]}).status_code == 403
    assert len(calls) == 1
