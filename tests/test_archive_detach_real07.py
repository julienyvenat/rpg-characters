"""The Hub11 engagement contract is exercised over actual service HTTP."""
from uuid import uuid4

import pytest

pytest.importorskip('argon2')
pytest.importorskip('alembic')

from campaign_world import campaign_world, EDITION
from test_creation_complete import valid_choices


def test_real_hub_session_and_assignment_guard_detach_and_archive(tmp_path, monkeypatch):
    with campaign_world(tmp_path, monkeypatch) as world:
        snapshot = world.http.get(world.urls['rules'] + '/api/v1/editions/' + EDITION +
            '/character-mechanics', params={'version': '1.2.0'}).json()
        def create(name):
            response = world.api('characters', 'POST', '/api/v1/characters', json={
                'name': name, 'campaign_ref': world.campaign, 'expected_version': 0,
                'operation_id': str(uuid4()), 'choices': valid_choices(snapshot)})
            assert response.status_code == 201, response.text
            return response.json()

        first, second = create('First'), create('Second')
        first_path = '/api/v1/characters/' + first['id'].split('/')[-1]
        second_path = '/api/v1/characters/' + second['id'].split('/')[-1]
        campaign_path = '/api/v1/campaigns/' + world.campaign.split('/')[-1]
        first_ref = 'characters:' + first['id']
        assert world.api('hub', 'PUT', campaign_path + '/character',
                         json={'character_ref': first_ref}).status_code == 200
        created = world.api('hub', 'POST', campaign_path + '/sessions', 'admin',
            json={'names': {'en': 'Session'}, 'scheduled_at': '2026-10-20T19:00:00Z'})
        assert created.status_code == 201, created.text
        game = created.json()
        session_path = '/api/v1/sessions/' + game['id'].split('/')[-1]
        def advance(state):
            nonlocal game
            response = world.api('hub', 'PATCH', session_path, 'admin',
                json={'expected_version': game['version'], 'state': state})
            assert response.status_code == 200, response.text
            game = response.json()
        advance('open')
        assert world.api('hub', 'PUT', session_path + '/presence',
            json={'character_ref': first_ref}).status_code == 200
        detach = {'expected_version': first['version'], 'operation_id': str(uuid4())}
        archive = {'expected_version': first['version'], 'operation_id': str(uuid4())}
        assert world.api('characters', 'POST', first_path + '/campaign/detach', json=detach).status_code == 409
        assert world.api('characters', 'DELETE', first_path, json=archive).status_code == 409
        advance('running')
        assert world.api('characters', 'POST', first_path + '/campaign/detach', json=detach).status_code == 409
        advance('closed')
        # Engagement is now false, but the durable member assignment remains.
        assert world.api('characters', 'POST', first_path + '/campaign/detach', json=detach).status_code == 409
        assert world.api('characters', 'DELETE', first_path, json=archive).status_code == 409
        assert world.api('hub', 'PUT', campaign_path + '/character',
            json={'character_ref': 'characters:' + second['id']}).status_code == 200
        response = world.api('characters', 'POST', first_path + '/campaign/detach', json=detach)
        assert response.status_code == 200, response.text
        assert response.json()['campaign_ref'] is None and response.json()['universe_ref'] is None
        assert world.api('characters', 'POST', first_path + '/campaign/detach', json=detach).json() == response.json()
        assert world.api('characters', 'DELETE', second_path,
                         json={'expected_version': second['version'], 'operation_id': str(uuid4())}).status_code == 409
        archive['expected_version'] = response.json()['version']
        removed = world.api('characters', 'DELETE', first_path, json=archive)
        assert removed.status_code == 200, removed.text
        assert world.api('characters', 'GET', first_path).status_code == 404
