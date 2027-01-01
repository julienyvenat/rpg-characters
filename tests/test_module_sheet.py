"""YVE-505 (CDC Systèmes de règles multiples, SR-1 et SR-3) : une fiche Starfinder 2e de niveau 1 construite depuis la
facette `character_creation` du module de règles, avec son bloc `combat` ; la 5e ne change pas."""
from copy import deepcopy
import re
from uuid import uuid4

import pytest
from sqlmodel import Session

from rpg_characters.core.character import Character
from rpg_characters.core.module_sheet import UNCOMPUTED, build, default_choices
from rpg_characters.core.repository import CreateCharacter, CreatePregen
from support.rules_module import SF2E, SF_FACETS
from test_api_characters import headers
from test_text_sheet import as_, campaign_with, text_api  # noqa: F401  (fixture)
from test_frontend_join import join_ui  # noqa: F401  (fixture)
from test_skeleton import identity  # noqa: F401  (fixture)

REPLY = SF_FACETS['character_creation/en']
CREATION, ABILITIES = REPLY['data']['data'], SF_FACETS['abilities_skills/en']['data']['data']
SOLDIER = {'ancestry_ref': 'ancestry/human', 'heritage_ref': 'heritage/urbanite-human',
           'background_ref': 'background/bounty-hunter', 'class_ref': 'class/soldier',
           'class_options': {'fightingStyle': 'feature/bombard'}, 'ancestry_boosts': ['con', 'dex'],
           'background_boosts': ['con', 'str'], 'key_attribute': 'con', 'free_boosts': ['con', 'dex', 'wis', 'str'],
           'skills': ['acrobatics', 'athletics', 'computers'], 'ancestry_feat': 'feat/adapted-augmentations',
           'class_feat': 'feat/quick-swap', 'armor_ref': 'armor/carbon-skin', 'weapons': []}


def built(choices, reply=REPLY):
    creation = reply['data']['data']
    return build(choices, creation, ABILITIES, module=reply['data']['module'], license=reply['license'],
                 attribution=reply['attribution'], names=creation['names'])


def test_level_one_soldier_from_the_module():
    data, derived = built(SOLDIER)
    assert data == {'module_choices': SOLDIER}
    assert derived['attributes'] == {'str': 2, 'dex': 2, 'con': 4, 'int': 0, 'wis': 1, 'cha': 0}
    # PV : ascendance 8 + classe 10 + CON ; CA : 10 + DEX (plafond de l'armure 4) + armure 1 + qualifié (2 + niveau).
    assert (derived['hp_max'], derived['armor_class'], derived['speed_ft']) == (22, 16, 25)
    assert derived['perception'] == derived['initiative'] == 1 + 3  # SAG + qualifié
    assert derived['saves'] == {'fortitude': 4 + 5, 'reflex': 2 + 3, 'will': 1 + 5}
    assert derived['skills']['intimidation'] == {'rank': 1, 'bonus': 3} and derived['skills']['crafting']['rank'] == 0
    assert derived['skills']['survival']['rank'] == 1  # historique
    assert derived['lore'] == [{'name': 'Underworld Lore', 'rank': 1, 'bonus': 3}]
    assert derived['unavailable'] == {} and 'feat/experienced-tracker' in derived['feats']
    names = derived['names']
    assert (names['class/soldier'], names['ancestry/human'], names['feature/bombard']) == ('Soldier', 'Human', 'Bombard')
    assert derived['provenance']['license'] == 'ORC' and 'Paizo' in derived['provenance']['attribution']


def test_heavy_armor_slows_unless_strong_enough():
    _, derived = built(SOLDIER | {'armor_ref': 'armor/aegis-series'})
    assert (derived['armor_class'], derived['speed_ft']) == (10 + 0 + 6 + 3, 25 - 10)  # FOR 2 < 3
    strong = SOLDIER | {'armor_ref': 'armor/aegis-series', 'free_boosts': ['con', 'dex', 'wis', 'str'],
                        'background_boosts': ['str', 'con'], 'ancestry_boosts': ['str', 'con']}
    assert built(strong)[1]['attributes']['str'] == 3 and built(strong)[1]['speed_ft'] == 25 - 5
    # Malus d'armure aux tests (-3) sur les compétences de FOR et de DEX tant que la FOR n'atteint pas 3 (revue YVE-505).
    light, heavy = built(SOLDIER | {'armor_ref': None})[1]['skills'], derived['skills']
    for skill in ('acrobatics', 'athletics', 'stealth', 'thievery', 'piloting'):
        assert heavy[skill]['bonus'] == light[skill]['bonus'] - 3, skill
    assert heavy['intimidation'] == light['intimidation'] and heavy['computers'] == light['computers']
    assert built(strong)[1]['skills']['stealth']['bonus'] == built(strong | {'armor_ref': None})[1]['skills']['stealth']['bonus']


def test_flexible_armor_and_armor_without_strength_value():
    creation = deepcopy(CREATION)
    creation['armor']['armor/aegis-series'] |= {'flexible': True}
    reply = deepcopy(REPLY)
    reply['data']['data'] = creation
    skills = built(SOLDIER | {'armor_ref': 'armor/aegis-series'}, reply)[1]['skills']
    plain = built(SOLDIER | {'armor_ref': None})[1]['skills']
    assert skills['athletics'] == plain['athletics'] and skills['stealth']['bonus'] == plain['stealth']['bonus'] - 3
    creation['armor']['armor/aegis-series'] |= {'strength': None}
    _, derived = built(SOLDIER | {'armor_ref': 'armor/aegis-series'}, reply)
    assert derived['speed_ft'] == 15  # pas de FOR d'armure : aucun allègement, pas d'erreur
    del creation['armor']['armor/aegis-series']['check_penalty']
    _, derived = built(SOLDIER | {'armor_ref': 'armor/aegis-series'}, reply)
    assert derived['skills'] is None and derived['unavailable'] == {'skills': UNCOMPUTED}


@pytest.mark.parametrize('change', [
    {'heritage_ref': 'heritage/networked-android'},          # héritage d'une autre ascendance
    {'ancestry_boosts': ['con', 'con']},                      # deux primes au même attribut dans une source
    {'free_boosts': ['con', 'dex', 'wis']},                   # quatre primes libres
    {'key_attribute': 'dex'},                                 # pas un attribut clé du soldat
    {'class_options': {}},                                    # style de combat manquant
    {'class_options': {'fightingStyle': 'feature/ghost'}},    # option d'une autre classe
    {'skills': ['acrobatics', 'athletics']},                  # une compétence de moins
    {'skills': ['acrobatics', 'athletics', 'intimidation']},  # déjà qualifié par la classe
    {'class_feat': 'feat/quip'},                              # don d'une autre classe
    {'ancestry_feat': 'feat/emotionless'},                    # don d'une autre ascendance
    {'armor_ref': 'armor/unknown'},
    {'ancestry_boosts': ['con', 'dex'], 'background_boosts': ['con', 'con']},
])
def test_choices_outside_the_module_are_refused(change):
    with pytest.raises(ValueError):
        built(SOLDIER | change)


def test_feat_prerequisite_is_checked():
    envoy = default_choices(CREATION, ABILITIES, class_ref='class/envoy', ancestry_ref='ancestry/human',
                            background_ref='background/bounty-hunter')
    skills = [s for s in envoy['skills'] if s != 'deception'][:len(envoy['skills']) - 1]
    other = next(s['id'] for s in ABILITIES['skills'] if s['id'] not in skills + ['deception', 'survival'])
    _, derived = built(envoy | {'class_feat': 'feat/pardon-me', 'skills': skills + ['deception']})
    # L'Envoy porte lui-même une compétence au choix, non calculée par le module (revue YVE-505).
    assert derived['skills'] is None and 'skills' in derived['unavailable']
    with pytest.raises(ValueError):
        built(envoy | {'class_feat': 'feat/pardon-me', 'skills': skills + [other]})


def test_uncomputed_effects_leave_values_unavailable():
    # Versatile Human : un don général au choix, que le module ne calcule pas (`affects` = *).
    _, derived = built(SOLDIER | {'heritage_ref': 'heritage/versatile-human'})
    assert set(derived['unavailable']) == {'perception', 'saves', 'hp', 'ac', 'speed', 'skills'}
    assert derived['hp_max'] is derived['initiative'] is derived['speed_ft'] is derived['skills'] is None
    assert set(derived['unavailable'].values()) == {UNCOMPUTED}
    # Skilled Human : une compétence de plus, au choix : seules les compétences sont touchées.
    _, derived = built(SOLDIER | {'heritage_ref': 'heritage/skilled-human'})
    assert derived['unavailable'] == {'skills': UNCOMPUTED} and derived['initiative'] == 4


def test_ready_made_choices_are_valid_for_every_class_and_ancestry():
    for cls in CREATION['classes']:
        for ancestry in CREATION['ancestries']:
            choices = default_choices(CREATION, ABILITIES, class_ref=cls, ancestry_ref=ancestry,
                                      background_ref='background/bounty-hunter')
            _, derived = built(choices)
            assert derived['initiative'] is not None and derived['speed_ft'] == 25, (cls, ancestry)
            assert derived['attributes'][CREATION['classes'][cls]['key_attributes'][0]] >= 3, (cls, ancestry)


def test_create_character_variants_with_module_choices():
    base = {'name': 'Nadia', 'expected_version': 0, 'operation_id': str(uuid4())}
    value = CreateCharacter.model_validate(base | {'edition_id': SF2E, 'module_choices': SOLDIER})
    assert value.variant() == {'choices', 'text_sheet'}
    for invalid in ({'module_choices': SOLDIER}, {'edition_id': SF2E, 'module_choices': SOLDIER, 'text_sheet': 'x'},
                    {'edition_id': SF2E, 'module_choices': SOLDIER | {'skills': ['Bad Skill']}}):
        with pytest.raises(ValueError):
            CreateCharacter.model_validate(base | invalid)
    build = {'class_ref': 'class/soldier', 'ancestry_ref': 'ancestry/human', 'background_ref': 'background/bounty-hunter'}
    assert CreatePregen.model_validate(base | {'edition_id': SF2E, 'build': build})
    with pytest.raises(ValueError):
        CreatePregen.model_validate(base | {'build': build})


def sf_body(campaign, **changes):
    return {'name': 'Nadia Orsel', 'expected_version': 0, 'operation_id': str(uuid4()), 'edition_id': SF2E,
            'campaign_ref': campaign, 'module_choices': SOLDIER} | changes


def accepted_by_the_table(sheet):
    """The checks of rpg-table `combat.mechanics` on a character's `combat` block."""
    combat = sheet['combat']
    assert combat['schema_version'] == '1' and combat['edition_id'] == SF2E
    assert combat['character_version'] == sheet['version'] and re.fullmatch(r'[0-9a-f]{64}', combat['catalog']['sha256'])
    assert combat['capabilities']['scope'] == 'effective_passive_parameters_within_reviewed_coverage'
    assert combat['sources']['license'] == 'ORC' and combat['sources']['attribution']
    return combat['initiative_bonus'], combat['walk_speed_ft']


def test_campaign_sheet_with_combat_block(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, SF2E)
    alice, bob, gm = (as_(token, sub, campaign, role) for sub, role in
                      (('user/alice', 'player'), ('user/bob', 'player'), ('user/gm', 'gm')))
    body = sf_body(campaign)
    created = client.post('/api/v1/characters', headers=alice, json=body)
    assert created.status_code == 201, created.text
    sheet = created.json()
    assert sheet['sheet_mode'] == 'rules' and sheet['adapter_version'] == 'module-1.1.0'
    assert sheet['mechanics_sha256'] == REPLY['data']['module']['sha256'] and sheet['data'] == {'module_choices': SOLDIER}
    assert accepted_by_the_table(sheet) == (4, 25)
    assert sheet['combat']['armor_class'] == sheet['derived']['armor_class'] is not None  # YVE-537
    # Même opération : même fiche ; autres choix sous la même opération : conflit.
    assert client.post('/api/v1/characters', headers=alice, json=body).json()['id'] == sheet['id']
    other = body | {'module_choices': SOLDIER | {'armor_ref': None}}
    assert client.post('/api/v1/characters', headers=alice, json=other).status_code == 409
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    for reader in (alice, gm):
        assert accepted_by_the_table(client.get(path, headers=reader).json()) == (4, 25)
    public = client.get(path, headers=bob).json()
    assert set(public) == {'id', 'name', 'description_public', 'level', 'class_ref', 'species_ref', 'sheet_mode'}
    assert public['sheet_mode'] == 'rules' and 'SOLDIER' not in str(public).upper()
    for wrong in (SOLDIER | {'skills': ['acrobatics']}, SOLDIER | {'heritage_ref': 'heritage/networked-android'},
                  SOLDIER | {'class_feat': 'feat/unknown'}):
        refused = client.post('/api/v1/characters', headers=alice, json=sf_body(campaign, module_choices=wrong))
        assert refused.status_code == 422, refused.text
    patched = client.patch(path, headers=alice, json={'name': 'Nadia', 'expected_version': 1, 'operation_id': str(uuid4())})
    assert patched.status_code == 200, patched.text
    assert accepted_by_the_table(patched.json()) == (4, 25) and patched.json()['combat']['character_version'] == 2


def test_uncomputed_initiative_is_not_offered_to_the_table(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, SF2E)
    alice = as_(token, 'user/alice', campaign, 'player')
    body = sf_body(campaign, module_choices=SOLDIER | {'heritage_ref': 'heritage/versatile-human'})
    combat = client.post('/api/v1/characters', headers=alice, json=body).json()['combat']
    assert combat['initiative_bonus'] is combat['walk_speed_ft'] is None
    assert combat['unavailable'] == {'initiative_bonus': UNCOMPUTED, 'walk_speed_ft': UNCOMPUTED, 'armor_class': UNCOMPUTED}


def test_5e_mechanics_refuse_a_module_sheet(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, SF2E)
    alice = as_(token, 'user/alice', campaign, 'player')
    sheet = client.post('/api/v1/characters', headers=alice, json=sf_body(campaign)).json()
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    op = lambda **body: {'operation_id': str(uuid4()), 'expected_version': 1} | body  # noqa: E731
    calls = [('post', '/state', op(kind='initialize')), ('post', '/state', op(kind='damage', amount=1)),
             ('post', '/rolls', {'operation_id': str(uuid4()), 'check': 'ability/strength', 'mode': 'auto'}),
             ('get', '/check-bonus?check=ability/strength', None), ('get', '/check-bonuses', None),
             ('get', '/rules-context', None), ('post', '/level-up', op(change={})),
             ('post', '/rollback', op(target_version=1))]
    for method, suffix, body in calls:
        response = getattr(client, method)(path + suffix, headers=alice, **({'json': body} if body else {}))
        assert response.status_code == 409, (suffix, response.text)
        assert response.json()['error']['code'] == 'module_sheet', suffix
    with Session(store.engine) as session:
        assert session.get(Character, sheet['id']).version == 1


def test_module_choices_need_a_module_that_provides_creation(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, 'homebrew-cyberpunk-1')
    alice = as_(token, 'user/alice', campaign, 'player')
    refused = client.post('/api/v1/characters', headers=alice, json=sf_body(campaign, edition_id='homebrew-cyberpunk-1'))
    assert refused.status_code == 422
    sf = campaign_with(access, SF2E)
    alice = as_(token, 'user/alice', sf, 'player')
    client.app.state.rules.transport.editions[SF2E] = {key: value for key, value in deepcopy(SF_FACETS).items()
                                                       if not key.startswith('character_creation')}
    assert client.post('/api/v1/characters', headers=alice, json=sf_body(sf)).status_code == 422


def test_ready_made_starfinder_character(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, SF2E)
    alice = as_(token, 'user/alice', campaign, 'player')
    body = {'name': 'Nadia Orsel', 'expected_version': 0, 'operation_id': str(uuid4()), 'edition_id': SF2E,
            'campaign_ref': campaign, 'build': {'class_ref': 'class/operative', 'ancestry_ref': 'ancestry/human',
                                                'background_ref': 'background/bounty-hunter'}}
    created = client.post('/api/v1/characters/pregen', headers=alice, json=body)
    assert created.status_code == 201, created.text
    sheet = created.json()
    assert sheet['data']['module_choices']['class_ref'] == 'class/operative' and accepted_by_the_table(sheet)[0] == 6
    unknown = body | {'operation_id': str(uuid4()), 'build': body['build'] | {'class_ref': 'class/fighter'}}
    assert client.post('/api/v1/characters/pregen', headers=alice, json=unknown).status_code == 422


def test_web_creation_in_two_steps_then_sheet_with_module_names(join_ui):  # noqa: F811
    """Critère YVE-505 : un joueur crée un personnage Starfinder de niveau 1 et la fiche montre les bons noms."""
    from urllib.parse import urlencode, urlsplit
    from test_frontend import Forms, login, post
    from test_frontend_join import SEAT
    client, token, access, state, job_id, asset_id = join_ui
    campaign = campaign_with(access, SF2E)
    login(client, token, campaigns={campaign: 'player'})
    query = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': SF2E, 'return_to': SEAT,
             'lang': 'fr'}
    page = client.get('/characters/new?' + urlencode(query))
    assert page.status_code == 200 and 'name="ancestry_ref"' in page.text and 'name="text_sheet"' not in page.text
    assert 'Ascendance' in page.text and 'Soldier' in page.text and 'anglais seulement' in page.text
    form = next(f for f in Forms(page.text).forms if f['action'].startswith('/characters/new'))
    first = {key: value for key, value in form['values'].items() if key not in ('heritage_ref',)} | {
        'name': ['Nadia Orsel'], 'ancestry_ref': ['ancestry/human'], 'background_ref': ['background/bounty-hunter'],
        'class_ref': ['class/soldier'], 'action': ['next']}
    second = post(client, form['action'], first)
    assert second.status_code == 200 and 'name="free_boosts"' in second.text and 'Bombard' in second.text
    expected = default_choices(CREATION, ABILITIES, class_ref='class/soldier', ancestry_ref='ancestry/human',
                               background_ref='background/bounty-hunter')
    form = next(f for f in Forms(second.text).forms if f['action'].startswith('/characters/new'))
    assert form['values']['module_step'] == ['2'] and form['values']['heritage_ref'] == [expected['heritage_ref']]
    values = form['values'] | {key: expected[key] for key in ('ancestry_boosts', 'background_boosts', 'free_boosts',
                                                               'skills')} | {'action': ['create']}
    values.pop('weapons', None)
    # Une prime libre en INT de plus : une compétence de plus à choisir, annoncée par la page réaffichée.
    boosted = values | {'free_boosts': ['con', 'dex', 'int', 'str'], 'skills': expected['skills']}
    again = post(client, form['action'], boosted)
    assert again.status_code == 422 and f"({len(expected['skills']) + 1})" in again.text
    wrong = post(client, form['action'], values | {'skills': expected['skills'][:-1]})
    assert wrong.status_code == 422 and 'compétences' in wrong.text and 'name="free_boosts"' in wrong.text
    created = post(client, form['action'], values)
    assert created.status_code == 303, created.text
    ident = urlsplit(created.headers['location']).path.split('/')[2]
    assert created.headers['location'].startswith('/characters/' + ident + '/portrait-step?')
    sheet = client.get('/characters/' + ident + '?lang=fr')
    assert sheet.status_code == 200, sheet.text
    style = CREATION['names'][expected['class_options']['fightingStyle']]
    for shown in ('Nadia Orsel', 'Human', 'Urbanite', 'Soldier', 'Bounty Hunter', style, 'Perception', 'Vigueur',
                  'Réflexes', 'Volonté', 'Acrobaties', 'Qualifié', 'Expert', 'ORC', 'Paizo'):
        assert shown in sheet.text, shown
    assert 'data-field="perception">+4' in sheet.text and 'data-field="save-fortitude">+9' in sheet.text
    assert '/inventory?' not in sheet.text and 'dice-mode' not in sheet.text
    assert 'data-field="hp">— / 22' in sheet.text  # PV max ; l'état de jeu (PV courants) n'est pas suivi ici


def test_pdf_of_a_module_sheet(text_api):  # noqa: F811
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access, SF2E)
    alice = as_(token, 'user/alice', campaign, 'player')
    sheet = client.post('/api/v1/characters', headers=alice, json=sf_body(campaign)).json()
    response = client.get('/api/v1/characters/' + sheet['id'].split('/')[-1] + '/pdf?lang=fr', headers=alice)
    assert response.status_code == 200, response.text
    assert response.content.startswith(b'%PDF') and response.headers['content-type'] == 'application/pdf'


def test_pdf_model_shows_module_names():
    from rpg_characters.api.pdf_export import TEXT, sheet_model
    from rpg_characters.core.rules_module import module_view
    data, derived = built(SOLDIER)
    character = {'name': 'Nadia', 'data': data, 'derived': derived, 'state': {}}
    view = module_view({facet: SF_FACETS[facet + '/fr']['data']['data'] for facet in ('abilities_skills', 'character_creation')})
    model = sheet_model(character, lang='fr', labels=derived['names'], entities={}, bonuses=None, roll=None, portrait=None,
                        attribution='ORC', module=view)
    assert model['subtitle'] == 'Human · Soldier · Niveau 1 · Bounty Hunter'
    assert ('Classe d’armure', '16') in model['boxes'] and ('Perception', '+4') in model['boxes']
    assert [row['label'] for row in model['saves']] == ['Vigueur (Expert)', 'Réflexes (Qualifié)', 'Volonté (Expert)']
    assert {'label': 'Underworld Lore', 'proficient': True, 'bonus': '+3'} in model['skills']
    assert model['abilities'][0] == ('FOR', 'Force', '+2') and TEXT['fr']['worn_armor'] in dict(model['proficiencies'])
