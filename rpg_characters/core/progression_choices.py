"""Pure bounded checks for individual progression domains.

Callers must validate the authority and grants in the whole transition. These
helpers do not approve a character or a complete class progression on their own.
"""
from copy import deepcopy
from .creation_selections import validate_selection, validate_feat_instances

ABILITIES = ('strength','dexterity','constitution','intelligence','wisdom','charisma')


def validate_domain(rule, selected, *, context=None):
    context = context or {}
    result = validate_selection(rule, selected, context=context)
    for flag, source in (('exclude_already_expertise','expertise'),('exclude_existing_feats','feats')):
        if rule.get(flag):
            if source not in context or set(result)&set(context[source]):
                raise ValueError('Missing or conflicting choice context')
    if 'maximum_spell_level' in rule:
        maximum = rule['maximum_spell_level']
        if isinstance(maximum,str):maximum=context.get(maximum)
        entities=context.get('entities')
        if type(maximum) is not int or entities is None:
            raise ValueError('Missing spell level context')
        for ref in result:
            entity=entities.get(ref)
            if (not entity or entity['type']!='spell' or entity['data']['level']>maximum
                    or (entity['data']['level']==0 and not rule.get('allow_cantrips'))):
                raise ValueError('Spell outside class level domain')
    return result


def validate_feat_grant(domains, instance, *, total_level, abilities, features, previous=()):
    """Validate one entitled feat grant; entitlement/budget belongs to caller."""
    if type(total_level) is not int or not 1<=total_level<=20:
        raise ValueError('Invalid total level')
    if (not isinstance(abilities,dict) or set(abilities)!=set(ABILITIES)
            or any(type(score) is not int or not 1<=score<=30 for score in abilities.values())):
        raise ValueError('Invalid abilities')
    if not isinstance(instance,dict) or set(instance)!={'ref','increases','choices','spells'}:
        raise ValueError('Invalid feat instance')
    ref=instance['ref']
    if not isinstance(ref,str) or ref not in domains['feats']:
        raise ValueError('Unknown feat')
    rule=domains['feats'][ref]
    if total_level<rule['minimum_total_level'] or not set(rule['requires_features'])<=set(features):
        raise ValueError('Feat prerequisite')
    prereq=rule.get('prerequisite_abilities')
    if prereq:
        meets=[abilities[a]>=prereq['minimum'] for a in prereq['abilities']]
        if not (all(meets) if prereq['operator']=='all' else any(meets)):
            raise ValueError('Feat ability prerequisite')
    duplicates=[old for old in previous if old['ref']==ref]
    if duplicates and not rule['repeatable']:
        raise ValueError('Unrepeatable feat')
    increases=instance['increases']
    if not isinstance(increases,dict) or any(type(v) is not int for v in increases.values()):
        raise ValueError('Invalid feat increase')
    increase_rule=rule['ability_increases']
    if increase_rule is None:
        if increases:raise ValueError('Feat does not grant an ability increase')
    elif (sorted(increases.values()) not in [sorted(p) for p in increase_rule['patterns']]
            or not set(increases)<=set(increase_rule['abilities'])
            or any(abilities[a]+v>increase_rule['maximum'] for a,v in increases.items())):
        raise ValueError('Feat increase budget or maximum')
    if rule['category']=='origin':
        origin={'feats':{r:d['choices'] for r,d in domains['feats'].items() if d['category']=='origin'}}
        validate_feat_instances(origin,[{k:old[k] for k in ('ref','choices','spells')} for old in duplicates]+[
            {k:instance[k] for k in ('ref','choices','spells')}])
    elif instance['choices']!={} or instance['spells']!={}:
        raise ValueError('Feat has no persistent choice group')
    return deepcopy(instance)


def validate_invocations(registry, instances, *, class_level, known_warlock_cantrips, prepared):
    """Validate final invocation instances, prerequisites and exact table count.

    Replacements vs the previous state are a separate transition check.
    """
    if type(class_level) is not int or str(class_level) not in registry['counts_by_class_level']:
        raise ValueError('Invalid Warlock level')
    if (not isinstance(instances,list) or len(instances)!=registry['counts_by_class_level'][str(class_level)]
            or len(instances)>20):raise ValueError('Invocation count')
    names=[]
    for instance in instances:
        if not isinstance(instance,dict) or set(instance)!={'ref','choices'} or not isinstance(instance['ref'],str):
            raise ValueError('Invalid invocation instance')
        names.append(instance['ref'])
    context={'known_warlock_cantrips':known_warlock_cantrips,'prepared':prepared}
    seen={}
    for instance in instances:
        name=instance['ref'];rule=registry['options'].get(name)
        if (rule is None or class_level<rule['minimum_class_level']
                or not set(rule['requires_invocations'])<=set(names)):
            raise ValueError('Invocation prerequisite')
        choices=instance['choices']
        if not isinstance(choices,dict) or set(choices)!=set(rule['choices']):
            raise ValueError('Missing or unknown invocation choice')
        checked={key:validate_domain(selection,choices[key],context=context)
                 for key,selection in rule['choices'].items()}
        unique=checked[rule['repeat_distinct_by']][0] if rule.get('repeat_distinct_by') else None
        if name in seen and (not rule['repeatable'] or unique in seen[name]):
            raise ValueError('Invocation repetition')
        seen.setdefault(name,set()).add(unique)
    return deepcopy(instances)


def validate_spell_transition(domains, entities, class_ref, class_level, selected, *, previous=None,
                              class_choices=None, extra_always_prepared=(), when='class_level',
                              subclass_ref=None, subclass_book_additions=()):
    """Class spell counts/access and replacement budgets, without global grants.

    Previous state and subclass always-prepared grants must come from the trusted
    caller's validated state. Wizard subclass book grants need their own check.
    """
    cls=domains['classes'].get(class_ref)
    if cls is None or type(class_level) is not int or str(class_level) not in cls['spells_by_class_level']:
        raise ValueError('Invalid spellcasting class level')
    if when not in ('class_level','long_rest','short_rest'):
        raise ValueError('Invalid spell change trigger')
    rule=cls['spells_by_class_level'][str(class_level)]
    names={'cantrips','prepared'} | ({'spellbook'} if class_ref=='class/wizard' else set())
    if not isinstance(selected,dict) or set(selected)!=names:
        raise ValueError('Missing or unknown spell group')
    if previous is not None and (not isinstance(previous,dict) or set(previous)!=names):
        raise ValueError('Invalid previous spell groups')
    if previous is None and class_level!=1:
        raise ValueError('Previous class spell state required')
    class_choices=class_choices or {}
    lists=rule.get('prepared_lists',[rule['list_ref']])
    prepared_options={ref for list_ref in lists for ref in domains['spell_lists'][list_ref]
                      if 1<=entities[ref]['data']['level']<=rule['maximum_spell_level']}
    cantrip_options={ref for ref in domains['spell_lists'][rule['list_ref']] if entities[ref]['data']['level']==0}
    always=set(rule['always_prepared'])|set(extra_always_prepared)
    prepared_options-=always
    count=rule['cantrips']
    for key,bonus in rule.get('cantrip_bonus_by_choice',{}).items():
        if class_choices.get(key) not in bonus:
            raise ValueError('Missing order choice')
        count+=bonus[class_choices[key]]
    for group,expected,options in (('cantrips',count,cantrip_options),('prepared',rule['prepared'],prepared_options)):
        chosen=selected[group]
        if (not isinstance(chosen,list) or len(chosen)!=expected or any(not isinstance(ref,str) for ref in chosen)
                or len(chosen)!=len(set(chosen)) or not set(chosen)<=options):
            raise ValueError('Invalid class spell count or access')
        if previous is not None:
            old=set(previous[group])-(always if group=='prepared' else set())
            new=set(chosen)
            change=rule['cantrip_replacement' if group=='cantrips' else 'prepared_replacement']
            replacements=change['count'] if change['when']==when else 0
            if group=='prepared':
                replacements=rule.get('prepared_replacement_by_trigger',{}).get(when,replacements)
            if replacements!='any' and len(old-new)>replacements:
                raise ValueError('Spell replacement budget')
    if 'spellbook' in names:
        book=selected['spellbook']
        if (not isinstance(book,list) or len(book)>300 or any(not isinstance(ref,str) for ref in book)
                or len(book)!=len(set(book)) or not set(book)<=prepared_options|always):
            raise ValueError('Invalid spellbook')
        old=set(previous['spellbook']) if previous else set()
        grants=rule['spellbook_grants'] if when=='class_level' else 0
        additions=list(subclass_book_additions)
        if additions:
            subclass=domains['subclasses'].get(subclass_ref,{})
            grant=subclass.get('spellbook_grants_by_class_level',{}).get(str(class_level))
            if when!='class_level' or grant is None:
                raise ValueError('No subclass spellbook entitlement')
            validate_domain(grant,additions,context={'granted':old})
            if not set(additions)<=set(book):
                raise ValueError('Subclass additions missing from spellbook')
        if not old<=set(book) or len(set(book)-old-set(additions))!=grants:
            raise ValueError('Spellbook grant budget')
        if not set(selected['prepared'])<=set(book):
            raise ValueError('Prepared spells must belong to spellbook')
    elif subclass_book_additions:
        raise ValueError('Class has no spellbook')
    return deepcopy(selected)


def validate_counted_transition(rule, selected, *, class_level, previous=(), when='class_level'):
    """Exact final count plus removal budget; grants cannot hide replacements."""
    if type(class_level) is not int or str(class_level) not in rule['counts_by_class_level']:
        raise ValueError('Invalid class choice level')
    if when not in ('class_level','long_rest','short_rest'):
        raise ValueError('Invalid choice change trigger')
    options=rule.get('options_by_class_level',{}).get(str(class_level),rule.get('options'))
    result=validate_domain({'count':rule['counts_by_class_level'][str(class_level)],
                            'options':options},selected)
    if (not isinstance(previous,(list,tuple)) or any(not isinstance(ref,str) for ref in previous)
            or len(set(previous))!=len(previous)):
        raise ValueError('Invalid previous class choices')
    replacement=rule['replacement']
    budget=replacement['count'] if replacement['when']==when else 0
    if budget!='any' and len(set(previous)-set(result))>budget:
        raise ValueError('Class choice replacement budget')
    return result
