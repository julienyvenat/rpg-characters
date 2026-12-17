"""REST du carnet du joueur (CDC Carnet du joueur, lot 0) : carnet privé, carnet de groupe, partage, recherche,
brouillon, documents du MJ et entrées automatiques du MJ IA. Contrat détaillé : docs/notebook.md."""
from typing import Literal
from uuid import UUID

from fastapi import Depends, Query, Request

from rpg_characters.api.party_inventory import CAMPAIGN
from rpg_characters.core.auth import read_principal
from rpg_characters.core.notebook import AutomaticEntry, Draft, EntryChange, Kind, NewEntry, Notebook

ENTRY = 'notebook-entry/'


def register_notebook(app, repository, *, mutation):
    notebook = Notebook(repository.engine, app.state.experience)
    app.state.notebook = notebook

    def character(ident):
        return 'character/' + str(ident)

    @app.get('/api/v1/characters/{ident}/notebook',
             description='Carnet du joueur (CJ-1, CJ-6, CJ-10) : ses entrées et celles qu’un autre joueur lui a '
                         'partagées. Joueur propriétaire seulement : MJ, MJ IA et autres joueurs reçoivent 404. '
                         'q : mots cherchés (sans casse ni accents) ; kind : filtre par type.')
    def personal(request: Request, ident: UUID, q: str | None = Query(None, max_length=200), kind: Kind | None = None,
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return notebook.personal(principal, character(ident), request.state.request_id, q=q, kind=kind,
                                 limit=limit, offset=offset)

    @app.post('/api/v1/characters/{ident}/notebook', status_code=201,
              description='Joueur : écrire une entrée dans son carnet (privée par défaut, ou partagée avec le groupe '
                          'ou un joueur). MJ humain ou MJ IA : remettre un document (kind=document, privé) ; la '
                          'réponse ne contient que le reçu, le MJ ne relit pas le carnet.')
    def create(request: Request, ident: UUID, body: NewEntry, lang: Literal['en', 'fr'] = 'en',
               principal=Depends(mutation)):
        return notebook.create(principal, character(ident), body, request.state.request_id)

    @app.post('/api/v1/characters/{ident}/notebook/automatic',
              description='MJ IA (service/gm-agents, characters:state) : entrée automatique (PNJ, lieu, quête, objet) '
                          'limitée à ce que le personnage sait, idempotente par référence codex et par personnage.')
    def automatic(request: Request, ident: UUID, body: AutomaticEntry, lang: Literal['en', 'fr'] = 'en',
                  principal=Depends(mutation)):
        return notebook.automatic(principal, character(ident), body, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/notebook/drafts',
             description='Brouillons enregistrés du joueur propriétaire : la note en cours (entry_id null) et les '
                         'modifications en cours.')
    def drafts(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return notebook.drafts(principal, character(ident), request.state.request_id)

    @app.put('/api/v1/characters/{ident}/notebook/drafts',
             description='Enregistrer le brouillon d’une note en cours (sans entry_id) ou d’une modification ; '
                         'effacé quand la note est enregistrée avec from_draft=true.')
    def save_draft(request: Request, ident: UUID, body: Draft, lang: Literal['en', 'fr'] = 'en',
                   principal=Depends(mutation)):
        return notebook.save_draft(principal, character(ident), body, request.state.request_id)

    @app.delete('/api/v1/characters/{ident}/notebook/drafts',
                description='Abandonner un brouillon (entry_id absent : la nouvelle note en cours).')
    def discard_draft(request: Request, ident: UUID,
                      entry_id: str | None = Query(None, pattern=r'^notebook-entry/[0-9a-f-]{36}$'),
                      lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        return notebook.discard_draft(principal, character(ident), entry_id, request.state.request_id)

    @app.get('/api/v1/campaigns/{campaign}/notebook',
             description='Carnet de groupe (CJ-7, CJ-12) : entrées partagées avec le groupe, lisibles des joueurs, '
                         'du MJ et du MJ IA de la campagne ; jamais une entrée privée.')
    def group(request: Request, campaign: str = CAMPAIGN, q: str | None = Query(None, max_length=200),
              kind: Kind | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
              lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return notebook.group(principal, 'campaign/' + campaign, request.state.request_id, q=q, kind=kind,
                              limit=limit, offset=offset)

    @app.get('/api/v1/notebook/{entry}', description='Lire une entrée : son joueur, le groupe si elle est partagée '
                                                     'avec lui, le joueur avec qui elle est partagée ; sinon 404.')
    def read(request: Request, entry: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return notebook.entry(principal, ENTRY + str(entry), request.state.request_id)

    @app.patch('/api/v1/notebook/{entry}',
               description='Joueur propriétaire : modifier une note, ou partager (visibility group/player avec '
                           'shared_with) ou reprendre (private) une entrée. Un document du MJ ou une entrée '
                           'automatique se partage mais ne se réécrit pas.')
    def change(request: Request, entry: UUID, body: EntryChange, lang: Literal['en', 'fr'] = 'en',
               principal=Depends(mutation)):
        return notebook.change(principal, ENTRY + str(entry), body, request.state.request_id)

    @app.delete('/api/v1/notebook/{entry}', description='Joueur propriétaire : supprimer une entrée de son carnet.')
    def delete(request: Request, entry: UUID, expected_version: int = Query(ge=1), lang: Literal['en', 'fr'] = 'en',
               principal=Depends(mutation)):
        return notebook.delete(principal, ENTRY + str(entry), expected_version, request.state.request_id)
