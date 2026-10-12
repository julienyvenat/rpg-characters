import gzip
import json
from pathlib import Path
import pytest
from rpg_characters.core.mechanics import MAX_BYTES

@pytest.fixture
def snapshot():
    path = Path(__file__).parent / 'fixtures/srd-mechanics-1.0.0.json.gz'
    with gzip.open(path, 'rb') as source:
        raw = source.read(MAX_BYTES + 1)
    assert len(raw) <= MAX_BYTES
    catalog = json.loads(raw)
    catalog['labels'] = {ref: labels['en'] for ref, labels in catalog['labels'].items()}
    catalog['pages'] = {ref: pages['en'] for ref, pages in catalog['pages'].items()}
    return {'data': catalog, 'lang':'en', 'license':'CC BY 4.0', 'attribution':'SRD 5.2.1, Wizards of the Coast LLC'}


@pytest.fixture
def creation_snapshot():
    path = Path(__file__).parent / 'fixtures/srd-mechanics-1.1.0.json.gz'
    with gzip.open(path, 'rb') as source:
        raw = source.read(MAX_BYTES + 1)
    assert len(raw) <= MAX_BYTES
    catalog = json.loads(raw)
    catalog['labels'] = {ref: labels['en'] for ref, labels in catalog['labels'].items()}
    catalog['pages'] = {ref: pages['en'] for ref, pages in catalog['pages'].items()}
    return {'data': catalog, 'lang': 'en', 'license': 'CC BY 4.0',
            'attribution': 'SRD 5.2.1, Wizards of the Coast LLC'}

@pytest.fixture
def progression_snapshot():
    path = Path(__file__).parent / 'fixtures/srd-mechanics-1.2.0.json.gz'
    with gzip.open(path, 'rb') as source:
        raw = source.read(MAX_BYTES + 1)
    assert len(raw) <= MAX_BYTES
    catalog = json.loads(raw)
    catalog['labels'] = {ref: labels['en'] for ref, labels in catalog['labels'].items()}
    catalog['pages'] = {ref: pages['en'] for ref, pages in catalog['pages'].items()}
    return {'data': catalog, 'lang': 'en', 'license': 'CC BY 4.0',
            'attribution': 'SRD 5.2.1, Wizards of the Coast LLC'}


@pytest.fixture
def game_snapshot():
    path = Path(__file__).parent / 'fixtures/srd-mechanics-1.3.1.json.gz'
    with gzip.open(path, 'rb') as source:
        raw = source.read(MAX_BYTES + 1)
    assert len(raw) <= MAX_BYTES
    catalog = json.loads(raw)
    catalog['labels'] = {ref: labels['en'] for ref, labels in catalog['labels'].items()}
    catalog['pages'] = {ref: pages['en'] for ref, pages in catalog['pages'].items()}
    return {'data': catalog, 'lang': 'en', 'license': 'CC BY 4.0',
            'attribution': 'SRD 5.2.1, Wizards of the Coast LLC'}
