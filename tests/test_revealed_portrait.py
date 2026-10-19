"""A campaign viewer sees only Media-attested revealed portraits."""
from dataclasses import replace
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_frontend import login
from test_skeleton import identity


def test_public_projection_and_image_follow_media_visibility(identity, progression_snapshot, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, media_origin='http://localhost', media_token_file=token_file)
    campaign, asset_id = 'campaign/portrait-public', str(uuid4())
    asset_ref = 'media:asset/' + asset_id
    current = {'revealed': True, 'requests': 0}
    access = CurrentAccess()
    access.roles['user/alice', campaign] = 'player'
    access.roles['user/bob', campaign] = 'player'

    def media(request):
        current['requests'] += 1
        assert request.headers['authorization'] == 'Bearer portrait-service-token'
        assert request.method == 'POST'
        assert request.read().decode().find('"viewer_sub":"user/bob"') >= 0
        assert request.url.path.startswith('/api/v1/assets/' + asset_id + '/')
        if not current['revealed']:
            return httpx.Response(404)
        if request.url.path.endswith('/character-revealed-portrait-status'):
            return httpx.Response(200, json={'asset_ref': asset_ref, 'revealed': True})
        assert request.url.path.endswith('/character-revealed-portrait-file')
        return httpx.Response(200, content=b'\x89PNG\r\n\x1a\nimage',
                              headers={'Content-Type': 'image/png'})

    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=access, media_transport=httpx.MockTransport(media))
    with TestClient(app) as client:
        char, _ = create(client, token, progression_snapshot)
        ident = char['id'].split('/')[-1]
        with Session(app.state.characters.engine) as session:
            row = session.get(Character, char['id'])
            row.campaign_ref = campaign
            row.portrait_asset = asset_ref
            session.add(row)
            session.commit()
        bob = headers(token, sub='user/bob', campaigns={campaign: 'player'})
        path = '/api/v1/characters/' + ident
        public = client.get(path, headers=bob)
        assert public.status_code == 200
        assert public.json()['portrait_asset'] == asset_ref
        assert public.json()['portrait_revealed'] is True
        listing = client.get('/api/v1/characters', headers=bob)
        assert listing.status_code == 200
        assert listing.json()['items'][0]['portrait_asset'] == asset_ref
        image = client.get(path + '/revealed-portrait-image', headers=bob)
        assert image.status_code == 200 and image.content.startswith(b'\x89PNG')
        assert image.headers['Cache-Control'] == 'no-store'
        login(client, token, sub='user/bob', campaigns={campaign: 'player'})
        assert '/revealed-portrait-image' in client.get('/characters/' + ident).text

        current['revealed'] = False
        hidden = client.get(path, headers=bob)
        assert hidden.status_code == 200 and 'portrait_asset' not in hidden.json()
        assert 'portrait_asset' not in client.get('/api/v1/characters', headers=bob).json()['items'][0]
        assert client.get(path + '/revealed-portrait-image', headers=bob).status_code == 404
        assert '/revealed-portrait-image' not in client.get('/characters/' + ident).text
        access.roles['user/bob', campaign] = None
        calls = current['requests']
        assert client.get(path, headers=bob).status_code == 404
        assert current['requests'] == calls
