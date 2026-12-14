"""Personnages prêts (CDC « Parcours jusqu'à la première séance et démo de recette », lot 0) : une fiche niveau 1
complète à partir d'un profil classe / espèce / historique, choix calculés sur le catalogue épinglé du service."""
from uuid import uuid4

import pytest

from rpg_characters.core.pregens import choices
from test_api_characters import api, headers  # noqa: F401  (fixtures partagées)
from test_skeleton import identity  # noqa: F401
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
    assert choices(progression_snapshot, 'class/fighter', 'species/dwarf', 'background/soldier') == \
        valid_choices(progression_snapshot)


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
