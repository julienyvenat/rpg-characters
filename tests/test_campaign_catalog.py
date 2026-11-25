import httpx
import pytest
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway


def gateway():
    calls=[]
    class Tokens:
        def token(self,audience,scopes):
            assert audience=='rpg-hub' and scopes==('hub:read',)
            return 'read-service-token'
    actor={'sub':'user/alice','token_use':'user','campaigns':{'campaign/own':'player','campaign/foreign':'player'}}
    active={'campaign/own':'player','campaign/foreign':None}
    def upstream(request):
        calls.append(request)
        assert request.url.path=='/api/v1/campaigns/own'
        assert request.headers['authorization']=='Bearer read-service-token'
        assert request.url.params['lang']=='fr'
        return httpx.Response(200,json={'id':'campaign/own','edition_id':'dnd5e-srd-5.2.1','name':'Mon aventure','universe_ref':'codex:universe/test','private':'SECRET'})
    access=AccessGateway(Settings(),tokens=Tokens(),transport=httpx.MockTransport(upstream))
    checks=[]
    def check(principal,ref,rid):
        checks.append((principal['sub'],ref))
        return active[ref]
    access.check=check
    return access,actor,active,calls,checks,upstream


def test_current_user_campaigns_only_and_minimal_projection():
    access,actor,_,calls,checks,_=gateway()
    assert access.campaign_choices(actor,'review')==[{'ref':'campaign/own','name':'Mon aventure','universe_ref':'codex:universe/test'}]
    assert len(calls)==1
    assert checks==[('user/alice','campaign/own'),('user/alice','campaign/own'),('user/alice','campaign/foreign')]


def test_revocation_during_campaign_read_discards_choice():
    access,actor,active,_,_,upstream=gateway()
    def changed(request):
        result=upstream(request)
        active['campaign/own']=None
        return result
    access.transport=httpx.MockTransport(changed)
    assert access.campaign_choices(actor,'review')==[]


def test_machine_cannot_browse_user_campaign_choices():
    access,actor,_,calls,checks,_=gateway()
    actor.update(token_use='service',sub='service/characters')
    with pytest.raises(PermissionError):access.campaign_choices(actor,'review')
    assert calls==[] and checks==[]
