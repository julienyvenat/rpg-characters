"""Join -> character creation/attachment -> hub assignment/presence -> table.

All services and API contracts are real; no campaign_ref database seed.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import sys
from uuid import uuid4

import pytest

pytest.importorskip('argon2')
pytest.importorskip('alembic')
from campaign_world import campaign_world, ROOT, EDITION
from test_creation_complete import valid_choices


def test_real_campaign_creation_attachment_and_table_sources(tmp_path, monkeypatch):
    with campaign_world(tmp_path, monkeypatch) as world:
        snapshot = world.http.get(world.urls['rules'] + '/api/v1/editions/' + EDITION + '/character-mechanics',
                                  params={'version': '1.2.0'}).json()
        def new(user='alice', **extra):
            value = {'name': 'Real campaign hero', 'expected_version': 0, 'operation_id': str(uuid4()),
                     'choices': valid_choices(snapshot), **extra}
            return world.api('characters', 'POST', '/api/v1/characters', user, json=value), value

        # Campaign membership has been obtained through the hub invitation API.
        response, request = new(campaign_ref=world.campaign)
        assert response.status_code == 201, response.text
        first = response.json()
        assert first['campaign_ref'] == world.campaign and first['universe_ref'] == 'codex:universe/actual'
        assert first['combat']['initiative_bonus'] == 2 and first['combat']['walk_speed_ft'] == 30
        assert world.api('characters', 'POST', '/api/v1/characters', json=request).json() == first
        # Second real campaign exists, but Alice is not its member.
        assert new(campaign_ref=world.second)[0].status_code == 404
        assert new(campaign_ref=world.campaign, universe_ref='codex:universe/foreign')[0].status_code == 422
        assert new(universe_ref='codex:universe/actual')[0].status_code == 422
        # Other player's current GM/admin identity cannot attach Alice's sheet.
        private, _ = new()
        assert private.status_code == 201, private.text
        draft = private.json()
        path = '/api/v1/characters/' + draft['id'].split('/')[-1]
        body = {'campaign_ref': world.campaign, 'expected_version': 1, 'operation_id': str(uuid4())}
        assert world.api('characters', 'PATCH', path + '/campaign', 'admin', json=body).status_code == 404
        # True owner attaches before the hub assignment; there is no circular dependency.
        def attach(_):
            return world.api('characters', 'PATCH', path + '/campaign', json=body)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attach, range(2)))
        assert [result.status_code for result in results] == [200, 200], [result.text for result in results]
        attached = results[0].json()
        assert results[1].json() == attached
        assert attached['version'] == 2 and attached['campaign_ref'] == world.campaign
        for key in ('data', 'derived', 'state', 'adapter_version', 'mechanics_sha256'):
            assert attached[key] == draft[key]
        assert world.api('characters', 'PATCH', path + '/campaign', json={**body,
            'campaign_ref': world.second, 'expected_version': 2, 'operation_id': str(uuid4())}).status_code == 409
        world.restart_characters()
        assert world.api('characters', 'PATCH', path + '/campaign', json=body).json() == attached
        ref = 'characters:' + attached['id']
        campaign_path = '/api/v1/campaigns/' + world.campaign.split('/')[-1]
        assigned = world.api('hub', 'PUT', campaign_path + '/character', json={'character_ref': ref})
        assert assigned.status_code == 200, assigned.text
        planned = world.api('hub', 'POST', campaign_path + '/sessions', 'admin', json={
            'names': {'en': 'Real assigned table'}, 'scheduled_at': '2026-10-16T19:00:00Z'})
        assert planned.status_code == 201, planned.text
        game = planned.json()
        session_path = '/api/v1/sessions/' + game['id'].split('/')[-1]
        for state in ('open', 'running'):
            changed = world.api('hub', 'PATCH', session_path, 'admin', json={
                'expected_version': game['version'], 'state': state})
            assert changed.status_code == 200, changed.text
            game = changed.json()
        presence = world.api('hub', 'PUT', session_path + '/presence', json={'character_ref': ref})
        assert presence.status_code == 200, presence.text
        assert presence.json()['expires_in'] == 90
        context = world.api('hub', 'GET', session_path + '/context').json()
        assert any(row['user_id'] == world.users['alice'].id and row['character_ref'] == ref
                   for row in context['participants'])
        # Invoke table's actual source validation over real HTTP with a dedicated
        # machine credential; no local branch or arbitrary character DTO injection.
        secret = world.hub.state.issuer.register_service(world.users['admin'].id, world.cookies['admin'], 'table',
            {'rpg-hub': ['hub:read', 'hub:membership', 'hub:append'], 'rpg-characters': ['characters:read']},
            {world.campaign: 'gm'})
        secret_file = world.private('table.secret', secret)
        sys.path.insert(0, str(ROOT / 'rpg-table'))
        from rpg_table.config import Settings as TableSettings
        from rpg_table.sources import Sources
        from rpg_table.hub import Hub
        from rpg_table.auth import IdentityVerifier
        table_settings = TableSettings(development=True, issuer=world.urls['hub'],
            jwks_url=world.urls['hub'] + '/.well-known/jwks.json', hub_origin=world.urls['hub'],
            characters_origin=world.urls['characters'], hub_secret_file=secret_file)
        async def validate():
            hub = Hub(table_settings)
            actor = await IdentityVerifier(table_settings).verify(world.token('alice', 'table'))
            verified = await hub.authorize(actor, game['id'].split('/')[-1], str(uuid4()), permission='read')
            source = Sources(table_settings, hub=hub)
            owners = await hub.owners(verified, game['id'].split('/')[-1], str(uuid4()))
            return await source.character(ref, verified, str(uuid4()), owners=owners)
        read = asyncio.run(validate())
        assert read['id'] == attached['id'] and read['owner_sub'] == world.users['alice'].id
        assert read['combat']['initiative_bonus'] == 2 and read['combat']['walk_speed_ft'] == 30
        # Removing the real codex service grant blocks new writes without creating a partial sheet.
        grants = world.api('codex', 'GET', '/api/v1/universes/actual/service-grants', 'admin').json()['items']
        grant = next(value for value in grants if value['service_sub'] == 'service/characters' and value['campaign_ref'] == world.campaign)
        removed = world.api('codex', 'DELETE', '/api/v1/universes/actual/service-grants/' + grant['id'].split('/')[-1], 'admin')
        assert removed.status_code == 204, removed.text
        count = world.api('characters', 'GET', '/api/v1/characters').json()['total']
        assert new(campaign_ref=world.campaign)[0].status_code == 503
        assert world.api('characters', 'GET', '/api/v1/characters').json()['total'] == count
        # Existing retry also rechecks the grant, even with the original receipt.
        assert world.api('characters', 'PATCH', path + '/campaign', json=body).status_code == 503
        excluded = world.api('hub', 'DELETE', campaign_path + '/members/' + world.users['alice'].id.split('/')[-1], 'admin')
        assert excluded.status_code == 200, excluded.text
        assert world.api('characters', 'PATCH', path + '/campaign', json=body).status_code == 404
