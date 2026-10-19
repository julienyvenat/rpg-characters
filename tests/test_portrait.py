from dataclasses import replace
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_skeleton import identity


def test_media_settings_from_env_startup(monkeypatch, tmp_path):
    for name in ('CHARACTERS_MECHANICS_VERSION', 'CHARACTERS_MEDIA_ORIGIN', 'CHARACTERS_MEDIA_TOKEN_FILE'):
        monkeypatch.delenv(name, raising=False)
    defaults = Settings.from_env()
    assert defaults.mechanics_version == '1.2.0'
    assert defaults.media_origin == 'https://media.jdr.yvenat.eu'
    assert defaults.media_token_file is None
    monkeypatch.setenv('CHARACTERS_MECHANICS_VERSION', '1.3.1')
    monkeypatch.setenv('CHARACTERS_MEDIA_ORIGIN', 'http://localhost:8003')
    monkeypatch.setenv('CHARACTERS_MEDIA_TOKEN_FILE', str(tmp_path / 'media.token'))
    monkeypatch.setenv('CHARACTERS_DEVELOPMENT', 'true')
    configured = Settings.from_env()
    assert configured.mechanics_version == '1.3.1'
    assert configured.media_origin == 'http://localhost:8003'
    assert configured.media_token_file == tmp_path / 'media.token'


def test_portrait_attestation_owner_cas_replay_and_refusals(identity, progression_snapshot, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('media-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, media_origin='http://localhost', media_token_file=token_file)
    access = CurrentAccess()
    calls = []
    fail = {'response': None, 'race': None}

    def verify(request):
        calls.append(request)
        assert request.method == 'POST'
        assert request.headers['authorization'] == 'Bearer media-service-token'
        assert request.headers['content-type'] == 'application/json'
        assert request.url.path.endswith('/verify-character-portrait')
        assert request.content in (b'{"owner_sub":"user/alice","campaign_ref":null}',)
        if fail['race']:
            fail['race']()
        if fail['response']:
            return fail['response']
        return httpx.Response(200, json={'asset_ref': 'media:asset/' + request.url.path.split('/')[-2], 'valid': True})

    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=access, media_transport=httpx.MockTransport(verify))
    with TestClient(app) as client:
        char, _ = create(client, token, progression_snapshot)
        path = '/api/v1/characters/' + char['id'].split('/')[-1] + '/portrait'
        body = {'asset_ref': 'media:asset/' + str(uuid4()), 'expected_version': 1,
                'operation_id': str(uuid4())}
        first = client.patch(path, headers=headers(token), json=body)
        assert first.status_code == 200, first.text
        assert first.json()['portrait_asset'] == body['asset_ref']
        assert client.patch(path, headers=headers(token), json=body).json() == first.json()
        assert len(calls) == 2
        assert client.patch(path, headers=headers(token), json={**body, 'asset_ref': 'media:asset/' + str(uuid4())}).status_code == 409
        assert client.patch(path, headers=headers(token), json={**body, 'operation_id': str(uuid4())}).status_code == 409
        assert client.patch(path, headers=headers(token, sub='user/bob'), json=body).status_code == 404
        assert client.patch(path, headers=headers(token, sub='service/table', token_use='service', roles=['service']), json=body).status_code in (403, 404)
        assert client.patch(path, headers=headers(token), json={**body, 'owner_sub': 'user/alice'}).status_code == 422
        history = client.get(path.removesuffix('/portrait') + '/history', headers=headers(token))
        assert history.status_code == 200
        assert history.json()['items'][-1]['portrait_asset'] == body['asset_ref']
        fail['response'] = httpx.Response(200, json={'asset_ref': body['asset_ref'], 'valid': False})
        assert client.patch(path, headers=headers(token), json=body).status_code == 503
        fail['response'] = None
        next_body = {**body, 'expected_version': 2, 'operation_id': str(uuid4())}

        def change_during_call():
            with Session(app.state.characters.engine) as session:
                row = session.get(Character, char['id'])
                row.version += 1
                session.add(row)
                app.state.characters._append(session, row, 'user/alice', str(uuid4()),
                                             'metadata', app.state.characters._digest({'race': True}))
                session.commit()
        fail['race'] = change_during_call
        assert client.patch(path, headers=headers(token), json=next_body).status_code == 409
        fail['race'] = None
