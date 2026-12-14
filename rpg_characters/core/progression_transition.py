"""One-level transitions over server-owned, previously validated choice state.

The initial state must come from validated creation. Never accept a state supplied
by a player; clients supply only the conditional request for their new level.
"""
from collections import Counter
from copy import deepcopy
import json

from .progression import progression_summary
from .progression_choices import (validate_domain, validate_feat_grant,
    validate_invocations, validate_spell_transition, validate_counted_transition)


def progression_initial_state(rules, creation):
    if creation.get('validation',{}).get('creation_choices_validated') is not True or creation.get('level')!=1:
        raise ValueError('Validated creation required')
    ref=creation['class_ref']
    choices=deepcopy(creation['class_choices'])
    cls={'choices':choices,'spells':{key:value for key,value in creation['spells'].items()
                                   if key!='always_prepared'},'additional':{},'subclass_choices':{},
         'always_prepared':creation['spells'].get('always_prepared',[])}
    if 'weapon_mastery' in choices:cls['weapon_mastery']=choices['weapon_mastery']
    if ref=='class/warlock':
        name=choices['invocation'][0]
        invocation={'ref':name,'choices':{}}
        if name=='pact_of_the_tome':
            invocation['choices']={'cantrips':choices['tome_cantrips'],'rituals':choices['tome_rituals']}
        cls['invocations']=[invocation];cls['invocation_feats']=[]
    state=deepcopy({'class_levels':[ref],'abilities':creation['abilities'],'subclasses':{},'classes':{ref:cls},
                     'feats':[dict(instance,increases={}) for instance in creation['feats']],
                     'skill_proficiencies':creation['skill_proficiencies'],
                     'creation_skill_proficiencies':creation['skill_proficiencies'],
                     'expertise':choices.get('expertise',[]),'languages':creation['languages'],
                     'tool_proficiencies':creation['tool_proficiencies'],
                     'creation_tool_proficiencies':creation['tool_proficiencies'],
                     'species_spells':creation['origin_spells'],
                     'species_ref':creation['species_ref'],'origin_spells':creation['origin_spells']+
                     [spell for instance in creation['feats'] for group in instance['spells'].values() for spell in group]})
    state['summary']=progression_summary(rules['progression'],state['class_levels'],state['abilities'],
        species_hp_per_level=rules['species_effects'].get(state['species_ref'],{}).get('hp_per_level',0))
    state['summary']['pact_weapon_attack_count']=1
    state['summary']['validation']={'scope':'validated_creation_initial_state','progression_choices_validated':True,
                                    'combat_effects_validated':False,'armor_class_requires_choose_one_formula':True}
    return state


def _identity(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'))


def _removed(previous, selected):
    return sum((Counter(map(_identity,previous))-Counter(map(_identity,selected))).values())


def _feat_refs(state):
    refs=[instance['ref'] for instance in state['feats']]
    for cls in state['classes'].values():
        for source in (cls['choices'],cls['additional'],cls['subclass_choices']):
            refs.extend(source.get('fighting_style',[]))
        refs.extend(instance['ref'] for instance in cls.get('invocation_feats',[]))
    return refs


def _prepared_spells(state):
    spells=set(state['origin_spells'])
    for cls in state['classes'].values():
        spells.update(cls.get('spells',{}).get('cantrips',[]))
        spells.update(cls.get('spells',{}).get('prepared',[]))
        spells.update(cls.get('always_prepared',[]))
        for instance in cls.get('invocation_feats',[]):
            for group in instance['spells'].values():spells.update(group)
    return sorted(spells)


def _apply_feat_proficiencies(rules,state):
    skills=set(state.get('creation_skill_proficiencies',state['skill_proficiencies']))
    tools=set(state.get('creation_tool_proficiencies',state.get('tool_proficiencies',[])))
    feats=list(state['feats'])
    for cls in state['classes'].values():
        feats.extend(cls.get('invocation_feats',[]))
        tools.update(cls.get('multiclass_granted_tools',[]))
        for source in ('choices','additional','subclass_choices'):
            for key in ('skill','skills','multiclass_skill'):skills.update(cls[source].get(key,[]))
            tools.update(cls[source].get('multiclass_tool',[]))
    for feat in feats:
        for ref in feat['choices'].get('proficiencies',[]):
            if ref in rules['creation']['skills']:skills.add(ref)
            elif ref.startswith('equipment/'):tools.add(ref)
            else:
                variant=next((generic for generic,rule in rules['creation']['equipment_variants'].items()
                              if ref in rule['options']),None)
                if variant is None:raise ValueError('Unknown feat tool')
                tools.add(variant+'#'+ref)
    normalized=set()
    for ref in tools:
        if ref.startswith('equipment/'):normalized.add(ref)
        else:
            variant=next((generic for generic,rule in rules['creation']['equipment_variants'].items()
                          if ref in rule['options']),None)
            if variant is None:raise ValueError('Unknown class tool')
            normalized.add(variant+'#'+ref)
    state['skill_proficiencies']=sorted(skills);state['tool_proficiencies']=sorted(normalized)
    state['origin_spells']=sorted(set(state.get('species_spells',[]))|{
        spell for feat in feats for group in feat['spells'].values() for spell in group})
    if not set(state['expertise'])<=skills:raise ValueError('Expertise proficiency lost')


def _replace_level_choices(domains,state,ref,cls_rule,cls,old,level,replacements,entities):
    if not isinstance(replacements,dict) or not replacements or not set(replacements)<= {'fighting_style','magical_discoveries','magic_initiate'}:
        raise ValueError('Invalid level replacement')
    if 'fighting_style' in replacements:
        if old is None or 'fighting_style_replacement' not in cls_rule:
            raise ValueError('No Fighting Style replacement entitlement')
        rule=cls_rule['level_one_choices']['fighting_style']
        refs=_feat_refs(state)
        refs.remove(old['choices']['fighting_style'][0])
        checked=validate_domain(dict(rule,exclude_existing_feats=True),replacements['fighting_style'],context={'feats':refs})
        cls['choices']['fighting_style']=checked
    if 'magical_discoveries' in replacements:
        subref=state['subclasses'].get('class/bard')
        sub=domains['subclasses'].get(subref,{})
        if ref!='class/bard' or old is None or level<=6 or 'magical_discoveries_replacement' not in sub:
            raise ValueError('No Magical Discoveries replacement entitlement')
        rule=sub['choices_by_class_level']['6']['magical_discoveries']
        checked=validate_domain(rule,replacements['magical_discoveries'],context={'entities':entities,
            'individual_bard_level_slots':cls_rule['spells_by_class_level'][str(level)]['maximum_spell_level']})
        if len(set(old['subclass_choices']['magical_discoveries'])-set(checked))>1:
            raise ValueError('Magical Discoveries replacement budget')
        cls['subclass_choices']['magical_discoveries']=checked
    if 'magic_initiate' in replacements:
        swaps=replacements['magic_initiate']
        if not isinstance(swaps,list) or not swaps or len(swaps)>3:raise ValueError('Invalid feat replacement')
        seen=set()
        for swap in swaps:
            if (not isinstance(swap,dict) or set(swap) not in ({'index','spells'},{'class_ref','index','spells'})
                    or type(swap['index']) is not int):
                raise ValueError('Invalid feat replacement')
            source=swap.get('class_ref')
            if 'class_ref' in swap and not isinstance(source,str):
                raise ValueError('Invalid invocation feat source')
            if source is not None and (not isinstance(source,str) or source not in state['classes']
                                       or 'invocation_feats' not in state['classes'][source]):
                raise ValueError('Invalid invocation feat source')
            instances=state['feats'] if source is None else state['classes'][source]['invocation_feats']
            index=swap['index']
            identity=(source,index)
            if identity in seen or not 0<=index<len(instances):raise ValueError('Invalid feat replacement index')
            seen.add(identity);previous=instances[index]
            if previous['ref']!='feat/magic-initiate':raise ValueError('Feat cannot replace spells')
            instance=dict(previous,spells=swap['spells'])
            validate_feat_grant(domains,instance,total_level=len(state['class_levels']),
                abilities=state['abilities'],features=[],previous=instances[:index]+instances[index+1:])
            if sum(len(set(previous['spells'][key])-set(instance['spells'][key])) for key in previous['spells'])>1:
                raise ValueError('Magic Initiate replacement budget')
            instances[index]=instance
        state['origin_spells']=state.get('species_spells',[])+[
            spell for instance in state['feats'] for group in instance['spells'].values() for spell in group]


def validate_level_transition(rules, entities, state, request):
    """Append exactly one class level. Previous state is trusted server storage."""
    if not isinstance(request,dict) or not isinstance(request.get('class_ref'),str):
        raise ValueError('Invalid level request')
    if 'spells' in request and not isinstance(request['spells'],dict):
        raise ValueError('Invalid spell groups')
    registry=rules['progression'];domains=rules['progression_choices']
    ref=request['class_ref']
    if ref not in registry['classes'] or len(state['class_levels'])>=20:
        raise ValueError('Invalid progression class or maximum level')
    result=deepcopy(state)
    result.setdefault('creation_skill_proficiencies',deepcopy(state['skill_proficiencies']))
    result.setdefault('creation_tool_proficiencies',deepcopy(state.get('tool_proficiencies',[])))
    levels=Counter(state['class_levels']);level=levels[ref]+1
    cls_rule=domains['classes'][ref]
    old=state['classes'].get(ref)
    cls=result['classes'].setdefault(ref,{'choices':{},'spells':{},'additional':{},'subclass_choices':{}})
    if level==1:
        result['languages']=sorted(set(result['languages'])|set(rules['creation']['classes'][ref].get('granted_languages',[])))
        cls['multiclass_granted_tools']=deepcopy(registry['classes'][ref]['multiclass_grants']['tool_proficiencies'])
    expected={'class_ref','choices'}
    # Check prerequisites with the pre-grant abilities, preventing an ASI from
    # qualifying the very transition that awards it.
    if len(levels)>1 or ref not in levels:
        for class_ref in set(levels)|{ref}:
            prereq=registry['classes'][class_ref]['multiclass_prerequisite']
            meets=[state['abilities'][a]>=prereq['minimum'] for a in prereq['abilities']]
            if not (all(meets) if prereq['operator']=='all' else any(meets)):
                raise ValueError('Multiclass prerequisite')
    result['class_levels'].append(ref)
    if 'hit_points' in request:
        expected.add('hit_points')
        # Fixed value by default; a roll is a server-drawn Hit Die value stored per level.
        choice=request['hit_points']
        if (isinstance(choice,dict) and set(choice)=={'method','roll'} and choice['method']=='roll'
                and type(choice['roll']) is int and 1<=choice['roll']<=registry['classes'][ref]['hit_die']):
            result.setdefault('hit_point_rolls',{})[str(len(result['class_levels'])-1)]=choice['roll']
        elif choice!={'method':'average'}:
            raise ValueError('Invalid hit point choice')
    if level==3:
        expected.add('subclass_ref')
        subref=request.get('subclass_ref')
        if subref not in cls_rule['subclass']['options']:raise ValueError('Invalid subclass')
        result['subclasses'][ref]=subref
    subref=result['subclasses'].get(ref)
    subclass=domains['subclasses'].get(subref,{})
    if 'replacements' in request:
        expected.add('replacements')
        _replace_level_choices(domains,result,ref,cls_rule,cls,old,level,request['replacements'],entities)
    choices=request.get('choices')
    if not isinstance(choices,dict):raise ValueError('Invalid level choices')
    choice_rules=deepcopy(cls_rule['additional_choices_by_class_level'].get(str(level),{}))
    subclass_rules=deepcopy(subclass.get('choices_by_class_level',{}).get(str(level),{}))
    if set(choice_rules)&set(subclass_rules):raise ValueError('Ambiguous choice registry')
    choice_rules.update(subclass_rules)
    if level==1:
        # Core trait proficiencies are reduced by Becoming a Class. Persistent
        # class features (order/expertise/style) still apply at class level one.
        choice_rules.update({key:rule for key,rule in cls_rule['level_one_choices'].items()
                             if key not in ('weapon_mastery','invocation','tome_cantrips','tome_rituals','tools')})
        choice_rules.update({'multiclass_'+key:rule for key,rule in
                            registry['classes'][ref]['multiclass_grants']['choices'].items()})
    if set(choices)!=set(choice_rules):raise ValueError('Missing or unknown level choice')
    context={'skill_proficiencies':result['skill_proficiencies'],'expertise':result['expertise'],
             'feats':_feat_refs(result),'granted':result['languages'],
             'entities':entities,'spellbook':request.get('spells',{}).get('spellbook',[])}
    if ref=='class/bard':
        context['individual_bard_level_slots']=cls_rule['spells_by_class_level'][str(level)]['maximum_spell_level']
    # Proficiency grants must precede expertise in the same level.
    for key in sorted(choice_rules,key=lambda key:key=='expertise'):
        rule=choice_rules[key]
        if key in ('skill','skills','multiclass_skill'):context['granted']=result['skill_proficiencies']
        else:context['granted']=result['languages']
        checked=validate_domain(rule,choices[key],context=context)
        target=cls['choices'] if level==1 else cls['subclass_choices'] if key in subclass_rules else cls['additional']
        if key=='expertise':
            result['expertise'].extend(checked)
        elif key in ('skill','skills','multiclass_skill'):
            result['skill_proficiencies']=sorted(set(result['skill_proficiencies'])|set(checked))
        elif key in ('language','languages'):
            result['languages']=sorted(set(result['languages'])|set(checked))
        elif key=='multiclass_tool':
            result.setdefault('tool_proficiencies',[]).extend(checked)
        target[key]=checked
        context.update(skill_proficiencies=result['skill_proficiencies'],expertise=result['expertise'],feats=_feat_refs(result))
    if cls_rule['spells_by_class_level']:
        expected.add('spells')
        always=[]
        for n,spells in subclass.get('always_prepared_by_class_level',{}).items():
            if int(n)<=level:always.extend(spells)
        if 'always_prepared_by_land' in subclass:
            land=cls['subclass_choices']['land'][0]
            for n,spells in subclass['always_prepared_by_land'][land].items():
                if int(n)<=level:always.extend(spells)
        for key in ('magical_discoveries','spell_mastery_1','spell_mastery_2','signature_spells'):
            always.extend(cls['additional'].get(key,[]));always.extend(cls['subclass_choices'].get(key,[]))
        savant=[]
        if str(level) in subclass.get('spellbook_grants_by_class_level',{}):
            expected.add('savant_spells');savant=request.get('savant_spells')
            if not isinstance(savant,list):raise ValueError('Invalid Savant grant')
            if level==3 or savant:
                validate_domain(subclass['spellbook_grants_by_class_level'][str(level)],savant,
                                context={'granted':old['spells']['spellbook']})
        cls['spells']=validate_spell_transition(domains,entities,ref,level,request.get('spells'),
            previous=old['spells'] if old else None,
            class_choices={key:value[0] for key,value in cls['choices'].items() if len(value)==1},
            extra_always_prepared=always,subclass_ref=subref,subclass_book_additions=savant)
        cls['always_prepared']=sorted(set(always)|set(cls_rule['spells_by_class_level'][str(level)]['always_prepared']))
    if 'weapon_mastery' in cls_rule:
        expected.add('weapon_mastery')
        cls['weapon_mastery']=validate_counted_transition(cls_rule['weapon_mastery'],request.get('weapon_mastery'),
                               class_level=level,previous=old.get('weapon_mastery',[]) if old else [])
    if 'metamagic' in cls_rule and level>=2:
        expected.add('metamagic')
        cls['metamagic']=validate_counted_transition(cls_rule['metamagic'],request.get('metamagic'),
                         class_level=level,previous=old.get('metamagic',[]) if old else [])
    if ref=='class/druid' and level>=2:
        expected.add('wild_shapes')
        cls['wild_shapes']=validate_counted_transition(cls_rule['wild_shapes'],request.get('wild_shapes'),
                            class_level=level,previous=old.get('wild_shapes',[]) if old else [])
    if 'style_cantrips' in cls_rule:
        style=cls['additional'].get('fighting_style',[None])[0]
        if style==cls_rule['style_cantrips']['requires_style']:
            expected.add('style_cantrips')
            rule=cls_rule['style_cantrips']
            checked=validate_domain(rule,request.get('style_cantrips'))
            if old and len(set(old.get('style_cantrips',[]))-set(checked))>1:raise ValueError('Style cantrip replacement budget')
            cls['style_cantrips']=checked
    if 'invocations' in cls_rule:
        expected.update(('invocations','invocation_feats'))
        invocation_rule=cls_rule['invocations']
        prepared=_prepared_spells(result)
        checked=validate_invocations(invocation_rule,request.get('invocations'),class_level=level,
                                     known_warlock_cantrips=cls['spells']['cantrips'],prepared=prepared)
        if old and _removed(old['invocations'],checked)>1:raise ValueError('Invocation replacement budget')
        cls['invocations']=checked
        instances=request.get('invocation_feats')
        granted=[i['choices']['origin_feat'][0] for i in checked if i['ref']=='lessons_of_the_first_ones']
        if (not isinstance(instances,list) or any(not isinstance(i,dict) or not isinstance(i.get('ref'),str) for i in instances)
                or Counter(i.get('ref') for i in instances)!=Counter(granted)):
            raise ValueError('Invocation feat entitlement')
        previous=list(result['feats'])
        authorized_instances=deepcopy(cls.get('invocation_feats',[]))
        cls['invocation_feats']=[]
        for instance in instances:
            retained=next((i for i in authorized_instances if i['ref']==instance.get('ref')),None)
            if retained is not None and retained!=instance:
                raise ValueError('Retained invocation feat choices cannot change')
            if domains['feats'][instance['ref']]['category']!='origin':raise ValueError('Invocation feat domain')
            checked_feat=validate_feat_grant(domains,instance,total_level=len(result['class_levels']),
                         abilities=result['abilities'],features=[],previous=previous)
            cls['invocation_feats'].append(checked_feat);previous.append(checked_feat)
        grants=invocation_rule['arcanum']['grants_by_class_level']
        unlocked={key:rule for key,rule in grants.items() if int(key)<=level}
        if unlocked:
            expected.add('arcanum');arcanum=request.get('arcanum')
            if not isinstance(arcanum,dict) or set(arcanum)!=set(unlocked):raise ValueError('Arcanum entitlement')
            cls['arcanum']={key:validate_domain(rule,arcanum[key]) for key,rule in unlocked.items()}
            if old and sum(old.get('arcanum',{}).get(key,value)!=value for key,value in cls['arcanum'].items())>1:
                raise ValueError('Arcanum replacement budget')
    grant=cls_rule['feat_grants_by_class_level'].get(str(level))
    if grant:
        expected.add('feat')
        features=[feature for class_ref,class_level in Counter(result['class_levels']).items()
                  for n in range(1,class_level+1) for feature in registry['classes'][class_ref]['levels'][str(n)]['features']]
        previous=list(result['feats'])
        previous.extend({'ref':feat_ref,'choices':{},'spells':{},'increases':{}}
            for feat_ref in _feat_refs(result) if domains['feats'].get(feat_ref,{}).get('category')=='fighting_style')
        previous.extend(i for class_data in result['classes'].values() for i in class_data.get('invocation_feats',[]))
        instance=validate_feat_grant(domains,request.get('feat'),total_level=len(result['class_levels']),
                    abilities=result['abilities'],features=features,previous=previous)
        result['feats'].append(instance)
        for ability,increase in instance['increases'].items():result['abilities'][ability]+=increase
        if instance['ref']=='feat/skilled':
            result['skill_proficiencies']=sorted(set(result['skill_proficiencies'])|
                (set(instance['choices']['proficiencies'])&set(rules['creation']['skills'])))
    if set(request)!=expected:raise ValueError('Missing or inactive transition field')
    _apply_feat_proficiencies(rules,result)
    if ref=='class/warlock' or 'magic_initiate' in request.get('replacements',{}):
        warlock=result['classes'].get('class/warlock')
        if warlock:
            validate_invocations(domains['classes']['class/warlock']['invocations'],warlock['invocations'],
                class_level=result['class_levels'].count('class/warlock'),
                known_warlock_cantrips=warlock['spells']['cantrips'],prepared=_prepared_spells(result))
    # Automatic class capstones are not elective ability grants.
    capstone=rules['class_effects'].get(ref,{})
    if capstone.get('capstone_level')==level:
        for ability in capstone['abilities']:
            result['abilities'][ability]=min(capstone['maximum'],result['abilities'][ability]+capstone['increase'])
    result['summary']=progression_summary(registry,result['class_levels'],result['abilities'],
        subclasses=result['subclasses'],species_hp_per_level=rules['species_effects'].get(result['species_ref'],{}).get('hp_per_level',0),
        hit_point_rolls=result.get('hit_point_rolls'))
    warlock=result['classes'].get('class/warlock',{})
    pact_attacks=max((domains['classes']['class/warlock']['invocations']['options'][i['ref']].get('pact_weapon_attack_count',1)
                     for i in warlock.get('invocations',[])),default=1)
    result['summary']['pact_weapon_attack_count']=max(result['summary']['extra_attack_count'],pact_attacks)
    for class_ref,class_level in Counter(result['class_levels']).items():
        sub=domains['subclasses'].get(result['subclasses'].get(class_ref),{})
        hp=sub.get('hit_points',{})
        if class_level>=hp.get('minimum_class_level',21):
            result['summary']['hit_points']+=class_level*hp['bonus_per_sorcerer_level']
    result['summary']['validation']={'scope':'one_class_level_transition','progression_choices_validated':True,
                                     'combat_effects_validated':False,'armor_class_requires_choose_one_formula':True}
    return result


def validate_rest_transition(rules, entities, state, request):
    """Rest-authorized replacements only; never award a level, feat or book grant."""
    if (not isinstance(request,dict) or set(request)!={'class_ref','when','changes'}
            or not isinstance(request['class_ref'],str)
            or request['when'] not in ('short_rest','long_rest')
            or request['class_ref'] not in state['classes']
            or not isinstance(request['changes'],dict) or not request['changes']):
        raise ValueError('Invalid rest request')
    result=deepcopy(state);ref=request['class_ref'];when=request['when'];changes=request['changes']
    level=state['class_levels'].count(ref)
    domains=rules['progression_choices'];rule=domains['classes'][ref]
    old=state['classes'][ref];cls=result['classes'][ref]
    sub=domains['subclasses'].get(state['subclasses'].get(ref),{})
    allowed=set()
    if when=='long_rest':
        if 'weapon_mastery' in rule:allowed.add('weapon_mastery')
        if ref=='class/druid' and level>=2:allowed.add('wild_shapes')
        if 'always_prepared_by_land' in sub:allowed.add('land')
        if ref=='class/wizard' and level>=18:allowed.add('spell_mastery')
    if rule['spells_by_class_level']:
        spellrule=rule['spells_by_class_level'][str(level)]
        if (spellrule['prepared_replacement']['when']==when or spellrule['cantrip_replacement']['when']==when
                or when in spellrule.get('prepared_replacement_by_trigger',{})):
            allowed.add('spells')
    for n,groups in sub.get('choices_by_class_level',{}).items():
        if int(n)<=level:
            for name,choice in groups.items():
                if choice.get('replacement_when') in (when,'short_or_long_rest'):
                    allowed.add(name)
                elif sub.get('choice_replacement',{}).get('when')=='short_or_long_rest':allowed.add(name)
    if ref=='class/warlock' and any(i['ref']=='pact_of_the_tome' for i in old['invocations']):allowed.add('invocations')
    if not set(changes)<=allowed:raise ValueError('Choice cannot change on this rest')
    for key in ('weapon_mastery','wild_shapes'):
        if key in changes:
            cls[key]=validate_counted_transition(rule[key],changes[key],class_level=level,previous=old[key],when=when)
    for key in ('land','hunters_prey','defensive_tactics','fiendish_resilience'):
        if key in changes:
            choice=next(groups[key] for groups in sub['choices_by_class_level'].values() if key in groups)
            cls['subclass_choices'][key]=validate_domain(choice,changes[key])
    if 'spell_mastery' in changes:
        selected=changes['spell_mastery']
        keys={'spell_mastery_1','spell_mastery_2'}
        if not isinstance(selected,dict) or set(selected)!=keys:raise ValueError('Invalid Spell Mastery replacement')
        for key in keys:
            cls['additional'][key]=validate_domain(rule['additional_choices_by_class_level']['18'][key],selected[key],
                                                   context={'spellbook':old['spells']['spellbook']})
        if sum(cls['additional'][key]!=old['additional'][key] for key in keys)>1:
            raise ValueError('Spell Mastery replacement budget')
    always=[]
    for n,spells in sub.get('always_prepared_by_class_level',{}).items():
        if int(n)<=level:always.extend(spells)
    if 'always_prepared_by_land' in sub:
        for n,spells in sub['always_prepared_by_land'][cls['subclass_choices']['land'][0]].items():
            if int(n)<=level:always.extend(spells)
    for key in ('magical_discoveries','spell_mastery_1','spell_mastery_2','signature_spells'):
        always.extend(cls['additional'].get(key,[]));always.extend(cls['subclass_choices'].get(key,[]))
    if rule['spells_by_class_level']:
        # An always-prepared grant that changes may free a counted preparation.
        # Require the complete final spell group even if only the grant changed.
        if any(key in changes for key in ('land','spell_mastery')) and 'spells' not in changes:
            raise ValueError('Spell groups required with changed always-prepared grants')
        if 'spells' in changes:
            cls['spells']=validate_spell_transition(domains,entities,ref,level,changes['spells'],
                previous=old['spells'],class_choices={key:value[0] for key,value in cls['choices'].items() if len(value)==1},
                extra_always_prepared=always,when=when)
        cls['always_prepared']=sorted(set(always)|set(rule['spells_by_class_level'][str(level)]['always_prepared']))
    if 'invocations' in changes:
        checked=validate_invocations(rule['invocations'],changes['invocations'],class_level=level,
              known_warlock_cantrips=cls['spells']['cantrips'],prepared=_prepared_spells(result))
        if Counter(i['ref'] for i in checked)!=Counter(i['ref'] for i in old['invocations']):
            raise ValueError('Cannot replace invocations on rest')
        if any(i not in checked for i in old['invocations'] if i['ref']!='pact_of_the_tome'):
            raise ValueError('Only Pact of the Tome choices can change on rest')
        cls['invocations']=checked
    return result
