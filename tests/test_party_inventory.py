"""Butin et inventaire de groupe, lots 0 et 3 (CDC Butin BU-1 à BU-3, BU-10 à BU-14) : tests du §13.

Le moteur de règles est simulé ci-dessous (capacité = Force × 15, comme le paquet 1.6.0 pour une taille moyenne) ; le
contrat réel est vérifié par rpg-rules tests/test_inventory_rules.py. Aucun barème n'est codé dans rpg-characters."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import re
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from rpg_characters.api.app import create_app
from rpg_characters.core.rules import RulesError
from test_api_characters import create, headers
from test_campaign_operations import CAMPAIGN, gm
from test_creation_complete import valid_choices
from test_experience import FakeExperienceRules, ProgressionAccess, agent
from test_history import principal
from test_mcp_server import payload, tool
from test_rules_context import RESOLUTION
from test_skeleton import identity  # noqa: F401  (fixture)

LEVELS = ('within', 'over_capacity', 'over_limit')
SECRET = {'rarity': 'rare', 'true_name': 'Lame du serment brisé', 'bonus': 1}
ROPE = {'lang': 'en', 'license': 'CC-BY-4.0', 'attribution': 'SRD 5.2.1',
        'data': {'id': 'equipment/rope', 'edition_id': 'dnd5e-srd-5.2.1', 'name': 'Rope',
                 'data': {'category': 'adventuring_gear', 'cost': {'amount': 1, 'cp': 100, 'unit': 'gp'},
                          'weight_lb': 5.0}}}


MULE = {'lang': 'en', 'license': 'CC-BY-4.0', 'attribution': 'SRD 5.2.1',
        'data': {'id': 'equipment/mule', 'edition_id': 'dnd5e-srd-5.2.1', 'name': 'Mule',
                 'data': {'category': 'mount', 'carrying_capacity_lb': 420.0, 'cost': {'amount': 8, 'cp': 800, 'unit': 'gp'}}}}
ENTITIES = {'rope': ROPE, 'mule': MULE}


class Transport:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        if kind == 'resolution':
            return deepcopy(RESOLUTION)
        if kind == 'entity':
            assert typ == 'equipment' and slug in ENTITIES
            return deepcopy(ENTITIES[slug]) | {'lang': lang}
        return deepcopy(self.snapshot) | {'lang': lang}


class FakeInventoryRules:
    """Réponses du moteur (actions encumbrance et identify_item du paquet 1.6.0)."""

    def __init__(self):
        self.calls, self.down = [], False

    def resolve(self, edition, body, request_id):
        if self.down:
            raise RulesError()
        self.calls.append(deepcopy(body))
        action = body['action']
        creatures = {creature['id']: creature for creature in body['context']['creatures']}
        if action['kind'] == 'encumbrance':
            creature = creatures[action['target']]
            capacity = creature.get('carrying_capacity_lb') or creature['abilities']['str'] * 15

            def status(load):
                return 'within' if load <= capacity else 'over_capacity' if load <= 2 * capacity else 'over_limit'
            outcome = {'brick': 'outcome.encumbrance', 'creature': creature['id'], 'load_lb': action['load_lb'],
                       'capacity_lb': capacity, 'drag_lift_push_lb': 2 * capacity,
                       'status': status(action['load_lb']), 'warning': False, 'rules': ['rule:carrying_capacity']}
            final = outcome['status']
            if 'adding_lb' in action:
                after = action['load_lb'] + action['adding_lb']
                final = status(after)
                outcome.update(adding_lb=action['adding_lb'], after_lb=after, after_status=final,
                               warning=LEVELS.index(final) > LEVELS.index(outcome['status']))
            effects = [outcome]
            if final != 'within':
                effects.append({'brick': 'effect.speed', 'creature': creature['id'],
                                **({'max': 5} if final == 'over_capacity' else {'set': 0})})
            return {'outcome': 'effects', 'effects': effects, 'catalog': {'version': '1.6.0', 'sha256': 'c' * 64}}
        if action['kind'] == 'trade_payment':
            return {'outcome': 'effects', 'effects': [payment(action)]}
        assert action['kind'] == 'identify_item'
        outcome = {'brick': 'outcome.identification', 'method': action['method'], 'user': action.get('user'),
                   'identified': True, 'curse_revealed': False}
        if action['method'] == 'study' and not all(action['facts'].get(fact) for fact in ('short_rest_completed',
                                                                                         'physical_contact')):
            return {'outcome': 'gm_referral', 'referral': {'reason': 'insufficient_context'}}
        if action['method'] == 'merchant':
            return {'outcome': 'gm_referral', 'referral': {'reason': 'rule_not_validated', 'status': 'proposed'}}
        if action['method'] == 'arcana_check':
            if 'dc' not in action:
                return {'outcome': 'gm_referral', 'referral': {'reason': 'rule_not_validated', 'suggested_dc': 20}}
            roll_id = 'ability_check:' + action['user']
            rolls = {roll['id']: roll for roll in body.get('rolls', [])}
            if roll_id not in rolls:
                return {'outcome': 'roll_required', 'rolls': [{'id': roll_id, 'dice': '1d20', 'modifier': 2,
                                                               'target': {'kind': 'dc', 'value': action['dc']}}]}
            outcome['identified'] = rolls[roll_id]['dice'][0] + 2 >= action['dc']
        return {'outcome': 'effects', 'effects': [outcome]}


COINS = {'gp': 100, 'sp': 10, 'cp': 1}  # simulés comme le paquet 1.7.0 ; le vrai barème est testé dans rpg-rules


def payment(action):
    """Action trade_payment du moteur : petites pièces d'abord, monnaie rendue ; vente : le marchand paie."""
    price, purse = action['price_cp'], {} if action['side'] == 'sell' else action['purse']
    outcome = {'brick': 'outcome.trade_payment', 'price_cp': price, 'affordable': False, 'pay': {}, 'change': {}}
    if action['side'] == 'buy' and sum(COINS[cur] * n for cur, n in purse.items()) < price:
        return outcome
    remaining, pay = price if action['side'] == 'buy' else -price, {}
    for cur in sorted((cur for cur in purse if purse[cur] > 0), key=COINS.get):
        if remaining <= 0:
            break
        pay[cur] = min(purse[cur], -(-remaining // COINS[cur]))
        remaining -= pay[cur] * COINS[cur]
    change, rest = {}, -remaining
    for cur in ('gp', 'sp', 'cp'):
        if rest >= COINS[cur]:
            change[cur], rest = rest // COINS[cur], rest % COINS[cur]
    return outcome | {'affordable': True, 'pay': pay, 'change': change}


@pytest.fixture
def party(identity, progression_snapshot):
    settings, token = identity
    access = ProgressionAccess()
    rules = FakeInventoryRules()
    app = create_app(settings, rules_transport=Transport(progression_snapshot), access_gateway=access,
                     experience_rules=FakeExperienceRules(), inventory_rules=rules)
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('service/gm-agents', 'gm'), ('service/table', 'gm'),
                      ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role
    store = app.state.characters
    with TestClient(app) as client:
        ids = []
        for sub in ('user/alice', 'user/carol'):
            char, _ = create(client, lambda **c: token(**{'sub': sub, **c}), progression_snapshot,
                             choices=valid_choices(progression_snapshot, cls='wizard'))
            owner = principal(sub, scopes=('characters:read', 'characters:write', 'characters:state'))
            state = store.operate(owner, char['id'], {'kind': 'initialize', 'expected_version': 1,
                                                      'operation_id': str(uuid4())}, progression_snapshot)
            path = '/api/v1/characters/' + char['id'].split('/')[-1]
            response = client.patch(path + '/campaign', headers=player(token, sub), json={
                'campaign_ref': CAMPAIGN, 'expected_version': state['version'], 'operation_id': str(uuid4())})
            assert response.status_code == 200, response.text
            ids.append(char['id'])
        yield client, token, rules, ids


def player(token, sub='user/alice'):
    return headers(token, sub=sub, campaigns={CAMPAIGN: 'player'})


BASE = '/api/v1/campaigns/' + CAMPAIGN.split('/')[1]


def post(client, who, path, expect=200, method='post', **body):
    response = client.request(method, BASE + path, headers=who, json={'operation_id': str(uuid4()), **body})
    assert response.status_code == expect, response.text
    return response.json()


def view(client, who):
    response = client.get(BASE + '/inventory', headers=who, params={'lang': 'fr'})
    assert response.status_code == 200, response.text
    return response.json()


def loot(client, token, status='found', title='Coffre du gobelin', **body):
    return post(client, gm(token), '/loot', 201, title=title, status=status, **body)


def strength(rules):
    return next(call['context']['creatures'][0]['abilities']['str'] for call in rules.calls
                if call['action']['kind'] == 'encumbrance')


def test_unknown_item_properties_never_reach_a_player_screen(party):
    """BU-12, §13 : propriétés d'un objet inconnu jamais envoyées à un joueur avant identification ; butin préparé
    caché (liste, journal, réclamation)."""
    client, token, rules, (alice, carol) = party
    found = loot(client, token, items=[{'name': 'Épée ternie', 'description': 'Une lame noircie, tiède au toucher.',
                                        'weight_lb': 3, 'price': {'gp': 400}, 'identified': False,
                                        'properties': SECRET}])
    hidden = loot(client, token, status='prepared', title='Trésor du dragon',
                  items=[{'name': 'Couronne', 'weight_lb': 2, 'properties': {'note': 'Couronne du roi perdu'}}])
    for who in (player(token), player(token, 'user/carol')):
        seen = view(client, who)
        raw = json.dumps(seen, ensure_ascii=False)
        # Le prix (400) est cherché comme nombre isolé : un UUID tiré au hasard peut contenir « 400 ».
        assert 'Lame du serment' not in raw and not re.search(r'(?<![\w-])400(?![\w-])', raw)
        assert 'Trésor du dragon' not in raw
        assert 'Couronne' not in raw and hidden['id'] not in raw
        [shown] = seen['loots']
        [item] = shown['items']
        assert item['name'] == 'Épée ternie' and item['description'].startswith('Une lame')
        assert item['identified'] is False and 'properties' not in item and 'price' not in item
    # Même filtre par MCP.
    mcp = payload(tool(client, 'get_party_inventory', {'campaign': 'first'}, player(token)))
    assert 'Lame du serment' not in json.dumps(mcp, ensure_ascii=False) and 'Trésor du dragon' not in json.dumps(mcp)
    # Le MJ voit tout.
    master = view(client, gm(token))
    by_title = {row['title']: row for row in master['loots']}
    assert by_title['Coffre du gobelin']['items'][0]['properties'] == SECRET
    assert by_title['Trésor du dragon']['status'] == 'prepared'
    # Un joueur ne réclame pas un objet d'un butin préparé ni ne l'identifie.
    crown = by_title['Trésor du dragon']['items'][0]['id']
    post(client, player(token), '/inventory/moves', 404, item_id=crown, to=alice)
    response = client.post(BASE + '/party-items/' + crown.split('/')[1] + '/identification', headers=player(token),
                           json={'operation_id': str(uuid4()), 'method': 'spell', 'character_id': alice})
    assert response.status_code == 404
    assert found['items'][0]['properties'] == SECRET  # réponse au MJ qui a créé le butin


def test_shared_bag_purse_and_journal(party):
    """BU-1, BU-2 : sac commun et caisse visibles de tous ; chaque mouvement est tracé (qui, quoi, quand)."""
    client, token, rules, (alice, carol) = party
    found = loot(client, token, coins={'gp': 30, 'sp': 5},
                 items=[{'ref': 'rules:equipment/rope'}, {'name': 'Torche', 'weight_lb': 1, 'quantity': 3}])
    rope = found['items'][0]
    # Nom, poids et prix d'un objet du SRD lus dans le moteur de règles.
    assert (rope['name'], rope['weight_lb'], rope['price']) == ('Rope', 5.0, {'gp': 1})
    post(client, player(token), '/loot/' + found['id'].split('/')[1] + '/share')
    seen = view(client, player(token, 'user/carol'))
    assert {item['name'] for item in seen['stash']['items']} == {'Rope', 'Torche'} and seen['stash']['weight_lb'] == 8
    assert seen['purse'] == {'gp': 30, 'sp': 5}
    body = {'operation_id': str(uuid4()), 'currency': 'gp', 'amount': -10, 'reason': 'Chambre à l’auberge',
            'character_id': alice}
    first = client.post(BASE + '/purse', headers=player(token), json=body)
    assert first.status_code == 200 and first.json()['purse']['gp'] == 20
    assert client.post(BASE + '/purse', headers=player(token), json=body).json() == first.json()  # rejeu
    assert client.post(BASE + '/purse', headers=player(token), json={**body, 'amount': -5}).status_code == 409
    post(client, player(token), '/purse', 409, currency='gp', amount=-100)
    assert view(client, gm(token))['purse']['gp'] == 20
    # Prendre une torche du sac commun.
    torch = next(item for item in seen['stash']['items'] if item['name'] == 'Torche')
    post(client, player(token), '/inventory/moves', item_id=torch['id'], to=alice, quantity=1)
    journal = view(client, player(token))['journal']
    kinds = [entry['kind'] for entry in reversed(journal)]
    assert kinds == ['loot_found', 'loot_shared', 'purse', 'move']
    purse, move = journal[1], journal[0]
    assert (purse['currency'], purse['amount'], purse['character_id'], purse['actor_role']) == ('gp', -10, alice, 'player')
    assert (move['item_name'], move['quantity'], move['from_holder'], move['to_holder']) == ('Torche', 1, 'party', alice)
    assert all(entry['created_at'] for entry in journal) and 'actor_sub' not in move
    assert view(client, gm(token))['journal'][0]['actor_sub'] == 'user/alice'
    # Un joueur ne prépare pas de butin ; il ne prend pas un objet porté par un autre joueur.
    post(client, player(token), '/loot', 403, title='Triche')
    [mine] = next(row['items'] for row in view(client, gm(token))['characters'] if row['id'] == alice)
    post(client, player(token, 'user/carol'), '/inventory/moves', 409, item_id=mine['id'], to=carol)


def test_concurrent_claims_never_lose_or_duplicate_an_item(party):
    """§13 : réclamations simultanées du même objet ; une seule réussit, la quantité totale reste la même."""
    client, token, rules, (alice, carol) = party
    found = loot(client, token, items=[{'name': 'Anneau', 'weight_lb': 0}, {'name': 'Flèche', 'quantity': 3}])
    ring, arrows = found['items']
    claims = [(player(token), alice), (player(token, 'user/carol'), carol)] * 3
    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(lambda claim: client.post(BASE + '/inventory/moves', headers=claim[0], json={
            'operation_id': str(uuid4()), 'item_id': ring['id'], 'to': claim[1]}).status_code, claims))
    assert statuses.count(200) == 1 and statuses.count(409) == 5
    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(lambda claim: client.post(BASE + '/inventory/moves', headers=claim[0], json={
            'operation_id': str(uuid4()), 'item_id': arrows['id'], 'to': claim[1], 'quantity': 2}).status_code, claims))
    assert statuses.count(200) == 1
    master = view(client, gm(token))
    everything = [item for row in master['characters'] for item in row['items']] + master['loots'][0]['items']
    assert sorted((item['name'], item['quantity']) for item in everything) == [('Anneau', 1), ('Flèche', 1), ('Flèche', 2)]
    assert [entry['kind'] for entry in master['journal']].count('move') == 2
    # Coupure réseau : le même mouvement renvoyé rend le même reçu, sans rien déplacer deux fois.
    torch = loot(client, token, items=[{'name': 'Torche', 'quantity': 2}])['items'][0]
    body = {'operation_id': str(uuid4()), 'item_id': torch['id'], 'to': alice, 'quantity': 1}
    first = client.post(BASE + '/inventory/moves', headers=player(token), json=body).json()
    assert client.post(BASE + '/inventory/moves', headers=player(token), json=body).json() == first
    assert [item['quantity'] for item in view(client, gm(token))['loots'][1]['items']] == [1]


def test_table_shares_a_loot_for_the_gm_but_prepares_nothing(party):
    """Lot 1 (rpg-table) : la table révèle un butin, attribue ce que les joueurs ont réclamé, partage le reste et
    verse les parts égales depuis la caisse, au nom du MJ. Elle ne prépare ni n'identifie rien."""
    client, token, rules, (alice, carol) = party
    table = gm(token, 'service/table', 'service')
    prepared = loot(client, token, status='prepared', coins={'gp': 10}, items=[{'name': 'Anneau'}, {'name': 'Corde'}])
    ident = prepared['id'].split('/')[1]
    post(client, table, '/loot/' + ident + '/found')
    ring, rope = prepared['items']
    move = post(client, table, '/inventory/moves', item_id=ring['id'], to=alice)
    assert move['movement']['actor_role'] == 'agent' and move['movement']['character_id'] == alice
    post(client, table, '/loot/' + ident + '/share')
    paid = post(client, table, '/purse', currency='gp', amount=-5, reason='Part du butin', character_id=carol)
    assert paid['purse']['gp'] == 5
    seen = view(client, player(token))
    assert [item['name'] for item in seen['stash']['items']] == ['Corde']
    post(client, table, '/purse', 403, currency='gp', amount=5, character_id=carol)  # elle ne fait que verser
    post(client, table, '/purse', 403, currency='gp', amount=-1)
    post(client, table, '/loot', 403, title='Triche')
    response = client.post(BASE + '/party-items/' + rope['id'].split('/')[1] + '/identification', headers=table,
                           json={'operation_id': str(uuid4()), 'method': 'merchant', 'gm_confirmed': True})
    assert response.status_code == 403
    # Hors de ses campagnes, la table ne voit rien.
    other = headers(token, sub='service/table', token_use='service', roles=['service'], campaigns={})
    post(client, other, '/inventory/moves', 404, item_id=rope['id'], to=alice)


def test_encumbrance_warns_before_exceeding_and_applies_its_effects(party):
    """BU-3, BU-10, BU-11, §13 : le moteur calcule la charge ; dépasser est signalé avant ; Vitesse réduite."""
    client, token, rules, (alice, carol) = party
    found = loot(client, token, items=[{'name': 'Enclume', 'weight_lb': 300}, {'name': 'Plume', 'weight_lb': 0.5}])
    anvil, feather = found['items']
    light = post(client, player(token), '/inventory/moves', item_id=feather['id'], to=alice)
    assert light['applied'] and light['encumbrance']['status'] == 'within'
    capacity = strength(rules) * 15
    assert capacity < 300.5 <= 2 * capacity, 'la fiche de test doit dépasser sa capacité avec l’enclume'
    warned = post(client, player(token), '/inventory/moves', item_id=anvil['id'], to=alice)
    assert warned['applied'] is False and warned['warning'] is True
    assert warned['encumbrance']['after_status'] in ('over_capacity', 'over_limit')
    assert 'Enclume' in {item['name'] for item in view(client, gm(token))['loots'][0]['items']}  # rien n'a bougé
    done = post(client, player(token), '/inventory/moves', item_id=anvil['id'], to=alice, confirm_over_capacity=True)
    assert done['applied'] is True
    load = client.get('/api/v1/characters/' + alice.split('/')[1] + '/load', headers=player(token)).json()
    assert load['status'] == done['encumbrance']['after_status'] == 'over_capacity' and load['speed_ft'] == 5
    assert load['load_lb'] == 300.5 and load['capacity_lb'] == capacity
    # Porteur du sac commun : une monture, dont la capacité compte ; puis Carol, dont la charge inclut le sac.
    post(client, gm(token), '/inventory/carrier', method='put', kind='mount', name='Mule', carrying_capacity_lb=420)
    rope = loot(client, token, items=[{'ref': 'rules:equipment/rope'}])['items'][0]
    moved = post(client, player(token), '/inventory/moves', item_id=rope['id'], to='party')
    assert moved['encumbrance']['capacity_lb'] == 420 and rules.calls[-1]['context']['creatures'][0]['id'] == 'mount'
    post(client, player(token, 'user/carol'), '/inventory/carrier', method='put', kind='character', character_id=carol)
    carol_load = client.get('/api/v1/characters/' + carol.split('/')[1] + '/load', headers=player(token)).json()
    assert carol_load['load_lb'] == 5.0
    assert view(client, player(token))['stash']['carrier']['character_id'] == carol


def test_rules_engine_down_does_not_block_a_move(party):
    client, token, rules, (alice, carol) = party
    item = loot(client, token, items=[{'name': 'Sac', 'weight_lb': 2}])['items'][0]
    rules.down = True
    moved = post(client, player(token), '/inventory/moves', item_id=item['id'], to=alice)
    assert moved['applied'] and moved['encumbrance'] == {'status': 'unavailable', 'reason': 'service_unavailable'}


def identify(client, who, item, status=200, **body):
    response = client.post(BASE + '/party-items/' + item['id'].split('/')[1] + '/identification', headers=who,
                           json={'operation_id': str(uuid4()), **body})
    assert response.status_code == status, response.text
    return response.json()


def test_identification_reveals_properties_and_keeps_who_identified(party, monkeypatch):
    """Lot 3, BU-13 : sort, test d'Arcanes, étude, marchand ; les propriétés s'affichent et l'objet garde qui l'a
    identifié. Un joueur n'identifie que ce que tient son personnage ou le sac commun, sans s'attribuer de faits."""
    client, token, rules, (alice, carol) = party
    found = loot(client, token, items=[
        {'name': 'Épée ternie', 'identified': False, 'properties': SECRET},
        {'name': 'Amulette', 'identified': False, 'properties': {'rarity': 'rare', 'identify_dc': 15, 'aura': 'protection'}},
        {'name': 'Orbe', 'identified': False, 'properties': {'rarity': 'uncommon'}},
        {'name': 'Bague', 'identified': False, 'properties': {'rarity': 'common'}}])
    sword, amulet, orb, ring = sorted(found['items'], key=lambda item: ['Épée ternie', 'Amulette', 'Orbe', 'Bague'].index(item['name']))
    # Dans un butin pas encore partagé : un joueur ne l'identifie pas.
    identify(client, player(token), sword, 403, method='spell', character_id=alice, ritual=True)
    post(client, player(token), '/loot/' + found['id'].split('/')[1] + '/share')
    post(client, gm(token), '/inventory/moves', item_id=ring['id'], to=carol)
    identify(client, player(token), ring, 403, method='arcana_check', character_id=alice)  # tenu par Carol
    # Sort Identification : il doit être préparé ; sans rituel, un emplacement de niveau 1 est dépensé.
    identify(client, player(token), sword, 403, method='spell', character_id=alice)
    from rpg_characters.api.party_inventory import Sheet
    context = Sheet.context
    monkeypatch.setattr(Sheet, 'context', lambda self, cid: (lambda value: value | {'creature': {
        **value['creature'], 'prepared_spells': [*value['creature'].get('prepared_spells', []), 'spell/identify']}})(
        context(self, cid)))
    identify(client, player(token), sword, 422, method='spell', character_id=alice)
    sheet = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    slots = sheet['state']['spell_slots'][0]
    done = identify(client, player(token), sword, method='spell', character_id=alice, expected_version=sheet['version'])
    assert done['identified'] is True and done['item']['properties'] == SECRET
    assert (done['item']['identified_by'], done['item']['identified_method']) == (alice, 'spell')
    assert rules.calls[-1]['action'] == {'kind': 'identify_item', 'method': 'spell', 'rarity': 'rare', 'facts': {},
                                         'user': alice}
    after = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    assert after['state']['spell_slots'][0] == slots - 1
    shown = {item['name']: item for item in view(client, player(token, 'user/carol'))['stash']['items']}
    assert shown['Épée ternie']['properties'] == SECRET and 'properties' not in shown['Orbe']
    # Étude : les faits déclarés par un joueur sont ignorés, le MJ les atteste.
    studied = identify(client, player(token), orb, method='study', character_id=alice,
                       facts={'short_rest_completed': True, 'physical_contact': True})
    assert studied['identified'] is False and studied['referral'] == {'reason': 'insufficient_context'}
    # Test d'Arcanes : le DD du MJ reste caché, le joueur voit seulement le jet à faire.
    pending = identify(client, player(token), amulet, method='arcana_check', character_id=alice)
    assert pending['identified'] is False and pending['outcome'] == 'roll_required'
    assert pending['rolls'] == [{'id': 'ability_check:' + alice, 'dice': '1d20', 'modifier': 2}]
    failed = identify(client, player(token), amulet, method='arcana_check', character_id=alice,
                      rolls=[{'id': 'ability_check:' + alice, 'dice': [5]}])
    assert failed == {'identified': False, 'outcome': 'effects'}
    success = identify(client, player(token), amulet, method='arcana_check', character_id=alice,
                       rolls=[{'id': 'ability_check:' + alice, 'dice': [13]}])
    assert success['identified'] and success['item']['properties']['aura'] == 'protection'
    # Sans DD : renvoi au MJ ; le joueur ne voit pas le DD suggéré, le MJ si.
    referred = identify(client, player(token), orb, method='arcana_check', character_id=alice)
    assert referred['referral'] == {'reason': 'rule_not_validated'}
    assert identify(client, gm(token), orb, method='arcana_check', character_id=alice)['referral']['suggested_dc'] == 20
    # Marchand : le MJ, qui joue le marchand, tranche ; un joueur ne peut pas confirmer à sa place.
    identify(client, player(token), orb, 403, method='merchant', gm_confirmed=True)
    bought = identify(client, gm(token), orb, method='merchant', gm_confirmed=True)
    assert bought['item']['identified_method'] == 'merchant' and bought['item']['identified_by'] == 'user/bob'
    entries = [entry for entry in view(client, player(token))['journal'] if entry['kind'] == 'identify']
    assert len(entries) == 3 and {entry['item_name'] for entry in entries} == {'Épée ternie', 'Amulette', 'Orbe'}


def use(client, who, item, character_id, version, operation_id=None):
    return client.post(BASE + '/party-items/' + item['id'].split('/')[1] + '/use', headers=who, json={
        'operation_id': operation_id or str(uuid4()), 'character_id': character_id, 'expected_version': version})


def test_unknown_item_can_be_used_blind_and_its_effects_apply(party):
    """BU-14 : un objet inconnu s'utilise à l'aveugle ; ses effets s'appliquent sans révéler ses propriétés."""
    client, token, rules, (alice, carol) = party
    post(client, gm(token), '/loot', 422, title='Piège', items=[
        {'name': 'Fiole', 'properties': {'on_use': {'effects': [{'brick': 'effect.teleport'}]}}}])
    vial = loot(client, token, items=[{'name': 'Fiole trouble', 'identified': False, 'properties': {
        'true_name': 'Poison de vipère', 'on_use': {'consumable': True, 'effects': [{'brick': 'outcome.damage', 'total': 3}]}}}])['items'][0]
    post(client, player(token), '/inventory/moves', item_id=vial['id'], to=alice)
    sheet = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    hp = sheet['state']['hp_current']
    # Version de fiche périmée : la fiche refuse, la fiole reste et rien n'est noté.
    assert use(client, player(token), vial, alice, sheet['version'] + 5).status_code == 409
    assert [row['items'] for row in view(client, gm(token))['characters'] if row['id'] == alice][0][0]['quantity'] == 1
    assert not [entry for entry in view(client, gm(token))['journal'] if entry['kind'] == 'use']
    operation = str(uuid4())
    response = use(client, player(token), vial, alice, sheet['version'], operation)
    assert response.status_code == 200, response.text
    used = response.json()
    assert used['effects_applied'] and used['character']['state']['hp_current'] == hp - 3
    raw = json.dumps(used, ensure_ascii=False)
    assert 'Poison' not in raw and 'outcome.damage' not in raw
    # Renvoi après coupure : même reçu, les PV ne baissent pas deux fois ; la dose consommée ne resert pas.
    again = use(client, player(token), vial, alice, sheet['version'], operation)
    assert again.status_code == 200 and again.json()['character']['state']['hp_current'] == hp - 3
    assert use(client, player(token), vial, alice, used['character']['version']).status_code == 404
    assert not any(row['items'] for row in view(client, player(token))['characters'])  # consommée
    assert 'detail' not in view(client, player(token))['journal'][0]
    assert view(client, gm(token))['journal'][0]['detail']['effects'] == [{'brick': 'outcome.damage', 'total': 3}]


def test_interrupted_use_is_finished_by_a_retry_never_given_back(party, monkeypatch):
    """Coupure pendant l'application des effets : la dose reste consommée et l'usage noté ; un renvoi avec le même
    operation_id termine l'application, sans doubler les effets ni rendre la dose."""
    client, token, rules, (alice, carol) = party
    post(client, gm(token), '/loot', 422, title='Piège', items=[{'name': 'Fiole', 'properties': {
        'on_use': {'effects': [{'brick': 'item.consume', 'item': 'equipment/rope', 'quantity': 1, 'spell': 'x'}]}}}])
    potion = loot(client, token, items=[{'name': 'Potion', 'properties': {'on_use': {'consumable': True, 'effects': [
        {'brick': 'outcome.damage', 'total': 1}, {'brick': 'outcome.damage', 'total': 2}]}}}])['items'][0]
    post(client, player(token), '/inventory/moves', item_id=potion['id'], to=alice)
    sheet = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    from rpg_characters.api.party_inventory import Sheet
    apply = Sheet.apply_owed

    def cut(self, *args):
        monkeypatch.setattr(Sheet, 'apply_owed', apply)
        raise RuntimeError('network cut')
    monkeypatch.setattr(Sheet, 'apply_owed', cut)
    operation = str(uuid4())
    assert use(client, player(token), potion, alice, sheet['version'], operation).status_code == 500
    assert not any(row['items'] for row in view(client, gm(token))['characters'])  # dose réservée, pas rendue
    done = use(client, player(token), potion, alice, sheet['version'], operation)
    assert done.status_code == 200 and done.json()['character']['state']['hp_current'] == sheet['state']['hp_current'] - 3
    again = use(client, player(token), potion, alice, sheet['version'], operation).json()
    assert again['character']['state']['hp_current'] == sheet['state']['hp_current'] - 3
    assert [entry['kind'] for entry in view(client, gm(token))['journal']].count('use') == 1


def test_sheet_changed_between_reservation_and_effects_still_gets_them(party, monkeypatch):
    """La table écrit sur la fiche pendant l'usage : les effets réservés s'appliquent quand même, une seule fois."""
    client, token, rules, (alice, carol) = party
    potion = loot(client, token, items=[{'name': 'Potion', 'properties': {'on_use': {'consumable': True, 'effects': [
        {'brick': 'outcome.damage', 'total': 2}, {'brick': 'outcome.damage', 'total': 3}]}}}])['items'][0]
    post(client, player(token), '/inventory/moves', item_id=potion['id'], to=alice)
    path = '/api/v1/characters/' + alice.split('/')[1]
    sheet = client.get(path, headers=player(token)).json()
    from rpg_characters.api.party_inventory import Sheet
    apply = Sheet.apply_owed

    def table_hits_first(self, *args):
        current = client.get(path, headers=gm(token)).json()
        hit = client.post(path + '/rules-effects', headers=gm(token), json={
            'operation_id': str(uuid4()), 'expected_version': current['version'],
            'effects': [{'brick': 'outcome.damage', 'total': 1}]})
        assert hit.status_code == 200, hit.text
        return apply(self, *args)
    monkeypatch.setattr(Sheet, 'apply_owed', table_hits_first)
    operation = str(uuid4())
    done = use(client, player(token), potion, alice, sheet['version'], operation)
    assert done.status_code == 200, done.text
    assert done.json()['character']['state']['hp_current'] == sheet['state']['hp_current'] - 6
    monkeypatch.setattr(Sheet, 'apply_owed', apply)
    again = use(client, player(token), potion, alice, sheet['version'], operation)
    assert again.status_code == 200 and client.get(path, headers=player(token)).json()['state']['hp_current'] == \
        sheet['state']['hp_current'] - 6


def test_concurrent_uses_of_one_dose_apply_once(party):
    client, token, rules, (alice, carol) = party
    potion = loot(client, token, items=[{'name': 'Potion', 'properties': {
        'on_use': {'consumable': True, 'effects': [{'brick': 'outcome.damage', 'total': 1}]}}}])['items'][0]
    post(client, player(token), '/inventory/moves', item_id=potion['id'], to=alice)
    sheet = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: use(client, player(token), potion, alice, sheet['version']).status_code,
                                 range(4)))
    assert statuses.count(200) == 1 and all(code in (404, 409) for code in statuses if code != 200)
    after = client.get('/api/v1/characters/' + alice.split('/')[1], headers=player(token)).json()
    assert after['state']['hp_current'] == sheet['state']['hp_current'] - 1
    assert [entry['kind'] for entry in view(client, gm(token))['journal']].count('use') == 1


def test_review_guards_names_attribution_carrier_and_prepared_journal(party):
    """Nom d'un objet inconnu donné par le MJ, attribution d'un mouvement, porteur, journal d'un butin préparé."""
    client, token, rules, (alice, carol) = party
    post(client, gm(token), '/loot', 422, title='Sans nom', items=[{'ref': 'rules:equipment/rope', 'identified': False}])
    coil = loot(client, token, items=[{'ref': 'rules:equipment/rope', 'identified': False, 'name': 'Cordage étrange'}])
    assert 'Rope' not in json.dumps(view(client, player(token)), ensure_ascii=False)
    item = coil['items'][0]
    assert item['name'] == 'Cordage étrange' and item['weight_lb'] == 5.0
    # Un joueur n'attribue pas un mouvement au personnage d'un autre.
    post(client, player(token), '/inventory/moves', 403, item_id=item['id'], to='party', character_id=carol)
    # Porteur : un joueur désigne son personnage ou une monture du SRD (capacité lue dans le moteur), pas une
    # capacité inventée, ni le personnage d'un autre.
    post(client, player(token), '/inventory/carrier', 403, method='put', kind='mount', name='Âne', carrying_capacity_lb=1e6)
    post(client, player(token), '/inventory/carrier', 403, method='put', kind='character', character_id=carol)
    mule = post(client, player(token), '/inventory/carrier', method='put', kind='mount', ref='rules:equipment/mule')
    assert mule['carrier'] == {'kind': 'mount', 'ref': 'rules:equipment/mule', 'name': 'Mule', 'carrying_capacity_lb': 420.0}
    # Le porteur pose un objet dans le sac : sa charge ne change pas, pas de contrôle.
    post(client, player(token), '/inventory/carrier', method='put', kind='character', character_id=alice)
    post(client, player(token), '/inventory/moves', item_id=item['id'], to=alice)
    calls = len(rules.calls)
    put_down = post(client, player(token), '/inventory/moves', item_id=item['id'], to='party')
    assert 'encumbrance' not in put_down and len(rules.calls) == calls
    # Le MJ sort un objet d'un butin préparé : rien n'en paraît au journal des joueurs.
    hidden = loot(client, token, status='prepared', title='Trésor caché', items=[{'name': 'Gemme noire'}])
    post(client, gm(token), '/inventory/moves', item_id=hidden['items'][0]['id'], to=carol)
    post(client, gm(token), '/inventory/moves', item_id=hidden['items'][0]['id'], to=hidden['id'], expect=422)
    raw = json.dumps(view(client, player(token))['journal'], ensure_ascii=False)
    assert hidden['id'] not in raw


def test_ai_gm_prepares_loot_and_rest_matches_mcp(party):
    client, token, rules, (alice, carol) = party
    created = post(client, agent(token), '/loot', 201, title='Butin de la crypte', status='prepared',
                   items=[{'name': 'Calice', 'weight_lb': 1}])
    post(client, agent(token), '/loot/' + created['id'].split('/')[1] + '/found')
    rest = view(client, player(token))
    assert rest['loots'][0]['status'] == 'found'
    mcp = payload(tool(client, 'get_party_inventory', {'campaign': 'first', 'lang': 'fr'}, player(token)))
    assert mcp == rest


def purse_of(client, who, character):
    return next(row['purse'] for row in view(client, who)['characters'] if row['id'] == character)


def test_buy_and_sell_at_a_merchant_with_purse_and_journal(party):
    """Lot 4 (BU-16, §13) : achat payé depuis la bourse d'un personnage ou la caisse, vente créditée ; le journal
    retrace chaque achat et vente ; pas de perte ni de duplication d'objet ou d'argent."""
    client, token, rules, (alice, carol) = party
    table = gm(token, 'service/table', 'service')
    start = purse_of(client, player(token), alice)  # richesse de départ de la création
    loot(client, token, status='prepared', coins={'gp': 20})
    shared = loot(client, token, coins={'gp': 20})
    post(client, table, '/loot/' + shared['id'].split('/')[1] + '/share')
    # La part versée par la table arrive dans la bourse du personnage.
    before = view(client, gm(token))['purse']['gp']
    post(client, table, '/purse', currency='gp', amount=-10, reason='Part du butin', character_id=alice, transfer=True)
    assert purse_of(client, player(token), alice)['gp'] == start.get('gp', 0) + 10
    # Sans transfert, character_id dit seulement pour qui la caisse paie (l'auberge) : la bourse ne bouge pas.
    post(client, gm(token), '/purse', currency='gp', amount=-1, reason='Auberge', character_id=alice)
    assert purse_of(client, player(token), alice)['gp'] == start.get('gp', 0) + 10
    assert view(client, gm(token))['purse']['gp'] == before - 11
    # Dépôt depuis la bourse : jamais plus que ce qu'elle contient.
    post(client, player(token), '/purse', 409, currency='gp', amount=10**6, character_id=alice, transfer=True)
    wallet = {**start, 'gp': start.get('gp', 0) + 10, 'sp': start.get('sp', 0)}
    body = {'operation_id': str(uuid4()), 'side': 'buy', 'payer': alice, 'price_cp': 95, 'merchant': 'Brann le forgeron',
            'merchant_ref': 'codex:merchant/brann', 'item': {'ref': 'rules:equipment/rope'}}
    response = client.post(BASE + '/inventory/trades', headers=table, json=body)
    assert response.status_code == 200, response.text
    bought = response.json()
    assert bought['item']['name'] == 'Rope' and bought['item']['holder'] == alice
    assert bought['movement']['kind'] == 'buy' and bought['movement']['amount'] == 95
    paid = [call['action'] for call in rules.calls if call['action']['kind'] == 'trade_payment'][-1]
    assert paid['purse'] == {cur: n for cur, n in wallet.items() if n}
    after = purse_of(client, player(token), alice)
    assert sum(COINS[cur] * n for cur, n in after.items()) == sum(COINS[cur] * n for cur, n in wallet.items()) - 95
    # Coupure réseau : le même achat renvoyé rend le même reçu, sans payer ni créer l'objet deux fois.
    assert client.post(BASE + '/inventory/trades', headers=table, json=body).json() == bought
    assert purse_of(client, gm(token), alice) == after
    # Vente d'un objet du groupe depuis la caisse commune : l'objet disparaît, la caisse est créditée.
    rope = bought['item']['id']
    # L'objet n'est plus où l'appelant le croit (pris par un autre entre-temps) : rien n'est vendu.
    post(client, gm(token), '/inventory/trades', 409, side='sell', payer='party', price_cp=55, merchant='Brann',
         item_id=rope, from_holder='party')
    sold = post(client, gm(token), '/inventory/trades', side='sell', payer='party', price_cp=55, merchant='Brann',
                item_id=rope, character_id=alice, from_holder=alice)
    assert sold['movement']['kind'] == 'sell' and sold['purse'] == {'gp': 9, 'sp': 5, 'cp': 5}
    assert rope not in json.dumps(view(client, gm(token))['characters'])
    post(client, gm(token), '/inventory/trades', 404, side='sell', payer='party', price_cp=55, merchant='Brann',
         item_id=rope)  # déjà vendu : l'objet n'existe plus
    # Bourse insuffisante : rien ne bouge.
    post(client, table, '/inventory/trades', 409, side='buy', payer=carol, price_cp=10**8, merchant='Brann',
         item={'name': 'Couronne', 'price': {'gp': 10**6}})
    journal = view(client, player(token))['journal']
    trades = [entry for entry in journal if entry['kind'] in ('buy', 'sell')]
    assert [(entry['kind'], entry['item_name'], entry['amount']) for entry in trades] == [
        ('sell', 'Rope', 55), ('buy', 'Rope', 95)]
    assert 'detail' not in trades[0] and trades[1]['character_id'] == alice
    # Un joueur ne fait pas d'échange lui-même : il passe par l'étal de la table ; la table ne prépare rien.
    post(client, player(token), '/inventory/trades', 403, side='buy', payer=alice, price_cp=1, merchant='Brann',
         item={'name': 'Pomme'})
    mcp = payload(tool(client, 'trade_with_merchant', {
        'campaign': 'first', 'operation_id': str(uuid4()), 'side': 'buy', 'payer': 'party', 'price_cp': 100,
        'merchant': 'Brann', 'item': {'ref': 'rules:equipment/rope'}, 'to': 'party'}, gm(token, 'service/gm-agents', 'service')))
    assert mcp['movement']['kind'] == 'buy' and mcp['purse']['gp'] == 8


def test_concurrent_trades_never_spend_twice(party):
    """§13 : deux achats simultanés que la bourse ne peut payer qu'une fois, deux ventes du même objet : un seul
    réussit ; l'argent et les objets restent justes."""
    client, token, rules, (alice, carol) = party
    table = gm(token, 'service/table', 'service')
    found = loot(client, token, coins={'gp': 3}, items=[{'name': 'Gemme', 'price': {'gp': 50}}])
    post(client, table, '/loot/' + found['id'].split('/')[1] + '/share')

    def buy(_):
        return client.post(BASE + '/inventory/trades', headers=table, json={
            'operation_id': str(uuid4()), 'side': 'buy', 'payer': 'party', 'price_cp': 200, 'merchant': 'Brann',
            'item': {'name': 'Lanterne'}}).status_code
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(buy, range(4)))
    assert statuses.count(200) == 1 and statuses.count(409) == 3
    master = view(client, gm(token))
    assert sum(COINS[cur] * n for cur, n in master['purse'].items()) == 100
    gem = next(item for item in master['stash']['items'] if item['name'] == 'Gemme')

    def sell(_):
        return client.post(BASE + '/inventory/trades', headers=table, json={
            'operation_id': str(uuid4()), 'side': 'sell', 'payer': 'party', 'price_cp': 5000, 'merchant': 'Brann',
            'item_id': gem['id']}).status_code
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(sell, range(4)))
    assert statuses.count(200) == 1
    master = view(client, gm(token))
    assert sum(COINS[cur] * n for cur, n in master['purse'].items()) == 5100
    assert [item['name'] for item in master['stash']['items']] == ['Lanterne']
