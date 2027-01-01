"""Automatic navigation retains private state/PKCE and only local UI destinations."""
from time import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
import httpx
import pytest
from fastapi import HTTPException
from rpg_characters.core.sso import SSOClient, SSOSettings, destination

SERVICE='characters'
DEFAULT='/characters'


def test_resume_target_is_bound_to_pending_state_and_consumed_with_callback(tmp_path):
    identity=SimpleNamespace(verify=lambda token:{'sub':'user/alice','token_use':'user','exp':time()+900})
    def exchange(request):
        assert request.url.path=='/oauth/token'
        return httpx.Response(200,json={'access_token':'opaque-server-side-token','token_type':'Bearer'})
    store=SSOClient(SSOSettings(SERVICE,tmp_path),identity,transport=httpx.MockTransport(exchange))
    target=DEFAULT+'?lang=fr'
    pending,url=store.begin(target)
    state=parse_qs(urlsplit(url).query)['state'][0]
    with store.db() as db:
        # Existing 4-column pending schema is unchanged for rolling rollback.
        assert len(db.execute('PRAGMA table_info(pending)').fetchall())==4
        assert db.execute('SELECT destination FROM pending_destinations').fetchone()[0]==target
    with pytest.raises(HTTPException):store.callback('foreign-browser',state,'C'*43,'rid',with_destination=True)
    cookie,actual=store.callback(pending,state,'C'*43,'rid',with_destination=True)
    assert actual==target and cookie!=pending and 'token' not in cookie
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM pending').fetchone()[0]==0
        assert db.execute('SELECT COUNT(*) FROM pending_destinations').fetchone()[0]==0
    with pytest.raises(HTTPException):store.callback(pending,state,'C'*43,'rid')


def test_plain_default_and_invalid_targets(tmp_path):
    assert destination(DEFAULT,SERVICE)==DEFAULT
    assert destination('/',SERVICE)==DEFAULT
    target='/characters/0171ffdb-ecbf-46e4-b0e8-9f2ef981e1fd?lang=fr&portrait_offset=12'
    assert destination(target,SERVICE)==target
    seat='/games/00000000-0000-4000-8000-000000000042/seat'
    target='/characters/describe?campaign_ref=campaign%2Fc&edition_id=dnd5e-srd-5.2.1&return_to='+seat.replace('/','%2F')
    assert destination(target,SERVICE)==target
    for seat_target in ['https://evil.example'+seat,'//evil.example'+seat,seat+'?x=1','/games/42/seat','']:
        with pytest.raises(HTTPException):destination('/characters/describe?'+urlencode({'return_to':seat_target}),SERVICE)
    with pytest.raises(HTTPException):destination('/studio?'+urlencode({'return_to':seat}),'codex')
    for target in ['https://evil.example/path','//evil.example/path','/auth/login','/api/v1/me',DEFAULT+'#fragment',DEFAULT+'?next=https://evil.example',DEFAULT+'?lang=fr&lang=en',DEFAULT+'%2fmore','/\\evil.example']:
        with pytest.raises(HTTPException):destination(target,SERVICE)


def test_expired_target_cleanup_and_old_pending_compatibility(tmp_path):
    identity=SimpleNamespace(verify=lambda token:{'sub':'user/alice','token_use':'user','exp':time()+900})
    store=SSOClient(SSOSettings(SERVICE,tmp_path),identity)
    pending,url=store.begin(DEFAULT+'?lang=fr')
    with store.db() as db:db.execute('UPDATE pending SET expires=?',(time()-1,))
    store.begin(DEFAULT)
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM pending_destinations').fetchone()[0]==1
