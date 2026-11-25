from sqlmodel import Session, select
from rpg_characters.core.character import Character
from test_frontend import Forms, login, post
from test_api_characters import api
from test_skeleton import identity


def wizard(response):
    return next(f for f in Forms(response.text).forms
                if f['action'].startswith('/characters/new') and f['method']=='post')


def test_origin_change_preserves_name_campaign_and_does_not_create(api):
    client,token,store,access,snapshot=api
    campaign='campaign/test'
    access.roles[('user/alice',campaign)]='player'
    login(client,token,campaigns={campaign:'player'})
    form=wizard(client.get('/characters/new?lang=fr'))
    form['values'].update(name=['Alix des bois'],campaign_ref=[campaign],class_ref=['class/cleric'])
    response=post(client,form['action'],form['values']|{'action':['refresh']})
    assert response.status_code==200,response.text
    refreshed=wizard(response)
    assert refreshed['values']['name']==['Alix des bois']
    assert refreshed['values']['campaign_ref']==[campaign]
    assert refreshed['values']['class_ref']==['class/cleric']
    assert refreshed['values']['operation_id']==form['values']['operation_id']
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()


def test_revoked_campaign_stays_selected_in_real_formdata_until_explicit_choice(api):
    import pytest
    sync_playwright = pytest.importorskip('playwright.sync_api').sync_playwright
    client,token,store,access,snapshot=api
    campaign='campaign/test'
    access.roles[('user/alice',campaign)]='player'
    login(client,token,campaigns={campaign:'player'})
    form=wizard(client.get('/characters/new?lang=fr'))
    form['values'].update(name=['Alix'],campaign_ref=[campaign])
    access.roles.clear()
    response=post(client,form['action'],form['values']|{'action':['refresh']})
    assert response.status_code==200,response.text
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            page=browser.new_page()
            page.set_content(response.text)
            values=page.evaluate("Object.fromEntries(new FormData(document.querySelector('form[action^=\"/characters/new\"]')))")
            assert values['campaign_ref']==campaign
        finally: browser.close()
    form=wizard(response)
    rejected=post(client,form['action'],form['values']|{'action':['create']})
    assert rejected.status_code==200,rejected.text
    assert 'Choisissez une campagne disponible' in rejected.text
    assert wizard(rejected)['values']['name']==['Alix']
    assert wizard(rejected)['values']['campaign_ref']==[campaign]
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()
    private=wizard(rejected)
    created=post(client,private['action'],private['values']|{'action':['create'],'campaign_ref':['']})
    assert created.status_code==303,created.text
    with Session(store.engine) as db:
        rows=db.exec(select(Character)).all()
        assert len(rows)==1 and rows[0].campaign_ref is None


def test_refresh_and_roll_preserve_form_without_creating_character(api):
    client,token,store,access,snapshot=api
    login(client,token)
    response=client.get('/characters/new?lang=fr')
    assert response.status_code==200
    assert 'name="universe"' not in response.text
    form=next(f for f in Forms(response.text).forms if f['action'].startswith('/characters/new') and f['method']=='post')
    form['values']['name']=['Alix']
    response=post(client,form['action'],form['values']|{'action':['refresh']})
    assert response.status_code==200 and 'value="Alix"' in response.text
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()
    form=next(f for f in Forms(response.text).forms if f['action'].startswith('/characters/new') and f['method']=='post')
    response=post(client,form['action'],form['values']|{'action':['roll']})
    assert response.status_code==200 and 'Résultats' in response.text
    form=next(f for f in Forms(response.text).forms if f['action'].startswith('/characters/new') and f['method']=='post')
    assert form['values']['roll_id'][0]
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()
    created=post(client,form['action'],form['values']|{'action':['create']})
    assert created.status_code==303,created.text
    with Session(store.engine) as db:
        rows=db.exec(select(Character)).all();assert len(rows)==1 and rows[0].name=='Alix'
