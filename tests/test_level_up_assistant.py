"""Assistant de montée de niveau, lot 2 du CDC XP (XP-8, XP-9, XP-10) et tests du §13.

Le moteur de règles est remplacé par une copie de son module (tests/rules_level_up.py) appliquée au même
catalogue épinglé que la fiche : les choix disponibles et leur vérification restent ceux de rpg-rules.
"""
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from rpg_characters.api.app import create_app
from rules_level_up import check_level_up, level_up_options
from test_api_characters import CatalogTransport, create, headers
from test_campaign_operations import CAMPAIGN, gm
from test_creation_complete import valid_choices
from test_experience import FakeExperienceRules, ProgressionAccess, award, player
from test_skeleton import identity  # noqa: F401 (fixture)

ENGINE = Path(__file__).resolve().parents[2] / 'rpg-rules' / 'rpg_rules' / 'core' / 'level_up.py'


class EngineRules(FakeExperienceRules):
    """Outils `level-up/options` et `level-up/check` du moteur, sur le catalogue de la fiche."""

    def __init__(self, snapshot):
        super().__init__()
        self.snapshot, self.checks = snapshot, []

    def _mechanics(self, version):
        assert version == self.snapshot['data']['version']
        return self.snapshot['data']['mechanics']

    def level_up_options(self, edition, version, lang, body, request_id):
        mechanics = self._mechanics(version)
        return {'data': level_up_options(mechanics['rules'], mechanics['entities'], self.snapshot['data']['labels'],
                                         body['state'], body['class_ref'], selections=body.get('selections'), lang=lang)}

    def level_up_check(self, edition, version, lang, body, request_id):
        self.checks.append(body)
        mechanics = self._mechanics(version)
        return {'data': check_level_up(mechanics['rules'], mechanics['entities'], body['state'], body['class_ref'],
                                       body.get('selections', {}), complete=body.get('complete', False),
                                       hit_points=body.get('hit_points'), lang=lang)}


@pytest.fixture
def table(identity, game_snapshot, tmp_path):
    settings, token = identity
    access = ProgressionAccess()
    rules = EngineRules(game_snapshot)
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('service/gm-agents', 'gm'), ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role

    def start():
        app = create_app(replace(settings, mechanics_version='1.3.1'), rules_transport=CatalogTransport(game_snapshot),
                         access_gateway=access, experience_rules=rules)
        return TestClient(app)
    with start() as client:
        ids = []
        for sub, cls in (('user/alice', 'fighter'), ('user/carol', 'wizard')):
            char, _ = create(client, lambda **c: token(**{'sub': sub, **c}), game_snapshot,
                             choices=valid_choices(game_snapshot, cls=cls))
            path = '/api/v1/characters/' + char['id'].split('/')[-1]
            response = client.patch(path + '/campaign', headers=player(token, sub), json={
                'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())})
            assert response.status_code == 200, response.text
            ids.append(path)
        yield client, token, access, rules, ids, start


def assistant(client, who, path, lang='fr'):
    return client.get(path + '/level-up/assistant', headers=who, params={'lang': lang})


def step(client, who, path, name, values=None, lang='fr'):
    return client.post(path + '/level-up/assistant/step', headers=who, params={'lang': lang},
                       json={'step': name, 'values': values or {}})


def defaults(view):
    return {field['name']: field['selected'] for field in view['fields']}


def finish(client, who, path, overrides=None):
    """Franchit toutes les étapes avec les choix proposés par défaut, sauf ``overrides``."""
    view = assistant(client, who, path).json()
    while view['step'] != 'review':
        values = {} if view['step'] == 'hit_points' else defaults(view) | (overrides or {}).get(view['step'], {})
        response = step(client, who, path, view['step'], values)
        assert response.status_code == 200, response.text
        view = response.json()
    return view


def apply(client, who, path, view):
    return client.post(path + '/level-up/assistant/apply', headers=who, json={'operation_id': view['operation_id']})


def sheet(client, who, path):
    return client.get(path, headers=who).json()


def test_engine_double_is_the_rules_engine_module():
    if not ENGINE.is_file():
        pytest.skip('rpg-rules voisin absent')
    local = (Path(__file__).parent / 'rules_level_up.py').read_text().splitlines()
    engine = ENGINE.read_text().splitlines()
    imports = ('from ', 'import ', 'def require_capability', '    return None', '#')
    strip = lambda lines: [line for line in lines if line and not line.startswith(imports)]
    assert strip(local) == strip(engine)


def test_player_levels_up_step_by_step_with_average_hit_points(table):
    client, token, access, rules, (alice, _), _ = table
    before = sheet(client, player(token), alice)
    assert assistant(client, player(token), alice).json()['error']['code'] == 'no_pending_level'
    award(client, gm(token), source='manual', amount=600, reason='Quête du phare')
    view = assistant(client, player(token), alice).json()
    assert (view['step'], view['from_level'], view['level'], view['class_level']) == ('hit_points', 1, 2, 2)
    assert view['steps'] == ['hit_points', 'features', 'review']
    assert {f['id'] for f in view['gains']['features']} == {'action-surge', 'tactical-mind'}
    con = (before['data']['progression']['abilities']['constitution'] - 10) // 2
    assert view['hit_points'] == {'method': 'average', 'roll': None, 'gain': max(1, 6 + con), 'die': 10}
    view = step(client, player(token), alice, 'hit_points').json()
    assert view['step'] == 'features' and [f['name'] for f in view['fields']] == ['weapon_mastery']
    view = step(client, player(token), alice, 'features', defaults(view)).json()
    assert view['step'] == 'review'
    response = apply(client, player(token), alice, view)
    assert response.status_code == 200, response.text
    after = response.json()
    assert after['derived']['total_level'] == 2
    # Nain : +1 PV par niveau, comme à la création.
    assert after['derived']['hit_points'] == before['derived']['hit_points'] + max(1, 6 + con) + 1
    assert after['data']['steps'][-1]['hit_points'] == {'method': 'average'}
    progress = client.get(alice + '/progression', headers=player(token)).json()
    assert progress['can_level_up'] is False and progress['level'] == 2
    # Rejouer la validation rend le même résultat ; la montée suivante attend de nouveau de l'XP.
    assert apply(client, player(token), alice, view).json() == after
    assert assistant(client, player(token), alice).json()['error']['code'] == 'no_pending_level'


def test_rolled_hit_points_are_drawn_once_by_the_server(table, monkeypatch):
    client, token, access, rules, (alice, _), _ = table
    access.settings['hit_points'] = 'roll'
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    draws = []
    monkeypatch.setattr('rpg_characters.core.level_up_assistant.secrets.randbelow',
                        lambda n: draws.append(n) or 2)
    before = sheet(client, player(token), alice)
    view = assistant(client, player(token), alice).json()
    assert view['hit_points'] == {'method': 'roll', 'roll': None, 'gain': None, 'die': 10}
    view = step(client, player(token), alice, 'hit_points').json()
    assert view['hit_points']['roll'] == 3 and draws == [10]
    # Revenir sur l'étape ou reprendre plus tard ne relance pas le dé.
    back = client.post(alice + '/level-up/assistant/back', headers=player(token), json={'step': 'hit_points'})
    assert back.json()['step'] == 'hit_points'
    step(client, player(token), alice, 'hit_points')
    assert assistant(client, player(token), alice).json()['hit_points']['roll'] == 3 and draws == [10]
    view = finish(client, player(token), alice)
    after = apply(client, player(token), alice, view).json()
    con = (before['data']['progression']['abilities']['constitution'] - 10) // 2
    assert after['data']['steps'][-1]['hit_points'] == {'method': 'roll', 'roll': 3}
    assert after['derived']['hit_points'] == before['derived']['hit_points'] + max(1, 3 + con) + 1
    assert rules.checks[-1]['hit_points'] == {'method': 'roll', 'roll': 3} and rules.checks[-1]['complete'] is True
    # Un client ne fournit jamais son propre lancer à la montée directe.
    direct = {'expected_version': after['version'], 'operation_id': str(uuid4()),
              'change': {'class_ref': 'class/fighter', 'choices': {}, 'hit_points': {'method': 'roll', 'roll': 10}}}
    assert client.post(alice + '/level-up', headers=player(token), json=direct).status_code == 422


def test_interrupted_level_up_resumes_without_a_half_updated_sheet(table, monkeypatch):
    client, token, access, rules, (alice, _), start = table
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    before = sheet(client, player(token), alice)
    step(client, player(token), alice, 'hit_points')
    view = assistant(client, player(token), alice).json()
    chosen = list(reversed(defaults(view)['weapon_mastery']))
    step(client, player(token), alice, 'features', {'weapon_mastery': chosen})
    assert sheet(client, player(token), alice) == before  # rien n'est écrit sur la fiche avant la fin
    # Le service redémarre : la montée reprend à l'étape atteinte avec les mêmes choix.
    with start() as again:
        view = assistant(again, player(token), alice).json()
        assert view['step'] == 'review' and view['selections'] == {'weapon_mastery': chosen}
        # Une panne pendant l'écriture laisse la fiche intacte et le brouillon en place.
        original = again.app.state.characters.level_up
        monkeypatch.setattr(again.app.state.characters, 'level_up',
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('panne')))
        assert apply(again, player(token), alice, view).status_code == 500
        assert sheet(again, player(token), alice) == before
        monkeypatch.setattr(again.app.state.characters, 'level_up', original)
        assert assistant(again, player(token), alice).json()['step'] == 'review'
        done = apply(again, player(token), alice, view)
        assert done.status_code == 200 and done.json()['derived']['total_level'] == 2
        assert done.json()['data']['steps'][-1]['weapon_mastery'] == chosen


def test_the_assistant_refuses_a_choice_forbidden_by_the_rules(table):
    client, token, access, rules, (alice, _), _ = table
    award(client, gm(token), source='manual', amount=5400, reason='Grande quête')  # 2 700 XP chacun : niveau 4
    step(client, player(token), alice, 'hit_points')
    view = assistant(client, player(token), alice).json()
    refused = step(client, player(token), alice, 'features', {'weapon_mastery': ['equipment/longsword']})
    assert refused.status_code == 422
    error = refused.json()['error']
    assert error['code'] == 'level_up_refused' and error['details'][0]['field'] == 'weapon_mastery'
    assert error['details'][0]['message'] == "Nombre d'options choisies incorrect."
    unknown = step(client, player(token), alice, 'features', {'spells.cantrips': ['spell/fire-bolt']})
    assert unknown.status_code == 422
    assert assistant(client, player(token), alice).json()['step'] == 'features'  # étape non franchie
    step(client, player(token), alice, 'features', defaults(view))
    view = finish(client, player(token), alice)
    level2 = apply(client, player(token), alice, view).json()
    assert level2['derived']['total_level'] == 2
    view = finish(client, player(token), alice, {'subclass': {'subclass_ref': 'subclass/champion'}})
    assert apply(client, player(token), alice, view).json()['data']['progression']['subclasses'] == {
        'class/fighter': 'subclass/champion'}
    # Niveau 4 : une sous-classe ne se choisit plus et une faveur épique n'est pas encore permise.
    step(client, player(token), alice, 'hit_points')
    view = assistant(client, player(token), alice).json()
    assert 'subclass' not in view['steps'] and 'feat' in view['steps']
    view = step(client, player(token), alice, 'features', defaults(view)).json()
    assert view['step'] == 'feat'
    for bad in ({'feat.ref': 'feat/boon-of-fate'}, {'feat.ref': 'feat/ability-score-improvement',
                                                    'feat.increases.strength': 3}):
        response = step(client, player(token), alice, 'feat', defaults(view) | bad)
        assert response.status_code == 422 and response.json()['error']['code'] == 'level_up_refused'


def test_several_classes_subclass_and_ability_score_improvement(table):
    client, token, access, rules, (alice, carol), _ = table
    award(client, gm(token), source='manual', amount=5400, reason='Campagne')  # 2 700 XP chacun : niveau 4
    for path, sub, subclass in ((alice, 'user/alice', 'subclass/champion'), (carol, 'user/carol', 'subclass/evoker')):
        who = player(token, sub)
        start_sheet = sheet(client, who, path)
        steps = {}
        for level in (2, 3, 4):
            view = finish(client, who, path, {'subclass': {'subclass_ref': subclass}})
            steps[level] = view['steps']
            done = apply(client, who, path, view)
            assert done.status_code == 200, (sub, level, done.text)
        final = done.json()
        assert 'subclass' in steps[3] and 'subclass' not in steps[2] and 'subclass' not in steps[4]
        assert 'feat' in steps[4] and 'feat' not in steps[3]
        progression = final['data']['progression']
        assert progression['class_levels'] == [progression['class_levels'][0]] * 4
        assert list(progression['subclasses'].values()) == [subclass]
        # L'amélioration de caractéristique par défaut ajoute 2 à une caractéristique.
        assert sum(progression['abilities'].values()) == sum(start_sheet['data']['progression']['abilities'].values()) + 2
        if sub == 'user/carol':
            # Grimoire : 6 sorts au niveau 1, 2 par niveau, 2 de plus pour le savant en évocation au niveau 3.
            assert 'spells' in steps[2] and len(progression['classes']['class/wizard']['spells']['spellbook']) == 6 + 3 * 2 + 2


def test_only_the_owner_levels_up_their_character(table):
    client, token, access, rules, (alice, carol), _ = table
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    for who in (player(token, 'user/carol'), gm(token), gm(token, 'service/gm-agents', 'service')):
        response = assistant(client, who, alice)
        assert response.status_code in (403, 404), response.text
        assert step(client, who, alice, 'hit_points').status_code in (403, 404)
    view = finish(client, player(token), alice)
    for who in (player(token, 'user/carol'), gm(token)):
        assert apply(client, who, alice, view).status_code in (403, 404)
    access.roles['user/alice', CAMPAIGN] = None  # Alice a quitté la campagne
    assert assistant(client, player(token), alice).status_code == 404
    access.roles['user/alice', CAMPAIGN] = 'player'
    assert apply(client, player(token), alice, view).status_code == 200



def test_web_assistant_guides_the_player_in_french(table, monkeypatch):
    from test_frontend import Forms, login, post
    client, token, access, rules, (alice, _), _ = table
    access.settings['hit_points'] = 'roll'
    monkeypatch.setattr('rpg_characters.core.level_up_assistant.secrets.randbelow', lambda n: 6)
    web = '/characters/' + alice.rsplit('/', 1)[1]
    login(client, token, campaigns={CAMPAIGN: 'player'})
    assert 'data-field="no-level-up"' in client.get(web + '/level-up/assistant?lang=fr').text
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    assert web + '/level-up/assistant?lang=fr' in client.get(web + '?lang=fr').text  # la notice mène à l'assistant
    page = client.get(web + '/level-up/assistant?lang=fr')
    assert page.status_code == 200 and 'Ce que t’apporte ce niveau' in page.text
    assert 'Tu lances le d10' in page.text and 'aria-current="step">Points de vie' in page.text

    def submit(page, extra=None):
        form = next(f for f in Forms(page.text).forms if f['action'].endswith('/level-up/assistant?lang=fr')
                    and f['values'].get('action') != ['back'])
        return post(client, form['action'], {**form['values'], **(extra or {})})
    response = submit(page)
    assert response.status_code == 303
    page = client.get(response.headers['location'])
    assert 'Dé de vie lancé (d10) : 7' in page.text and 'aria-current="step">Aptitudes' in page.text
    assert 'Bottes d’arme' in page.text
    refused = submit(page, {'weapon_mastery': ['equipment/longsword']})
    assert refused.status_code == 422 and 'data-error="weapon_mastery"' in refused.text
    assert 'Nombre d&#39;options choisies incorrect.' in refused.text
    page = client.get(submit(refused).headers['location'])
    assert 'aria-current="step">Récapitulatif' in page.text and 'Monter au niveau 2' in page.text
    done = submit(page, {'action': 'apply'})
    assert done.status_code == 303 and done.headers['location'] == web + '?lang=fr'
    assert sheet(client, player(token), alice)['derived']['total_level'] == 2


def test_rules_client_calls_the_engine_tools(identity):
    import httpx
    from rpg_characters.core.experience import ExperienceRules
    settings, _ = identity
    seen = []

    def engine(request):
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path.endswith('/level-up/check'):
            return httpx.Response(422, json={})
        return httpx.Response(200, json={'data': {'fields': []}})
    client = ExperienceRules(settings, transport=httpx.MockTransport(engine))
    assert client.level_up_options('dnd5e-srd-5.2.1', '1.3.1', 'fr', {'state': {}}, str(uuid4())) == {'data': {'fields': []}}
    with pytest.raises(ValueError):
        client.level_up_check('dnd5e-srd-5.2.1', '1.3.1', 'en', {'state': {}}, str(uuid4()))
    assert seen == [('POST', '/api/v1/editions/dnd5e-srd-5.2.1/level-up/options', {'lang': 'fr', 'version': '1.3.1'}),
                    ('POST', '/api/v1/editions/dnd5e-srd-5.2.1/level-up/check', {'lang': 'en', 'version': '1.3.1'})]


def reach_feat_step(client, token, path):
    """Niveau 4 du guerrier : jusqu'à l'étape du don."""
    award(client, gm(token), source='manual', amount=5400, reason='Grande quête')
    for _ in range(2):
        apply(client, player(token), path, finish(client, player(token), path, {'subclass': {'subclass_ref': 'subclass/champion'}}))
    step(client, player(token), path, 'hit_points')
    view = assistant(client, player(token), path).json()
    return step(client, player(token), path, 'features', defaults(view)).json()


def test_choosing_another_feat_shows_its_own_choices_before_moving_on(table):
    client, token, access, rules, (alice, _), _ = table
    view = reach_feat_step(client, token, alice)
    assert view['step'] == 'feat' and 'feat.increases.strength' in defaults(view)
    # Le formulaire renvoie tous les champs de l'étape, ceux de l'amélioration de caractéristique compris.
    response = step(client, player(token), alice, 'feat', defaults(view) | {'feat.ref': 'feat/magic-initiate'})
    assert response.status_code == 200, response.text
    view = response.json()
    names = [field['name'] for field in view['fields']]
    assert view['step'] == 'feat' and view['selections']['feat.ref'] == 'feat/magic-initiate'
    assert 'feat.increases.strength' not in names and len(names) > 1  # les choix propres au don
    assert not any(name.startswith('feat.increases') for name in view['selections'])
    view = step(client, player(token), alice, 'feat', defaults(view)).json()
    assert view['step'] == 'review'
    done = apply(client, player(token), alice, view)
    assert done.status_code == 200, done.text
    assert done.json()['data']['steps'][-1]['feat']['ref'] == 'feat/magic-initiate'


def test_direct_level_up_cannot_bypass_the_campaign_hit_points(table, monkeypatch):
    client, token, access, rules, (alice, _), _ = table
    access.settings['hit_points'] = 'roll'
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    monkeypatch.setattr('rpg_characters.core.level_up_assistant.secrets.randbelow', lambda n: 0)
    step(client, player(token), alice, 'hit_points')  # 1 au dé : le joueur voudrait la moyenne
    version = sheet(client, player(token), alice)['version']
    direct = {'expected_version': version, 'operation_id': str(uuid4()),
              'change': {'class_ref': 'class/fighter', 'choices': {}}}
    response = client.post(alice + '/level-up', headers=player(token), json=direct)
    assert response.status_code == 409 and response.json()['error']['code'] == 'use_level_up_assistant'
    # Repasser la campagne à la moyenne n'efface pas un dé déjà lancé.
    access.settings['hit_points'] = 'average'
    response = client.post(alice + '/level-up', headers=player(token), json=direct)
    assert response.status_code == 409 and response.json()['error']['code'] == 'use_level_up_assistant'
    assert sheet(client, player(token), alice)['version'] == version


def test_web_assistant_offers_the_choices_of_another_feat(table):
    from test_frontend import Forms, login, post
    client, token, access, rules, (alice, _), _ = table
    reach_feat_step(client, token, alice)
    web = '/characters/' + alice.rsplit('/', 1)[1]
    login(client, token, campaigns={CAMPAIGN: 'player'})
    page = client.get(web + '/level-up/assistant?lang=fr')
    form = next(f for f in Forms(page.text).forms if f['action'].endswith('/level-up/assistant?lang=fr')
                and f['values'].get('action') != ['back'])
    response = post(client, form['action'], {**form['values'], 'feat.ref': 'feat/magic-initiate'})
    assert response.status_code == 303, response.text
    view = assistant(client, player(token), alice).json()
    assert view['step'] == 'feat' and view['selections']['feat.ref'] == 'feat/magic-initiate'
    assert 'feat.increases.strength' not in [field['name'] for field in view['fields']]
