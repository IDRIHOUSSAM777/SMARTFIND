import json
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
import auth

from data import models
from data import schemas
from data.database import get_db

import redis
try:
    redis_client = redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
    redis_client.ping()
except Exception as e:
    redis_client = None

router = APIRouter(tags=["Données Publiques (Catégories & Salles)"])

@router.get("/categories", response_model=List[schemas.CategoryResponse])
def get_categories(
    db: Session = Depends(get_db),
    current_user: Optional[models.Utilisateur] = Depends(auth.get_current_user_optional)
):
    """
    Catégories strictes = vocab_types uniquement.

    Un objet appartient à une catégorie SI ET SEULEMENT SI son `type_objet`
    correspond. Une imprimante multifonction avec capacité scan n'apparaît
    PAS dans la catégorie « Scanner » — seuls les scanners natifs y sont
    listés.

    Filtrage de visibilité : utilisateurs voient uniquement Disponible /
    Occupé, admin voit tout.

    Source de la taxonomie : table persistante `vocab_types`. Une fois
    entrée, une catégorie reste affichée même si tous les objets
    correspondants sont supprimés (count = 0).
    """
    is_admin = (current_user and (current_user.email == "admin@smartfind.com" or getattr(current_user, "id_utilisateur", None) == 0))
    # Bump : v3 — nouvelle logique stricte par type. Les anciennes entrées v2
    # (qui comptaient aussi les fonctionnalités) ne doivent pas être réutilisées.
    cache_key = "categories_list_admin_v3" if is_admin else "categories_list_user_v3"
    if redis_client:
        try:
            cached_result = redis_client.get(cache_key)
            if cached_result:
                return json.loads(cached_result)
        except Exception:
            pass

    type_names = {row[0] for row in db.query(models.VocabType.nom).all() if row[0]}

    if not type_names:
        return []

    # Comptage strict : un objet est compté dans la catégorie de son type_objet,
    # rien d'autre. Les fonctionnalités déclarées ne participent pas au comptage.
    base = db.query(models.Objet.type_objet)
    if not is_admin:
        base = base.filter(models.Objet.statut.in_(["Disponible", "Occupé"]))

    counts = {name: 0 for name in type_names}
    for (type_objet,) in base.all():
        if type_objet and type_objet in type_names:
            counts[type_objet] += 1

    final_results = [
        {"nom": name, "count": counts.get(name, 0), "kinds": ["type"]}
        for name in type_names
    ]

    # 4) Tri : non-vides d'abord (par count desc), puis vides à la fin (alphabétique).
    final_results.sort(key=lambda x: (x["count"] == 0, -x["count"], x["nom"].lower()))

    if redis_client:
        try:
            # TTL court pour que les changements de statuts (Panne/Disponible) se voient.
            redis_client.set(cache_key, json.dumps(final_results), ex=120)
        except Exception:
            pass

    return final_results

@router.get("/salles")
def get_all_salles(db: Session = Depends(get_db)):
    return db.query(models.Salle).all()
