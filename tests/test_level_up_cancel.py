"""Annulation d'une montée de niveau par le MJ, lot 3 du CDC XP (XP-12) et tests du §13.

Le MJ humain de la campagne annule la dernière montée de niveau d'une fiche : la fiche revient exactement à son
niveau précédent, la montée redevient en attente et le joueur la refait avec l'assistant. L'annulation est
journalisée (révision de la fiche et trace du MJ) ; un joueur ou le MJ IA ne peuvent pas annuler.
"""
from uuid import uuid4

from test_campaign_operations import gm
from test_experience import agent, award, player
from test_level_up_assistant import apply, assistant, defaults, finish, sheet, step, table  # noqa: F401 (fixture)
from test_skeleton import identity  # noqa: F401 (fixture)


def cancel(client, who, path, version, reason='Mauvaise maîtrise choisie', operation_id=None):
    return client.post(path + '/level-up/cancel', headers=who, params={'lang': 'fr'}, json={
        'expected_version': version, 'operation_id': operation_id or str(uuid4()), 'reason': reason})


def level_up_with(client, token, path, mastery):
    view = finish(client, player(token), path, {'features': {'weapon_mastery': mastery}})
    response = apply(client, player(token), path, view)
    assert response.status_code == 200, response.text
    return response.json()


def test_gm_cancels_a_level_up_and_it_is_redone_without_an_incoherent_sheet(table):
    client, token, access, rules, (alice, _), _ = table
    award(client, gm(token), source='manual', amount=600, reason='Quête du phare')
    before = sheet(client, player(token), alice)
    view = assistant(client, player(token), alice).json()
    step(client, player(token), alice, 'hit_points')
    options = assistant(client, player(token), alice).json()['fields'][0]
    wrong, right = options['selected'], list(reversed(options['selected']))
    done = level_up_with(client, token, alice, wrong)
    assert done['derived']['total_level'] == 2 and view['from_level'] == 1

    operation = str(uuid4())
    response = cancel(client, gm(token), alice, done['version'], operation_id=operation)
    assert response.status_code == 200, response.text
    cancelled = response.json()
    # La fiche revient exactement au niveau 1 : mêmes données, mêmes valeurs dérivées.
    assert cancelled['version'] == done['version'] + 1
    assert (cancelled['data'], cancelled['derived']) == (before['data'], before['derived'])
    # Rejouer la même annulation rend le même résultat, sans nouvelle révision.
    assert cancel(client, gm(token), alice, done['version'], operation_id=operation).json() == cancelled
    progress = client.get(alice + '/progression', headers=player(token)).json()
    assert progress['level'] == 1 and progress['can_level_up'] is True

    # Le joueur refait la montée avec l'assistant, avec d'autres choix.
    redone = level_up_with(client, token, alice, right)
    assert redone['derived']['total_level'] == 2
    assert redone['data']['steps'][-1]['weapon_mastery'] == right
    # Journal : montée, annulation par le MJ (avec sa raison), nouvelle montée.
    history = client.get(alice + '/history', headers=player(token)).json()
    kinds = [row['kind'] for row in history['items']] if isinstance(history, dict) else [row['kind'] for row in history]
    assert kinds[-3:] == ['level_up', 'level_up_cancel', 'level_up']
    coherent(client, token, alice)


def test_cancel_keeps_the_table_state_and_the_rolled_hit_die(table, monkeypatch):
    client, token, access, rules, (alice, _), _ = table
    access.settings['hit_points'] = 'roll'
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    current = sheet(client, player(token), alice)['version']
    initialized = client.post(alice + '/state', headers=player(token), json={
        'kind': 'initialize', 'expected_version': current, 'operation_id': str(uuid4())})
    assert initialized.status_code == 200, initialized.text
    monkeypatch.setattr('rpg_characters.core.level_up_assistant.secrets.randbelow', lambda n: 6)
    done = level_up_with(client, token, alice, defaults_of(client, token, alice))
    hurt = client.post(alice + '/state', headers=gm(token), json={
        'kind': 'damage', 'amount': 3, 'expected_version': done['version'], 'operation_id': str(uuid4())})
    assert hurt.status_code == 200, hurt.text
    hp = hurt.json()['state']['hp_current']

    cancelled = cancel(client, gm(token), alice, hurt.json()['version'])
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['derived']['total_level'] == 1
    # Les dégâts de la table restent (PV courants bornés par le nouveau maximum).
    assert cancelled.json()['state']['hp_current'] == min(hp, cancelled.json()['derived']['hit_points'])
    # Refaire la montée ne relance pas le dé de vie : annuler ne sert pas à relancer un mauvais jet.
    monkeypatch.setattr('rpg_characters.core.level_up_assistant.secrets.randbelow', lambda n: 0)
    view = assistant(client, player(token), alice).json()
    assert view['hit_points']['roll'] == 7
    redone = apply(client, player(token), alice, finish(client, player(token), alice))
    assert redone.status_code == 200, redone.text
    assert redone.json()['data']['steps'][-1]['hit_points'] == {'method': 'roll', 'roll': 7}
    coherent(client, token, alice)


def coherent(client, token, path):
    """Une opération d'état rejoue tout le journal de la fiche : elle échoue si une révision est incohérente."""
    current = sheet(client, player(token), path)
    if current['state'] == {}:
        current = client.post(path + '/state', headers=player(token), json={
            'kind': 'initialize', 'expected_version': current['version'], 'operation_id': str(uuid4())}).json()
    hurt = client.post(path + '/state', headers=gm(token), json={
        'kind': 'damage', 'amount': 1, 'expected_version': current['version'], 'operation_id': str(uuid4())})
    assert hurt.status_code == 200, hurt.text


def defaults_of(client, token, path):
    step(client, player(token), path, 'hit_points')
    return defaults(assistant(client, player(token), path).json())['weapon_mastery']


def test_only_the_human_gm_cancels_a_level_up(table):
    client, token, access, rules, (alice, carol), _ = table
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    done = level_up_with(client, token, alice, defaults_of(client, token, alice))
    # Le joueur propriétaire, un autre joueur et le MJ IA ne peuvent pas annuler.
    assert cancel(client, player(token), alice, done['version']).status_code == 403
    assert cancel(client, player(token, 'user/carol'), alice, done['version']).status_code in (403, 404)
    assert cancel(client, agent(token), alice, done['version']).status_code == 403
    assert sheet(client, player(token), alice)['version'] == done['version']
    # Une version périmée est refusée.
    assert cancel(client, gm(token), alice, done['version'] - 1).status_code == 409


def test_only_the_last_level_up_can_be_cancelled_once(table):
    client, token, access, rules, (alice, _), _ = table
    award(client, gm(token), source='manual', amount=600, reason='Quête')
    # Pas de montée à annuler.
    fresh = sheet(client, player(token), alice)
    refused = cancel(client, gm(token), alice, fresh['version'])
    assert refused.status_code == 409 and refused.json()['error']['code'] == 'level_up_not_cancellable'
    done = level_up_with(client, token, alice, defaults_of(client, token, alice))
    first = cancel(client, gm(token), alice, done['version'])
    assert first.status_code == 200
    again = cancel(client, gm(token), alice, first.json()['version'])
    assert again.status_code == 409 and again.json()['error']['code'] == 'level_up_not_cancellable'


def test_mcp_exposes_the_cancel_and_the_suggestion():
    from rpg_characters.mcp.server import TOOLS
    assert {'cancel_level_up', 'suggest_level_up'} <= TOOLS
