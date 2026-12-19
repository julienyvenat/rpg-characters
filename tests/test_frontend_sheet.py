"""Fiche mobile : en-tête, onglets, propositions du MJ, informations privées et deux modes de dés."""
from uuid import uuid4

from rpg_characters.api.frontend_sheet import DICE_COOKIE, change_body
from test_api_characters import headers
from test_campaign_operations import CAMPAIGN, attached, game_api
from test_frontend import Forms, login, post
from test_skeleton import identity


def setup(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    assert client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': 2, 'operation_id': str(uuid4())}).status_code == 200
    web = '/characters/' + path.split('/')[-1]
    return client, token, char, path, owner, web


def forms(client, url, predicate):
    return [form for form in Forms(client.get(url).text).forms if predicate(form)]


def test_header_and_four_tabs_for_owner(game_api):
    client, token, char, path, owner, web = setup(game_api)
    login(client, token, campaigns={CAMPAIGN: 'player'})
    page = client.get(web + '?lang=fr')
    assert page.status_code == 200, page.text
    html = page.text
    for text in ('class="hero"', 'data-field="hp"', 'CA', 'Init.', 'Vitesse', 'XP', 'Stats', 'Inventaire', 'Sorts', 'Histoire',
                 'Compétences maîtrisées', 'Bonus de maîtrise', 'aria-current="page"'):
        assert text in html, text
    for tab in ('/inventory', '/spells', '/story', '/history', '/resources'):
        response = client.get(web + tab + '?lang=fr')
        assert response.status_code == 200, (tab, response.text)
        assert 'class="hero"' in response.text
    assert 'Bourse' in client.get(web + '/inventory?lang=fr').text
    assert client.get(web + '/inventory?lang=fr&q=' + 'x' * 101).status_code == 422
    bag = client.get(web + '/inventory?lang=en&q=zzzz-no-match').text
    assert 'Bag' in bag and '/equip' not in bag.split('Bag', 1)[1].split('Purse', 1)[0]


def test_gm_proposal_confirmed_by_player_through_pages(game_api):
    client, token, char, path, owner, web = setup(game_api)
    cookie, _ = login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    form = forms(client, web, lambda f: f['action'].startswith(web + '/proposals'))[0]
    form['values'].update(kind=['damage'], value=['4'], message=['Une flèche te touche.'])
    assert post(client, form['action'], form['values']).status_code == 303
    gm_view = client.get(web).text
    assert 'Une flèche te touche.' in gm_view and '/decision' not in gm_view
    assert not forms(client, web, lambda f: '/proposals/' in f['action'])  # the GM cannot decide

    login(client, token, campaigns={CAMPAIGN: 'player'})
    before = client.get(path, headers=owner).json()
    page = client.get(web + '/story?lang=fr').text
    assert 'Une flèche te touche.' in page and 'Déjà fait' in page and 'class="proposal private"' in page
    accept = forms(client, web, lambda f: '/proposals/' in f['action'] and f['values'].get('decision') == ['accept'])[0]
    assert post(client, accept['action'], accept['values']).status_code == 303
    after = client.get(path, headers=owner).json()
    assert after['state']['hp_current'] == before['state']['hp_current'] - 4
    # Replaying the same browser form is idempotent; the banner is gone.
    assert post(client, accept['action'], accept['values']).status_code == 303
    assert client.get(path, headers=owner).json() == after
    assert 'Une flèche te touche.' not in client.get(web).text

    response = client.post(path + '/proposals', headers=headers(token, sub='user/bob', campaigns={CAMPAIGN: 'gm'}),
                           json={'operation_id': str(uuid4()), 'change': {'kind': 'heal', 'amount': 4}})
    assert response.status_code == 201
    done = forms(client, web, lambda f: '/proposals/' in f['action'] and f['values'].get('decision') == ['already_done'])[0]
    assert post(client, done['action'], {**done['values'], 'tab': ['story']}).headers['Location'].startswith(web + '/story')
    assert client.get(path, headers=owner).json() == after


def test_gm_information_is_violet_and_private(game_api):
    client, token, char, path, owner, web = setup(game_api)
    login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    form = forms(client, web + '/story', lambda f: f['action'].startswith(web + '/notes'))[0]
    for title, visibility in (('Secret de famille', 'private'), ('Rumeur du port', 'party')):
        values = {**form['values'], 'operation_id': [str(uuid4())], 'title': [title], 'body': ['…'], 'visibility': [visibility]}
        assert post(client, form['action'], values).status_code == 303
    login(client, token, campaigns={CAMPAIGN: 'player'})
    story = client.get(web + '/story?lang=fr').text
    assert 'Visible par toi seul' in story and 'class="note private"' in story
    assert 'Secret de famille' in story and 'Rumeur du port' in story
    carol = client.get(path + '/notes', headers=headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})).json()
    assert [note['title'] for note in carol['items']] == ['Rumeur du port']


def test_two_dice_modes_and_mode_is_remembered(game_api):
    client, token, char, path, owner, web = setup(game_api)
    cookie, _ = login(client, token, campaigns={CAMPAIGN: 'player'})
    skill = char['data']['progression']['skill_proficiencies'][0]
    bonus = client.get(path + '/check-bonus', headers=owner, params={'check': 'skill/' + skill}).json()['bonus']
    auto = forms(client, web, lambda f: f['action'].startswith(web + '/roll') and f['values'].get('check') == ['skill/' + skill])[0]
    assert auto['values']['mode'] == ['auto']
    rolled = post(client, auto['action'], auto['values'])
    assert rolled.status_code == 200, rolled.text
    assert 'data-field="total"' in rolled.text
    # Switch to real dice: the choice sticks for the following rolls.
    mode = forms(client, web, lambda f: f['action'].startswith(web + '/dice-mode'))[0]
    switched = post(client, mode['action'], {**mode['values'], 'mode': ['manual']})
    assert switched.status_code == 303 and DICE_COOKIE + '=manual' in switched.headers['set-cookie']
    client.cookies.set(DICE_COOKIE, 'manual', path='/characters')
    sheet = client.get(web).text
    assert '/roll?check=skill/' + skill in sheet
    entry = client.get(web + '/roll?check=skill/' + skill + '&lang=fr')
    assert 'Résultat du d20' in entry.text and 'Modificateur ajouté automatiquement' in entry.text
    form = next(f for f in Forms(entry.text).forms if f['action'].startswith(web + '/roll'))
    assert form['values']['mode'] == ['manual']
    result = post(client, form['action'], {**form['values'], 'natural': ['15']})
    assert result.status_code == 200
    assert '<strong data-field="total">%d</strong>' % (15 + bonus) in result.text
    assert DICE_COOKIE + '=manual' in result.headers['set-cookie']
    assert post(client, form['action'], {**form['values'], 'natural': ['25']}).status_code == 422
    # Advantage with real dice (CDC Jets en un clic, JU-4): both faces typed, the highest kept.
    form = next(f for f in Forms(client.get(web + '/roll?check=skill/' + skill + '&lang=fr').text).forms
                if f['action'].startswith(web + '/roll'))
    assert form['values']['roll_mode'] == ['normal']
    advantage = post(client, form['action'], {**form['values'], 'roll_mode': ['advantage'], 'natural': ['4'], 'natural_2': ['17']})
    assert advantage.status_code == 200 and '<strong data-field="total">%d</strong>' % (17 + bonus) in advantage.text
    assert 'Avantage · 4, 17' in advantage.text
    assert post(client, form['action'], {**form['values'], 'natural': ['15'], 'modifier': ['99']}).status_code == 422


def test_gm_form_change_translation():
    assert change_body('damage', '3') == {'kind': 'damage', 'amount': 3}
    assert change_body('add_item', 'dagger') == {'kind': 'add_item', 'ref': 'equipment/dagger', 'quantity': 1}
    assert change_body('add_condition', 'condition/prone')['ref'] == 'condition/prone'
    for kind, value in (('initialize', ''), ('damage', 'x')):
        try:
            change_body(kind, value)
        except ValueError:
            continue
        raise AssertionError(kind)
