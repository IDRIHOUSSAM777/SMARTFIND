import json
from datetime import datetime
from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session
from typing import List, Optional

from data import models
from data import schemas
import auth
from security.redaction import public_objet
from data.database import get_db
from search.search_engine import engine as search_engine
from search.nlp_service import normalize_text

from data.redis_client import redis_client
import logging

router = APIRouter(tags=["Recherche & Consultation"])

@router.get("/search", response_model=List[schemas.ObjetResponse])
def search_global(
    q: Optional[str] = None,
    etage: Optional[str] = None, salle: Optional[str] = None,
    type: Optional[str] = None, marque: Optional[str] = None,
    statut: Optional[str] = None, fonction: Optional[str] = None,
    # Catégorie unifiée : matche `type_objet=X` OU `fonction=X`. Utilisé par
    # la page Catégories pour qu'un click sur "Scanner" remonte les scanners
    # natifs ET les imprimantes multi-fonctions avec capacité scan.
    category: Optional[str] = None,
    distance: bool = False,
    distance_max: Optional[float] = None,
    sort_by: Optional[str] = None,
    save_history: bool = False,
    user_x: Optional[float] = None,
    user_y: Optional[float] = None,
    user_etage: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Optional[models.Utilisateur] = Depends(auth.get_current_user_optional)
):
    try: etage_id = int(etage) if etage and etage.lower() != 'null' else None
    except: etage_id = None
    
    try: salle_id = int(salle) if salle and salle.lower() != 'null' else None
    except: salle_id = None
    
    try: user_etage_id = int(user_etage) if user_etage and user_etage.lower() != 'null' else None
    except: user_etage_id = None
    if current_user and getattr(current_user, "id_utilisateur", None) != 0 and save_history and q and q.strip():
        try:
            query_text = q.strip()
            last_entry = db.query(models.Historique)\
                .filter(
                    models.Historique.id_utilisateur == current_user.id_utilisateur,
                    models.Historique.requete_search == query_text
                )\
                .order_by(models.Historique.date_his.desc())\
                .first()

            should_insert = True
            if last_entry and last_entry.date_his:
                should_insert = (datetime.utcnow() - last_entry.date_his).total_seconds() > 2

            if should_insert:
                hist = models.Historique(requete_search=query_text, id_utilisateur=current_user.id_utilisateur)
                db.add(hist)
                db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"⚠️ Search history error: {e}")

    is_admin = (current_user.email == "admin@smartfind.com" or getattr(current_user, "id_utilisateur", None) == 0) if current_user else False

    cache_key = None
    if redis_client and not save_history:
        # user_etage entre toujours dans la clé : il déclenche le floor_bonus
        # et sert de clé de tri secondaire. user_x/y en revanche ne sont
        # consultés que si la distance est explicitement demandée — sinon on
        # les exclut pour éviter que chaque position utilisateur invalide
        # l'entrée de cache.
        distance_active = distance or (distance_max is not None) or (sort_by == "distance")
        pos_part = f":{user_x}:{user_y}" if distance_active else ""
        # `role` dans la clé : critical, sinon une recherche admin (qui voit
        # les Panne/Signalé) serait resservie aux utilisateurs lambda.
        role_part = "admin" if is_admin else "user"
        params_str = f"search:{role_part}:{q}:{etage}:{salle}:{type}:{marque}:{statut}:{fonction}:{category}:{distance}:{distance_max}:{sort_by}{pos_part}:{user_etage}"
        cache_key = params_str
        try:
            cached_result = redis_client.get(cache_key)
            if cached_result:
                cached = json.loads(cached_result)
                return cached if is_admin else [public_objet(o) for o in cached]
        except Exception as e:
            logger.error(f"⚠️ Redis GET error in search_global: {e}")
            pass

    results = search_engine.search(
        db=db,
        query=q,
        filtre_etage_id=etage_id,
        filtre_salle_id=salle_id,
        filtre_type=type,
        filtre_marque=marque,
        filtre_statut=statut if is_admin else (statut if statut in ["Disponible", "Occupé"] else None),
        filtre_fonction=fonction,
        filtre_category=category,
        sort_by_distance=distance,
        max_distance=distance_max,
        sort_by=sort_by,
        user_x=user_x,
        user_y=user_y,
        user_etage=user_etage_id,
        # Force visibility for users
        allowed_statuses=None if is_admin else ["Disponible", "Occupé"]
    )

    # MAC / IP réservées à l'admin (identité des webhooks IoT et cible des actions).
    if not is_admin:
        results = [public_objet(o) for o in results]

    if redis_client and cache_key:
        try:
            encoded_results = jsonable_encoder(results)
            redis_client.set(cache_key, json.dumps(encoded_results), ex=300)
        except Exception as e:
            logger.error(f"⚠️ Redis SET error in search_global: {e}")
            pass

    return results

@router.get("/search/debug")
def search_debug(
    q: Optional[str] = None,
    etage: Optional[str] = None, salle: Optional[str] = None,
    type: Optional[str] = None, marque: Optional[str] = None,
    statut: Optional[str] = None, fonction: Optional[str] = None,
    distance: bool = False,
    distance_max: Optional[float] = None,
    sort_by: Optional[str] = None,
    user_x: Optional[float] = None,
    user_y: Optional[float] = None,
    user_etage: Optional[str] = None,
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """
    Même logique que /search mais retourne la ventilation du score pour chaque
    résultat (BM25, phrase, palier, étage, distance, total) — utile pour la
    démo du jury et le tuning des pondérations.
    """
    try: etage_id = int(etage) if etage and etage.lower() != 'null' else None
    except: etage_id = None
    try: salle_id = int(salle) if salle and salle.lower() != 'null' else None
    except: salle_id = None
    try: user_etage_id = int(user_etage) if user_etage and user_etage.lower() != 'null' else None
    except: user_etage_id = None

    results = search_engine.search(
        db=db, query=q,
        filtre_etage_id=etage_id, filtre_salle_id=salle_id,
        filtre_type=type, filtre_marque=marque,
        filtre_statut=statut, filtre_fonction=fonction,
        sort_by_distance=distance, max_distance=distance_max, sort_by=sort_by,
        user_x=user_x, user_y=user_y, user_etage=user_etage_id,
        debug=True,
    )

    return {
        "query": q,
        "count": len(results),
        "results": [
            {
                "id_objet": o.id_objet,
                "nom_model": o.nom_model,
                "type_objet": o.type_objet,
                "nom_marque": o.nom_marque,
                "statut": o.statut,
                "etage": o.salle.num_etage if o.salle else None,
                "salle": o.salle.nom_salle if o.salle else None,
                "score_breakdown": getattr(o, "_score_breakdown", None),
            }
            for o in results[:limit]
        ],
    }


@router.get("/search/suggest")
def search_suggest(
    q: str = Query(..., min_length=1),
    limit: int = Query(8, ge=1, le=20),
    db: Session = Depends(get_db),
):
    return {
        "suggestions": search_engine.suggest(
            db=db,
            query=q,
            limit=limit,
        )
    }


@router.get("/search/parse")
def search_parse(
    q: str = Query(""),
    db: Session = Depends(get_db),
):
    """
    Passe la query à travers le pipeline NLP et renvoie les filtres
    détectés (type, marque, fonction, statut, étage, salle) SANS exécuter
    la recherche. Utilisé par le frontend pour pré-remplir les chips de
    filtres au fur et à mesure que l'utilisateur tape — il voit ce que
    le moteur a compris.

    Réponse :
        {
          "type_objet":   "Imprimante" | None,
          "nom_marque":   "HP" | None,
          "fonction":     "Couleur" | None,
          "statut":       "Disponible" | "Panne" | None,
          "num_etage":    1 | None,
          "salle_text":   "Salle d'Accueil" | None,
          "salle_id":     12 | None,     // résolu en id quand possible
          "raw":          "Imprimante étage 1"
        }

    Tout est nullable. Le frontend doit lire chaque champ et auto-remplir
    le contrôle UI correspondant uniquement si non-null.
    """
    raw = (q or "").strip()
    if not raw:
        return {
            "type_objet": None, "nom_marque": None, "fonction": None,
            "statut": None, "num_etage": None,
            "salle_text": None, "salle_id": None, "raw": "",
        }

    parser = search_engine.nlp
    tokens = parser.extract_tokens(raw)
    avail_types = parser.load_available_types(db)
    avail_marques = parser.load_available_marques(db)
    avail_fonctions = parser.load_available_fonctions(db)
    avail_salles = parser.load_available_salles(db)
    vocabulary = parser.load_domain_vocabulary(db)

    filters, cleaned_terms = parser.extract_filters(
        raw, tokens, avail_types, avail_marques, avail_fonctions, avail_salles
    )

    # Si extract_filters n'a pas trouvé de type_objet (parce que la query
    # contient des fautes lourdes type « imprmnt »), on rejoue la pipeline
    # complète autocorrect + expansion + intent comme dans engine.search.
    # Sans ce fallback, le frontend ne pourrait pas pré-remplir le chip
    # « Type : Imprimante » sur les saisies typo-agressives.
    if not filters.get("type_objet"):
        corrected_terms, _ = parser.autocorrect_terms(cleaned_terms, vocabulary)
        expanded_terms = parser.expand_terms(corrected_terms)
        inferred = parser.infer_type_from_terms(
            expanded_terms or tokens, avail_types, normalize_text(raw),
        )
        if inferred:
            filters["type_objet"] = inferred

    # Résolution salle_text → id_salle pour que le frontend puisse pré-sélectionner
    # l'option du <select> directement par son id (les options du filtre Salle
    # sont indexées par id_salle dans le UI).
    salle_text = filters.get("salle_text")
    salle_id = None
    if salle_text:
        s = (
            db.query(models.Salle)
            .filter(models.Salle.nom_salle == salle_text)
            .first()
        )
        if s:
            salle_id = s.id_salle

    return {
        "type_objet": filters.get("type_objet"),
        "nom_marque": filters.get("nom_marque"),
        "fonction": filters.get("fonction"),
        "statut": filters.get("statut"),
        "num_etage": filters.get("num_etage"),
        "salle_text": salle_text,
        "salle_id": salle_id,
        "raw": raw,
    }


@router.get("/search/filters")
def get_search_filters(
    active_only: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: Optional[models.Utilisateur] = Depends(auth.get_current_user_optional)
):
    # 1) Types persistants (Vocabulaire)
    types = [
        row[0]
        for row in db.query(models.VocabType.nom).filter(models.VocabType.nom.isnot(None)).order_by(models.VocabType.nom.asc()).all()
        if row[0]
    ]

    # 2) Marques persistantes (Vocabulaire)
    marques = [
        row[0]
        for row in db.query(models.VocabMarque.nom).filter(models.VocabMarque.nom.isnot(None)).order_by(models.VocabMarque.nom.asc()).all()
        if row[0]
    ]

    # 3) Statuts (Liste fixe)
    statuts_raw = ["Disponible", "Occupé", "Quarantaine", "Panne"]
    is_admin = current_user and (current_user.email == "admin@smartfind.com" or getattr(current_user, "id_utilisateur", None) == 0)
    
    if not is_admin:
        allowed = ["Disponible", "Occupé"]
        statuts = [s for s in statuts_raw if s in allowed]
    else:
        statuts = statuts_raw

    # 4) Fonctionnalités persistantes
    fonctionnalites = [
        row[0]
        for row in db.query(models.Fonctionnalite.nom).filter(models.Fonctionnalite.nom.isnot(None)).order_by(models.Fonctionnalite.nom.asc()).all()
        if row[0]
    ]

    # 5) Escaliers & Salles (Persistants)
    # Même si 'active_only' est demandé, on privilégie la persistance demandée par l'utilisateur
    # ("le backend ne vérifiera plus la BDD à chaque fois pour voir s'ils existent").
    etages = [
        row[0]
        for row in db.query(models.Etage.num_etage).distinct().order_by(models.Etage.num_etage.asc()).all()
        if row[0] is not None
    ]

    salles_query = db.query(models.Salle).order_by(models.Salle.num_etage.asc(), models.Salle.nom_salle.asc()).all()

    return {
        "types": types,
        "marques": marques,
        "statuts": statuts,
        "fonctionnalites": fonctionnalites,
        "etages": etages,
        "salles": [
            {
                "id_salle": s.id_salle,
                "nom_salle": s.nom_salle,
                "num_etage": s.num_etage,
                "coord_x": s.coord_x,
                "coord_y": s.coord_y,
                "largeur": getattr(s, 'largeur', 20),
                "longueur": getattr(s, 'longueur', 20),
            }
            for s in salles_query
        ],
    }
