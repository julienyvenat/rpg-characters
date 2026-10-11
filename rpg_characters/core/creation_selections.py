"""Characters-side checks over published choices, adopted from rules13.

These helpers validate one selection domain. They do not finalize a character,
apply combat effects, or trust a client-supplied dice result as a server roll.
"""
from collections import Counter


def validate_selection(rule, selected, *, context=None):
    context = context or {}
    if not isinstance(selected,list) or any(not isinstance(x,str) for x in selected):
        raise ValueError('Selection must be a list of identifiers')
    for key,value in rule.get('requires',{}).items():
        if context.get(key)!=value:
            raise ValueError('Selection prerequisite not met')
    count=rule['count']
    for key,counts in rule.get('count_by_choice',{}).items():
        if context.get(key) not in counts:
            raise ValueError('Missing choice controlling selection count')
        count=counts[context[key]]
    if len(selected)!=count or len(set(selected))!=len(selected):
        raise ValueError('Invalid selection count or duplicate')
    if not set(selected)<=set(rule['options']):
        raise ValueError('Selection outside the allowed options')
    if 'subset_of' in rule:
        if rule['subset_of'] not in context or not set(selected)<=set(context[rule['subset_of']]):
            raise ValueError('Selection must be a subset of its source')
    for key,source in [('exclude_granted','granted'),('exclude_prepared','prepared')]:
        if rule.get(key) and source not in context:
            raise ValueError('Missing selection exclusion context')
        if rule.get(key) and set(selected)&set(context[source]):
            raise ValueError('Selection already granted')
    return list(selected)


def validate_abilities(rules, method, scores, increases, background, *, server_rolls=None):
    abilities=rules['abilities']
    if not isinstance(scores,dict) or set(scores)!=set(abilities) or any(type(v) is not int for v in scores.values()):
        raise ValueError('Exactly six integer ability scores are required')
    if method=='standard_array':
        if Counter(scores.values())!=Counter(rules['standard_array']):
            raise ValueError('Invalid standard array assignment')
    elif method=='point_buy':
        buy=rules['point_buy']; costs=buy['costs']
        if any(str(v) not in costs for v in scores.values()) or sum(costs[str(v)] for v in scores.values())>buy['budget']:
            raise ValueError('Invalid point-buy scores or budget')
    elif method=='rolled':
        rolled=rules['creation']['abilities']['rolled']
        if not isinstance(server_rolls,list) or len(server_rolls)!=rolled['sets']:
            raise ValueError('Trusted server rolls required')
        totals=[]
        for dice in server_rolls:
            if not isinstance(dice,list) or len(dice)!=rolled['dice_per_set'] or any(type(v) is not int or not 1<=v<=rolled['die_sides'] for v in dice):
                raise ValueError('Invalid server roll')
            totals.append(sum(sorted(dice,reverse=True)[:rolled['keep_highest']]))
        if Counter(scores.values())!=Counter(totals):
            raise ValueError('Scores do not match server rolls')
    else:
        raise ValueError('Unsupported ability generation method')
    inc=rules['creation']['abilities']['background_increases']
    if (not isinstance(increases,dict) or any(type(v) is not int for v in increases.values())
        or sorted(increases.values()) not in [sorted(pattern) for pattern in inc['patterns']]
        or not set(increases)<=set(background['ability_options'])):
        raise ValueError('Invalid background ability increases')
    adjusted={key:value+increases.get(key,0) for key,value in scores.items()}
    if any(value>inc['maximum'] for value in adjusted.values()):
        raise ValueError('Background ability increase exceeds maximum')
    return adjusted


def validate_spell_choices(creation, class_ref, selected, *, class_choices=None):
    cls=creation['classes'].get(class_ref)
    if cls is None:
        raise ValueError('Unknown class')
    groups=cls['spells']
    names=set(groups)-{'always_prepared'}
    if not isinstance(selected,dict) or set(selected)!=names:
        raise ValueError('Missing or unknown spell group')
    context=dict(class_choices or {})
    if 'spellbook' in selected:
        context['spellbook']=validate_selection(groups['spellbook'],selected['spellbook'])
    result={key:validate_selection(groups[key],selected[key],context=context) for key in sorted(names)}
    return {**result,'always_prepared':list(groups['always_prepared'])}


def validate_feat_instances(creation, instances):
    if not isinstance(instances,list):
        raise ValueError('Feat instances must be a list')
    seen={}
    for instance in instances:
        if not isinstance(instance,dict) or set(instance)!={'ref','choices','spells'}:
            raise ValueError('Invalid feat instance')
        ref=instance['ref']
        if not isinstance(ref,str): raise ValueError('Invalid feat reference')
        feat=creation['feats'].get(ref)
        if feat is None:
            raise ValueError('Feat is not an SRD Origin feat')
        choices=instance['choices']
        if not isinstance(choices,dict) or set(choices)!=set(feat['choices']):
            raise ValueError('Missing or unknown feat choice')
        checked={key:validate_selection(rule,choices[key]) for key,rule in feat['choices'].items()}
        spell_list=checked.get('spell_list',[None])[0]
        if ref in seen and (not feat['repeatable'] or (feat.get('repeat_distinct_by') and spell_list in seen[ref])):
            raise ValueError('Invalid repeated feat')
        seen.setdefault(ref,set()).add(spell_list)
        groups=feat.get('spells_by_list',{}).get(spell_list,{})
        if not isinstance(instance['spells'],dict) or set(instance['spells'])!=set(groups):
            raise ValueError('Missing or unknown feat spell group')
        for key,rule in groups.items(): validate_selection(rule,instance['spells'][key])
    return instances


def resolve_starting_equipment(creation, class_ref, background_ref, alternatives,
                               *, class_choices=None, background_choices=None, package_choices=None):
    if not isinstance(alternatives,dict) or set(alternatives)!={'class','background'}:
        raise ValueError('Select one class and one background equipment alternative')
    references={'class':class_ref,'background':background_ref}
    contexts={'class':class_choices or {},'background':background_choices or {}}
    package_choices=package_choices or {}
    if set(package_choices)-{'class','background'}:
        raise ValueError('Unknown equipment choice source')
    items=Counter(); currency=0; variants={}; features=[]
    for kind,ref in references.items():
        entity=creation[kind+'es' if kind=='class' else 'backgrounds'].get(ref)
        if entity is None: raise ValueError('Unknown equipment source')
        selected=alternatives[kind]
        if not isinstance(selected,str) or selected not in entity['equipment']:
            raise ValueError('Invalid equipment alternative')
        pack=entity['equipment'][selected]
        supplied=package_choices.get(kind,{})
        if not isinstance(supplied,dict) or set(supplied)!=set(pack.get('choices',{})):
            raise ValueError('Missing or unknown package choice')
        for key,rule in pack.get('choices',{}).items():
            for value in validate_selection(rule,supplied[key]):
                if key=='holy_symbol':
                    variants[kind+':equipment/holy-symbol']=value
                else: items['equipment/musical-instrument#'+value]+=1
        for key,path in pack.get('bindings',{}).items():
            choice_name=path.split('.',1)[1]
            value=contexts[kind].get(choice_name)
            if choice_name not in entity['choices']:
                raise ValueError('Unknown package binding')
            for selected_item in validate_selection(entity['choices'][choice_name],value):
                item_ref=selected_item if selected_item.startswith('equipment/') else ('equipment/gaming-set#' if key=='gaming_set' else 'equipment/musical-instrument#')+selected_item
                items[item_ref]+=1
        for item in pack['items']:
            item_ref = item['ref']
            variant = variants.get(kind + ':' + item_ref, pack.get('variants', {}).get(item_ref))
            if variant:
                item_ref += '#' + variant
            items[item_ref] += item['quantity']
        currency+=pack['currency_cp']; variants.update(pack.get('variants',{})); features.extend(pack.get('feature_items',[]))
    return {'items':[{'ref':ref,'quantity':quantity} for ref,quantity in sorted(items.items())],
            'currency_cp':currency,'variants':variants,'feature_items':features}


def validate_class_choices(creation, class_ref, selected, *, skill_proficiencies=(), prepared=None, granted=None):
    cls=creation['classes'].get(class_ref)
    if cls is None or not isinstance(selected,dict):
        raise ValueError('Invalid class choices')
    context={'skill_proficiencies':skill_proficiencies}
    if prepared is not None: context['prepared']=prepared
    if granted is not None: context['granted']=granted
    context.update({key:value[0] for key,value in selected.items()
                    if isinstance(value,list) and len(value)==1 and isinstance(value[0],str)})
    required={key for key,rule in cls['choices'].items()
              if all(context.get(k)==v for k,v in rule.get('requires',{}).items())}
    if set(selected)!=required:
        raise ValueError('Missing, inactive or unknown class choice')
    return {key:validate_selection(cls['choices'][key],selected[key],context=context) for key in sorted(required)}


def validate_origin_choices(creation, species_ref, background_ref, species_choices, background_choices, feats):
    species=creation['species'].get(species_ref); background=creation['backgrounds'].get(background_ref)
    if species is None or background is None:
        raise ValueError('Unknown origin')
    for entry,chosen in [(species,species_choices),(background,background_choices)]:
        if not isinstance(chosen,dict) or set(chosen)!=set(entry['choices']):
            raise ValueError('Missing or unknown origin choice')
        for key,rule in entry['choices'].items(): validate_selection(rule,chosen[key])
    validate_feat_instances(creation,feats)
    expected=Counter([background['feat']['ref'],*species_choices.get('origin_feat',[])])
    if Counter(instance['ref'] for instance in feats)!=expected:
        raise ValueError('Origin grants do not match selected feats')
    restricted=background['feat'].get('spell_list')
    if restricted and not any(instance['ref']==background['feat']['ref']
                              and instance['choices'].get('spell_list')==[restricted] for instance in feats):
        raise ValueError('Background fixes the Magic Initiate spell list')
    granted=list(species['granted_spells'])
    for key,variants in species.get('spells_by_choice',{}).items():
        granted.extend(variants[species_choices[key][0]])
    return {'background_skills':list(background['skills']), 'background_tools':list(background['tools']),
            'granted_spells':granted,'feats':feats}


def purchase_equipment(creation, equipment, purchases):
    """Purchases in retail units, charged in integer copper; never sell starter gear."""
    if not isinstance(purchases,list): raise ValueError('Invalid purchases')
    inventory=Counter({item['ref']:item['quantity'] for item in equipment['items']})
    remaining=equipment['currency_cp']
    for purchase in purchases:
        if not isinstance(purchase,dict) or set(purchase)!={'ref','units'}:
            raise ValueError('Invalid purchase')
        ref=purchase['ref']; units=purchase['units']
        if not isinstance(ref,str) or type(units) is not int or not 1<=units<=1000000:
            raise ValueError('Invalid purchase identifier or quantity')
        option=creation['purchase_options'].get(ref)
        if option is None: raise ValueError('Unknown or unpriced purchase')
        remaining-=option['cost_cp']*units
        if remaining<0: raise ValueError('Starting equipment budget exceeded')
        inventory[ref]+=option['quantity_per_unit']*units
    return {**equipment,'items':[{'ref':ref,'quantity':quantity} for ref,quantity in sorted(inventory.items())],
            'currency_cp':remaining}
