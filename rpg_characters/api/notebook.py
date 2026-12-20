"""REST du carnet du joueur (CDC Carnet du joueur, lot 0) : carnet privé, carnet de groupe, partage, recherche,
brouillon, documents du MJ et entrées automatiques du MJ IA. Contrat détaillé : docs/notebook.md."""
import re
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request, Response

from rpg_characters.api import pdf_export
from rpg_characters.api.party_inventory import CAMPAIGN
from rpg_characters.core.auth import read_principal
from rpg_characters.core.notebook import MAP, AutomaticEntry, Draft, EntryChange, Kind, NewEntry, Notebook
from rpg_characters.core.observability import bind
from rpg_characters.core.pdf.document import theme
from rpg_characters.core.pdf.notebook import render_notebook
from rpg_characters.core.pdf.style import universe_style

ENTRY = 'notebook-entry/'
ACTING = re.compile(r'user/[A-Za-z0-9_-]{1,64}')


def relayed(request: Request, principal: dict) -> dict:
    """La table relaie l'humain connecté à son écran (en-tête X-Acting-Sub) : il agit avec ses propres droits, son
    rôle lu au hub. Réservé au service table muni de characters:state ; tout autre appelant qui l'envoie : 403."""
    acting = request.headers.get('X-Acting-Sub')
    if acting is None:
        if 'relayed_by' in principal:  # marqueur réservé au relais, jamais accepté d'un jeton
            raise HTTPException(403)
        return principal
    if (principal.get('token_use') != 'service' or principal.get('sub') != 'service/table'
            or 'characters:state' not in principal.get('scope', []) or not ACTING.fullmatch(acting)):
        raise HTTPException(403)
    bind(user_id=acting)  # le journal de l'action porte l'humain relayé
    return {'sub': acting, 'token_use': 'user', 'scope': ['characters:read', 'characters:write'],
            'relayed_by': principal['sub']}


def register_notebook(app, repository, *, mutation):
    notebook = Notebook(repository.engine, app.state.experience)
    app.state.notebook = notebook

    def reader(request: Request, principal=Depends(read_principal)):
        return relayed(request, principal)

    def writer(request: Request, principal=Depends(mutation)):
        return relayed(request, principal)

    def character(ident):
        return 'character/' + str(ident)

    @app.get('/api/v1/characters/{ident}/notebook',
             description='Carnet du joueur (CJ-1, CJ-6, CJ-10) : ses entrées et celles qu’un autre joueur lui a '
                         'partagées. Joueur propriétaire seulement : MJ, MJ IA et autres joueurs reçoivent 404. '
                         'q : mots cherchés (sans casse ni accents) ; kind : filtre par type ; map : épingles '
                         'd’une carte (codex:map/<slug>).')
    def personal(request: Request, ident: UUID, q: str | None = Query(None, max_length=200), kind: Kind | None = None,
                 pin_map: str | None = Query(None, alias='map', pattern=MAP, max_length=200), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 lang: Literal['en', 'fr'] = 'en', principal=Depends(reader)):
        return notebook.personal(principal, character(ident), request.state.request_id, q=q, kind=kind,
                                 pin_map=pin_map, limit=limit, offset=offset)

    @app.get('/api/v1/characters/{ident}/notebook/pdf',
             description='CDC Exports PDF, lot 1 (PDF-3, PDF-4) : le carnet du joueur en PDF, construit en mémoire et '
                         'jamais conservé. Joueur propriétaire seulement (403 sinon) : une note privée n’apparaît que '
                         'dans son propre export. ink : normal ou light (encre légère).')
    def pdf(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
            ink: Literal['normal', 'light'] = 'normal', principal=Depends(reader)):
        book = notebook.export(principal, character(ident), request.state.request_id)
        model = pdf_export.notebook_model(book, lang=lang)
        content = render_notebook(model, theme(universe_style(None), ink))
        return Response(content, media_type='application/pdf', headers={
            'Content-Disposition': 'attachment; filename="' + pdf_export.filename(book['character_name'], lang, ink,
                                                                                   'notebook') + '"',
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.post('/api/v1/characters/{ident}/notebook', status_code=201,
              description='Joueur : écrire une entrée dans son carnet (privée par défaut, ou partagée avec le groupe '
                          'ou un joueur). MJ humain ou MJ IA : remettre un document (kind=document, privé) ; la '
                          'réponse ne contient que le reçu, le MJ ne relit pas le carnet.')
    def create(request: Request, ident: UUID, body: NewEntry, lang: Literal['en', 'fr'] = 'en',
               principal=Depends(writer)):
        return notebook.create(principal, character(ident), body, request.state.request_id)

    @app.post('/api/v1/characters/{ident}/notebook/automatic',
              description='MJ IA (service/gm-agents, characters:state) : entrée automatique (PNJ, lieu, quête, objet) '
                          'limitée à ce que le personnage sait, idempotente par référence codex et par personnage.')
    def automatic(request: Request, ident: UUID, body: AutomaticEntry, lang: Literal['en', 'fr'] = 'en',
                  principal=Depends(writer)):
        return notebook.automatic(principal, character(ident), body, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/notebook/drafts',
             description='Brouillons enregistrés du joueur propriétaire : la note en cours (entry_id null) et les '
                         'modifications en cours.')
    def drafts(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(reader)):
        return notebook.drafts(principal, character(ident), request.state.request_id)

    @app.put('/api/v1/characters/{ident}/notebook/drafts',
             description='Enregistrer le brouillon d’une note en cours (sans entry_id) ou d’une modification ; '
                         'effacé quand la note est enregistrée avec from_draft=true.')
    def save_draft(request: Request, ident: UUID, body: Draft, lang: Literal['en', 'fr'] = 'en',
                   principal=Depends(writer)):
        return notebook.save_draft(principal, character(ident), body, request.state.request_id)

    @app.delete('/api/v1/characters/{ident}/notebook/drafts',
                description='Abandonner un brouillon (entry_id absent : la nouvelle note en cours).')
    def discard_draft(request: Request, ident: UUID,
                      entry_id: str | None = Query(None, pattern=r'^notebook-entry/[0-9a-f-]{36}$'),
                      lang: Literal['en', 'fr'] = 'en', principal=Depends(writer)):
        return notebook.discard_draft(principal, character(ident), entry_id, request.state.request_id)

    @app.get('/api/v1/campaigns/{campaign}/notebook',
             description='Carnet de groupe (CJ-7, CJ-12) : entrées partagées avec le groupe, lisibles des joueurs, '
                         'du MJ et du MJ IA de la campagne ; jamais une entrée privée. q, kind, map comme le carnet.')
    def group(request: Request, campaign: str = CAMPAIGN, q: str | None = Query(None, max_length=200),
              kind: Kind | None = None, pin_map: str | None = Query(None, alias='map', pattern=MAP, max_length=200),
              limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
              lang: Literal['en', 'fr'] = 'en', principal=Depends(reader)):
        return notebook.group(principal, 'campaign/' + campaign, request.state.request_id, q=q, kind=kind,
                              pin_map=pin_map, limit=limit, offset=offset)

    @app.get('/api/v1/notebook/{entry}', description='Lire une entrée : son joueur, le groupe si elle est partagée '
                                                     'avec lui, le joueur avec qui elle est partagée ; sinon 404.')
    def read(request: Request, entry: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(reader)):
        return notebook.entry(principal, ENTRY + str(entry), request.state.request_id)

    @app.patch('/api/v1/notebook/{entry}',
               description='Joueur propriétaire : modifier une note, ou partager (visibility group/player avec '
                           'shared_with) ou reprendre (private) une entrée. Un document du MJ ou une entrée '
                           'automatique se partage mais ne se réécrit pas.')
    def change(request: Request, entry: UUID, body: EntryChange, lang: Literal['en', 'fr'] = 'en',
               principal=Depends(writer)):
        return notebook.change(principal, ENTRY + str(entry), body, request.state.request_id)

    @app.delete('/api/v1/notebook/{entry}', description='Joueur propriétaire : supprimer une entrée de son carnet.')
    def delete(request: Request, entry: UUID, expected_version: int = Query(ge=1), lang: Literal['en', 'fr'] = 'en',
               principal=Depends(writer)):
        return notebook.delete(principal, ENTRY + str(entry), expected_version, request.state.request_id)
