"""Personnages prêts : choix de création niveau 1 calculés depuis un profil classe / espèce / historique.

Aucun choix n'est inventé : on prend les premières options valides du catalogue épinglé et le tableau standard,
comme la matrice de création des tests. Repris du hub (`rpg_hub/core/pregens.py`), qui pourra appeler ce service.
"""


def known(snapshot, class_ref, species_ref, background_ref):
    """Le profil existe-t-il dans le catalogue ? À vérifier avant `choices`, dont les autres erreurs sont des bugs."""
    creation = snapshot['data']['mechanics']['rules']['creation']
    return (class_ref in creation['classes'] and species_ref in creation['species']
            and background_ref in creation['backgrounds'])


def choices(snapshot, class_ref, species_ref, background_ref):
    """Choix de création complets d'un profil connu (`known`)."""
    rules = snapshot['data']['mechanics']['rules']
    creation = rules['creation']
    entry = creation['classes'][class_ref]
    bg = creation['backgrounds'][background_ref]
    origin = creation['species'][species_ref]
    species_choices = {key: rule['options'][:rule['count']] for key, rule in origin['choices'].items()}
    if 'origin_feat' in species_choices:
        species_choices['origin_feat'] = ['feat/skilled']
    feats = []
    for ref in [bg['feat']['ref'], *species_choices.get('origin_feat', [])]:
        feat = creation['feats'][ref]
        chosen = {key: rule['options'][:rule['count']] for key, rule in feat['choices'].items()}
        if ref == 'feat/magic-initiate' and bg['feat'].get('spell_list'):
            chosen['spell_list'] = [bg['feat']['spell_list']]
        groups = feat.get('spells_by_list', {}).get(chosen.get('spell_list', [None])[0], {})
        feats.append({'ref': ref, 'choices': chosen,
                      'spells': {key: rule['options'][:rule['count']] for key, rule in groups.items()}})
    skills = entry['skills']['options'][:entry['skills']['count']]
    all_skills = set(skills + bg['skills'] + species_choices.get('skill', []) + species_choices.get('keen_senses', []))
    for feat in feats:
        all_skills.update(ref for ref in feat['choices'].get('proficiencies', []) if ref in creation['skills'])
    class_choices = {}
    for key, rule in entry['choices'].items():
        if rule.get('requires'):
            continue
        options = rule['options']
        if rule.get('subset_of') == 'skill_proficiencies':
            options = [ref for ref in options if ref in all_skills]
        if rule.get('exclude_granted'):
            granted = ['common', *creation['languages']['choose']['options'][:2], *entry.get('granted_languages', [])]
            options = [ref for ref in options if ref not in granted]
        class_choices[key] = options[:rule['count']]
    spells = {}
    if 'spellbook' in entry['spells']:
        rule = entry['spells']['spellbook']
        spells['spellbook'] = rule['options'][:rule['count']]
    for key, rule in entry['spells'].items():
        if key == 'always_prepared':
            continue
        count = rule['count']
        for choice, counts in rule.get('count_by_choice', {}).items():
            count = counts[class_choices[choice][0]]
        options = spells['spellbook'] if rule.get('subset_of') == 'spellbook' else rule['options']
        spells[key] = options[:count]
    abilities = dict(zip(rules['abilities'], rules['standard_array']))
    return {
        'class_ref': class_ref, 'species_ref': species_ref, 'background_ref': background_ref,
        'size': origin['sizes'][0],
        'class_skills': skills, 'ability_method': 'standard_array', 'base_abilities': abilities,
        'background_increases': dict(zip(bg['ability_options'][:2], [2, 1])),
        'languages': creation['languages']['choose']['options'][:2],
        'species_choices': species_choices,
        'background_choices': {key: rule['options'][:rule['count']] for key, rule in bg['choices'].items()},
        'class_choices': class_choices, 'feats': feats, 'spells': spells,
        # Équipement de départ plutôt que l'or (YVE-537) : l'option A de la classe et de l'historique, armes et armure.
        'equipment_alternatives': {'class': 'A', 'background': 'A'},
        'equipment_choices': {kind: {key: rule['options'][:rule['count']]
                                     for key, rule in source['equipment']['A'].get('choices', {}).items()}
                              for kind, source in (('class', entry), ('background', bg))},
    }
