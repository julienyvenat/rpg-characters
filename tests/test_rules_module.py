"""CDC Systèmes de règles multiples, lot 2 (SR-2, SR-3, SR-12) : la fiche affiche les noms du module de règles de
l'édition, rien n'est figé sur la 5e."""
from copy import deepcopy
import re

from rpg_characters.core.character import ABILITIES
from rpg_characters.core.rules_module import ability_ids, check_label, facet_data, module_view
from support.rules_module import FACETS
from test_api_characters import headers
from test_frontend import login
from test_frontend_sheet import setup
from test_campaign_operations import CAMPAIGN, game_api  # noqa: F401  (fixture)
from test_skeleton import identity  # noqa: F401  (fixture)


def view(lang):
    return module_view({facet: FACETS[f'{facet}/{lang}']['data'] for facet in ('resolution', 'abilities_skills', 'currency', 'action_economy')})


def test_sheet_abilities_pair_with_the_module_by_order():
    # The only table between the sheet's identifiers and the module's: the order of `abilities`.
    assert ability_ids(view('en')) == {'strength': 'str', 'dexterity': 'dex', 'constitution': 'con',
                                       'intelligence': 'int', 'wisdom': 'wis', 'charisma': 'cha'}
    assert list(ability_ids(view('fr'))) == list(ABILITIES)
    assert ability_ids(None) == {}


def test_view_reads_names_dice_coins_and_rests_in_the_language():
    fr = view('fr')
    assert [a['abbreviation'] for a in fr['abilities']] == ['FOR', 'DEX', 'CON', 'INT', 'SAG', 'CHA']
    assert next(s for s in fr['skills'] if s['id'] == 'stealth') == {'id': 'stealth', 'ability': 'dex', 'label': 'Discrétion'}
    assert [(m['id'], m['label']) for m in fr['modes']] == [('normal', 'Normal'), ('advantage', 'Avantage'), ('disadvantage', 'Désavantage')]
    assert fr['die'] == 'd20'
    assert [(c['id'], c['abbreviation']) for c in fr['coins']] == [('gp', 'po'), ('sp', 'pa'), ('cp', 'pc')]
    assert [(r['id'], r['label']) for r in fr['rests']] == [('short', 'Repos court'), ('long', 'Repos long')]
    assert check_label(fr, 'save/wisdom') == 'Jet de sauvegarde · Sagesse'
    assert check_label(fr, 'skill/sleight_of_hand') == 'Escamotage' and check_label(fr, 'initiative') is None
    assert check_label(None, 'ability/strength') is None
    assert facet_data({'data': {'facet': 'currency', 'data': {'a': 1}}}) == {'a': 1} and facet_data('x') == {}


def rename(rules, skill=('stealth', 'Furtivité'), coin=('gp', 'couronne')):
    """Another system's words in the module the client reads: one skill and one coin renamed."""
    for lang in ('en', 'fr'):
        data = rules.transport.facets[f'abilities_skills/{lang}']['data']
        next(item for item in data['skills'] if item['id'] == skill[0])['label'] = skill[1]
        rules.transport.facets[f'currency/{lang}']['data']['coin_labels'][coin[0]]['abbreviation'] = coin[1]
    rules.modules.clear()


def test_sheet_inventory_and_pdf_show_the_module_names_not_a_frozen_copy(game_api):
    client, token, char, path, owner, web = setup(game_api)
    login(client, token, campaigns={CAMPAIGN: 'player'})
    assert 'Discrétion' in client.get(web + '?lang=fr').text and ' po' in client.get(web + '/inventory?lang=fr').text
    rename(client.app.state.rules)
    page = client.get(web + '?lang=fr').text
    assert 'Furtivité' in page and 'Discrétion' not in page
    purse = client.get(web + '/inventory?lang=fr').text
    assert 'couronne' in purse and not re.search(r'\d+ po\b', purse)
    pdf = client.get(path + '/pdf?lang=fr', headers=owner)
    assert pdf.status_code == 200


def test_roll_page_and_rests_use_the_module_labels(game_api):
    client, token, char, path, owner, web = setup(game_api)
    login(client, token, campaigns={CAMPAIGN: 'player'})
    rules = client.app.state.rules
    for lang in ('en', 'fr'):
        for facet in (rules.transport.facets[f'resolution/{lang}']['data'],):
            facet['labels']['advantage'] = 'Atout'
        for rest in rules.transport.facets[f'action_economy/{lang}']['data']['rests']:
            rest['label'] = 'Pause ' + rest['id']
    rules.modules.clear()
    page = client.get(web + '/roll?check=skill/stealth&lang=fr').text
    assert 'Atout' in page and 'Avantage' not in page
    login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})  # the GM declares rests
    assert 'Pause short' in client.get(web + '/resources?lang=fr').text


def test_without_rules_module_the_sheet_still_shows_with_raw_identifiers(game_api):
    client, token, char, path, owner, web = setup(game_api)
    login(client, token, campaigns={CAMPAIGN: 'player'})
    rules = client.app.state.rules
    rules.transport.down = True
    rules.modules.clear()
    for tab in ('', '/inventory', '/resources', '/roll?check=skill/stealth', '/roll?check=save/wisdom'):
        response = client.get(web + tab + ('&' if '?' in tab else '?') + 'lang=fr')
        assert response.status_code == 200, (tab, response.text)
    sheet = client.get(web + '?lang=fr').text
    assert 'stealth' in sheet and 'strength' in sheet and 'Discrétion' not in sheet and 'FOR' not in sheet
    assert client.get(path + '/pdf?lang=fr', headers=owner).status_code == 200
    reads = rules.transport.reads
    client.get(web + '?lang=fr')
    assert rules.transport.reads == reads  # a module that could not be read is not asked again at once


def test_roll_options_carry_a_label_from_the_module(game_api):
    client, token, char, path, owner, web = setup(game_api)
    options = client.get(path + '/roll-options?lang=fr', headers=owner).json()
    labels = {check['check']: check['label'] for check in options['checks']}
    assert labels['ability/strength'] == 'Force' and labels['save/wisdom'] == 'Jet de sauvegarde · Sagesse'
    assert labels['skill/stealth'] == 'Discrétion' and labels['initiative'] is None
    assert client.get(path + '/roll-options?lang=en', headers=owner).json()['checks'][0]['label'] == 'Strength'
    rules = client.app.state.rules
    rename(rules)
    assert {c['check']: c['label'] for c in client.get(path + '/roll-options?lang=fr', headers=owner).json()['checks']}['skill/stealth'] == 'Furtivité'
    rules.transport.down = True
    rules.modules.clear()
    again = client.get(path + '/roll-options?lang=fr', headers=owner)
    assert again.status_code == 200 and {c['label'] for c in again.json()['checks']} == {None}
