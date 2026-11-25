"""Convert narrative suggestions into the existing editable wizard."""
from rpg_characters.core.creation import CreationGuide
from .frontend_forms import creation_form, submitted_choices

def prepare_form(catalog, profile, operation, campaign):
    """Assign legal standard-array scores; validate before offering the existing wizard."""
    guide=CreationGuide(catalog,catalog['lang'])
    options=guide.options()
    form={'operation_id':[operation],'campaign_ref':[campaign],'name':[profile.name],
          'description':[profile.description]}
    form.update({'base_abilities.'+ability:[str(score)] for ability,score in
                 zip(profile.ability_priorities,sorted(options['standard_array'],reverse=True))})
    # Prefer background boosts for the two highest-ranked allowed abilities.
    allowed=options['creation']['backgrounds'][profile.background_ref]['ability_options']
    boosts=[ability for ability in profile.ability_priorities if ability in allowed]
    form.update({'background_increases.'+ability:[str(2 if index==0 else 1 if index==1 else 0)]
                 for index,ability in enumerate(boosts)})
    defaults,fields=creation_form(options,profile.class_ref,profile.species_ref,profile.background_ref,form=form)
    for field in fields:
        selected=field['selected']
        form[field['name']]=list(selected) if field['kind']=='multiple' else [str(selected)]
    form.update({key:[getattr(profile,key)] for key in ('class_ref','species_ref','background_ref')})
    choices=submitted_choices(defaults,fields,form)
    guide.finalize(choices)
    return defaults,fields,form
