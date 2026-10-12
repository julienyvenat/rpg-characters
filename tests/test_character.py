"""Hand-computed SRD examples using the reviewed artifact, never rule prose."""
from copy import deepcopy
import json
from pathlib import Path
import httpx
import pytest
from pydantic import ValidationError
from sqlmodel import Session, select
from rpg_characters.config import Settings
from rpg_characters.core.character import DndAdapter, UnsupportedMechanics
from rpg_characters.core.mechanics import EDITION, SHA256, MAX_BYTES, PinnedMechanics, get_mechanics, validate_snapshot
from rpg_characters.core.rules import RulesClient, RestTransport, RulesError


def sheet(cls='wizard', level=1, species='human', abilities=None, armor=(), feats=()):
    return {'abilities':dict(zip(('strength','dexterity','constitution','intelligence','wisdom','charisma'),
                                  abilities or (10,14,12,16,10,8))),
            'class_ref':'class/'+cls, 'level':level, 'species_ref':'species/'+species,
            'background_ref':'background/sage', 'feats':list(feats),
            'inventory':[{'item_ref':'equipment/'+ref,'quantity':1,'equipped':True} for ref in armor]}

@pytest.mark.parametrize('inputs,expected', [
    (sheet(), (7,12,2,13,5,150)),
    (sheet('fighter',abilities=(16,12,14,10,10,8),armor=('chain-mail','shield')), (12,18,1,None,None,240)),
    (sheet('cleric',5,'dwarf',(10,12,14,10,18,8),('scale-mail','shield')), (43,17,1,15,7,150)),
    (sheet('monk',5,'human',(10,18,14,10,16,8)), (38,17,4,None,None,150)),
    (sheet('barbarian',20,'goliath',(20,14,20,10,10,8)), (285,19,2,None,None,720)),
])
def test_five_hand_computed_characters(snapshot, inputs, expected):
    result = DndAdapter().compute(inputs, snapshot)
    assert tuple(result[key] for key in ('hp_max','armor_class','initiative','spell_save_dc','spell_attack','carry_lb')) == expected
    assert result['validation']['complete_character_creation'] is False
    assert result['provenance']['sha256'] == SHA256
    if inputs['level'] == 20:
        assert result['ability_scores']['strength'] == result['ability_scores']['constitution'] == 24

def test_armor_negative_dex_defense_alert_and_draconic(snapshot):
    adapter = DndAdapter()
    fighter = sheet('fighter',abilities=(16,6,14,10,10,8),armor=('scale-mail','shield'),feats=('feat/defense','feat/alert'))
    result = adapter.compute(fighter,snapshot)
    assert result['armor_class'] == 15
    assert result['initiative'] == 0
    assert adapter.compute(sheet('fighter',armor=('shield',),feats=('feat/defense',)),snapshot)['armor_class'] == 14
    sorcerer = sheet('sorcerer',3,abilities=(10,14,12,10,10,16)) | {'subclass_ref':'subclass/draconic-sorcery'}
    result = adapter.compute(sorcerer,snapshot)
    assert (result['hp_max'],result['armor_class'],result['spell_save_dc']) == (20,15,13)

def test_invalid_input_and_explicit_unsupported_effects(snapshot):
    adapter = DndAdapter()
    for change in ({'level':True},{'level':21},{'multiclass':[]},{'derived':{}},{'feats':['feat/alert','feat/alert']}):
        with pytest.raises(ValidationError):
            adapter.compute(sheet() | change,snapshot)
    with pytest.raises(ValueError):
        adapter.compute(sheet() | {'spells':['spell/not-real']},snapshot)
    with pytest.raises(UnsupportedMechanics):
        adapter.compute(sheet() | {'feats':['feat/magic-initiate']},snapshot)
    with pytest.raises(UnsupportedMechanics):
        adapter.compute(sheet() | {'subclass_ref':'subclass/evoker','level':3},snapshot)
    with pytest.raises(UnsupportedMechanics):
        adapter.compute(sheet(armor=('chain-mail',)),snapshot)
    schema = adapter.schema()
    assert schema['additionalProperties'] is False
    assert 'derived' not in schema['properties']

def test_snapshot_integrity_immutable_cache_and_transport_size(snapshot,tmp_path):
    calls=[]
    def handler(request):
        calls.append(request)
        assert request.url.path == f'/api/v1/editions/{EDITION}/character-mechanics'
        assert 'Authorization' not in request.headers
        return httpx.Response(200,json=snapshot)
    settings=Settings(tmp_path)
    client=RulesClient(settings,RestTransport(settings,httpx.MockTransport(handler)))
    try:
        assert get_mechanics(client) == snapshot
        client.transport.fetch=lambda *args: (_ for _ in ()).throw(RulesError())
        assert get_mechanics(client) == snapshot
        with pytest.raises(RulesError):
            get_mechanics(client,refresh=True)
        assert len(calls)==1
        with Session(client.engine) as session:
            record=session.exec(select(PinnedMechanics)).one()
            record.payload='{}'
            session.add(record)
            session.commit()
        with pytest.raises(RulesError):
            get_mechanics(client)
    finally:
        client.close()
    for mutate in ('edition','hash','mechanics','version'):
        bad=deepcopy(snapshot)
        key={'edition':'edition_id','hash':'sha256','version':'version'}.get(mutate)
        if key:
            bad['data'][key]='invalid'
        else:
            bad['data']['mechanics']['rules']['carry']['pounds_per_strength']=99
        with pytest.raises(RulesError):
            validate_snapshot(bad)


def test_concurrent_pinned_cache_fill_returns_both_verified_snapshots(snapshot, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlmodel import SQLModel
    barrier = Barrier(2)
    settings = Settings(tmp_path)
    transport = RestTransport(settings, httpx.MockTransport(lambda request: httpx.Response(200, json=snapshot)))
    clients = [RulesClient(settings, transport) for _ in range(2)]
    SQLModel.metadata.create_all(clients[0].engine, tables=[PinnedMechanics.__table__])
    original = Session.merge
    def merge(session, instance, **kwargs):
        result = original(session, instance, **kwargs)
        if isinstance(instance, PinnedMechanics):
            barrier.wait(timeout=5)
        return result
    monkeypatch.setattr(Session, 'merge', merge)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(get_mechanics, clients))
        assert results == [snapshot, snapshot]
        with Session(clients[0].engine) as session:
            assert len(session.exec(select(PinnedMechanics)).all()) == 1
    finally:
        for client in clients:
            client.close()
