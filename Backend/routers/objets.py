import os
import shutil
import uuid
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List, Optional

from data import models
from data import schemas
import auth
from data.database import get_db
from data.redis_client import clear_search_cache, publish_status_change, publish_objet_event
from data.alert_service import raise_or_rearm_alert, auto_resolve_alerts_for_object
from data.usage_service import record_usage_event

router = APIRouter(tags=["Gestion Objets (Admin)"])


def _record_vocab(db: Session, type_nom: Optional[str], marque_nom: Optional[str]) -> None:
    """Inscrit type_objet et nom_marque dans les vocabulaires persistants.
    Idempotent (ON CONFLICT DO NOTHING). À appeler à chaque création/mise à
    jour d'objet pour faire grossir la taxonomie sans rien retirer.
    """
    from sqlalchemy import text
    try:
        if type_nom and type_nom.strip():
            db.execute(
                text("INSERT INTO vocab_types (nom, date_added) VALUES (:n, NOW()) ON CONFLICT (nom) DO NOTHING"),
                {"n": type_nom.strip()},
            )
        if marque_nom and marque_nom.strip():
            db.execute(
                text("INSERT INTO vocab_marques (nom, date_added) VALUES (:n, NOW()) ON CONFLICT (nom) DO NOTHING"),
                {"n": marque_nom.strip()},
            )
    except Exception as e:
        print(f"⚠️ _record_vocab: {e}")


@router.get("/objets/statuses")
def get_all_statuses(
    db: Session = Depends(get_db),
    current_user: Optional[models.Utilisateur] = Depends(auth.get_current_user_optional)
):
    """
    Snapshot initial des statuts pour hydrater le state React au chargement.
    Restriction : les utilisateurs ne voient que les statuts sains.
    """
    is_admin = (current_user and (current_user.email == "admin@smartfind.com" or getattr(current_user, "id_utilisateur", None) == 0))
    
    query = db.query(models.Objet.id_objet, models.Objet.statut)
    if not is_admin:
        query = query.filter(models.Objet.statut.in_(["Disponible", "Occupé"]))
        
    rows = query.all()
    return {str(id_objet): (statut or "Disponible") for id_objet, statut in rows}

@router.post("/objets", response_model=schemas.ObjetResponse)
def create_objet(
    objet: schemas.ObjetCreate, 
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
    db: Session = Depends(get_db)
):
    # Pré-check d'unicité MAC pour renvoyer un 409 propre au lieu d'une 500
    # IntegrityError (qui casse la réponse CORS côté navigateur).
    mac_clean = (objet.mac_adresse or "").strip().lower()
    if mac_clean:
        existant = db.query(models.Objet).filter(
            models.Objet.mac_adresse == mac_clean
        ).first()
        if existant:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Adresse MAC {mac_clean} déjà utilisée par l'objet "
                    f"#{existant.id_objet} ({existant.nom_marque} {existant.nom_model})."
                ),
            )

    # WoL activé automatiquement dès qu'une MAC est présente : le système
    # enverra un Magic Packet lors de l'invocation d'une action utilisateur.
    db_objet = models.Objet(
        nom_model=objet.nom_model,
        nom_marque=objet.nom_marque,
        type_objet=objet.type_objet,
        description=objet.description,
        id_salle=objet.id_salle,
        mac_adresse=mac_clean or None,
        ip_adress=objet.ip_adress,
        pos_x=objet.pos_x,
        pos_y=objet.pos_y,
        supports_wol=bool(mac_clean),
        statut="Disponible",
    )

    for nom_fonc in objet.fonctionnalites:
        nom_clean = nom_fonc.capitalize()
        fonc = db.query(models.Fonctionnalite).filter_by(nom=nom_clean).first()
        if not fonc:
            fonc = models.Fonctionnalite(nom=nom_clean)
        db_objet.fonctionnalites.append(fonc)

    db.add(db_objet)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        # Filet de sécurité si une course concurrente a inséré la même MAC
        # entre le pré-check et le commit.
        raise HTTPException(
            status_code=409,
            detail=f"Violation d'unicité en base : {str(e.orig).splitlines()[0]}",
        )
    db.refresh(db_objet)
    # Persiste la taxonomie (type + marque) — l'entrée restera affichée dans
    # les filtres et catégories même si tous les objets de ce type sont
    # supprimés plus tard.
    _record_vocab(db, db_objet.type_objet, db_objet.nom_marque)
    db.commit()
    clear_search_cache()

    # Edge Nodes : annonce le nouvel objet au Edge de sa zone.
    # No-op si EDGE_NODE_FLOORS n'est pas configuré → aucun risque pour
    # le système actuel (rétro-compat totale).
    try:
        import orchestrator
        orchestrator.provision_async(db_objet)
    except Exception as e:
        # Ne JAMAIS faire échouer une création d'objet pour une erreur Edge.
        print(f"⚠️ orchestrator.provision_async a échoué : {e}")

    publish_objet_event("created", db_objet.id_objet, {
        "nom_model": db_objet.nom_model, "type_objet": db_objet.type_objet,
    })

    return db_objet

@router.get("/objets/{objet_id}", response_model=schemas.EquipmentDetailsResponse)
def get_objet(
    objet_id: int, 
    user_x: float = None, 
    user_y: float = None, 
    user_etage: int = None,
    db: Session = Depends(get_db), 
    current_user: models.Utilisateur = Depends(auth.get_current_user)
):
    objet = db.query(models.Objet).filter(models.Objet.id_objet == objet_id).first()
    if not objet:
        raise HTTPException(404, "Objet introuvable")
    
    # Map to EquipmentDetailsResponse
    localisation = schemas.EquipmentLocation(
        building=objet.salle.etage.nom_building if objet.salle and objet.salle.etage else None,
        floor=objet.salle.num_etage if objet.salle else None,
        room=objet.salle.nom_salle if objet.salle else None
    )
    
    # Calcul de la distance réelle si les coordonnées utilisateur sont fournies
    actual_distance = 0.0
    if user_x is not None and user_y is not None and user_etage is not None:
        from search.ranking_service import RankingEngine
        etages_index = {e.num_etage: e for e in db.query(models.Etage).all()}
        actual_distance = RankingEngine.distance_from_user(objet, user_x, user_y, user_etage, etages_index)
        if actual_distance == float("inf"):
            actual_distance = 0.0

    return schemas.EquipmentDetailsResponse(
        id=objet.id_objet,
        name=objet.nom_model,
        type=objet.type_objet,
        marque=objet.nom_marque,
        
        # Compatibility fields
        nom_model=objet.nom_model,
        type_objet=objet.type_objet,
        nom_marque=objet.nom_marque,
        id_salle=objet.id_salle,
        
        status=objet.statut,
        # MAC / IP visibles uniquement par l'admin.
        mac_adresse=objet.mac_adresse if auth.is_admin(current_user) else None,
        ip_adress=objet.ip_adress if auth.is_admin(current_user) else None,
        localisation=localisation,
        distance_m=actual_distance,
        description=objet.description,
        url_photo=objet.url_photo,
        fonctionnalites=[f.nom for f in objet.fonctionnalites],
        supports_wol=bool(getattr(objet, "supports_wol", False)),
        power_state=getattr(objet, "power_state", "unknown") or "unknown",
        last_wake_at=getattr(objet, "last_wake_at", None),
    )

@router.put("/objets/{objet_id}", response_model=schemas.ObjetResponse)
def update_objet(objet_id: int, update_data: schemas.ObjetUpdate, current_user: models.Utilisateur = Depends(auth.get_current_admin), db: Session = Depends(get_db)):
    objet = db.query(models.Objet).filter(models.Objet.id_objet == objet_id).first()
    if not objet: raise HTTPException(404, "Objet introuvable")

    ancien_statut = objet.statut
    # On capture la zone AVANT la mutation pour détecter un changement
    # d'étage (déplacement) et notifier les Edge Nodes concernés.
    ancien_etage = objet.salle.num_etage if objet.salle else None
    if update_data.statut: objet.statut = update_data.statut

    # Compteur d'usage : transition franche vers Occupé déclenchée par l'admin.
    if update_data.statut == "Occupé" and ancien_statut != "Occupé":
        record_usage_event(db, objet_id, source="admin")

    # NB : un passage manuel à "Panne" par l'admin via cet endpoint ne
    # déclenche PAS d'alerte. L'admin sait déjà que la panne existe (il
    # vient de la déclarer lui-même) — l'alerter à nouveau serait du bruit.
    # Les alertes Panne ne sont créées que par les chemins AUTOMATIQUES :
    #   - IoT heartbeat critique     (routers/iot.py)
    #   - Heartbeat TTL expiré       (main.heartbeat_ttl_watcher)
    #   - Edge node webhook lost     (routers/edge.py)
    # qui sont les seuls capables de DÉTECTER une panne sans connaissance
    # préalable de l'admin.

    # Auto-résolution des alertes ouvertes dès que l'admin remet l'objet
    # à un état SAIN (Disponible / Occupé). On résout toutes les sources
    # (IoT + Utilisateur + Edge) car l'admin valide explicitement que le
    # problème est traité — peu importe qui a levé l'alerte.
    #
    # Avant : seules les transitions Panne → Disponible/Occupé fermaient
    # les alertes IoT. Conséquence : un signalement utilisateur (`source=
    # Utilisateur`) restait actif pour toujours puisque l'objet ne passait
    # plus en Panne (nouveau comportement signalement). Le bouton "Résoudre"
    # côté UI était donc cassé pour ce cas. Le nouveau comportement résout
    # le bouton ET reste correct pour les autres flows.
    if update_data.statut and update_data.statut in ("Disponible", "Occupé"):
        auto_resolve_alerts_for_object(db, objet_id, source=None)
        # Réamorce la grâce du ping monitor pour éviter qu'il recrée une
        # alerte au prochain cycle si le device n'a pas encore eu le temps
        # de répondre (changement manuel = décision admin → on lui fait
        # confiance pendant PING_PANNE_THRESHOLD_SEC secondes).
        try:
            from main import reset_ping_grace
            reset_ping_grace(objet_id)
        except Exception:
            pass
    if update_data.nom_model: objet.nom_model = update_data.nom_model
    if update_data.description: objet.description = update_data.description
    if update_data.nom_marque is not None: objet.nom_marque = update_data.nom_marque
    if update_data.type_objet is not None: objet.type_objet = update_data.type_objet
    if update_data.mac_adresse is not None: objet.mac_adresse = update_data.mac_adresse
    if update_data.ip_adress is not None: objet.ip_adress = update_data.ip_adress
    if update_data.id_salle is not None: objet.id_salle = update_data.id_salle
    if hasattr(update_data, 'pos_x') and update_data.pos_x is not None: objet.pos_x = update_data.pos_x
    if hasattr(update_data, 'pos_y') and update_data.pos_y is not None: objet.pos_y = update_data.pos_y
    if update_data.supports_wol is not None: objet.supports_wol = update_data.supports_wol
    if update_data.power_state is not None and update_data.power_state in ("on", "sleep", "unknown"):
        objet.power_state = update_data.power_state
    
    if update_data.fonctionnalites is not None:
        # Clear existing and update
        objet.fonctionnalites = []
        for nom_fonc in update_data.fonctionnalites:
            nom_clean = nom_fonc.capitalize()
            fonc = db.query(models.Fonctionnalite).filter_by(nom=nom_clean).first()
            if not fonc: 
                fonc = models.Fonctionnalite(nom=nom_clean)
            objet.fonctionnalites.append(fonc)
    db.commit()
    db.refresh(objet)
    # Met à jour la taxonomie persistante au cas où l'admin a renseigné un
    # nouveau type / marque inédit dans cette modification.
    _record_vocab(db, objet.type_objet, objet.nom_marque)
    db.commit()
    clear_search_cache()
    if update_data.statut and update_data.statut != ancien_statut:
        publish_status_change(objet.id_objet, objet.statut, source="admin", extra={"ancien": ancien_statut})

    # Edge Nodes : si la zone a changé, on bascule l'objet d'un Edge à
    # l'autre. Sinon on ne fait rien (le Edge actuel a déjà l'objet).
    try:
        nouveau_etage = objet.salle.num_etage if objet.salle else None
        if nouveau_etage != ancien_etage:
            import orchestrator
            orchestrator.move_async(objet, ancien_etage)
    except Exception as e:
        print(f"⚠️ orchestrator.move_async a échoué : {e}")

    publish_objet_event("updated", objet.id_objet, {
        "nom_model": objet.nom_model, "statut": objet.statut,
    })
    return objet

@router.delete("/objets/{objet_id}")
def delete_objet(objet_id: int, current_user: models.Utilisateur = Depends(auth.get_current_admin), db: Session = Depends(get_db)):
    objet = db.query(models.Objet).filter(models.Objet.id_objet == objet_id).first()
    if not objet: raise HTTPException(404, "Objet introuvable")

    # On capture la zone AVANT la suppression — après le commit,
    # `objet.salle` ne sera plus accessible (cascade) et l'orchestrator ne
    # saurait plus à quel Edge envoyer le dé-provisioning.
    ancien_etage = objet.salle.num_etage if objet.salle else None

    try:
        # Nettoyage de toutes les FK qui pointent vers cet objet — sinon
        # PostgreSQL refuse le DELETE (erreur 23503) et l'objet reste en base.
        db.query(models.Alerte).filter(models.Alerte.id_objet == objet_id).delete(synchronize_session=False)
        db.query(models.Favori).filter(models.Favori.id_objet == objet_id).delete(synchronize_session=False)
        db.query(models.DeviceTask).filter(models.DeviceTask.id_objet == objet_id).delete(synchronize_session=False)

        # Clear M2M associations manually (Fonctionnalites)
        objet.fonctionnalites = []

        db.delete(objet)
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"Error on delete: {e}")
        raise HTTPException(500, f"Erreur interne lors de la suppression : {str(e).splitlines()[0]}")

    clear_search_cache()

    # Edge Node : retire l'objet de la liste surveillée (best-effort).
    try:
        import orchestrator
        orchestrator.deprovision_async(objet_id, ancien_etage)
    except Exception as e:
        print(f"⚠️ orchestrator.deprovision_async a échoué : {e}")

    publish_objet_event("deleted", objet_id)
    return {"message": "Objet supprimé avec succès"}

@router.post("/objets/{objet_id}/upload-photo")
def upload_objet_photo(
    objet_id: int, 
    file: UploadFile = File(...), 
    current_user: models.Utilisateur = Depends(auth.get_current_admin), 
    db: Session = Depends(get_db)
):
    objet = db.query(models.Objet).filter(models.Objet.id_objet == objet_id).first()
    if not objet:
        raise HTTPException(404, "Objet introuvable")

    ext = (file.filename or "").split(".")[-1]
    if not ext or ext.lower() not in ["jpg", "jpeg", "png", "webp"]:
        raise HTTPException(400, "Format de fichier non supporté. Utilisez JPG, PNG ou WEBP.")

    safe_filename = f"{uuid.uuid4().hex}.{ext}"
    filepath = os.path.join("uploads", safe_filename)

    with open(filepath, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    objet.url_photo = f"/uploads/{safe_filename}"
    db.commit()
    clear_search_cache()

    return {"message": "Image uploadée avec succès", "url": objet.url_photo}

@router.get("/types", response_model=List[str])
def get_types(db: Session = Depends(get_db)):
    """Lit la taxonomie persistante (vocab_types). Une fois ajouté, un type
    reste affiché dans les filtres même si tous les objets correspondants
    sont supprimés — UX prévisible et zéro `SELECT DISTINCT` chaud."""
    rows = db.query(models.VocabType.nom).order_by(models.VocabType.nom.asc()).all()
    return [r[0] for r in rows if r[0]]

@router.get("/marques", response_model=List[str])
def get_marques(db: Session = Depends(get_db)):
    """Idem `get_types` mais pour les marques."""
    rows = db.query(models.VocabMarque.nom).order_by(models.VocabMarque.nom.asc()).all()
    return [r[0] for r in rows if r[0]]

@router.get("/fonctionnalites", response_model=List[str])
def get_fonctionnalites(db: Session = Depends(get_db)):
    foncs = db.query(models.Fonctionnalite.nom).all()
    return [f[0] for f in foncs if f[0]]
