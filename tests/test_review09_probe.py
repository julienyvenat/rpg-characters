import pytest
from test_creation_complete import valid_choices
from rpg_characters.api.frontend_progression import progression_form, submitted_progression
from rpg_characters.core.progression_adapter import ProgressionAdapter
from rpg_characters.core.progression_transition import validate_level_transition

@pytest.mark.parametrize('target', ['barbarian','bard','cleric','druid','monk','paladin','ranger','rogue','sorcerer','warlock','wizard'])
def test_multiclass_domains(game_snapshot, target):
    adapter = ProgressionAdapter(game_snapshot, rolls=None, owner='user/alice',version='1.3.1')
    data,_=adapter.create(valid_choices(game_snapshot))
    state=data['progression']
    state['abilities']={a:16 for a in state['abilities']}
    context=progression_form(game_snapshot,state,{'class_ref':['class/'+target]})
    values={f['name']: [str(f['selected'])] if f['kind']!='multiple' else f['selected'] for f in context['fields']}
    validate_level_transition(adapter.rules,adapter.entities,state,submitted_progression(context,values))

from test_api_characters import api, create
from test_skeleton import identity
from test_frontend import Forms, login, post


def test_level_up_form_retry(api):
    client, token, store, access, snapshot = api
    char,_=create(client,token,snapshot)
    login(client,token)
    path='/characters/'+char['id'].split('/')[-1]+'/level-up'
    form=next(f for f in Forms(client.get(path).text).forms if '/level-up' in f['action'])
    assert post(client,form['action'],form['values']).status_code==303
    assert post(client,form['action'],form['values']).status_code==303
    from uuid import uuid4
    from test_api_characters import headers
    assert post(client,form['action'],form['values'] | {'operation_id':[str(uuid4())]}).status_code==409
    changed = dict(form['values'])
    changed['weapon_mastery'] = list(reversed(changed['weapon_mastery']))
    assert post(client,form['action'],changed).status_code==409
    next_form=next(f for f in Forms(client.get(path).text).forms if '/level-up' in f['action'])
    assert post(client,next_form['action'],next_form['values']).status_code==303
    assert post(client,form['action'],form['values']).status_code==303
    assert client.get('/api/v1/characters/'+char['id'].split('/')[-1],headers=headers(token)).json()['version']==3
    access.active=False
    assert post(client,form['action'],form['values']).status_code==403


def test_preserve_warlock_invocation_feat(game_snapshot):
    adapter=ProgressionAdapter(game_snapshot,rolls=None,owner='user/alice',version='1.3.1')
    data,_=adapter.create(valid_choices(game_snapshot,'warlock'))
    state=data['progression']
    for level in (2,3,4):
        selected={'invocations.1.ref':['lessons_of_the_first_ones']} if level==2 else {}
        context=progression_form(game_snapshot,state,selected)
        values={f['name']: [str(f['selected'])] if f['kind']!='multiple' else f['selected'] for f in context['fields']}
        state=validate_level_transition(adapter.rules,adapter.entities,state,submitted_progression(context,values))
