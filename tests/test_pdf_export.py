"""CDC Exports PDF, lot 0 (PDF-1, PDF-4, PDF-6, PDF-7, PDF-10) : fiche de personnage en PDF, normale et « encre légère »."""
from dataclasses import replace
from copy import deepcopy
import gzip
import io
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import ContentStream
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.api.frontend_progression import progression_form, submitted_progression
from support.rules_module import FACETS
from rpg_characters.api.pdf_export import TEXT
from rpg_characters.core.pdf.document import luminance as luminance_of, theme
from rpg_characters.core.pdf.sheet import render_sheet
from rpg_characters.core.pdf.style import CHARTER, UniverseStyle
from rpg_characters.core.character import Character
from rpg_characters.core.mechanics import MAX_BYTES
from test_api_characters import CurrentAccess, create, headers
from test_creation_complete import valid_choices
from test_history import principal
from test_skeleton import identity  # noqa: F401  (fixture)

OWNER = principal(scopes=('characters:read', 'characters:write', 'characters:state'))

CAMPAIGN = 'campaign/pdf'
ASSET = 'media:asset/' + str(uuid4())


def portrait_png():
    buffer = io.BytesIO()
    Image.new('RGB', (64, 64), (120, 40, 40)).save(buffer, 'PNG')
    return buffer.getvalue()


class LanguageCatalog:
    """The pinned SRD catalogue with the labels of the requested language, as rpg-rules serves it."""
    def __init__(self):
        with gzip.open(Path(__file__).parent / 'fixtures/srd-mechanics-1.3.1.json.gz', 'rb') as source:
            raw = source.read(MAX_BYTES + 1)
        self.catalog = json.loads(raw)

    def snapshot(self, lang):
        catalog = deepcopy(self.catalog)
        catalog['labels'] = {ref: labels[lang] for ref, labels in catalog['labels'].items()}
        catalog['pages'] = {ref: pages[lang] for ref, pages in catalog['pages'].items()}
        return {'data': catalog, 'lang': lang, 'license': 'CC BY 4.0',
                'attribution': 'SRD 5.2.1, Wizards of the Coast LLC'}

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        assert version == self.catalog['version']
        return self.snapshot(lang)


@pytest.fixture
def pdf_api(identity, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, mechanics_version='1.3.1', media_origin='http://localhost', media_token_file=token_file)
    access = CurrentAccess()
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm'), ('user/carol', 'player'), ('service/table', 'gm')):
        access.roles[sub, CAMPAIGN] = role
    calls = []

    def media(request):
        if ('down', {}) in calls:
            return httpx.Response(503)
        body = json.loads(request.content)
        calls.append((request.url.path.rsplit('/', 1)[-1], body))
        if request.url.path.endswith(('/character-portrait-file', '/character-revealed-portrait-file')):
            return httpx.Response(200, content=portrait_png(), headers={'Content-Type': 'image/png'})
        return httpx.Response(404)

    catalog = LanguageCatalog()
    app = create_app(settings, rules_transport=catalog, access_gateway=access, media_transport=httpx.MockTransport(media))
    with TestClient(app) as client:
        yield client, token, app, catalog.snapshot('en'), calls
    # Nothing is kept on the server after the download (CDC § 7, sécurité).
    assert not [path for path in settings.data_dir.rglob('*') if path.suffix == '.pdf']


def level_ten_wizard(client, token, app, snapshot):
    """A level 10 wizard with weapons, spells and a portrait, in the campaign of a GM."""
    choices = valid_choices(snapshot, cls='wizard')
    char, _ = create(client, token, snapshot, choices=choices, name='Ysolde Brumecendre')
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    owner = headers(token, campaigns={CAMPAIGN: 'player'})
    current = client.get(path, headers=owner).json()
    for _ in range(2, 11):
        context = progression_form(snapshot, current['data']['progression'])
        values = {f['name']: [str(f['selected'])] if f['kind'] != 'multiple' else f['selected'] for f in context['fields']}
        response = client.post(path + '/level-up', headers=owner, json={
            'expected_version': current['version'], 'operation_id': str(uuid4()),
            'change': submitted_progression(context, values)})
        assert response.status_code == 200, response.text
        current = response.json()
    response = client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': current['version'], 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    state = response.json()
    for ref in ('equipment/dagger', 'equipment/longbow'):
        state = app.state.characters.operate(OWNER, char['id'], {
            'kind': 'add_item', 'ref': ref, 'quantity': 1, 'expected_version': state['version'],
            'operation_id': str(uuid4())}, snapshot)
    current = client.get(path, headers=owner).json()
    response = client.patch(path, headers=owner, json={
        'operation_id': str(uuid4()), 'expected_version': current['version'], 'name': current['name'],
        'description': 'Cicatrice au front, parle aux corbeaux.', 'description_public': 'Une mage aux yeux gris.'})
    assert response.status_code == 200, response.text
    response = client.patch(path + '/campaign', headers=owner, json={
        'campaign_ref': CAMPAIGN, 'expected_version': response.json()['version'], 'operation_id': str(uuid4())})
    assert response.status_code == 200, response.text
    with Session(app.state.characters.engine) as session:
        row = session.get(Character, char['id'])
        row.portrait_asset = ASSET
        session.add(row)
        session.commit()
    return path, owner


def text_of(content):
    return '\n'.join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


def images_of(content):
    return sum(len(page.images) for page in PdfReader(io.BytesIO(content)).pages)


def painted_fills(content):
    """Fill colours of every painted area (rectangles, shapes), never of text."""
    reader = PdfReader(io.BytesIO(content))
    fills = []
    for page in reader.pages:
        colour, saved = (0.0, 0.0, 0.0), []
        for operands, operator in ContentStream(page.get_contents(), reader).operations:
            if operator == b'q':
                saved.append(colour)
            elif operator == b'Q':
                colour = saved.pop()
            elif operator == b'rg':
                colour = tuple(float(value) for value in operands)
            elif operator == b'g':
                colour = (float(operands[0]),) * 3
            elif operator in (b'f', b'F', b'f*', b'B', b'B*', b'b', b'b*'):
                fills.append(colour)
    return fills


def luminance(colour):
    red, green, blue = colour
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def test_sheet_pdf_holds_every_part_of_the_sheet_in_english_and_french(pdf_api):
    client, token, app, snapshot, calls = pdf_api
    path, owner = level_ten_wizard(client, token, app, snapshot)
    sheet = client.get(path, headers=owner).json()
    for lang in ('en', 'fr'):
        labels = LanguageCatalog().snapshot(lang)['data']['labels']
        started = perf_counter()
        response = client.get(path + '/pdf', headers=owner, params={'lang': lang})
        elapsed = perf_counter() - started
        assert response.status_code == 200, response.text
        assert elapsed < 5, elapsed  # PDF-8 : fiche de niveau 10 en moins de 5 s
        assert response.headers['content-type'] == 'application/pdf'
        assert response.headers['content-disposition'].startswith('attachment; filename="ysolde-brumecendre')
        assert response.headers['cache-control'] == 'no-store'
        text = ' '.join(text_of(response.content).split())
        progression = sheet['data']['progression']
        # Identité, caractéristiques, compétences, sauvegardes.
        for expected in ('Ysolde Brumecendre', labels['species/dwarf'], labels['class/wizard'], labels['subclass/evoker'],
                         labels['background/soldier'], 'Cicatrice au front, parle aux corbeaux.', 'Une mage aux yeux gris.'):
            assert expected in text, (lang, expected)
        for short in (('STR', 'DEX', 'CON', 'INT', 'WIS', 'CHA') if lang == 'en' else ('FOR', 'DEX', 'CON', 'INT', 'SAG', 'CHA')):
            assert short in text
        assert str(progression['abilities']['strength']) in text
        for name in [skill['label'] for skill in FACETS[f'abilities_skills/{lang}']['data']['skills']]:
            assert name in text, (lang, name)
        assert ('Saving throws' if lang == 'en' else 'Jets de sauvegarde').upper() in text  # section titles in capitals
        # Attaques : armes de l'inventaire et attaque de sort.
        for ref in ('equipment/dagger', 'equipment/longbow'):
            assert labels[ref] in text, (lang, ref)
        assert ('Spell attack' if lang == 'en' else 'Attaque de sort') in text
        # Sorts préparés et sorts mineurs, emplacements.
        spells = progression['classes']['class/wizard']['spells']
        for ref in spells['cantrips'] + spells['prepared']:
            assert labels[ref] in text, (lang, ref)
        # Équipement, traits (dons, capacités, langues, outils).
        for feat in progression['feats']:
            assert labels[feat['ref']] in text, (lang, feat)
        assert 'Arcane recovery' in text and 'Ritual adept' in text  # class features
        assert ('Purse' if lang == 'en' else 'Bourse') in text and '105' in text
        assert ('Languages' if lang == 'en' else 'Langues').upper() in text and 'Draconic' in text
        assert ('Simple' if lang == 'en' else 'Armes courantes') in text  # weapon training, translated here
        # Le portrait du propriétaire est intégré.
        assert images_of(response.content) == 1
    assert ('character-portrait-file', {'owner_sub': 'user/alice', 'campaign_ref': CAMPAIGN}) in calls


def test_light_ink_paints_no_dark_background(pdf_api):
    client, token, app, snapshot, _ = pdf_api
    path, owner = level_ten_wizard(client, token, app, snapshot)
    normal = client.get(path + '/pdf', headers=owner)
    light = client.get(path + '/pdf', headers=owner, params={'ink': 'light'})
    assert normal.status_code == light.status_code == 200
    # The normal version follows the charter: anthracite pages. The light one has no dark area at all.
    assert min(luminance(colour) for colour in painted_fills(normal.content)) < 0.15
    assert painted_fills(light.content) and min(luminance(colour) for colour in painted_fills(light.content)) > 0.5
    assert 'light' in light.headers['content-disposition'] or 'encre' in light.headers['content-disposition']
    assert text_of(light.content).split() == text_of(normal.content).split()


def test_only_the_owner_and_the_campaign_gm_export_a_sheet(pdf_api):
    client, token, app, snapshot, calls = pdf_api
    path, owner = level_ten_wizard(client, token, app, snapshot)
    gm = headers(token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    other_player = headers(token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    stranger = headers(token, sub='user/dave')
    assert client.get(path + '/pdf', headers=owner).status_code == 200
    response = client.get(path + '/pdf', headers=gm, params={'lang': 'fr'})
    assert response.status_code == 200
    # The GM gets the portrait only as Media reveals it to him, like on the sheet.
    assert ('character-revealed-portrait-file', {'viewer_sub': 'user/bob', 'campaign_ref': CAMPAIGN}) in calls
    assert 'Cicatrice au front' in text_of(response.content)
    before = len(calls)
    service = {'Authorization': 'Bearer ' + token(sub='service/table', token_use='service', roles=['service'],
                                                  campaigns={CAMPAIGN: 'gm'}, scope=['characters:read'])}
    response = client.get(path + '/pdf', headers=service)
    # The GM service gets the sheet, never a portrait: Media reveals portraits to people only.
    assert response.status_code == 200 and images_of(response.content) == 0 and len(calls) == before
    refused = client.get(path + '/pdf', headers=other_player)
    assert refused.status_code == 403 and refused.headers['content-type'].startswith('application/json')
    assert client.get(path + '/pdf', headers=stranger).status_code == 404
    assert client.get(path + '/pdf', headers=owner, params={'ink': 'dark'}).status_code == 422


def test_portrait_outage_still_exports_the_sheet(pdf_api):
    client, token, app, snapshot, calls = pdf_api
    path, owner = level_ten_wizard(client, token, app, snapshot)
    calls.append(('down', {}))  # the fake Media answers 503 from now on
    response = client.get(path + '/pdf', headers=owner)
    assert response.status_code == 200 and images_of(response.content) == 0
    assert 'Ysolde Brumecendre' in text_of(response.content)


def test_text_only_sheet_exports_its_text(pdf_api):
    client, token, app, snapshot, _ = pdf_api
    owner = headers(token)
    response = client.post('/api/v1/characters', headers=owner, json={
        'name': 'Mirelle', 'description': 'Voleuse des quais.', 'expected_version': 0, 'operation_id': str(uuid4()),
        'edition_id': 'homebrew-brumes-1', 'text_sheet': 'Couteau, grappin.\nŒil de verre.'})
    assert response.status_code == 201, response.text
    path = '/api/v1/characters/' + response.json()['id'].split('/')[-1]
    exported = client.get(path + '/pdf', headers=owner, params={'lang': 'fr', 'ink': 'light'})
    assert exported.status_code == 200, exported.text
    text = text_of(exported.content)
    for expected in ('Mirelle', 'Voleuse des quais.', 'Couteau, grappin.', 'Œil de verre.'):
        assert expected in text


def test_light_ink_keeps_a_dark_universe_accent_off_the_fills():
    dark = theme(UniverseStyle(accent='#202a60'), 'light')
    assert dark.page is None and luminance_of(dark.mark) >= 0.6 and dark.accent == '#202a60'
    assert theme(CHARTER, 'normal').mark == CHARTER.accent
    with pytest.raises(ValueError):
        theme(CHARTER, 'dark')


def test_only_png_or_jpeg_portraits_are_drawn():
    model = {'lang': 'en', 't': TEXT['en'], 'name': 'Ysolde', 'footer': '', 'story': []}
    for content, drawn in ((portrait_png(), 1), (b'<svg xmlns="http://www.w3.org/2000/svg"/>', 0), (b'not an image', 0)):
        assert images_of(render_sheet(model | {'portrait': content}, theme(CHARTER, 'light'))) == drawn
