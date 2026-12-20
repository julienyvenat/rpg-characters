"""CDC Exports PDF, lot 1 (PDF-3, PDF-4, PDF-7, PDF-10) : export du carnet du joueur en PDF."""
from time import perf_counter

from test_notebook import book, carnet, gm, player, write  # noqa: F401  (fixture)
from test_pdf_export import luminance, painted_fills, text_of
from test_skeleton import identity  # noqa: F401  (fixture)


def pdf(client, who, character_id, expect=200, **params):
    response = client.get(book(character_id) + '/pdf', headers=who, params=params)
    assert response.status_code == expect, response.text
    return response


def filled(client, token, alice, carol):
    write(client, player(token), alice, title='Brann ment', content='Brann ment sur l’incendie du phare.')
    write(client, player(token), alice, kind='npc', title='Maëlle la passeuse', content='Connaît la crique.',
          visibility='group')
    write(client, player(token), alice, kind='quest', title='Retrouver le sceau', content='Avant la marée.')
    write(client, gm(token), alice, kind='document', title='Lettre scellée', content='Retrouvez-moi après l’incendie.')
    write(client, player(token, 'user/carol'), carol, title='Plan de la crypte', content='Fouiller la crypte',
          visibility='player', shared_with=alice)
    write(client, player(token, 'user/carol'), carol, title='Secret de Carol', content='Carol cache une clé.')


def test_pdf_holds_every_note_entry_and_document_the_player_sees_in_both_languages(carnet):
    client, token, access, (alice, carol), _ = carnet
    filled(client, token, alice, carol)
    for lang, words in (('fr', ('Notes', 'Personnages', 'Quêtes', 'Documents', 'Remis par le MJ', 'Privé',
                                'Partagé avec le groupe', 'Partagé par un autre joueur')),
                        ('en', ('Notes', 'People', 'Quests', 'Documents', 'Handed over by the GM', 'Private',
                                'Shared with the group', 'Shared with another player'))):
        response = pdf(client, player(token), alice, lang=lang)
        assert response.headers['content-type'] == 'application/pdf' and response.headers['cache-control'] == 'no-store'
        assert response.headers['content-disposition'].endswith(('-carnet.pdf"' if lang == 'fr' else '-notebook.pdf"'))
        text = ' '.join(text_of(response.content).split())
        for expected in ('Brann ment sur l’incendie du phare.', 'Maëlle la passeuse', 'Connaît la crique.',
                         'Retrouver le sceau', 'Lettre scellée', 'Retrouvez-moi après l’incendie.',
                         'Plan de la crypte', 'Fouiller la crypte', *words):
            assert expected.casefold() in text.casefold(), (lang, expected)  # headings are set in capitals
        assert 'Secret de Carol' not in text and 'Carol cache' not in text


def test_a_private_note_only_appears_in_its_own_export_and_nobody_else_exports_it(carnet):
    client, token, access, (alice, carol), _ = carnet
    filled(client, token, alice, carol)
    carols = text_of(pdf(client, player(token, 'user/carol'), carol).content)
    assert 'Secret de Carol' in carols and 'Brann ment' not in carols
    for who in (player(token, 'user/carol'), gm(token), gm(token, 'service/gm-agents', 'service')):
        refused = pdf(client, who, alice, 403)
        assert refused.headers['content-type'].startswith('application/json')
    assert client.get(book(alice) + '/pdf').status_code in (401, 403)
    pdf(client, player(token), alice, 422, ink='dark')


def test_light_ink_paints_no_dark_area_and_an_empty_notebook_exports(carnet):
    client, token, access, (alice, carol), _ = carnet
    assert 'Le carnet est vide.' in text_of(pdf(client, player(token), alice, lang='fr', ink='light').content)
    filled(client, token, alice, carol)
    response = pdf(client, player(token), alice, lang='fr', ink='light')
    assert response.headers['content-disposition'].endswith('-carnet-encre-legere.pdf"')
    assert all(luminance(fill) > 0.5 for fill in painted_fills(response.content))
    assert 'Retrouver le sceau' in text_of(response.content)


def test_a_big_notebook_exports_in_under_five_seconds_and_the_relay_works(carnet):
    client, token, access, (alice, carol), _ = carnet
    for index in range(120):
        write(client, player(token), alice, title=f'Note {index}', content=('Un long texte de carnet. ' * 40))
    started = perf_counter()
    content = pdf(client, player(token), alice, lang='fr').content
    assert perf_counter() - started < 5
    assert 'Note 119' in text_of(content) and '120 entrées' in text_of(content)
    relay = {'Authorization': 'Bearer ' + token(sub='service/table', token_use='service', roles=['service'],
                                                campaigns={}, scope=['characters:read', 'characters:state']),
             'X-Acting-Sub': 'user/alice'}
    assert client.get(book(alice) + '/pdf', headers=relay).status_code == 200
