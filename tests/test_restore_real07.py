"""Restore revalidates campaign membership against the real Hub over actual HTTP."""
from uuid import uuid4

import pytest

pytest.importorskip('argon2')
pytest.importorskip('alembic')

from campaign_world import campaign_world, EDITION
from test_creation_complete import valid_choices


def test_real_hub_restore_requires_current_membership_and_unassigned_sheet(tmp_path, monkeypatch):
    with campaign_world(tmp_path, monkeypatch) as world:
        snapshot = world.http.get(world.urls['rules'] + '/api/v1/editions/' + EDITION +
            '/character-mechanics', params={'version': '1.2.0'}).json()
        created = world.api('characters', 'POST', '/api/v1/characters', json={
            'name': 'Back again', 'campaign_ref': world.campaign, 'expected_version': 0,
            'operation_id': str(uuid4()), 'choices': valid_choices(snapshot)})
        assert created.status_code == 201, created.text
        sheet = created.json()
        path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
        campaign_path = '/api/v1/campaigns/' + world.campaign.split('/')[-1]
        archived = world.api('characters', 'DELETE', path,
            json={'expected_version': sheet['version'], 'operation_id': str(uuid4())})
        assert archived.status_code == 200, archived.text
        version = archived.json()['version']
        assert world.api('characters', 'GET', path).status_code == 404
        listed = world.api('characters', 'GET', '/api/v1/characters?archived=only').json()
        assert [item['id'] for item in listed['items']] == [sheet['id']]
        assert world.api('characters', 'GET', '/api/v1/characters').json()['total'] == 0
        # The GM can neither see nor restore it, nor list it.
        assert world.api('characters', 'GET', path, 'admin').status_code == 404
        assert world.api('characters', 'POST', path + '/restore', 'admin',
            json={'expected_version': version, 'operation_id': str(uuid4())}).status_code == 404
        assert world.api('characters', 'GET', '/api/v1/characters?archived=only',
                         'admin').json()['total'] == 0
        # Owner excluded from the campaign in the real Hub: restore is refused, sheet stays hidden.
        excluded = world.api('hub', 'DELETE',
            campaign_path + '/members/' + world.users['alice'].id.split('/')[-1], 'admin')
        assert excluded.status_code == 200, excluded.text
        body = {'expected_version': version, 'operation_id': str(uuid4())}
        assert world.api('characters', 'POST', path + '/restore', json=body).status_code == 409
        assert world.api('characters', 'GET', path).status_code == 404
        # Rejoining the campaign re-opens the way: restore succeeds against the real Hub.
        world.join('alice', world.campaign, 'admin')
        restored = world.api('characters', 'POST', path + '/restore', json=body)
        assert restored.status_code == 200, restored.text
        assert restored.json()['campaign_ref'] == world.campaign
        assert restored.json()['version'] == version + 1
        assert world.api('characters', 'POST', path + '/restore', json=body).json() == restored.json()
        assert world.api('characters', 'GET', path).status_code == 200
        assert world.api('characters', 'GET', path, 'admin').status_code == 200
        history = world.api('characters', 'GET', path + '/history').json()['items']
        assert [row['kind'] for row in history] == ['creation', 'archive', 'restore']
        # Hub assignment of the restored sheet blocks archiving it again (409).
        ref = 'characters:' + sheet['id']
        assert world.api('hub', 'PUT', campaign_path + '/character',
                         json={'character_ref': ref}).status_code == 200
        assert world.api('characters', 'DELETE', path, json={
            'expected_version': version + 1, 'operation_id': str(uuid4())}).status_code == 409


def test_real_hub_excluded_owner_restores_detached_only_with_opt_in(tmp_path, monkeypatch):
    with campaign_world(tmp_path, monkeypatch) as world:
        snapshot = world.http.get(world.urls['rules'] + '/api/v1/editions/' + EDITION +
            '/character-mechanics', params={'version': '1.2.0'}).json()
        created = world.api('characters', 'POST', '/api/v1/characters', json={
            'name': 'Excluded', 'campaign_ref': world.campaign, 'expected_version': 0,
            'operation_id': str(uuid4()), 'choices': valid_choices(snapshot)})
        assert created.status_code == 201, created.text
        sheet = created.json()
        path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
        campaign_path = '/api/v1/campaigns/' + world.campaign.split('/')[-1]
        archived = world.api('characters', 'DELETE', path,
            json={'expected_version': sheet['version'], 'operation_id': str(uuid4())})
        assert archived.status_code == 200, archived.text
        version = archived.json()['version']
        excluded = world.api('hub', 'DELETE',
            campaign_path + '/members/' + world.users['alice'].id.split('/')[-1], 'admin')
        assert excluded.status_code == 200, excluded.text
        plain = {'expected_version': version, 'operation_id': str(uuid4())}
        # The dead end: detach is impossible while archived, restore is refused by default.
        assert world.api('characters', 'POST', path + '/restore', json=plain).status_code == 409
        assert world.api('characters', 'POST', path + '/campaign/detach', json=plain).status_code == 404
        # Nobody else can use the option for the owner.
        body = {**plain, 'operation_id': str(uuid4()), 'detach_if_campaign_invalid': True}
        assert world.api('characters', 'POST', path + '/restore', 'admin', json=body).status_code == 404
        assert world.api('characters', 'GET', path).status_code == 404
        restored = world.api('characters', 'POST', path + '/restore', json=body)
        assert restored.status_code == 200, restored.text
        result = restored.json()
        assert result['campaign_ref'] is None and result['universe_ref'] is None
        assert result['detached'] is True and result['previous_campaign_ref'] == world.campaign
        assert result['detach_reason'] == 'owner_not_member' and result['version'] == version + 1
        assert world.api('characters', 'POST', path + '/restore', json=body).json() == result
        assert world.api('characters', 'GET', path).json()['campaign_ref'] is None
        assert world.api('characters', 'GET', path, 'admin').status_code == 404  # private again
        history = world.api('characters', 'GET', path + '/history').json()['items']
        assert [row['kind'] for row in history] == ['creation', 'archive', 'restore']
        assert history[-1]['detached'] is True and history[-1]['previous_campaign_ref'] == world.campaign
        # Back in the campaign (real Hub), the free sheet can only rejoin the same one.
        world.join('alice', world.campaign, 'admin')
        world.join('alice', world.second, 'admin')
        other = world.api('characters', 'PATCH', path + '/campaign', json={
            'campaign_ref': world.second, 'expected_version': version + 1, 'operation_id': str(uuid4())})
        assert other.status_code == 409
        again = world.api('characters', 'PATCH', path + '/campaign', json={
            'campaign_ref': world.campaign, 'expected_version': version + 1, 'operation_id': str(uuid4())})
        assert again.status_code == 200, again.text
        assert again.json()['campaign_ref'] == world.campaign
