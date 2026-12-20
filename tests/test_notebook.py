"""Carnet du joueur, lot 0 (CDC Carnet du joueur CJ-1, CJ-6 à CJ-8, CJ-10) : tests d'acceptation du lot.

Rôles : Alice et Carol jouent dans la campagne, Bob en est le MJ humain, service/gm-agents le MJ IA ; Dave a un jeton
qui prétend la campagne mais le hub ne l'y connaît pas (joueur hors campagne)."""
from dataclasses import replace
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from test_api_characters import CatalogTransport, create, headers
from test_campaign_operations import CAMPAIGN, gm
from test_experience import FakeExperienceRules, ProgressionAccess, agent
from test_mcp_server import payload, tool
from test_skeleton import identity  # noqa: F401  (fixture)

SECRET = 'Brann ment sur l’incendie, à vérifier'
GROUP = '/api/v1/campaigns/' + CAMPAIGN.split('/')[1] + '/notebook'


@pytest.fixture
def carnet(identity, game_snapshot):
    settings, token = identity
    settings = replace(settings, mechanics_version='1.3.1')
    access = ProgressionAccess()
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('service/gm-agents', 'gm'),
                      ('service/table', 'gm'), ('user/carol', 'player')):
        access.roles[sub, CAMPAIGN] = role
    app = create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access,
                     experience_rules=FakeExperienceRules())
    with TestClient(app) as client:
        ids = []
        for sub in ('user/alice', 'user/carol'):
            char, _ = create(client, lambda **c: token(**{'sub': sub, **c}), game_snapshot)
            response = client.patch('/api/v1/characters/' + char['id'].split('/')[-1] + '/campaign',
                                    headers=player(token, sub), json={'campaign_ref': CAMPAIGN, 'expected_version': 1,
                                                                      'operation_id': str(uuid4())})
            assert response.status_code == 200, response.text
            ids.append(char['id'])
        yield client, token, access, ids, (settings, game_snapshot)


def player(token, sub='user/alice'):
    return headers(token, sub=sub, campaigns={CAMPAIGN: 'player'})


def book(character_id):
    return '/api/v1/characters/' + character_id.split('/')[1] + '/notebook'


def entry_path(entry_id):
    return '/api/v1/notebook/' + entry_id.split('/')[1]


def write(client, who, character_id, expect=201, **body):
    response = client.post(book(character_id), headers=who,
                           json={'operation_id': str(uuid4()), 'title': 'Note', **body})
    assert response.status_code == expect, response.text
    return response.json()


def read(client, who, path, expect=200, **params):
    response = client.get(path, headers=who, params=params)
    assert response.status_code == expect, response.text
    return response.json()


def titles(view):
    return [item['title'] for item in view['items']]


def test_player_writes_edits_and_deletes_notes(carnet):
    """CJ-1 : un joueur crée, modifie, supprime ses notes ; rejeu idempotent, version comparée."""
    client, token, access, (alice, carol), _ = carnet
    body = {'operation_id': str(uuid4()), 'title': 'Brann', 'content': SECRET}
    first = client.post(book(alice), headers=player(token), json=body)
    assert first.status_code == 201, first.text
    note = first.json()
    assert (note['kind'], note['source'], note['visibility'], note['version'], note['mine']) == (
        'note', 'player', 'private', 1, True)
    assert client.post(book(alice), headers=player(token), json=body).json() == note  # rejeu
    conflict = client.post(book(alice), headers=player(token), json={**body, 'title': 'Autre'})
    assert conflict.status_code == 409 and conflict.json()['error']['code'] == 'operation_conflict'
    assert titles(read(client, player(token), book(alice))) == ['Brann']
    # Un joueur n'écrit que dans son propre carnet.
    write(client, player(token, 'user/carol'), alice, 404)

    changed = client.patch(entry_path(note['id']), headers=player(token),
                           json={'expected_version': 1, 'content': 'Brann dit vrai finalement'})
    assert changed.status_code == 200 and changed.json()['version'] == 2
    assert changed.json()['content'] == 'Brann dit vrai finalement' and changed.json()['title'] == 'Brann'
    stale = client.patch(entry_path(note['id']), headers=player(token), json={'expected_version': 1, 'title': 'X'})
    assert stale.status_code == 409
    assert client.delete(entry_path(note['id']), headers=player(token), params={'expected_version': 1}).status_code == 409
    deleted = client.delete(entry_path(note['id']), headers=player(token), params={'expected_version': 2})
    assert deleted.status_code == 200 and deleted.json() == {'id': note['id'], 'deleted': True}
    assert read(client, player(token), book(alice))['items'] == []
    read(client, player(token), entry_path(note['id']), 404)


def test_draft_is_kept_server_side_across_a_restart(carnet):
    """Robustesse : une note en cours est enregistrée côté serveur ; une coupure (redémarrage) ne la perd pas, et
    elle disparaît quand la note est enregistrée."""
    client, token, access, (alice, carol), (settings, snapshot) = carnet
    saved = client.put(book(alice) + '/drafts', headers=player(token),
                       json={'title': 'Incendie', 'content': 'Brann ment sur l’incen'})
    assert saved.status_code == 200 and saved.json()['entry_id'] is None
    # Le MJ, le MJ IA et un autre joueur ne lisent ni n'écrasent le brouillon.
    for other in (gm(token), agent(token), player(token, 'user/carol')):
        read(client, other, book(alice) + '/drafts', 404)
        assert client.put(book(alice) + '/drafts', headers=other, json={'content': 'x'}).status_code == 404
    restarted = create_app(settings, rules_transport=CatalogTransport(snapshot), access_gateway=access,
                           experience_rules=FakeExperienceRules())
    with TestClient(restarted) as again:
        [draft] = read(again, player(token), book(alice) + '/drafts')['items']
        assert (draft['title'], draft['content']) == ('Incendie', 'Brann ment sur l’incen')
        # Une note écrite ailleurs (autre onglet, MCP) n'efface pas la note en cours ; seule la note tirée du
        # brouillon l'efface.
        write(again, player(token), alice, title='Autre note')
        assert titles(read(again, player(token), book(alice) + '/drafts')) == ['Incendie']
        note = write(again, player(token), alice, title='Incendie', content=SECRET, from_draft=True)
        assert read(again, player(token), book(alice) + '/drafts')['items'] == []
        # Brouillon d'une modification, abandonné ensuite.
        again.put(book(alice) + '/drafts', headers=player(token),
                  json={'entry_id': note['id'], 'title': 'Incendie', 'content': 'En cours'})
        assert [row['entry_id'] for row in read(again, player(token), book(alice) + '/drafts')['items']] == [note['id']]
        assert again.patch(entry_path(note['id']), headers=player(token),
                           json={'expected_version': 1, 'visibility': 'group'}).status_code == 200
        assert [row['entry_id'] for row in read(again, player(token), book(alice) + '/drafts')['items']] == [note['id']]
        discarded = again.delete(book(alice) + '/drafts', headers=player(token), params={'entry_id': note['id']})
        assert discarded.status_code == 200
        assert read(again, player(token), book(alice) + '/drafts')['items'] == []


def test_private_entry_is_refused_to_gm_agent_and_other_players_on_every_route(carnet):
    """CJ-6 : le MJ, le MJ IA, un autre joueur et un joueur hors campagne reçoivent 404/403 sur une entrée privée, par
    REST et par MCP ; aucune réponse ne contient son texte."""
    client, token, access, (alice, carol), _ = carnet
    note = write(client, player(token), alice, title='Mes soupçons', content=SECRET)
    outsider = headers(token, sub='user/dave', campaigns={CAMPAIGN: 'player'})
    uuid, ident = note['id'].split('/')[1], alice.split('/')[1]
    others = {'MJ humain': gm(token), 'MJ IA': agent(token), 'table': gm(token, 'service/table', 'service'),
              'autre joueur': player(token, 'user/carol'), 'hors campagne': outsider}
    for role, who in others.items():
        responses = [client.get(book(alice), headers=who), client.get(book(alice), headers=who, params={'q': 'Brann'}),
                     client.get(entry_path(note['id']), headers=who),
                     client.patch(entry_path(note['id']), headers=who, json={'expected_version': 1, 'title': 'X'}),
                     client.patch(entry_path(note['id']), headers=who,
                                  json={'expected_version': 1, 'visibility': 'group'}),
                     client.delete(entry_path(note['id']), headers=who, params={'expected_version': 1}),
                     client.get(book(alice) + '/drafts', headers=who),
                     client.put(book(alice) + '/drafts', headers=who, json={'content': 'x'}),
                     client.delete(book(alice) + '/drafts', headers=who)]
        for response in responses:
            assert response.status_code in (403, 404), (role, response.request.url, response.status_code)
            assert 'Brann' not in response.text and 'soupçons' not in response.text
        group = client.get(GROUP, headers=who)
        assert group.status_code in ((404,) if role == 'hors campagne' else (200, 403)), (role, group.text)
        assert 'soupçons' not in group.text
        calls = [('list_notebook', {'ident': ident}), ('list_notebook', {'ident': ident, 'q': 'brann'}),
                 ('get_notebook_entry', {'entry': uuid}),
                 ('update_notebook_entry', {'entry': uuid, 'expected_version': 1, 'content': 'X'}),
                 ('update_notebook_entry', {'entry': uuid, 'expected_version': 1, 'visibility': 'group'}),
                 ('delete_notebook_entry', {'entry': uuid, 'expected_version': 1}),
                 ('get_notebook_drafts', {'ident': ident}), ('save_notebook_draft', {'ident': ident, 'content': 'x'}),
                 ('read_group_notebook', {'campaign': 'first'})]
        for name, arguments in calls:
            value = tool(client, name, arguments, who)
            assert 'Brann' not in json.dumps(value, ensure_ascii=False), (role, name)
            if name != 'read_group_notebook' or role == 'hors campagne':
                assert value['isError'] and value['structuredContent']['error']['code'] in ('not_found', 'forbidden')
    # L'entrée est intacte, son joueur la lit toujours et personne n'a écrit de brouillon dans son carnet.
    assert read(client, player(token), entry_path(note['id']))['content'] == SECRET
    assert read(client, player(token), book(alice) + '/drafts')['items'] == []
    assert payload(tool(client, 'get_notebook_entry', {'entry': uuid}, player(token)))['version'] == 1


def test_sharing_with_the_group_or_with_one_player(carnet):
    """CJ-7, CJ-8 : une note partagée avec le groupe apparaît dans le carnet de groupe (joueurs, MJ, MJ IA) ; une note
    partagée avec un joueur n'apparaît que chez lui ; un joueur hors campagne ne voit pas le carnet de groupe."""
    client, token, access, (alice, carol), _ = carnet
    theory = write(client, player(token), alice, title='Théorie', content='Le phare cache un culte')
    for_carol = write(client, player(token), alice, title='Pour Carol', content='Rendez-vous à minuit',
                      visibility='player', shared_with=carol)
    # Carol complète le carnet de groupe.
    write(client, player(token, 'user/carol'), carol, title='Plan', content='Fouiller la crypte', visibility='group')
    shared = client.patch(entry_path(theory['id']), headers=player(token),
                          json={'expected_version': 1, 'visibility': 'group'})
    assert shared.status_code == 200 and shared.json()['visibility'] == 'group'
    for who in (player(token), player(token, 'user/carol'), gm(token), agent(token)):
        assert sorted(titles(read(client, who, GROUP))) == ['Plan', 'Théorie']
    mcp = payload(tool(client, 'read_group_notebook', {'campaign': 'first'}, agent(token)))
    assert sorted(titles(mcp)) == ['Plan', 'Théorie'] and 'minuit' not in json.dumps(mcp, ensure_ascii=False)
    outsider = headers(token, sub='user/dave', campaigns={CAMPAIGN: 'player'})
    read(client, outsider, GROUP, 404)
    read(client, outsider, entry_path(theory['id']), 404)
    # Un joueur exclu par le hub perd aussitôt le carnet de groupe.
    access.roles['user/carol', CAMPAIGN] = None
    read(client, player(token, 'user/carol'), GROUP, 404)
    access.roles['user/carol', CAMPAIGN] = 'player'

    # Partagée avec Carol : chez elle seulement.
    assert 'Pour Carol' in titles(read(client, player(token, 'user/carol'), book(carol)))
    seen = read(client, player(token, 'user/carol'), entry_path(for_carol['id']))
    assert seen['mine'] is False and 'shared_with' not in seen
    for who in (gm(token), agent(token)):
        read(client, who, entry_path(for_carol['id']), 404)
    # Carol lit mais ne réécrit pas les entrées d'Alice.
    assert client.patch(entry_path(theory['id']), headers=player(token, 'user/carol'),
                        json={'expected_version': 2, 'title': 'X'}).status_code == 403
    assert client.patch(entry_path(for_carol['id']), headers=player(token, 'user/carol'),
                        json={'expected_version': 1, 'title': 'X'}).status_code == 403
    # Partage seulement avec un personnage de la même campagne, et shared_with va avec visibility=player.
    assert client.patch(entry_path(theory['id']), headers=player(token),
                        json={'expected_version': 2, 'visibility': 'player',
                              'shared_with': 'character/' + str(uuid4())}).status_code == 422
    write(client, player(token), alice, 422, visibility='group', shared_with=carol)
    # Reprendre la note : elle quitte le carnet de groupe.
    client.patch(entry_path(theory['id']), headers=player(token), json={'expected_version': 2, 'visibility': 'private'})
    assert titles(read(client, gm(token), GROUP)) == ['Plan']
    read(client, player(token, 'user/carol'), entry_path(theory['id']), 404)


def test_shared_entries_follow_characters_that_leave_the_campaign(carnet):
    """Une entrée partagée ne reste visible des autres que tant que le personnage qui l'a écrite (et, pour un partage
    avec un joueur, celui qui la reçoit) est dans la campagne : détacher le personnage reprend ses partages."""
    client, token, access, (alice, carol), _ = carnet
    write(client, player(token), alice, title='Théorie', visibility='group')
    for_carol = write(client, player(token), alice, title='Pour Carol', visibility='player', shared_with=carol)
    plan = write(client, player(token, 'user/carol'), carol, title='Plan', visibility='group')
    with Session(client.app.state.notebook.engine) as session:  # détachement (route couverte par ses propres tests)
        character = session.get(Character, carol)
        character.campaign_ref = None
        session.add(character)
        session.commit()
    # Carol garde son rôle de joueuse dans la campagne (autre personnage à venir) : elle ne lit plus ce qu'on avait
    # partagé avec son personnage détaché, et le groupe ne lit plus ce que ce personnage avait partagé.
    read(client, player(token, 'user/carol'), entry_path(for_carol['id']), 404)
    for who in (player(token), player(token, 'user/carol'), gm(token), agent(token)):
        assert titles(read(client, who, GROUP)) == ['Théorie']
    # Carol peut toujours reprendre sa note, même si son personnage a quitté la campagne.
    taken = client.patch(entry_path(plan['id']), headers=player(token, 'user/carol'),
                         json={'expected_version': 1, 'visibility': 'private'})
    assert taken.status_code == 200 and taken.json()['visibility'] == 'private', taken.text


def test_gm_document_and_automatic_entries_are_write_only(carnet):
    """Points d'écriture des lots suivants : (a) document remis par le MJ, sans relecture ; (b) entrée automatique du
    MJ IA, idempotente par entité codex et par personnage."""
    client, token, access, (alice, carol), _ = carnet
    letter = write(client, gm(token), alice, kind='document', title='Lettre scellée',
                   content='Retrouvez-moi après l’incendie. — B.')
    assert letter['source'] == 'gm' and 'content' not in letter and 'title' not in letter
    read(client, gm(token), entry_path(letter['id']), 404)
    assert 'Lettre' not in client.get(book(alice), headers=gm(token)).text
    write(client, gm(token), alice, 403, kind='note', title='Note du MJ')
    write(client, gm(token), alice, 403, kind='document', title='Affiche', visibility='group')
    received = read(client, player(token), entry_path(letter['id']))
    assert (received['kind'], received['source'], received['content']) == (
        'document', 'gm', 'Retrouvez-moi après l’incendie. — B.')
    # Le joueur partage le document avec le groupe sans pouvoir le réécrire.
    assert client.patch(entry_path(letter['id']), headers=player(token),
                        json={'expected_version': 1, 'content': 'Faux'}).status_code == 403
    client.patch(entry_path(letter['id']), headers=player(token), json={'expected_version': 1, 'visibility': 'group'})
    assert titles(read(client, player(token, 'user/carol'), GROUP)) == ['Lettre scellée']

    path = book(alice) + '/automatic'
    body = {'kind': 'npc', 'codex_ref': 'codex:npc/brann', 'title': 'Le forgeron balafré', 'content': 'Forgeron du village'}
    first = client.post(path, headers=agent(token), json=body)
    assert first.status_code == 200, first.text
    again = client.post(path, headers=agent(token), json=body)
    assert again.json() == first.json() and first.json()['version'] == 1
    named = client.post(path, headers=agent(token), json={**body, 'title': 'Brann'}).json()
    assert (named['id'], named['version']) == (first.json()['id'], 2)
    # Même entité, autre personnage : une autre entrée.
    assert client.post(book(carol) + '/automatic', headers=agent(token), json=body).json()['id'] != named['id']
    for denied in (gm(token), player(token), gm(token, 'service/table', 'service')):
        assert client.post(path, headers=denied, json=body).status_code in (403, 404)
    npcs = read(client, player(token), book(alice), kind='npc')
    assert [(item['title'], item['source'], item['codex_ref']) for item in npcs['items']] == [
        ('Brann', 'automatic', 'codex:npc/brann')]
    receipt = payload(tool(client, 'record_notebook_entry', {**body, 'ident': alice.split('/')[1],
                                                             'title': 'Brann'}, agent(token)))
    assert receipt['id'] == named['id'] and receipt['version'] == 2

    # Même personnage, autre campagne : le MJ IA de la seconde campagne écrit une autre entrée, sans toucher à celle de
    # la première (qu'il ne doit ni modifier ni faire réapparaître dans le groupe de la première).
    second = 'campaign/second'
    access.roles['service/gm-agents', second] = 'gm'
    access.roles['user/alice', second] = 'player'

    def move(campaign_ref):
        with Session(client.app.state.notebook.engine) as session:
            character = session.get(Character, alice)
            character.campaign_ref = campaign_ref
            session.add(character)
            session.commit()

    move(second)
    other_agent = headers(token, sub='service/gm-agents', token_use='service', roles=['service'],
                          campaigns={second: 'gm'})
    there = client.post(path, headers=other_agent, json={**body, 'title': 'Brann de la seconde campagne'})
    assert there.status_code == 200 and there.json()['id'] != named['id'], there.text
    alice_there = headers(token, sub='user/alice', campaigns={second: 'player'})
    assert titles(read(client, alice_there, book(alice), kind='npc')) == ['Brann de la seconde campagne']
    move(CAMPAIGN)
    assert titles(read(client, player(token), book(alice), kind='npc')) == ['Brann']


def test_search_finds_a_note_and_a_document_by_word(carnet):
    """CJ-10 : la recherche retrouve une note et un document par mot, sans casse ni accents ; filtre par type."""
    client, token, access, (alice, carol), _ = carnet
    write(client, player(token), alice, title='Brann', content=SECRET)
    write(client, gm(token), alice, kind='document', title='Lettre scellée', content='Après l’INCENDIÉ, au phare.')
    write(client, player(token), alice, title='Taverne', content='Bière tiède')
    for query in ('incendie', 'Incendié', 'INCENDIE'):
        assert sorted(titles(read(client, player(token), book(alice), q=query))) == ['Brann', 'Lettre scellée']
    assert titles(read(client, player(token), book(alice), q='brann')) == ['Brann']
    assert titles(read(client, player(token), book(alice), q='lettre scellee')) == ['Lettre scellée']
    assert titles(read(client, player(token), book(alice), q='incendie', kind='document')) == ['Lettre scellée']
    assert read(client, player(token), book(alice), q='dragon')['items'] == []
    mcp = payload(tool(client, 'list_notebook', {'ident': alice.split('/')[1], 'q': 'incendie'}, player(token)))
    assert sorted(titles(mcp)) == ['Brann', 'Lettre scellée']


def relay(token, sub, caller='service/table', scope=('characters:read', 'characters:state'), use='service'):
    """Appel de la table au nom d'un humain (lot 1) : son jeton de service, et le sujet relayé en en-tête."""
    bearer = token(sub=caller, token_use=use, roles=['service'] if use == 'service' else ['user'], scope=list(scope),
                   campaigns={CAMPAIGN: 'gm'})
    return {'Authorization': 'Bearer ' + bearer, 'X-Acting-Sub': sub}


def test_table_relays_the_player_on_their_own_notebook_only(carnet):
    """Lot 1 : la table relaie le joueur connecté (X-Acting-Sub) sur son carnet, avec exactement ses droits ; relayer
    un autre joueur, le MJ ou un inconnu ne donne jamais une entrée privée."""
    client, token, access, (alice, carol), _ = carnet
    as_alice = relay(token, 'user/alice')
    note = write(client, as_alice, alice, title='Brann', content=SECRET)
    assert note['mine'] is True and note['source'] == 'player'
    assert titles(read(client, as_alice, book(alice), q='incendie')) == ['Brann']
    assert client.put(book(alice) + '/drafts', headers=as_alice, json={'content': 'En cours'}).status_code == 200
    assert [row['content'] for row in read(client, as_alice, book(alice) + '/drafts')['items']] == ['En cours']
    shared = client.patch(entry_path(note['id']), headers=as_alice, json={'expected_version': 1, 'visibility': 'group'})
    assert shared.status_code == 200, shared.text
    assert titles(read(client, relay(token, 'user/carol'), GROUP)) == ['Brann']
    client.patch(entry_path(note['id']), headers=as_alice, json={'expected_version': 2, 'visibility': 'private'})
    # Ce qu'Alice a écrit par la table est à elle : elle le relit directement, et réciproquement.
    assert read(client, player(token), entry_path(note['id']))['content'] == SECRET
    direct = write(client, player(token), alice, title='Écrite ailleurs')
    assert read(client, as_alice, entry_path(direct['id']))['title'] == 'Écrite ailleurs'

    access.roles['user/dave', CAMPAIGN] = None
    for other in ('user/carol', 'user/bob', 'user/dave'):
        who = relay(token, other)
        for response in (client.get(book(alice), headers=who), client.get(entry_path(note['id']), headers=who),
                         client.patch(entry_path(note['id']), headers=who, json={'expected_version': 3, 'title': 'X'}),
                         client.delete(entry_path(note['id']), headers=who, params={'expected_version': 3}),
                         client.get(book(alice) + '/drafts', headers=who),
                         client.put(book(alice) + '/drafts', headers=who, json={'content': 'x'})):
            assert response.status_code in (403, 404), (other, response.request.url, response.status_code)
            assert 'Brann' not in response.text
        write(client, who, alice, 403 if other == 'user/bob' else 404, title='Intrus')
    # Un joueur retiré par le hub, ou dont le compte est fermé, perd le carnet relayé aussitôt.
    access.roles['user/alice', CAMPAIGN] = None
    read(client, as_alice, book(alice), 404)
    access.roles['user/alice', CAMPAIGN] = 'player'
    access.active = False
    write(client, as_alice, alice, 403, title='Compte fermé')
    access.active = True


def test_table_relays_the_human_gm_handing_a_document(carnet):
    """CJ-4 par la table : le MJ humain relayé remet un document privé ; reçu seulement, lu par son seul joueur."""
    client, token, access, (alice, carol), _ = carnet
    as_bob = relay(token, 'user/bob')
    letter = write(client, as_bob, alice, kind='document', title='Lettre scellée', content='Au phare, minuit.')
    assert letter['source'] == 'gm' and 'content' not in letter
    write(client, as_bob, alice, 403, kind='note', title='Note du MJ')
    read(client, as_bob, entry_path(letter['id']), 404)
    received = read(client, relay(token, 'user/alice'), entry_path(letter['id']))
    assert (received['kind'], received['source'], received['content']) == ('document', 'gm', 'Au phare, minuit.')
    for other in (relay(token, 'user/carol'), player(token, 'user/carol'), agent(token)):
        read(client, other, entry_path(letter['id']), 404)


def test_only_the_table_service_with_characters_state_may_relay(carnet):
    """Le relais est réservé au service table muni de characters:state : le MJ IA, un humain, une table sans ce
    scope ou un sujet relayé qui n'est pas un humain sont refusés (403), sans rien lire ni écrire."""
    client, token, access, (alice, carol), _ = carnet
    note = write(client, player(token), alice, title='Brann', content=SECRET)
    denied = {'MJ IA': relay(token, 'user/alice', caller='service/gm-agents'),
              'humain': relay(token, 'user/alice', caller='user/carol', use='user'),
              'table sans state': relay(token, 'user/alice', scope=('characters:read', 'characters:write')),
              'service relayé': relay(token, 'service/gm-agents'),
              'sujet invalide': relay(token, 'user/alice x'), 'sujet vide': relay(token, '')}
    for role, who in denied.items():
        for response in (client.get(book(alice), headers=who), client.get(entry_path(note['id']), headers=who),
                         client.post(book(alice), headers=who, json={'operation_id': str(uuid4()), 'title': 'X'}),
                         client.get(GROUP, headers=who)):
            assert response.status_code == 403, (role, response.request.url, response.status_code)
            assert 'Brann' not in response.text
    assert titles(read(client, player(token), book(alice))) == ['Brann']
    # Relayé, le MJ n'écrit pas d'entrée automatique (réservée au MJ IA), et un jeton ne se dit pas relayé lui-même.
    automatic = {'kind': 'npc', 'codex_ref': 'codex:npc/brann', 'title': 'Brann', 'content': 'Forgeron'}
    assert client.post(book(alice) + '/automatic', headers=relay(token, 'user/bob'), json=automatic).status_code == 403
    forged = {'Authorization': 'Bearer ' + token(sub='user/carol', scope=['characters:read'],
                                                 campaigns={CAMPAIGN: 'player'}, relayed_by='service/table')}
    assert client.get(book(alice), headers=forged).status_code == 403


PIN = {'map': 'codex:map/mappemonde', 'x': 0.42, 'y': 0.18}


def test_map_pin_goes_into_the_notebook_private_then_shared(carnet):
    """CDC Carte du monde MO-14, MO-15 (CJ-5) : une épingle posée sur une carte est une entrée « lieu » du carnet, avec sa
    position ; privée par défaut (invisible des autres joueurs, du MJ et du MJ IA), partagée elle rejoint le carnet de
    groupe. `map` filtre les épingles d'une carte."""
    client, token, access, (alice, carol), _ = carnet
    as_alice = relay(token, 'user/alice')
    dragon = write(client, as_alice, alice, kind='place', title='Rumeur de dragon', content='Vers les pics', pin=PIN)
    assert dragon['pin'] == PIN and dragon['visibility'] == 'private'
    write(client, as_alice, alice, kind='place', title='Taverne sympa', pin=PIN | {'map': 'codex:map/royaume'})
    write(client, as_alice, alice, title='Sans épingle')
    assert titles(read(client, as_alice, book(alice), map=PIN['map'])) == ['Rumeur de dragon']
    assert len(read(client, as_alice, book(alice))['items']) == 3
    # Privée : ni Carol, ni le MJ, ni le MJ IA ne la voient, sur aucune route.
    for who in (relay(token, 'user/carol'), player(token, 'user/carol'), gm(token), agent(token)):
        read(client, who, entry_path(dragon['id']), 404)
        assert 'dragon' not in json.dumps(read(client, who, GROUP, map=PIN['map']), ensure_ascii=False)
    assert read(client, player(token, 'user/carol'), book(carol), map=PIN['map'])['items'] == []
    # Partagée avec le groupe : visible du groupe, avec sa position.
    shared = client.patch(entry_path(dragon['id']), headers=as_alice, json={'expected_version': 1, 'visibility': 'group'})
    assert shared.status_code == 200, shared.text
    seen = read(client, relay(token, 'user/carol'), GROUP, map=PIN['map'])['items']
    assert [(e['title'], e['pin'], e['mine']) for e in seen] == [('Rumeur de dragon', PIN, False)]
    assert read(client, relay(token, 'user/carol'), GROUP, map='codex:map/royaume')['items'] == []
    mcp = payload(tool(client, 'read_group_notebook', {'campaign': 'first', 'map': PIN['map']}, agent(token)))
    assert [e['pin'] for e in mcp['items']] == [PIN]


def test_map_pin_is_validated(carnet):
    client, token, access, (alice, carol), _ = carnet
    as_alice = relay(token, 'user/alice')
    for pin in (PIN | {'x': 1.5}, PIN | {'y': -0.1}, PIN | {'map': 'map/mappemonde'}, PIN | {'map': 'codex:npc/brann'},
                {'map': PIN['map'], 'x': 0.5}, PIN | {'extra': 1}):
        write(client, as_alice, alice, 422, kind='place', title='X', pin=pin)
    write(client, as_alice, alice, 422, kind='note', title='Épingle hors lieu', pin=PIN)
    read(client, as_alice, book(alice), 422, map='map/mappemonde')
    # Une entrée épinglée reste un lieu.
    pinned = write(client, as_alice, alice, kind='place', title='Gué', pin=PIN)
    assert client.patch(entry_path(pinned['id']), headers=as_alice, json={'expected_version': 1, 'kind': 'note'}).status_code == 422
    assert client.patch(entry_path(pinned['id']), headers=as_alice, json={'expected_version': 1, 'title': 'Gué sûr'}).status_code == 200
    # Le MJ ne remet pas un document épinglé.
    write(client, relay(token, 'user/bob'), alice, 422, kind='document', title='Lettre', pin=PIN)
