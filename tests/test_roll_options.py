"""CDC Jets en un clic, lot 1 (JU-1, JU-4, JU-8) : jets disponibles de la fiche et jet d20 avec avantage."""
from uuid import uuid4

from test_api_characters import create, headers
from test_campaign_operations import CAMPAIGN, attached, game_api  # noqa: F401  (fixture)
from test_creation_complete import valid_choices
from test_history import principal
from test_mcp_server import payload, tool
from test_rules_context import api  # noqa: F401  (fixture)
from test_skeleton import identity  # noqa: F401  (fixture)
from test_table_flow import started

OWNER = principal(scopes=('characters:read', 'characters:write', 'characters:state'))


def initialized(client, token, snapshot, store, cls):
    choices = valid_choices(snapshot, cls=cls)
    choices['equipment_alternatives']['class'] = 'A'  # starting weapons rather than gold
    char, _ = create(client, token, snapshot, choices=choices)
    state = store.operate(OWNER, char['id'], {'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())}, snapshot)
    for ref in ('equipment/longbow', 'equipment/dagger'):
        state = store.operate(OWNER, char['id'], {'kind': 'add_item', 'ref': ref, 'quantity': 1,
                                                  'expected_version': state['version'], 'operation_id': str(uuid4())}, snapshot)
    return char, '/api/v1/characters/' + char['id'].split('/')[-1]


def test_roll_options_list_checks_weapon_attacks_and_spell_attack(api):
    client, token, store, snapshot, _ = api
    rules = snapshot['data']['mechanics']['rules']
    fighter, path = initialized(client, token, snapshot, store, 'fighter')
    response = client.get(path + '/roll-options', headers=headers(token))
    assert response.status_code == 200, response.text
    options = response.json()
    progression = client.get(path, headers=headers(token)).json()['data']['progression']
    modifier = {name: rules['ability_modifiers'][str(score)] for name, score in progression['abilities'].items()}
    proficiency = rules['proficiency_by_level']['1']
    # Same bonuses as /check-bonuses: the list is what the sheet can roll in one gesture.
    bonuses = client.get(path + '/check-bonuses', headers=headers(token)).json()['items']
    assert [(c['check'], c['bonus']) for c in options['checks']] == [(c['check'], c['bonus']) for c in bonuses]
    assert {'skill/perception', 'save/dexterity', 'ability/strength', 'initiative'} <= {c['check'] for c in options['checks']}
    # The ability of a skill goes with it: the engine rolls Perception as a Wisdom check.
    assert next(c for c in options['checks'] if c['check'] == 'skill/perception')['ability'] == 'wisdom'
    attacks = {attack['ref']: attack for attack in options['attacks']}
    # Starting weapons, plus a ranged one (Archery) and a finesse one.
    entities = snapshot['data']['mechanics']['entities']
    assert {entities[ref]['data']['weapon_type'] for ref in attacks} == {'melee', 'ranged'}, attacks
    # The test fighter took Archery: +2 on the longbow only, never on the thrown dagger.
    assert progression['classes']['class/fighter']['choices']['fighting_style'] == ['feat/archery']
    assert attacks['equipment/longbow']['attack_bonus'] == modifier['dexterity'] + proficiency + 2
    assert attacks['equipment/longbow']['range'] == {'normal': 150, 'long': 600} and attacks['equipment/dagger']['range']['normal'] == 20
    for ref, attack in attacks.items():
        item = snapshot['data']['mechanics']['entities'][ref]['data']
        finesse = any(p['key'] == 'finesse' for p in item['properties'])
        ranged = item['weapon_type'] == 'ranged'
        ability = 'dexterity' if ranged else max(('strength', 'dexterity') if finesse else ('strength',), key=modifier.get)
        archery = 2 if ranged and 'feat/archery' in progression['classes']['class/fighter']['choices'].get('fighting_style', []) else 0
        # Fighter: simple and martial weapons are proficient.
        assert attack['kind'] == 'weapon' and attack['ability'] == ability
        assert attack['attack_bonus'] == modifier[ability] + proficiency + archery, (ref, attack)
        assert attack['damage'] == [{'dice': item['damage']['dice'], 'bonus': modifier[ability], 'damage_type': item['damage']['type']}]
        assert attack['unavailable'] is None and isinstance(attack['name'], str)
    assert not [a for a in options['attacks'] if a['kind'] == 'spell']

    wizard, path = initialized(client, token, snapshot, store, 'wizard')
    spell = [a for a in client.get(path + '/roll-options', headers=headers(token)).json()['attacks'] if a['kind'] == 'spell']
    progression = client.get(path, headers=headers(token)).json()['data']['progression']
    intelligence = rules['ability_modifiers'][str(progression['abilities']['intelligence'])]
    assert spell == [{'id': 'spell_attack:class/wizard', 'kind': 'spell', 'class': 'class/wizard', 'ability': 'intelligence',
                      'attack_bonus': rules['spellcasting']['attack_base'] + proficiency + intelligence, 'unavailable': None}]


def test_roll_options_follow_sheet_permissions_and_mcp(game_api):
    client, token, store, access, snapshot, char, path, owner = started(game_api)
    assert client.get(path + '/roll-options', headers=owner).status_code == 200
    carol = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    assert client.get(path + '/roll-options', headers=carol).status_code == 403
    listed = payload(tool(client, 'list_roll_options', {'ident': path.split('/')[-1]}, owner))
    assert listed['checks'] and listed['character_version'] >= 1


def test_roll_with_advantage_keeps_the_right_die_and_refuses_impossible_dice(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    check = 'skill/perception'
    bonus = client.get(path + '/check-bonus', headers=owner, params={'check': check}).json()['bonus']

    def roll(**body):
        return client.post(path + '/rolls', headers=owner, json={'operation_id': str(uuid4()), 'check': check, **body})

    advantage = roll(mode='manual', roll_mode='advantage', dice=[4, 17])
    assert advantage.status_code == 201, advantage.text
    result = advantage.json()
    assert result['dice'] == [4, 17] and result['natural'] == 17 and result['total'] == 17 + bonus
    assert result['roll_mode'] == 'advantage' and 'crit' not in result
    assert roll(mode='manual', roll_mode='disadvantage', dice=[4, 17]).json()['natural'] == 4
    automatic = roll(mode='auto', roll_mode='advantage').json()
    assert len(automatic['dice']) == 2 and automatic['natural'] == max(automatic['dice'])
    # A test never crits (SRD 5.2.1): a natural 20 is just its total.
    assert 'crit' not in roll(mode='manual', natural=20).json()
    for bad in ({'mode': 'manual', 'roll_mode': 'advantage', 'dice': [23, 4]}, {'mode': 'manual', 'roll_mode': 'advantage', 'dice': [4]},
                {'mode': 'manual', 'roll_mode': 'advantage', 'natural': 4}, {'mode': 'auto', 'roll_mode': 'advantage', 'dice': [4, 5]},
                {'mode': 'manual', 'natural': 23}, {'mode': 'manual', 'dice': [4, 5]}):
        assert roll(**bad).status_code == 422, bad
    mcp = payload(tool(client, 'roll_check', {'ident': path.split('/')[-1], 'check': check, 'mode': 'manual',
                                               'roll_mode': 'disadvantage', 'dice': [9, 3], 'operation_id': str(uuid4())}, owner))
    assert mcp['natural'] == 3 and mcp['total'] == 3 + bonus


def test_multiclass_weapon_attack_is_unavailable_rather_than_approximate(api):
    client, token, store, snapshot, _ = api
    fighter, path = initialized(client, token, snapshot, store, 'fighter')
    from sqlmodel import Session
    from rpg_characters.core.character import Character
    with Session(store.engine) as session:
        row = session.get(Character, fighter['id'])
        data = dict(row.data)
        progression = dict(data['progression'])
        progression['classes'] = {**progression['classes'], 'class/wizard': {'choices': {}, 'spells': {'cantrips': [], 'prepared': []}}}
        row.data = {**data, 'progression': progression}
        session.add(row)
        session.commit()
    attacks = client.get(path + '/roll-options', headers=headers(token)).json()['attacks']
    weapons = [a for a in attacks if a['kind'] == 'weapon']
    assert weapons and all(a['attack_bonus'] is None and a['unavailable'] == 'unsupported_multiclass_weapon_training' for a in weapons)


def test_normal_roll_keeps_the_request_hash_of_receipts_written_before_advantage():
    """A receipt stored before roll_mode existed is replayed, not refused with 409: same hashed body for a normal roll."""
    from rpg_characters.core.table_flow import RollRequest
    operation = str(uuid4())
    before = {'operation_id': operation, 'check': 'skill/perception', 'mode': 'manual', 'natural': 12}
    assert RollRequest(**before).digest_body() == before
    assert RollRequest(**before, roll_mode='normal').digest_body() == before
    assert 'roll_mode' in RollRequest(operation_id=operation, check='skill/perception', mode='auto', roll_mode='advantage').digest_body()
