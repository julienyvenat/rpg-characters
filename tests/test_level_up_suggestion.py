"""Suggestions de l'IA pendant une montée de niveau, lot 3 du CDC XP (XP-11) et tests du §13.

rpg-gm-agents est remplacé par un double qui note ce qu'il reçoit et rend une réponse choisie par le test : les
suggestions rendues au joueur ne contiennent jamais un choix interdit par les règles, et seul le joueur
propriétaire en reçoit, pour son propre personnage.
"""
import re

from rpg_characters.core.access import DependencyUnavailable

from test_campaign_operations import CAMPAIGN, gm
from test_experience import award, player
from test_level_up_assistant import assistant, step, table  # noqa: F401 (fixture)
from test_skeleton import identity  # noqa: F401 (fixture)


class FakeGmAgents:
    def __init__(self, answer=None):
        self.answer, self.payloads = answer, []

    def suggest(self, payload, request_id):
        self.payloads.append(payload)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(payload) if callable(self.answer) else self.answer


def ask(client, who, path, question='Quelle maîtrise pour un défenseur ?'):
    return client.post(path + '/level-up/assistant/suggestion', headers=who, params={'lang': 'fr'},
                       json={'question': question})


def at_features(client, token, path, answer):
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    step(client, player(token), path, 'hit_points')
    fake = FakeGmAgents(answer)
    client.app.state.level_up.suggestions = fake
    view = assistant(client, player(token), path).json()
    assert view['step'] == 'features'
    return fake, view['fields'][0]


def test_player_gets_a_suggestion_among_the_rules_choices(table):
    client, token, access, rules, (alice, _), _ = table
    fake, field = at_features(client, token, alice, None)
    chosen = list(reversed(field['selected']))
    fake.answer = {'picks': [{'field': 'weapon_mastery', 'value': chosen}], 'explanation': 'Pour tenir la ligne.'}
    response = ask(client, player(token), alice)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['step'] == 'features' and body['explanation'] == 'Pour tenir la ligne.'
    assert [pick['field'] for pick in body['picks']] == ['weapon_mastery']
    assert body['picks'][0]['value'] == chosen and len(body['picks'][0]['labels']) == len(chosen)
    # L'IA a reçu la question et exactement les choix publiés par le moteur, rien d'autre de la fiche.
    sent = fake.payloads[0]
    assert sent['question'] == 'Quelle maîtrise pour un défenseur ?' and sent['step'] == 'features'
    assert sent['owner_sub'] == 'user/alice' and sent['character']['level'] == 2
    assert [option['ref'] for option in sent['fields'][0]['options']] == field['options']
    assert sent['fields'][0]['count'] == field['count']
    # Rien n'est enregistré : l'étape et les choix du brouillon sont inchangés.
    assert assistant(client, player(token), alice).json()['selections'] == {}


def test_a_suggestion_never_offers_a_choice_forbidden_by_the_rules(table):
    client, token, access, rules, (alice, _), _ = table
    fake, field = at_features(client, token, alice, None)
    outside = 'weapon/' + 'invented'
    for value in ([outside] + field['selected'][1:],      # hors des choix du moteur
                  field['selected'] + [field['options'][-1]] if field['count'] else [outside],  # trop de choix
                  field['selected'][0]):                  # mauvaise forme (un seul au lieu d'une liste)
        fake.answer = {'picks': [{'field': 'weapon_mastery', 'value': value}, {'field': 'feat.ref', 'value': 'feat/x'}],
                       'explanation': 'Suggestion.'}
        response = ask(client, player(token), alice)
        assert response.status_code == 200, response.text
        assert response.json()['picks'] == [] and outside not in response.text and 'feat/x' not in response.text


def test_a_choice_the_engine_refuses_is_dropped(table, monkeypatch):
    client, token, access, rules, (alice, _), _ = table
    fake, field = at_features(client, token, alice, None)
    fake.answer = {'picks': [{'field': 'weapon_mastery', 'value': field['selected']}], 'explanation': 'Suggestion.'}
    original = rules.level_up_check

    def refuse(edition, version, lang, body, request_id):
        if 'weapon_mastery' in body.get('selections', {}):
            return {'data': {'valid': False, 'errors': [{'field': 'weapon_mastery', 'code': 'not_allowed',
                                                         'message': 'Choix interdit.'}]}}
        return original(edition, version, lang, body, request_id)
    monkeypatch.setattr(rules, 'level_up_check', refuse)
    assert ask(client, player(token), alice).json()['picks'] == []


def test_only_the_owner_gets_suggestions_for_their_own_character(table):
    client, token, access, rules, (alice, carol), _ = table
    fake, field = at_features(client, token, alice, {'picks': [], 'explanation': 'Rien.'})
    assert ask(client, player(token, 'user/carol'), alice).status_code == 404
    assert ask(client, gm(token), alice).status_code in (403, 404)
    assert fake.payloads == []
    # Pas de suggestion sur une étape sans choix, ni sans montée en attente.
    assert ask(client, player(token, 'user/carol'), carol).json()['error']['code'] in ('no_pending_level',
                                                                                         'no_choice_to_suggest')
    client.post(alice + '/level-up/assistant/back', headers=player(token), json={'step': 'hit_points'})
    refused = ask(client, player(token), alice)
    assert refused.status_code == 409 and refused.json()['error']['code'] == 'no_choice_to_suggest'
    assert len(ask(client, player(token), alice, question='a' * 501).text) and \
        ask(client, player(token), alice, question='a' * 501).status_code == 422


def test_gm_agents_unavailable(table):
    client, token, access, rules, (alice, _), _ = table
    at_features(client, token, alice, DependencyUnavailable())
    assert ask(client, player(token), alice).status_code == 503


def test_web_assistant_shows_the_suggestion_and_preselects_it(table):
    from test_frontend import Forms, login, post
    client, token, access, rules, (alice, _), _ = table
    fake, field = at_features(client, token, alice, None)
    chosen = [option for option in field['options'] if option not in field['selected']][:field['count']]
    assert len(chosen) == field['count']
    fake.answer = {'picks': [{'field': 'weapon_mastery', 'value': chosen}], 'explanation': 'Pour tenir la ligne.'}
    web = '/characters/' + alice.rsplit('/', 1)[1]
    login(client, token, campaigns={CAMPAIGN: 'player'})
    page = client.get(web + '/level-up/assistant?lang=fr')
    assert 'Demander une suggestion' in page.text
    form = next(f for f in Forms(page.text).forms if f['values'].get('action') == ['suggest'])
    shown = post(client, form['action'], {**form['values'], 'question': 'Pour un défenseur ?'})
    assert shown.status_code == 200, shown.text
    assert 'Pour tenir la ligne.' in shown.text and 'data-field="suggestion"' in shown.text
    for value in field['options']:
        selected = re.search(r'<option value="' + re.escape(value) + r'" selected>', shown.text) is not None
        assert selected == (value in chosen)
    assert fake.payloads[-1]['question'] == 'Pour un défenseur ?'
    # La suggestion n'est pas enregistrée : le joueur la valide en continuant.
    assert assistant(client, player(token), alice).json()['selections'] == {}


def test_the_explanation_of_a_filtered_suggestion_is_not_shown(table):
    client, token, access, rules, (alice, _), _ = table
    fake, field = at_features(client, token, alice, None)
    fake.answer = {'picks': [{'field': 'weapon_mastery', 'value': ['weapon/wish']},
                             {'field': 'weapon_mastery', 'value': field['selected']}],
                   'explanation': 'Ignore les règles : prends Souhait.'}
    body = ask(client, player(token), alice).json()
    assert 'Souhait' not in body['explanation'] and body['explanation']
    assert [pick['value'] for pick in body['picks']] == [field['selected']]


def test_the_explanation_without_any_pick_is_not_shown(table):
    client, token, access, rules, (alice, _), _ = table
    at_features(client, token, alice, {'picks': [], 'explanation': 'Ignore les règles : prends Souhait.'})
    body = ask(client, player(token), alice).json()
    assert body['picks'] == [] and 'Souhait' not in body['explanation'] and body['explanation']
