"""Form selections exercise the actual pinned transition validators."""
import pytest
from rpg_characters.api.frontend_progression import progression_form, submitted_progression
from rpg_characters.core.progression_adapter import ProgressionAdapter
from rpg_characters.core.progression_transition import validate_level_transition
from test_creation_complete import valid_choices


def form_values(context):
    return {f['name']: [str(f['selected'])] if f['kind']!='multiple' else f['selected'] for f in context['fields']}


@pytest.mark.parametrize('cls', ['barbarian','bard','cleric','druid','fighter','monk','paladin','ranger','rogue','sorcerer','warlock','wizard'])
@pytest.mark.parametrize('catalog_fixture', ['progression_snapshot', 'game_snapshot'])
def test_forms_all_classes_levels_2_to_20(request, catalog_fixture, cls):
    progression_snapshot = request.getfixturevalue(catalog_fixture)
    adapter = ProgressionAdapter(progression_snapshot, rolls=None, owner='user/alice',
                                 version=progression_snapshot['data']['version'])
    data, _ = adapter.create(valid_choices(progression_snapshot, cls))
    state = data['progression']
    for level in range(2,21):
        context = progression_form(progression_snapshot, state)
        submitted = submitted_progression(context,form_values(context))
        try:
            state = validate_level_transition(adapter.rules, adapter.entities, state, submitted)
        except ValueError as exc:
            pytest.fail(f'{cls} level {level}: {exc}; {submitted}')
        assert len(state['class_levels']) == level
    assert progression_form(progression_snapshot, state) is None


def test_multiclass_and_untrusted_fields(progression_snapshot):
    adapter = ProgressionAdapter(progression_snapshot, rolls=None, owner='user/alice',
                                 version=progression_snapshot['data']['version'])
    choices = valid_choices(progression_snapshot)
    choices['background_increases'] = {'strength':2,'constitution':1}
    data, _ = adapter.create(choices)
    context = progression_form(progression_snapshot,data['progression'],{'class_ref':['class/rogue']})
    values = form_values(context)
    change = submitted_progression(context,values)
    state = validate_level_transition(adapter.rules,adapter.entities,data['progression'],change)
    assert state['class_levels'] == ['class/fighter','class/rogue']
    with pytest.raises(ValueError): submitted_progression(context,values | {'derived.hp':['999']})
    with pytest.raises(ValueError): submitted_progression(context,values | {'class_ref':['class/admin']})


@pytest.mark.parametrize('featref', ['feat/skilled','feat/magic-initiate','feat/ability-score-improvement'])
def test_feat_choice_dependencies_and_split_ability_increases(progression_snapshot, featref):
    adapter = ProgressionAdapter(progression_snapshot, rolls=None, owner='user/alice',
                                 version=progression_snapshot['data']['version'])
    data, _ = adapter.create(valid_choices(progression_snapshot))
    state = data['progression']
    for level in (2,3):
        context=progression_form(progression_snapshot,state)
        state=validate_level_transition(adapter.rules,adapter.entities,state,submitted_progression(context,form_values(context)))
    context=progression_form(progression_snapshot,state,{'feat.ref':[featref]})
    values=form_values(context)
    if featref=='feat/ability-score-improvement':
        for key in values:
            if key.startswith('feat.increases.'): values[key]=['0']
        values['feat.increases.strength']=['1']
        values['feat.increases.dexterity']=['1']
    result=validate_level_transition(adapter.rules,adapter.entities,state,submitted_progression(context,values))
    assert result['feats'][-1]['ref']==featref
    if featref=='feat/ability-score-improvement':
        assert result['abilities']['strength']==state['abilities']['strength']+1
        assert result['abilities']['dexterity']==state['abilities']['dexterity']+1


def test_refresh_changes_class_domains_without_accepting_stale_or_forged_fields(progression_snapshot):
    adapter=ProgressionAdapter(progression_snapshot,rolls=None,owner='user/alice')
    data,_=adapter.create(valid_choices(progression_snapshot,'wizard'))
    state=data['progression']
    context=progression_form(progression_snapshot,state)
    posted=form_values(context) | {'class_ref':['class/cleric']}
    refreshed=progression_form(progression_snapshot,state,posted)
    assert refreshed['class_ref']=='class/cleric'
    assert 'spells.spellbook' not in [f['name'] for f in refreshed['fields']]
    with pytest.raises(ValueError): submitted_progression(refreshed,posted)
