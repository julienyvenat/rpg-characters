"""Lot 9 (moteur de règles) : contexte de fiche pour rpg-rules et application des briques de la fiche."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from test_api_characters import CurrentAccess, create, headers
from test_creation_complete import valid_choices
from test_history import principal
from test_mcp_server import payload, tool
from test_skeleton import identity  # noqa: F401  (fixture)

RESOLUTION = {'lang': 'en', 'license': 'CC-BY-4.0', 'attribution': 'SRD 5.2.1',
              'data': {'edition_id': 'dnd5e-srd-5.2.1', 'version': '1.3.0', 'sha256': 'b' * 64,
                       'abilities': ['str', 'dex', 'con', 'int', 'wis', 'cha'],
                       # Shape of GET /resolution?lang=en: labels projected in the requested language.
                       'labels': {'str': 'Strength', 'dex': 'Dexterity', 'con': 'Constitution',
                                  'int': 'Intelligence', 'wis': 'Wisdom', 'cha': 'Charisma'}}}


class Transport:
    """Pinned mechanics plus the resolution catalogue, counting resolution reads (cache)."""
    def __init__(self, snapshot):
        self.snapshot, self.resolution, self.reads = snapshot, deepcopy(RESOLUTION), 0

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        if kind == 'resolution':
            self.reads += 1
            return deepcopy(self.resolution)
        assert version == self.snapshot['data']['version']
        return deepcopy(self.snapshot) | {'lang': lang}


@pytest.fixture
def api(identity, progression_snapshot):
    settings, token = identity
    transport = Transport(progression_snapshot)
    app = create_app(settings, rules_transport=transport, access_gateway=CurrentAccess())
    with TestClient(app) as client:
        yield client, token, app.state.characters, progression_snapshot, transport


def wizard(client, token, snapshot, store):
    char, _ = create(client, token, snapshot, choices=valid_choices(snapshot, cls='wizard'))
    ident = char['id'].split('/')[-1]
    owner = principal(scopes=('characters:read', 'characters:write', 'characters:state'))
    state = store.operate(owner, char['id'], {'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())}, snapshot)
    state = store.operate(owner, char['id'], {'kind': 'add_item', 'ref': 'equipment/component-pouch', 'quantity': 1,
                                              'expected_version': state['version'], 'operation_id': str(uuid4())}, snapshot)
    return char, ident, state


def test_rules_context_maps_the_sheet_onto_engine_identifiers(api):
    client, token, store, snapshot, transport = api
    char, ident, state = wizard(client, token, snapshot, store)
    response = client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token))
    assert response.status_code == 200, response.text
    context = response.json()
    creature = context['creature']
    abilities = snapshot['data']['mechanics']['rules']['abilities']
    progression = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['data']['progression']
    # Identifiers come from the engine's labels, scores from the sheet: nothing is recomputed here.
    assert creature['abilities'] == {RESOLUTION['data']['abilities'][i]: progression['abilities'][name]
                                     for i, name in enumerate(abilities)}
    assert creature['save_proficiencies'] == ['int', 'wis']
    assert creature['classes'] == [{'class': 'class/wizard', 'level': 1}] and creature['level'] == 1
    assert creature['species'] == progression['species_ref']  # charge transportée (CDC Butin, BU-10)
    assert creature['proficiency_bonus'] == 2
    assert creature['spell_slots'] == {'1': 2} and 'pact_slots' not in creature
    assert set(creature['prepared_spells']) >= set(progression['classes']['class/wizard']['spells']['prepared'])
    assert creature['inventory'] == [{'id': 'equipment/component-pouch', 'quantity': 1, 'ref': 'equipment/component-pouch',
                                      'name': 'component pouch', 'value_gp': 25.0}]
    assert creature['hit_points']['current'] == creature['hit_points']['max'] == state['state']['hp_current']
    assert context['character_version'] == state['version'] and context['unavailable'] == {}
    assert context['catalog']['resolution'] == {'version': '1.3.0', 'sha256': 'b' * 64}
    assert 'conditions' not in creature and 'position' not in creature  # held by the table
    assert payload(tool(client, 'get_rules_context', {'ident': ident}, headers(token))) == context
    assert transport.reads == 1  # cached resolution catalogue

    transport.resolution['data']['labels']['dex'] = 'Agility'
    client.app.state.rules.engine.dispose()
    from sqlmodel import Session, select
    from rpg_characters.core.rules import CachedRules
    with Session(client.app.state.rules.engine) as session:
        for row in session.exec(select(CachedRules)).all():
            session.delete(row)
        session.commit()
    degraded = client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token)).json()
    assert degraded['unavailable'] == {'abilities': 'ability_labels_mismatch'} and 'abilities' not in degraded['creature']


def test_rules_context_gives_the_darkvision_of_the_species(api):
    """MV-15: the table reads the darkvision range on the sheet; it comes from the engine's catalogue (1.5.0)."""
    client, token, store, snapshot, transport = api
    char, ident, _ = wizard(client, token, snapshot, store)
    species = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['data']['progression']['species_ref']
    assert 'darkvision_ft' not in client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token)).json()['creature']
    transport.resolution['data']['light'] = {'species_darkvision_ft': {species: 60}}
    from sqlmodel import Session, select
    from rpg_characters.core.rules import CachedRules
    with Session(client.app.state.rules.engine) as session:
        for row in session.exec(select(CachedRules)).all():
            session.delete(row)
        session.commit()
    context = client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token)).json()
    assert context['creature']['darkvision_ft'] == 60
    # Passive Perception: 10 + the Perception check bonus the sheet already computes (MV-23).
    bonus = client.get(f'/api/v1/characters/{ident}/check-bonus', params={'check': 'skill/perception'},
                       headers=headers(token)).json()['bonus']
    assert context['creature']['passive_perception'] == 10 + bonus


def test_rules_effects_spend_slots_and_consume_items_only_when_confirmed(api):
    client, token, store, snapshot, _ = api
    char, ident, state = wizard(client, token, snapshot, store)
    path = f'/api/v1/characters/{ident}/rules-effects'
    spend = {'brick': 'resource.spend', 'creature': 'pc', 'resource': 'spell_slot', 'slot_level': 1}
    consume = {'brick': 'item.consume', 'creature': 'pc', 'item': 'equipment/component-pouch', 'quantity': 1, 'spell': 'spell/x'}
    version = state['version']
    unconfirmed = {'operation_id': str(uuid4()), 'expected_version': version, 'effects': [spend, consume]}
    assert client.post(path, headers=headers(token), json=unconfirmed).status_code == 422
    for bad in ({**spend, 'resource': 'free'}, {**spend, 'slot_level': 0}, {'brick': 'effect.death'},
                {**consume, 'item': 'equipment/component-pouch#instance'}):
        body = {'operation_id': str(uuid4()), 'expected_version': version, 'effects': [bad], 'confirmed': True}
        assert client.post(path, headers=headers(token), json=body).status_code == 422
    assert client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['version'] == version

    command = {**unconfirmed, 'confirmed': True}
    applied = client.post(path, headers=headers(token), json=command)
    assert applied.status_code == 200, applied.text
    receipt = applied.json()
    assert receipt['version'] == version + 2
    assert [op['kind'] for op in receipt['applied']] == ['spend_slot', 'consume_item']
    sheet = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()
    assert sheet['state']['spell_slots'][0] == 1 and sheet['state']['inventory'] == []
    assert client.post(path, headers=headers(token), json=command).json() == receipt  # idempotent retry
    context = client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token)).json()
    assert context['creature']['spell_slots'] == {'1': 1} and context['creature']['inventory'] == []
    again = {'operation_id': str(uuid4()), 'expected_version': version + 2, 'effects': [consume], 'confirmed': True}
    assert client.post(path, headers=headers(token), json=again).status_code == 422  # nothing left to consume
    mcp = {'expected_version': version + 2, 'operation_id': str(uuid4()), 'effects': [spend]}
    result = payload(tool(client, 'apply_rules_effects', {'ident': ident, 'body': mcp}, headers(token)))
    assert result['version'] == version + 3
    hp = sheet['state']['hp_current']
    hurt = {'operation_id': str(uuid4()), 'expected_version': version + 3,
            'effects': [{'brick': 'outcome.damage', 'creature': 'pc', 'total': 3}, {'brick': 'outcome.healing', 'creature': 'pc', 'total': 1},
                        {'brick': 'outcome.damage', 'creature': 'pc', 'total': 0}]}
    receipt = client.post(path, headers=headers(token), json=hurt).json()
    assert [op['kind'] for op in receipt['applied']] == ['damage', 'heal'] and receipt['state']['hp_current'] == hp - 2


def test_rules_context_requires_full_read(api):
    client, token, store, snapshot, _ = api
    char, ident, _ = wizard(client, token, snapshot, store)
    other = headers(token, sub='user/bob')
    assert client.get(f'/api/v1/characters/{ident}/rules-context', headers=other).status_code in (403, 404)
    body = {'operation_id': str(uuid4()), 'expected_version': 3,
            'effects': [{'brick': 'resource.spend', 'resource': 'spell_slot', 'slot_level': 1}]}
    assert client.post(f'/api/v1/characters/{ident}/rules-effects', headers=other, json=body).status_code in (403, 404)
