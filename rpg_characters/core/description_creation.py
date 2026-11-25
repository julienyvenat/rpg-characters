"""Text suggestions from GM Agents; mechanics and persistence stay in Characters."""
import json
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .access import DependencyUnavailable
from .character import ABILITIES
from ..config import trusted_origin

class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str = Field(min_length=1,max_length=200)
    description: str = Field(min_length=1,max_length=4000)
    class_ref: str = Field(max_length=128)
    species_ref: str = Field(max_length=128)
    background_ref: str = Field(max_length=128)
    ability_priorities: list[Literal['strength','dexterity','constitution','intelligence','wisdom','charisma']] = Field(min_length=6,max_length=6)
    explanation: str = Field(max_length=1200)
    limitations: str = Field(max_length=1200)

    @model_validator(mode='after')
    def abilities(self):
        if set(self.ability_priorities)!=set(ABILITIES): raise ValueError('Invalid priorities')
        return self

class DescriptionClient:
    def __init__(self, settings, tokens, transport=None):
        self.origin=trusted_origin(settings.gm_agents_origin,settings.development)
        self.tokens,self.transport=tokens,transport

    def propose(self, owner, description, lang, operation, options, request_id):
        if self.tokens is None: raise DependencyUnavailable()
        try:
            token=self.tokens.token('rpg-gm-agents',('gm-agents:run',),min_validity=110)
            catalog=options['creation']
            payload={'owner_sub':owner,'description':description,'lang':lang,'operation_id':operation,
                     'catalogue_sha256':options['provenance']['sha256']}
            for group in ('classes','species','backgrounds'):
                payload[group]=[{'ref':ref,'label':options['labels'].get(ref) or ref.split('/')[-1]}
                                for ref in catalog[group]]
            raw=json.dumps(payload,ensure_ascii=False).encode()
            if len(raw)>49152: raise ValueError()
            deadline=monotonic()+115
            with httpx.Client(timeout=115,transport=self.transport,trust_env=False,follow_redirects=False) as client:
                with client.stream('POST',self.origin+'/api/v1/character-proposals',content=raw,
                    headers={'Content-Type':'application/json','Authorization':'Bearer '+token,
                             'X-Request-ID':request_id,'Accept-Encoding':'identity'}) as response:
                    if response.status_code==429: raise ProposalBusy()
                    response.raise_for_status()
                    if response.headers.get('content-type','').split(';')[0]!='application/json' or response.headers.get('content-encoding','identity')!='identity': raise ValueError()
                    data=bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data)>32768 or monotonic()>deadline: raise ValueError()
            profile=Profile.model_validate_json(data)
            for field,group in [('class_ref','classes'),('species_ref','species'),('background_ref','backgrounds')]:
                if getattr(profile,field) not in catalog[group]: raise ValueError()
            return profile
        except ProposalBusy: raise
        except Exception: raise DependencyUnavailable() from None

class ProposalBusy(DependencyUnavailable):
    pass

