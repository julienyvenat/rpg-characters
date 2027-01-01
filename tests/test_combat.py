"""Independent expected bonuses and distances on real character API choices."""
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from test_api_characters import api, create, headers, CatalogTransport, CurrentAccess
from test_creation_complete import valid_choices
from test_mcp_server import tool, payload
from test_progression_history import advance_request
from test_skeleton import identity


def get(client, token, char):
    return client.get('/api/v1/characters/' + char['id'].split('/')[-1], headers=headers(token)).json()


def choices(snapshot, *, dex=14, species='dwarf', alert=False, cls='fighter'):
    value = valid_choices(snapshot, cls=cls, species=species, background='criminal' if alert else 'soldier')
    if dex == 8:
        value['base_abilities']['dexterity'], value['base_abilities']['charisma'] = 8, 14
    value['background_increases'] = {'intelligence': 2, 'constitution': 1} if alert else {'strength': 2, 'constitution': 1}
    if species == 'elf':
        value['species_choices']['lineage'] = ['wood_elf']
    return value


@pytest.mark.parametrize('dex,species,alert,bonus,speed', [
    (8, 'dwarf', False, -1, 30), (14, 'goliath', False, 2, 35),
    (14, 'elf', True, 4, 35), (8, 'elf', True, 1, 35),
])
def test_bonus_speed_from_validated_api_and_mcp(api, dex, species, alert, bonus, speed):
    client, token, store, access, snapshot = api
    char, request = create(client, token, snapshot, choices=choices(snapshot, dex=dex, species=species, alert=alert))
    read = get(client, token, char)
    combat = read['combat']
    assert combat['initiative_bonus'] == bonus
    assert combat['walk_speed_ft'] == speed
    assert combat['unavailable'] == {'initiative_bonus': None, 'walk_speed_ft': None, 'armor_class': 'game_state_not_initialized'}
    assert combat['character_version'] == 1 and combat['edition_id'] == char['edition_id']
    assert combat['catalog']['sha256'] == char['mechanics_sha256']
    assert combat['catalog']['version'] == '1.2.0'
    assert combat['catalog']['source_hashes'] == snapshot['data']['source_hashes']
    assert combat['sources']['license'] == 'CC BY 4.0'
    assert 'species/' + species in [source['ref'] for source in combat['sources']['references']]
    assert payload(tool(client, 'get_character', {'ident': char['id'].split('/')[-1]}, headers(token))) == read
    forged = {**request, 'operation_id': str(uuid4()), 'combat': {'initiative_bonus': 999}}
    assert client.post('/api/v1/characters', headers=headers(token), json=forged).status_code == 422


def test_progression_changes_restore_and_restart(api, identity):
    client, token, store, access, snapshot = api
    char, request = create(client, token, snapshot, choices=choices(snapshot, dex=8))
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    change = {'operation_id': str(uuid4()), 'expected_version': 1, 'choices': choices(snapshot, dex=14, species='goliath')}
    changed = client.patch(path + '/choices', headers=headers(token), json=change)
    assert changed.status_code == 200, changed.text
    assert get(client, token, char)['combat']['initiative_bonus'] == 2
    second = client.post(path + '/level-up', headers=headers(token), json=advance_request(snapshot, changed.json(), 2))
    assert second.status_code == 200, second.text
    assert get(client, token, char)['combat']['walk_speed_ft'] == 35
    third = client.post(path + '/level-up', headers=headers(token), json=advance_request(snapshot, second.json(), 3))
    assert third.status_code == 200, third.text
    unsupported = get(client, token, char)['combat']
    assert unsupported['initiative_bonus'] is None and unsupported['walk_speed_ft'] is None
    assert unsupported['unavailable']['initiative_bonus'] == 'unsupported_class_effects'
    restored = client.post(path + '/rollback', headers=headers(token), json={
        'operation_id': str(uuid4()), 'expected_version': 4, 'target_version': 2})
    assert restored.status_code == 200, restored.text
    before = get(client, token, char)['combat']
    assert before['initiative_bonus'] == 2 and before['character_version'] == 5
    reopened = create_app(identity[0], rules_transport=CatalogTransport(snapshot), access_gateway=access)
    with TestClient(reopened) as again:
        assert get(again, token, char)['combat'] == before


def test_state_conditions_armor_and_unknown_class(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot, choices=choices(snapshot))
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    version = 1

    def change(kind, **values):
        nonlocal version
        response = client.post(path + '/state', headers=headers(token), json={
            'kind': kind, 'operation_id': str(uuid4()), 'expected_version': version, **values})
        assert response.status_code == 200, response.text
        version = response.json()['version']
        return get(client, token, char)['combat']

    assert change('initialize')['initiative_bonus'] == 2
    assert change('add_condition', ref='condition/grappled')['walk_speed_ft'] is None
    assert change('remove_condition', ref='condition/grappled')['walk_speed_ft'] == 30
    assert change('damage', amount=100)['unavailable']['walk_speed_ft'] == 'character_incapacitated'
    assert change('heal', amount=100)['walk_speed_ft'] == 30
    # Level 1 monk: Unarmored Movement only comes at level 2 (YVE-537).
    monk, _ = create(client, token, snapshot, choices=choices(snapshot, cls='monk'))
    assert get(client, token, monk)['combat']['walk_speed_ft'] == 30


def test_game_catalog_exhaustion_via_real_routes(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version='1.3.1')
    app = create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=CurrentAccess())
    with TestClient(app) as client:
        char, _ = create(client, token, game_snapshot, choices=choices(game_snapshot, alert=True, species='goliath'))
        path = '/api/v1/characters/' + char['id'].split('/')[-1]
        initial = client.post(path + '/state', headers=headers(token), json={
            'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
        assert initial.status_code == 200, initial.text
        exhausted = client.post(path + '/state', headers=headers(token), json={
            'kind': 'exhaustion', 'delta': 2, 'expected_version': 2, 'operation_id': str(uuid4())})
        assert exhausted.status_code == 200, exhausted.text
        combat = get(client, token, char)['combat']
        # DEX14 +2, Alert proficiency +2, two exhaustion levels -4; speed35-10.
        assert combat['initiative_bonus'] == 0 and combat['walk_speed_ft'] == 25
        assert combat['catalog']['version'] == '1.3.1'
        restored = client.post(path + '/rollback', headers=headers(token), json={
            'target_version': 2, 'expected_version': 3, 'operation_id': str(uuid4())})
        assert restored.status_code == 200, restored.text
        # Historical rollback retains live-state debt by the existing state contract.
        assert get(client, token, char)['combat']['initiative_bonus'] == 0
        cleared = client.post(path + '/state', headers=headers(token), json={
            'kind': 'exhaustion', 'delta': -2, 'expected_version': 4, 'operation_id': str(uuid4())})
        assert cleared.status_code == 200, cleared.text
        assert get(client, token, char)['combat']['initiative_bonus'] == 4


def test_private_combat_projection_two_campaigns_and_scopes(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    foreign, _ = create(client, token, snapshot)
    campaigns = ['campaign/one', 'campaign/two']
    with Session(store.engine) as session:
        for character, campaign in zip((char, foreign), campaigns):
            row = session.get(Character, character['id'])
            row.campaign_ref = campaign
            row.owner_sub = 'user/bob'
            session.add(row)
        session.commit()
    campaign = campaigns[0]
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    access.roles[('user/alice', campaign)] = 'player'
    public = client.get(path, headers=headers(token, campaigns={campaign: 'player'})).json()
    assert 'combat' not in public and 'derived' not in public
    access.roles[('user/alice', campaign)] = 'gm'
    gm = headers(token, campaigns={campaign: 'gm'})
    assert 'combat' in client.get(path, headers=gm).json()
    access.roles[('service/table', campaign)] = 'gm'
    machine = headers(token, sub='service/table', token_use='service', roles=['service'], campaigns={campaign: 'gm'})
    assert 'combat' in client.get(path, headers=machine).json()
    assert client.get('/api/v1/characters/' + foreign['id'].split('/')[-1], headers=machine).status_code == 404
    assert client.get(path, headers={'Authorization': 'Bearer ' + token(scope=[])}).status_code == 403
    access.roles.clear()
    assert client.get(path, headers=machine).status_code == 404


def test_equipped_heavy_armor_requires_missing_movement_rule(api):
    client, token, store, access, snapshot = api
    value = choices(snapshot)
    value['equipment_alternatives']['class'] = 'A'
    # Strength 8, below the chain mail's 13: the catalogue holds no speed penalty rule.
    value['base_abilities']['strength'], value['base_abilities']['charisma'] = 8, 15
    value['background_increases'] = {'dexterity': 1, 'constitution': 2}
    char, _ = create(client, token, snapshot, choices=value)
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    response = client.post(path + '/state', headers=headers(token), json={
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    response = client.post(path + '/inventory/operations', headers=headers(token), json={
        'kind': 'equip', 'ref': 'equipment/chain-mail', 'equipped': True,
        'expected_version': 2, 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    combat = get(client, token, char)['combat']
    assert combat['initiative_bonus'] == 2
    assert combat['walk_speed_ft'] is None
    assert combat['unavailable']['walk_speed_ft'] == 'unsupported_armor_movement_effects'
    response = client.post(path + '/inventory/operations', headers=headers(token), json={
        'kind': 'equip', 'ref': 'equipment/chain-mail', 'equipped': False,
        'expected_version': 3, 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    assert get(client, token, char)['combat']['walk_speed_ft'] == 30
