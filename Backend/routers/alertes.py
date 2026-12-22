from fastapi import APIRouter, Depends, HTTPException, Body, Query
from sqlalchemy.orm import Session
from typing import List, Optional

from data import models
from data import schemas
import auth
from data.database import get_db
from data.alert_service import raise_or_rearm_alert

router = APIRouter(tags=["Gestion des Alertes (Admin)"])


@router.get("/admin/alertes/unread_count")
def get_unread_alertes_count(
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Nombre d'alertes non-lues (non résolues et non vues par l'admin)."""
    count = db.query(models.Alerte).filter(
        models.Alerte.est_resolu == False,
        models.Alerte.vu == False,
    ).count()
    return {"count": count}


@router.post("/admin/alertes/mark_all_read")
def mark_all_alertes_read(
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Marque toutes les alertes non résolues comme lues par l'admin."""
    updated = db.query(models.Alerte).filter(
        models.Alerte.est_resolu == False,
        models.Alerte.vu == False,
    ).update({models.Alerte.vu: True}, synchronize_session=False)
    db.commit()
    return {"updated": updated}


@router.get("/admin/alertes", response_model=List[schemas.AlerteResponse])
def get_alertes(
    status: Optional[str] = Query(None, description="« active », « resolved » ou None (= toutes, défaut)"),
    resolved: Optional[bool] = Query(None, description="Filtre legacy par est_resolu — laissé pour rétro-compat"),
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """
    Renvoie les alertes — par défaut toutes (actives + résolues), pour
    permettre l'historique côté UI. Filtrable par `?status=active|resolved`.
    Le paramètre legacy `resolved=true|false` reste accepté.
    """
    q = db.query(models.Alerte)
    if status in ("active", "resolved"):
        q = q.filter(models.Alerte.status == status)
    elif resolved is not None:
        q = q.filter(models.Alerte.est_resolu == resolved)
    # Trie : actives d'abord (par date desc), puis résolues (par date desc)
    alertes = q.order_by(models.Alerte.est_resolu.asc(), models.Alerte.date_alerte.desc()).all()

    import re as _re

    response = []
    for a in alertes:
        signaleur = "IoT Automatique"
        if a.id_utilisateur and a.utilisateur:
            signaleur = f"{a.utilisateur.nom} {a.utilisateur.prenom}"
        nom_objet = "Objet Inconnu"
        if a.objet:
            nom_salle = a.objet.salle.nom_salle if a.objet.salle else "Salle Inconnue"
            nom_objet = f"{a.objet.type_objet} {a.objet.nom_model} ({nom_salle})"
        elif a.source == "Orchestrator":
            nom_objet = "Orchestrateur Edge"

        # Statut explicite — fallback dérivé de `est_resolu` au cas où une
        # alerte ancienne n'aurait pas été backfilée.
        a_status = a.status or ("resolved" if a.est_resolu else "active")

        # Nettoie le préfixe technique `[KEY:xxx] ` utilisé pour la dedup
        # côté orchestrateur — pas pertinent pour l'admin.
        clean_message = _re.sub(r"^\[KEY:[^\]]+\]\s*", "", a.message or "")

        response.append({
            "id_alerte": a.id_alerte,
            "message": clean_message,
            "niveau": a.niveau,
            "source": a.source,
            "date_alerte": a.date_alerte,
            "est_resolu": a.est_resolu,
            "status": a_status,
            "nom_objet": nom_objet,
            "nom_signaleur": signaleur,
            "id_objet": a.id_objet,
        })
    return response

@router.put("/admin/alertes/{alerte_id}/resolve")
def resolve_alerte(
    alerte_id: int, 
    nouveau_statut_objet: str = Body(..., embed=True), 
    db: Session = Depends(get_db), 
    current_user: models.Utilisateur = Depends(auth.get_current_admin)
):
    alerte = db.query(models.Alerte).filter(models.Alerte.id_alerte == alerte_id).first()
    if not alerte: raise HTTPException(404, "Alerte introuvable")

    # On marque l'alerte comme résolue MAIS on ne la supprime PAS — elle reste
    # en BDD pour l'historique. Seule une suppression explicite via DELETE
    # /admin/alertes/{id} purge la ligne.
    alerte.est_resolu = True
    alerte.status = "resolved"
    alerte.vu = True   # une alerte explicitement résolue est forcément "vue"

    id_objet_local = alerte.id_objet

    if alerte.objet:
        alerte.objet.statut = nouveau_statut_objet

        if nouveau_statut_objet == "Disponible":
             pass
        elif nouveau_statut_objet == "Panne":
             alerte.objet.description = f"EN PANNE (Confirmé par Admin via alerte #{alerte_id})"

    db.commit()

    # Publication temps réel : event Pub/Sub pour que le frontend mette à
    # jour la liste alertes + badge sans refetch. Le canal `channel:statuts`
    # diffuse aussi bien les changements de statut que les évènements alerte.
    from data.redis_client import clear_search_cache, publish_status_change, publish_alert_event
    publish_alert_event(
        "resolved",
        id_objet=id_objet_local,
        id_alerte=alerte_id,
    )

    if alerte.objet:
        clear_search_cache()
        publish_status_change(
            alerte.objet.id_objet,
            nouveau_statut_objet,
            source="admin_resolve",
            extra={"alerte_id": alerte_id},
        )

        # Si l'admin remet l'objet à un état sain, on accorde une grâce au
        # ping monitor pour qu'il ne recrée pas instantanément une alerte
        # (le `last_success` en mémoire est encore vieux de >40s). Sans ça,
        # le clic "Résoudre" donne l'impression de ne rien faire : l'alerte
        # disparaît une seconde puis revient au prochain cycle ping.
        if nouveau_statut_objet in ("Disponible", "Occupé"):
            try:
                from main import reset_ping_grace
                reset_ping_grace(id_objet_local)
            except Exception:
                pass

    return {"message": f"Alerte résolue. L'objet est maintenant '{nouveau_statut_objet}'"}


@router.delete("/admin/alertes/{alerte_id}")
def delete_alerte(
    alerte_id: int,
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    alerte = db.query(models.Alerte).filter(models.Alerte.id_alerte == alerte_id).first()
    if not alerte:
        raise HTTPException(404, "Alerte introuvable")
    db.delete(alerte)
    db.commit()
    return {"message": "Alerte supprimée"}


@router.post("/objets/{objet_id}/report")
def signaler_probleme(
    objet_id: int,
    description: str = Body(..., embed=True),
    current_user: models.Utilisateur = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    objet = db.query(models.Objet).filter(models.Objet.id_objet == objet_id).first()
    if not objet: raise HTTPException(404, "Objet introuvable")

    description = (description or "").strip()
    if not description:
        raise HTTPException(400, "Description requise")

    # Le signalement utilisateur ne modifie PLUS le statut de l'objet : il
    # conserve son statut courant (Disponible / Occupé / …). L'admin reçoit
    # l'alerte via `raise_or_rearm_alert` (qui publie aussi `publish_alert_event`
    # pour rafraîchir le badge en temps réel) et décide manuellement de la suite
    # à donner après revue. Avant : passage automatique à "Signalé".

    print(f"📩 [REPORT] Nouveau signalement pour l'objet {objet_id}: {description}")
    id_utilisateur_db = current_user.id_utilisateur if current_user.id_utilisateur != 0 else None

    # Passe par le helper canonique : anti-doublon + publish_alert_event pour
    # rafraîchir le badge admin en temps réel (sans attendre le prochain poll).
    nouvelle_alerte = raise_or_rearm_alert(
        db,
        id_objet=objet_id,
        message=description,
        niveau="Warning",
        source="Utilisateur",
    )
    nouvelle_alerte.id_utilisateur = id_utilisateur_db
    db.commit()
    print(f"✅ [REPORT] Alerte #{nouvelle_alerte.id_alerte} enregistrée en BDD.")

    return {"message": "Signalement enregistré. Un administrateur va l'examiner."}
