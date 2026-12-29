from uuid import uuid4
import json
import httpx
import pytest
from sqlmodel import Session, select
from rpg_characters.core.character import Character
from rpg_characters.core.description_creation import Profile,DescriptionClient
from rpg_characters.core.creation import CreationGuide
from rpg_characters.api.frontend_description import prepare_form
from rpg_characters.core.access import DependencyUnavailable
from test_api_characters import api
from test_skeleton import identity
from test_frontend import Forms,login,post


def profile():
    return Profile(name='Alix des bois',description='Une éclaireuse curieuse, protectrice des voyageurs.',
        class_ref='class/ranger',species_ref='species/elf',background_ref='background/soldier',
        ability_priorities=['dexterity','wisdom','constitution','strength','charisma','intelligence'],
        explanation='Votre arc et votre lien avec la forêt correspondent au rôdeur.',limitations='')


def wizard(response):
    return next(f for f in Forms(response.text).forms if f['action'].startswith('/characters/new') and f['method']=='post')

@pytest.mark.parametrize('class_name',['barbarian','bard','cleric','druid','fighter','monk','paladin','ranger','rogue','sorcerer','warlock','wizard'])
def test_description_choices_validate_for_every_class(progression_snapshot,class_name):
    value=profile().model_copy(update={'class_ref':'class/'+class_name,'species_ref':'species/dwarf','background_ref':'background/soldier'})
    defaults,fields,form=prepare_form(progression_snapshot,value,str(uuid4()),'')
    assert form['description']==[value.description]
    assert sorted(defaults['base_abilities'].values())==[8,10,12,13,14,15]


def description_form(client):
    return next(f for f in Forms(client.get('/characters/describe?lang=fr').text).forms if '/describe' in f['action'])


def test_preview_no_character_then_creation_with_private_biography(api):
    client,token,store,access,snapshot=api
    calls=[]
    class Proposals:
        def propose(self,*args): calls.append(args);return profile()
    client.app.state.description_client=Proposals();login(client,token)
    form=description_form(client)
    form['values']['description']=['Une elfe archère, ancienne éclaireuse qui protège les voyageurs.']
    response=post(client,form['action'],form['values'])
    assert response.status_code==200,response.text
    assert calls[0][0]=='user/alice' and calls[0][1]==form['values']['description'][0]
    assert 'Votre proposition' in response.text and 'Alix des bois' in response.text
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()
    creation=wizard(response)
    creation['values']['description']=[profile().description]
    created=post(client,creation['action'],creation['values']|{'action':['create']})
    assert created.status_code==303,created.text
    assert post(client,creation['action'],creation['values']|{'action':['create']}).status_code==303
    with Session(store.engine) as db:
        rows=db.exec(select(Character)).all();assert len(rows)==1
        assert rows[0].description==profile().description and rows[0].description_public==''


def test_no_call_without_write_or_with_csrf_or_owner_override(api):
    client,token,_,_,_=api
    class NoCalls:
        def propose(self,*args): pytest.fail('Must reject before provider')
    client.app.state.description_client=NoCalls();login(client,token)
    form=description_form(client);form['values']['description']=['An archer travelling through the forest.']
    assert post(client,form['action'],form['values'],origin='https://evil.test').status_code==403
    assert post(client,form['action'],form['values']|{'owner_sub':['user/bob']}).status_code==422


def test_failed_proposal_preserves_description(api):
    client,token,_,_,_=api
    class Down:
        def propose(self,*args): raise DependencyUnavailable()
    client.app.state.description_client=Down();login(client,token)
    form=description_form(client);form['values']['description']=['Une magicienne curieuse qui aime les cartes anciennes.']
    result=post(client,form['action'],form['values'])
    assert result.status_code==503 and form['values']['description'][0] in result.text
    assert 'Traceback' not in result.text


def test_transport_uses_exact_scope_and_validates_catalogue(api):
    from rpg_characters.config import Settings
    options=CreationGuide(api[-1]).options()
    class Tokens:
        def token(self,audience,scopes,*,min_validity=0):
            assert min_validity==110
            assert audience=='rpg-gm-agents' and scopes==('gm-agents:run',)
            return 'private-service-token'
    def wire(request):
        assert request.url.path=='/api/v1/character-proposals'
        assert request.headers['authorization']=='Bearer private-service-token'
        assert json.loads(request.content)['owner_sub']=='user/alice'
        return httpx.Response(200,json=profile().model_dump())
    caller=DescriptionClient(Settings(),Tokens(),httpx.MockTransport(wire))
    assert caller.propose('user/alice','Description','fr',str(uuid4()),options,str(uuid4())).name==profile().name
    caller.transport=httpx.MockTransport(lambda r:httpx.Response(200,json=profile().model_dump()|{'class_ref':'class/invented'}))
    with pytest.raises(DependencyUnavailable):caller.propose('user/alice','Description','fr',str(uuid4()),options,str(uuid4()))

@pytest.mark.parametrize('species',['dragonborn','dwarf','elf','gnome','goliath','halfling','human','orc','tiefling'])
@pytest.mark.parametrize('background',['acolyte','criminal','sage','soldier'])
def test_available_origins_validate(progression_snapshot,species,background):
    value=profile().model_copy(update={'species_ref':'species/'+species,'background_ref':'background/'+background})
    prepare_form(progression_snapshot,value,str(uuid4()),'')


def test_private_description_creation_replay_and_atomic_validation(api):
    from rpg_characters.api.frontend_forms import creation_form,submitted_choices
    from rpg_characters.core.repository import CreateCharacter,CreationReceipt
    from test_api_characters import headers
    client,token,store,access,snapshot=api
    options=CreationGuide(snapshot).options()
    defaults,fields=creation_form(options,'class/fighter','species/dwarf','background/soldier')
    values={field['name']:field['selected'] if field['kind']=='multiple' else [str(field['selected'])] for field in fields}
    choices=submitted_choices(defaults,fields,values)
    request={'name':'Idempotent hero','choices':choices,'operation_id':str(uuid4()),'expected_version':0}
    first=client.post('/api/v1/characters',headers=headers(token),json=request)
    assert first.status_code==201
    model=CreateCharacter.model_validate(request)
    expected=store._digest({'kind':'creation',**model.model_dump(exclude={'description',*model.variant()})})
    # Same hash as before rules-module sheets (YVE-505): the unused variants never enter it.
    assert expected==store._digest({'kind':'creation',**{key:value for key,value in model.model_dump(exclude={'description','text_sheet'}).items() if key!='module_choices'}})
    with Session(store.engine) as db:
        receipt=db.exec(select(CreationReceipt).where(CreationReceipt.operation_id==request['operation_id'])).one()
        assert receipt.request_sha256==expected
    assert client.post('/api/v1/characters',headers=headers(token),json=request|{'description':''}).status_code==201
    assert client.post('/api/v1/characters',headers=headers(token),json=request|{'description':'Different biography'}).status_code==409
    bad=request|{'operation_id':str(uuid4()),'description':'Must never be written','choices':choices|{'class_ref':'class/invented'}}
    assert client.post('/api/v1/characters',headers=headers(token),json=bad).status_code==422
    with Session(store.engine) as db:
        assert len(db.exec(select(Character)).all())==1
        assert not db.exec(select(CreationReceipt).where(CreationReceipt.operation_id==bad['operation_id'])).all()


def test_every_supported_class_origin_combination_validates(progression_snapshot):
    from itertools import product
    creation=CreationGuide(progression_snapshot).options()['creation']
    for cls,species,background in product(creation['classes'],creation['species'],creation['backgrounds']):
        proposed=profile().model_copy(update={'class_ref':cls,'species_ref':species,'background_ref':background})
        try: prepare_form(progression_snapshot,proposed,str(uuid4()),'')
        except Exception as error:
            pytest.fail('Invalid supported combination '+repr((cls,species,background))+': '+str(getattr(error,'issues',type(error).__name__)))
