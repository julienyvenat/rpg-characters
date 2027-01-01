"""Personnages prêts (CDC « Parcours jusqu'à la première séance et démo de recette », lot 0) : une fiche niveau 1
complète à partir d'un profil classe / espèce / historique, choix calculés sur le catalogue épinglé du service."""
from uuid import uuid4

import pytest

from rpg_characters.core.pregens import choices
from test_api_characters import api, headers  # noqa: F401  (fixtures partagées)
from test_skeleton import identity  # noqa: F401
from test_rules_context import api as rules_api  # noqa: F401  (catalogue complet, état de jeu)
from test_creation_complete import valid_choices

# Les quatre personnages prêts de la démo de recette (paquet de démo du codex).
DEMO_BUILDS = [('fighter', 'dwarf', 'soldier'), ('wizard', 'human', 'sage'),
               ('rogue', 'halfling', 'criminal'), ('cleric', 'elf', 'acolyte')]


def pregen(profile, **changes):
    cls, species, background = profile
    value = {'name': 'Brunhild', 'expected_version': 0, 'operation_id': str(uuid4()),
             'build': {'class_ref': 'class/' + cls, 'species_ref': 'species/' + species,
                       'background_ref': 'background/' + background}}
    value.update(changes)
    return value


def test_choices_are_those_of_the_creation_matrix(progression_snapshot):
    """Mêmes choix que la matrice de création, sauf l'équipement : celui de départ, pas l'or (YVE-537)."""
    built = choices(progression_snapshot, 'class/fighter', 'species/dwarf', 'background/soldier')
    assert built['equipment_alternatives'] == {'class': 'A', 'background': 'A'}
    assert built['equipment_choices'] == {'class': {}, 'background': {}}
    expected = valid_choices(progression_snapshot)
    assert {k: v for k, v in built.items() if not k.startswith('equipment_')} == \
        {k: v for k, v in expected.items() if not k.startswith('equipment_')}


@pytest.mark.parametrize('build', DEMO_BUILDS)
def test_demo_builds_create_complete_level_one_sheets(api, build):
    client, token, _, _, _ = api
    response = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(build))
    assert response.status_code == 201, response.text
    sheet = response.json()
    assert sheet['name'] == 'Brunhild' and sheet['owner_sub'] == 'user/alice'
    origin = sheet['data'].get('creation', sheet['data'])
    assert (origin['class_ref'], origin['species_ref']) == ('class/' + build[0], 'species/' + build[1])
    assert sheet['derived']['total_level'] == 1


def test_replay_returns_the_same_sheet_and_conflicts_on_change(api):
    client, token, _, _, _ = api
    value = pregen(DEMO_BUILDS[0])
    first = client.post('/api/v1/characters/pregen', headers=headers(token), json=value)
    assert client.post('/api/v1/characters/pregen', headers=headers(token), json=value).json() == first.json()
    changed = {**value, 'build': {**value['build'], 'class_ref': 'class/wizard'}}
    assert client.post('/api/v1/characters/pregen', headers=headers(token), json=changed).status_code == 409


@pytest.mark.parametrize('build', [{'class_ref': 'class/necromancer', 'species_ref': 'species/dwarf',
                                    'background_ref': 'background/soldier'},
                                   {'class_ref': 'class/fighter', 'species_ref': 'species/dwarf',
                                    'background_ref': 'background/pirate'}])
def test_unknown_build_is_refused(api, build):
    client, token, _, _, _ = api
    response = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(DEMO_BUILDS[0], build=build))
    assert response.status_code == 422, response.text


def test_a_catalogue_inconsistency_is_not_disguised_as_an_unknown_build(progression_snapshot):
    import rpg_characters.core.pregens as pregens
    broken = {'data': {'mechanics': {'rules': {**progression_snapshot['data']['mechanics']['rules'], 'creation': {
        **progression_snapshot['data']['mechanics']['rules']['creation'], 'feats': {}}}}}}
    assert pregens.known(broken, 'class/fighter', 'species/dwarf', 'background/soldier')
    with pytest.raises(KeyError):
        choices(broken, 'class/fighter', 'species/dwarf', 'background/soldier')


def test_requires_write_scope(api):
    client, token, _, _, _ = api
    read_only = {'Authorization': 'Bearer ' + token(scope=['characters:read'])}
    assert client.post('/api/v1/characters/pregen', headers=read_only, json=pregen(DEMO_BUILDS[0])).status_code == 403


# YVE-537 : Julien a reçu Pippa et Brunhild sans arme, sans armure, CA vide et 0 attaque. Un personnage prêt part avec
# l'équipement de départ de sa classe et de son historique (option A des règles), armure et bouclier portés.
@pytest.mark.parametrize('build', DEMO_BUILDS)
def test_demo_builds_are_ready_to_fight(rules_api, build):
    from test_roll_options import OWNER
    client, token, store, snapshot, _ = rules_api
    sheet = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(build)).json()
    store.operate(OWNER, sheet['id'], {'kind': 'initialize', 'expected_version': sheet['version'], 'wear_armor': True,
                                       'operation_id': str(uuid4())}, snapshot)
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    body = client.get(path, headers=headers(token)).json()
    entities = snapshot['data']['mechanics']['entities']
    inventory = body['state']['inventory']
    assert any(entities[slot['ref'].split('#')[0]]['data'].get('category') == 'weapon' for slot in inventory), inventory
    worn = [slot['ref'] for slot in inventory if slot['equipped']]
    trained = entities['class/' + build[0]]['data']['armor_training']
    packed = [slot['ref'] for slot in inventory if entities[slot['ref'].split('#')[0]]['data'].get('category') == 'armor']
    assert sorted(worn) == sorted(packed) and (bool(packed) == bool(trained)), (worn, packed)
    combat = body['combat']
    assert type(combat['armor_class']) is int and combat['armor_class'] >= 10, combat
    assert type(combat['initiative_bonus']) is int and type(combat['walk_speed_ft']) in (int, float), combat
    attacks = client.get(path + '/roll-options', headers=headers(token)).json()['attacks']
    weapons = [attack for attack in attacks if attack['kind'] == 'weapon']
    assert weapons and all(type(a['attack_bonus']) is int and a['damage'] for a in weapons), attacks


def test_fighter_wears_chain_mail(rules_api):
    """Brunhild : cotte de mailles (16, sans Dex), Force 17 ≥ 13 : vitesse de naine intacte."""
    from test_roll_options import OWNER
    client, token, store, snapshot, _ = rules_api
    sheet = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(DEMO_BUILDS[0])).json()
    store.operate(OWNER, sheet['id'], {'kind': 'initialize', 'expected_version': sheet['version'], 'wear_armor': True,
                                       'operation_id': str(uuid4())}, snapshot)
    combat = client.get('/api/v1/characters/' + sheet['id'].split('/')[-1], headers=headers(token)).json()['combat']
    assert combat['armor_class'] == 16 and combat['walk_speed_ft'] == 30, combat


def test_initialize_without_wear_armor_keeps_the_former_state_and_replays(rules_api):
    """Les fiches initialisées avant YVE-537 (requête sans `wear_armor`) se rejouent à l'identique : rien n'est porté, et
    l'état reste modifiable (le journal recalcule l'état initial depuis la requête enregistrée)."""
    from test_roll_options import OWNER
    client, token, store, snapshot, _ = rules_api
    sheet = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(DEMO_BUILDS[3])).json()
    state = store.operate(OWNER, sheet['id'], {'kind': 'initialize', 'expected_version': sheet['version'],
                                               'operation_id': str(uuid4())}, snapshot)
    assert not any(slot['equipped'] for slot in state['state']['inventory'])
    hurt = store.operate(OWNER, sheet['id'], {'kind': 'damage', 'amount': 1, 'expected_version': state['version'],
                                              'operation_id': str(uuid4())}, snapshot)
    assert hurt['version'] == state['version'] + 1
    worn = client.post('/api/v1/characters/pregen', headers=headers(token), json=pregen(DEMO_BUILDS[3])).json()
    state = store.operate(OWNER, worn['id'], {'kind': 'initialize', 'expected_version': worn['version'], 'wear_armor': True,
                                              'operation_id': str(uuid4())}, snapshot)
    assert sorted(s['ref'] for s in state['state']['inventory'] if s['equipped']) == ['equipment/chain-shirt', 'equipment/shield']
    hurt = store.operate(OWNER, worn['id'], {'kind': 'damage', 'amount': 1, 'expected_version': state['version'],
                                             'operation_id': str(uuid4())}, snapshot)
    assert hurt['version'] == state['version'] + 1
