"""Character portrait attachment against actual media, with a disposable real Hub.

Run with the sibling media package available on PYTHONPATH. The normal characters
suite skips this cross-repository contract test when media is not installed.
"""
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

pytest.importorskip('rpg_media')
from rpg_media.api.app import create_app as create_media
from rpg_media.config import Settings as MediaSettings
from rpg_media.core.membership import HubMembership
from tests.test_visibility_real_hub import real_hub

from rpg_characters.api.app import create_app as create_characters
from rpg_characters.config import Settings as CharacterSettings
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport
from test_creation_complete import valid_choices


def test_portrait_assignment_uses_real_media_proof_and_server_sheet_owner(real_hub, tmp_path, progression_snapshot, monkeypatch):
    proc, hub, command = real_hub
    jwks = tmp_path / 'public-jwks.json'
    jwks.write_text(httpx.get(hub['origin'] + '/.well-known/jwks.json', trust_env=False).text)
    keydir = tmp_path / 'private'
    keydir.mkdir(mode=0o700)
    media_token = keydir / 'media.token'
    media_token.write_text(hub['tokens']['characters'])
    media_token.chmod(0o600)
    media_settings = MediaSettings(tmp_path / 'media', 'sqlite:///' + str(tmp_path / 'media/media.sqlite'),
        development=True, issuer=hub['origin'], jwks_file=jwks)
    membership = HubMembership(hub['origin'], hub['token_file'], development=True)
    auth = {key: {'Authorization': 'Bearer ' + token} for key, token in hub['tokens'].items()}
    chars_auth = {key: {'Authorization': 'Bearer ' + token} for key, token in hub['character_tokens'].items()}

    with TestClient(create_media(media_settings, membership=membership, run_worker=False)) as media:
        def media_reply(request):
            assert request.url.host == '127.0.0.1'
            assert request.headers['authorization'] == 'Bearer ' + hub['tokens']['characters']
            assert request.method == 'POST'
            reply = media.post(request.url.path, headers=dict(request.headers), content=request.content)
            return httpx.Response(reply.status_code, headers=dict(reply.headers), content=reply.content)

        char_settings = CharacterSettings(data_dir=tmp_path / 'characters', development=True,
            issuer=hub['origin'], jwks_file=jwks, hub_origin=hub['origin'],
            hub_token_file=Path(hub['characters_hub_token_file']),
            media_origin='http://127.0.0.1:8765', media_token_file=media_token)
        with TestClient(create_characters(char_settings, rules_transport=CatalogTransport(progression_snapshot),
                                          media_transport=httpx.MockTransport(media_reply))) as characters:
            import jwt
            alice = jwt.decode(hub['character_tokens']['alice'], options={'verify_signature': False})['sub']
            campaign = hub['campaign']
            ids = {}
            for scope in (None, campaign):
                created = characters.post('/api/v1/characters', headers=chars_auth['alice'], json={
                    'name': 'Test portrait', 'expected_version': 0,
                    'operation_id': str(uuid4()), 'choices': valid_choices(progression_snapshot)})
                assert created.status_code == 201, created.text
                sheet_id = created.json()['id'].split('/')[-1]
                if scope is not None:
                    # A campaign assignment normally also validates codex; keep this
                    # cross-service test focused on the portrait authority contract.
                    with Session(characters.app.state.characters.engine) as db:
                        sheet = db.get(Character, 'character/' + sheet_id)
                        sheet.campaign_ref = scope
                        db.add(sheet)
                        db.commit()
                ids[scope] = sheet_id

            def portrait(actor, scope):
                created = media.post('/api/v1/images', headers=auth[actor], json={
                    'provider': 'fake-image', 'campaign_ref': scope,
                    'image': {'type': 'portrait', 'prompt': 'Test portrait', 'width': 64, 'height': 64}})
                assert created.status_code == 202, created.text
                asyncio.run(media.app.state.queue.run_one())
                job = media.get(created.headers['location'], headers=auth[actor]).json()
                assert job['status'] == 'done', job
                return 'media:' + job['asset_ids'][0]

            private = portrait('alice', None)
            scoped = portrait('alice', campaign)
            other = portrait('admin', campaign)
            other_uuid = other.split('/')[-1]
            revealed = media.patch('/api/v1/assets/' + other_uuid + '/visibility', headers=auth['admin'], json={
                'operation_id': str(uuid4()), 'expected_version': 1, 'revealed': True})
            assert revealed.status_code == 200
            assert media.get('/api/v1/assets/' + other_uuid, headers=auth['alice']).status_code == 200

            public_owner = characters.post('/api/v1/characters', headers=chars_auth['admin'], json={
                'name': 'Revealed portrait hero', 'expected_version': 0,
                'operation_id': str(uuid4()), 'choices': valid_choices(progression_snapshot)})
            assert public_owner.status_code == 201, public_owner.text
            public_id = public_owner.json()['id'].split('/')[-1]
            with Session(characters.app.state.characters.engine) as db:
                sheet = db.get(Character, 'character/' + public_id)
                sheet.campaign_ref = campaign
                db.add(sheet)
                db.commit()
            linked = characters.patch('/api/v1/characters/' + public_id + '/portrait',
                                      headers=chars_auth['admin'], json={
                'asset_ref': other, 'expected_version': 1, 'operation_id': str(uuid4())})
            assert linked.status_code == 200, linked.text
            viewer_path = '/api/v1/characters/' + public_id
            public = characters.get(viewer_path, headers=chars_auth['alice'])
            assert public.status_code == 200 and public.json()['portrait_asset'] == other, public.text
            assert public.json()['portrait_revealed'] is True
            public_image = characters.get(viewer_path + '/revealed-portrait-image', headers=chars_auth['alice'])
            assert public_image.status_code == 200 and public_image.content.startswith(b'\x89PNG')
            hidden = media.patch('/api/v1/assets/' + other_uuid + '/visibility', headers=auth['admin'], json={
                'operation_id': str(uuid4()), 'expected_version': 2, 'revealed': False})
            assert hidden.status_code == 200, hidden.text
            assert 'portrait_asset' not in characters.get(viewer_path, headers=chars_auth['alice']).json()
            assert characters.get(viewer_path + '/revealed-portrait-image',
                                  headers=chars_auth['alice']).status_code == 404

            for scope, asset_ref in ((None, private), (campaign, scoped)):
                path = '/api/v1/characters/' + ids[scope] + '/portrait'
                body = {'asset_ref': asset_ref, 'expected_version': 1, 'operation_id': str(uuid4())}
                success = characters.patch(path, headers=chars_auth['alice'], json=body)
                assert success.status_code == 200, success.text
                assert success.json()['portrait_asset'] == asset_ref
                assert success.json()['version'] == 2
                assert characters.patch(path, headers=chars_auth['alice'], json=body).json() == success.json()

            # The UI's free generation path crosses both services with the real
            # Hub identities, then serves the owner-only bytes through Characters.
            from decimal import Decimal
            from rpg_media.providers.images import OpenRouterImageProvider, FakeImageProvider, ImageResult
            from rpg_media.providers.registry import ProviderRegistry, image_provider_key
            provider = OpenRouterImageProvider(model='test/free-portrait', api_key='test')
            media.app.state.queue.providers = ProviderRegistry(
                {image_provider_key(provider.model): provider},
                image_models=[provider.model], default_image_model=provider.model)

            async def free_model(self):
                return ['image']

            async def free_generate(self, request):
                fake = await FakeImageProvider().generate(request)
                return ImageResult(fake.content, fake.mime, self.name, self.model, Decimal('0'))

            monkeypatch.setattr(OpenRouterImageProvider, 'validate_free_model', free_model)
            monkeypatch.setattr(OpenRouterImageProvider, 'generate', free_generate)
            personal_path = '/api/v1/characters/' + ids[None]
            created_job = characters.post(personal_path + '/portrait-jobs', headers=chars_auth['alice'],
                                          json={'prompt': 'A free private hero portrait'})
            assert created_job.status_code == 202, created_job.text
            job_id = created_job.json()['id'].split('/')[-1]
            asyncio.run(media.app.state.queue.run_one())
            finished = characters.get(personal_path + '/portrait-jobs/' + job_id,
                                      headers=chars_auth['alice'])
            assert finished.status_code == 200 and finished.json()['status'] == 'done', finished.text
            generated_ref = 'media:' + finished.json()['asset_ids'][0]
            associated = characters.patch(personal_path + '/portrait', headers=chars_auth['alice'], json={
                'asset_ref': generated_ref, 'expected_version': 2, 'operation_id': str(uuid4())})
            assert associated.status_code == 200, associated.text
            image = characters.get(personal_path + '/portrait-image', headers=chars_auth['alice'])
            assert image.status_code == 200 and image.content.startswith(b'\x89PNG')
            assert image.headers['cache-control'] == 'no-store'
            assert characters.get(personal_path + '/portrait-image',
                                  headers=chars_auth['admin']).status_code in (403, 404)

            campaign_path = '/api/v1/characters/' + ids[campaign] + '/portrait'
            denied = characters.patch(campaign_path, headers=chars_auth['alice'], json={
                'asset_ref': other, 'expected_version': 2, 'operation_id': str(uuid4())})
            assert denied.status_code in (404, 503), denied.text
            assert characters.get('/api/v1/characters/' + ids[campaign], headers=chars_auth['alice']).json()['portrait_asset'] == scoped
            assert characters.patch(campaign_path, headers=chars_auth['admin'], json={
                'asset_ref': scoped, 'expected_version': 2, 'operation_id': str(uuid4())}).status_code in (403, 404)
            command('exclude')
            assert characters.patch(campaign_path, headers=chars_auth['alice'], json={
                'asset_ref': scoped, 'expected_version': 2, 'operation_id': str(uuid4())}).status_code in (403, 404)
    proc.terminate()
    proc.wait(timeout=10)
