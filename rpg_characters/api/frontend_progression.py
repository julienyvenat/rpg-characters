"""Catalogue-backed progression controls. REST remains the authority for transitions."""
from copy import deepcopy

from rpg_characters.api.frontend_forms import set_value


def progression_form(catalog, state, selections=None):
    selections = selections or {}
    mechanics = catalog['data']['mechanics']
    rules, entities = mechanics['rules'], mechanics['entities']
    domains = rules['progression_choices']
    levels = state.get('class_levels', [])
    if not levels or len(levels) >= 20:
        return None
    change, fields = {}, []

    def control(path, options, count=None, previous=(), *, kind='multiple', minimum=None, maximum=None):
        name = '.'.join(map(str, path))
        options = list(options)
        if kind == 'number':
            value = int(selections.get(name, [str(previous)])[0])
        elif kind == 'select':
            value = selections.get(name, [previous if previous in options else options[0] if options else ''])[0]
            if value not in options:
                value = previous if previous in options else options[0] if options else ''
        else:
            default = [v for v in previous if v in options]
            default += [v for v in options if v not in default]
            value = selections.get(name, default[:count] if count is not None else default)
            if not set(value) <= set(options):
                value = [v for v in value if v in options]
                value += [v for v in default if v not in value]
                value = value[:count] if count is not None else value
        set_value(change, path, value)
        fields.append(dict(name=name, path=path, kind=kind, options=options, count=count,
                           selected=deepcopy(value), minimum=minimum, maximum=maximum))
        return value

    change['class_ref'] = ''
    ref = control(('class_ref',), domains['classes'], kind='select', previous=levels[-1])
    level = levels.count(ref) + 1
    cls = domains['classes'][ref]
    old = state['classes'].get(ref, {})
    subref = state['subclasses'].get(ref)
    if level == 3:
        change['subclass_ref'] = ''
        subref = control(('subclass_ref',), cls['subclass']['options'], kind='select')
    sub = domains['subclasses'].get(subref, {})
    context = dict(skill_proficiencies=list(state['skill_proficiencies']), expertise=list(state['expertise']),
                   granted=list(state['languages']), feats=[f['ref'] for f in state['feats']], entities=entities)
    for current in state['classes'].values():
        for source in ('choices','additional','subclass_choices'):
            context['feats'].extend(current.get(source, {}).get('fighting_style', []))
        context['feats'].extend(f['ref'] for f in current.get('invocation_feats', []))
    if cls['spells_by_class_level']:
        context['individual_bard_level_slots'] = cls['spells_by_class_level'][str(level)]['maximum_spell_level']

    def domain(path, rule, previous=()):
        options = list(rule['options'])
        if 'subset_of' in rule:
            options = [v for v in options if v in context.get(rule['subset_of'], [])]
        for flag, source in [('exclude_granted', 'granted'), ('exclude_prepared', 'prepared'),
                             ('exclude_already_expertise', 'expertise'), ('exclude_existing_feats', 'feats')]:
            if rule.get(flag):
                options = [v for v in options if v not in context.get(source, [])]
        if 'maximum_spell_level' in rule:
            maximum = rule['maximum_spell_level']
            if isinstance(maximum, str): maximum = context[maximum]
            options = [v for v in options if v in entities and entities[v]['data']['level'] <= maximum
                       and (rule.get('allow_cantrips') or entities[v]['data']['level'] > 0)]
        return control(path, options, rule['count'], previous)

    change['choices'] = {}
    choice_rules = dict(cls['additional_choices_by_class_level'].get(str(level), {}))
    choice_rules.update(sub.get('choices_by_class_level', {}).get(str(level), {}))
    if level == 1:
        choice_rules.update({k:v for k,v in cls['level_one_choices'].items()
                            if k not in ('weapon_mastery','invocation','tome_cantrips','tome_rituals','tools')})
        choice_rules.update({'multiclass_'+k:v for k,v in rules['progression']['classes'][ref]['multiclass_grants']['choices'].items()})
    # Wizard mastery choices reference the final spellbook; expose its domain before those choices.
    spellrule = cls['spells_by_class_level'].get(str(level))
    book = []
    if ref == 'class/wizard':
        change['spells'] = {}
        options = [s for s in domains['spell_lists'][spellrule['list_ref']]
                   if 1 <= entities[s]['data']['level'] <= spellrule['maximum_spell_level']]
        oldbook = old.get('spells', {}).get('spellbook', [])
        savant_rule = sub.get('spellbook_grants_by_class_level', {}).get(str(level))
        savant = []
        if savant_rule:
            context['granted'] = oldbook
            savant = domain(('savant_spells',), savant_rule)
        count = len(set(oldbook + savant)) + spellrule['spellbook_grants']
        book = control(('spells','spellbook'), options, count, oldbook + savant)
        context['spellbook'] = book
    for key in sorted(choice_rules, key=lambda key: key == 'expertise'):
        context['granted'] = context['skill_proficiencies'] if key in ('skill','skills','multiclass_skill') else state['languages']
        chosen = domain(('choices',key), choice_rules[key])
        if key in ('skill','skills','multiclass_skill'): context['skill_proficiencies'] += chosen
        if key == 'expertise': context['expertise'] += chosen
    class_choices = dict(old.get('choices', {}))
    if level == 1: class_choices.update(change['choices'])
    additional = dict(old.get('additional', {})) | change['choices']
    subchoices = dict(old.get('subclass_choices', {})) | change['choices']
    if spellrule:
        change.setdefault('spells', {})
        always = list(spellrule['always_prepared'])
        for n, spells in sub.get('always_prepared_by_class_level', {}).items():
            if int(n) <= level: always.extend(spells)
        if 'always_prepared_by_land' in sub:
            for n, spells in sub['always_prepared_by_land'][subchoices['land'][0]].items():
                if int(n) <= level: always.extend(spells)
        for key in ('magical_discoveries','spell_mastery_1','spell_mastery_2','signature_spells'):
            always.extend(additional.get(key, [])); always.extend(subchoices.get(key, []))
        cantrips = [s for s in domains['spell_lists'][spellrule['list_ref']] if entities[s]['data']['level'] == 0]
        count = spellrule['cantrips']
        for key, bonuses in spellrule.get('cantrip_bonus_by_choice', {}).items():
            count += bonuses[class_choices[key][0]]
        control(('spells','cantrips'), cantrips, count, old.get('spells', {}).get('cantrips', []))
        prepared = list(dict.fromkeys(s for ls in spellrule.get('prepared_lists',[spellrule['list_ref']])
                         for s in domains['spell_lists'][ls]
                         if 1 <= entities[s]['data']['level'] <= spellrule['maximum_spell_level'] and s not in always))
        if ref == 'class/wizard': prepared = [s for s in prepared if s in book]
        control(('spells','prepared'), prepared, spellrule['prepared'], old.get('spells', {}).get('prepared', []))
        context['prepared'] = list(state.get('origin_spells', [])) + change['spells']['cantrips'] + change['spells']['prepared'] + always
        context['known_warlock_cantrips'] = change['spells']['cantrips']
    for key in ('weapon_mastery', 'metamagic', 'wild_shapes'):
        if key not in cls or key in ('metamagic', 'wild_shapes') and level < 2: continue
        rule = cls[key]
        control((key,), rule.get('options_by_class_level', {}).get(str(level),rule.get('options', [])),
                rule['counts_by_class_level'][str(level)], old.get(key, []))
    if 'style_cantrips' in cls and additional.get('fighting_style', [None])[0] == cls['style_cantrips']['requires_style']:
        domain(('style_cantrips',), cls['style_cantrips'], old.get('style_cantrips', []))

    def feat_instance(path, ref):
        rule = domains['feats'][ref]
        instance = {'ref': ref, 'choices': {}, 'spells': {}, 'increases': {}}
        set_value(change, path, instance)
        inc = rule['ability_increases']
        if inc:
            default = next((a for a in inc['abilities'] if state['abilities'][a] + max(inc['patterns'][0]) <= inc['maximum']), None)
            for ability in inc['abilities']:
                control((*path,'increases',ability), [], kind='number', previous=max(inc['patterns'][0]) if ability == default else 0,
                        minimum=0, maximum=min(max(max(p) for p in inc['patterns']), inc['maximum']-state['abilities'][ability]))
        if rule['category'] == 'origin':
            origin = rule['choices']
            for key, choice in origin['choices'].items(): domain((*path,'choices',key), choice)
            spell_list = instance['choices'].get('spell_list',[None])[0]
            for key, choice in origin.get('spells_by_list', {}).get(spell_list, {}).items(): domain((*path,'spells',key), choice)
        return instance

    if 'invocations' in cls:
        registry = cls['invocations']
        change['invocations'], change['invocation_feats'] = [], []
        eligible = [key for key, rule in registry['options'].items() if rule['minimum_class_level'] <= level]
        previous = old.get('invocations', [])
        chosen_names = []
        for index in range(registry['counts_by_class_level'][str(level)]):
            change['invocations'].append({'ref':'','choices':{}})
            candidate = previous[index]['ref'] if index < len(previous) else next((key for key in eligible
                if key not in chosen_names and not registry['options'][key]['requires_invocations'] and not registry['options'][key]['choices']), eligible[0])
            name = control(('invocations',index,'ref'), eligible, kind='select', previous=candidate)
            chosen_names.append(name)
            instance = change['invocations'][index]
            for key, rule in registry['options'][name]['choices'].items():
                retained = previous[index]['choices'].get(key, []) if index < len(previous) and previous[index]['ref']==name else []
                domain(('invocations',index,'choices',key), rule, retained)
            if name == 'lessons_of_the_first_ones':
                featref = instance['choices']['origin_feat'][0]
                retained = next((f for f in old.get('invocation_feats', []) if f['ref'] == featref), None)
                change['invocation_feats'].append({})
                if retained:
                    change['invocation_feats'][-1] = deepcopy(retained)
                else: feat_instance(('invocation_feats',len(change['invocation_feats'])-1), featref)
        arcanum = registry['arcanum']['grants_by_class_level']
        if any(int(n)<=level for n in arcanum):
            change['arcanum'] = {}
            for n, rule in arcanum.items():
                if int(n)<=level: domain(('arcanum',n), rule, old.get('arcanum',{}).get(n,[]))
    if str(level) in cls['feat_grants_by_class_level']:
        change['feat'] = {'ref':''}
        available = [ref for ref, rule in domains['feats'].items() if rule['minimum_total_level'] <= len(levels)+1]
        feat = control(('feat','ref'), available, kind='select', previous='feat/ability-score-improvement')
        feat_instance(('feat',), feat)
    return {'change':change, 'fields':fields, 'classes':list(domains['classes']), 'level':len(levels)+1,
            'class_level':level, 'class_ref':ref}


def submitted_progression(context, form):
    if context is None: raise ValueError('No progression available')
    allowed = {f['name'] for f in context['fields']} | {'csrf_token','operation_id','expected_version','action'}
    if set(form)-allowed: raise ValueError('Unknown progression field')
    result = deepcopy(context['change'])
    for field in context['fields']:
        values = form.get(field['name'], [])
        if field['kind'] == 'multiple':
            if len(values) != field['count'] or len(set(values)) != len(values) or not set(values)<=set(field['options']):
                raise ValueError('Invalid selection count or option')
            value = values
        else:
            if len(values)!=1: raise ValueError('Missing or repeated field')
            value = int(values[0]) if field['kind']=='number' else values[0]
            if field['kind']=='select' and value not in field['options']: raise ValueError('Invalid option')
            if field['kind']=='number' and not field['minimum']<=value<=field['maximum']: raise ValueError('Invalid number')
        set_value(result,field['path'],value)
    for feat in [result.get('feat'), *result.get('invocation_feats',[])]:
        if feat: feat['increases'] = {k:v for k,v in feat['increases'].items() if v}
    return result
