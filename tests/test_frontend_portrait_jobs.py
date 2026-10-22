"""Portrait job UI crosses Characters and Media without owner claims from the browser."""
from dataclasses import replace
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_frontend import Forms, login, post
from test_skeleton import identity


@pytest.fixture
def job_ui(identity, progression_snapshot, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, media_origin='http://localhost', media_token_file=token_file, portrait_generation_enabled=True)
    access, calls, result = CurrentAccess(), [], {'status': 'queued'}
    job_id, asset_id = str(uuid4()), str(uuid4())

    def media(request):
        if request.url.path.endswith('/character-portraits/choices'):
            return httpx.Response(200,json={'items':[],'total':0,'limit':50,'offset':0})
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer portrait-service-token'
        body = json.loads(request.content)
        assert body['owner_sub'] == 'user/alice' and body['campaign_ref'] is None
        if result.get('refuse'):
            return httpx.Response(503)
        path = request.url.path
        if path.endswith('/character-portrait-file'):
            assert request.method == 'POST'
            return httpx.Response(200, content=b'\x89PNG\r\n\x1a\nimage', headers={'Content-Type':'image/png'})
        if path.endswith('/verify-character-portrait'):
            return httpx.Response(200, json={'asset_ref': 'media:asset/' + asset_id, 'valid': True})
        data = {'id': 'job/' + job_id, 'status': result['status'],
                'asset_ids': ['asset/' + asset_id] if result['status'] == 'done' else []}
        return httpx.Response(202 if path.endswith('/character-portraits/jobs') else 200,
                              json=data)

    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=access, media_transport=httpx.MockTransport(media))
    with TestClient(app) as client:
        char, _ = create(client, token, progression_snapshot)
        yield client, token, char, access, calls, result, job_id, asset_id


def test_generate_poll_associate_and_private_image(job_ui):
    client, token, char, access, calls, result, job_id, asset_id = job_ui
    login(client, token)
    path = '/characters/' + char['id'].split('/')[-1]
    assert client.get('/api/v1' + path + '/portrait-image', headers=headers(token)).status_code == 404
    page = client.get(path + '?lang=fr')
    form = next(f for f in Forms(page.text).forms if '/portrait-jobs?' in f['action'])
    form['values']['prompt'] = ['Portrait héroïque']
    assert post(client, form['action'], form['values'], origin='https://evil.test').status_code == 403
    assert post(client, form['action'], form['values'] | {'owner_sub':['user/bob']}).status_code == 422
    created = post(client, form['action'], form['values'])
    assert created.status_code == 303
    job_path = created.headers['location']
    assert job_path.endswith('/portrait-jobs/' + job_id + '?lang=fr')
    assert json.loads(calls[-1].content)['image'] == {'type':'portrait','prompt':'Portrait héroïque',
                                                        'width':1024,'height':1024,'lang':'fr'}
    assert 'en cours' in client.get(job_path).text
    result['status'] = 'done'
    ready = client.get(job_path)
    assert ready.status_code == 200
    associate = next(f for f in Forms(ready.text).forms if '/portrait?' in f['action'])
    assert associate['values']['asset_ref'] == ['media:asset/' + asset_id]
    assert post(client, associate['action'], associate['values']).status_code == 303
    image = client.get('/api/v1' + path + '/portrait-image', headers=headers(token))
    assert image.status_code == 200 and image.content.startswith(b'\x89PNG')
    assert image.headers['content-type'].startswith('image/png')
    assert image.headers['Cache-Control'] == 'no-store'
    assert '/api/v1/characters/' in client.get(path).text
    assert client.get('/api/v1' + path + '/portrait-image', headers=headers(token, sub='user/bob')).status_code in (403,404)
    access.active = False
    assert client.get('/api/v1' + path + '/portrait-image', headers=headers(token)).status_code in (403,404)


def test_media_refusal_stops_job_and_image(job_ui):
    client, token, char, access, calls, result, job_id, asset_id = job_ui
    login(client, token)
    path = '/characters/' + char['id'].split('/')[-1]
    result['refuse'] = True
    form = next(f for f in Forms(client.get(path).text).forms if '/portrait-jobs?' in f['action'])
    form['values']['prompt'] = ['Another portrait']
    assert post(client, form['action'], form['values']).status_code == 503
    assert client.get('/api/v1' + path, headers=headers(token)).json()['version'] == 1
