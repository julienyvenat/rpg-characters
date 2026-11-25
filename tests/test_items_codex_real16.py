"""Actual Hub/Codex/Rules/Characters contract for item and ability grants."""
from uuid import uuid4

import pytest

pytest.importorskip('argon2')
pytest.importorskip('alembic')
from campaign_world import campaign_world, EDITION
from test_creation_complete import valid_choices


def test_real_codex_grant_then_offline_replay(tmp_path, monkeypatch):
    with campaign_world(tmp_path, monkeypatch) as world:
        world.character_env['CHARACTERS_MECHANICS_VERSION'] = '1.3.1'
        world.restart_characters()
        for entity in (
            {'id':'item/lantern','type':'item','data':{'category':'other'}},
            {'id':'ability/night-sight','type':'ability','data':{
                'kind':'blessing','usage':{'max_uses':2,'recharge':'long_rest'}}},
        ):
            created = world.api('codex','POST','/api/v1/universes/actual/entities','admin',json={
                **entity,'universe_id':'universe/actual','name':{'en':'Actual '+entity['type']},
                'visibility':'gm','field_visibility':{'data':'gm'}})
            assert created.status_code == 201, created.text
        snapshot = world.http.get(world.urls['rules']+'/api/v1/editions/'+EDITION+'/character-mechanics',
                                  params={'version':'1.3.1'}).json()
        created = world.api('characters','POST','/api/v1/characters','alice',json={
            'name':'Actual grantee','campaign_ref':world.campaign,'expected_version':0,
            'operation_id':str(uuid4()),'choices':valid_choices(snapshot)})
        assert created.status_code == 201, created.text
        path = '/api/v1/characters/'+created.json()['id'].split('/')[-1]
        initialized = world.api('characters','POST',path+'/state','alice',json={
            'kind':'initialize','expected_version':1,'operation_id':str(uuid4())})
        assert initialized.status_code == 200, initialized.text
        item = world.api('characters','POST',path+'/inventory/grants','admin',json={
            'kind':'grant_item','ref':'codex:item/lantern','quantity':1,'reason':'Actual grant',
            'expected_version':2,'operation_id':str(uuid4())})
        assert item.status_code == 200, item.text
        ability = world.api('characters','POST',path+'/abilities/operations','admin',json={
            'kind':'grant_ability','ref':'codex:ability/night-sight','reason':'Actual blessing',
            'expected_version':3,'operation_id':str(uuid4())})
        assert ability.status_code == 200, ability.text
        assert ability.json()['state']['abilities'][0]['max_uses'] == 2
        grants = world.api('codex','GET','/api/v1/universes/actual/service-grants','admin').json()['items']
        grant = next(row for row in grants if row['service_sub']=='service/characters'
                     and row['campaign_ref']==world.campaign)
        revoked = world.api('codex','DELETE','/api/v1/universes/actual/service-grants/'+grant['id'].split('/')[-1],
                            'admin')
        assert revoked.status_code == 204, revoked.text
        world.restart_characters()
        read = world.api('characters','GET',path,'alice')
        assert read.status_code == 200, read.text
        assert any(row['ref']=='codex:item/lantern' for row in read.json()['state']['inventory'])
        used = world.api('characters','POST',path+'/abilities/operations','alice',json={
            'kind':'use_ability','ref':'codex:ability/night-sight','amount':1,
            'expected_version':4,'operation_id':str(uuid4())})
        assert used.status_code == 200, used.text
        assert used.json()['state']['abilities'][0]['spent'] == 1
        refused = world.api('characters','POST',path+'/inventory/grants','admin',json={
            'kind':'grant_item','ref':'codex:item/lantern','quantity':1,'reason':'No grant',
            'expected_version':5,'operation_id':str(uuid4())})
        assert refused.status_code == 503
