import hmac
from fastapi import APIRouter, Depends, HTTPException, Body, Header
from sqlalchemy.orm import Session
from typing import List, Optional, Dict, Any
import orchestrator
from data import models, schemas
from data.database import get_db
from auth import get_current_admin
from data.redis_client import clear_search_cache, publish_status_change
from data.alert_service import raise_or_rearm_alert, auto_resolve_alerts_for_object
import os

router = APIRouter(prefix="/api", tags=["Architecture Update (Report 2.0)"])

def _verify_edge_token(x_edge_token: Optional[str]) -> None:
    expected = (os.getenv("EDGE_NODE_TOKEN") or "").strip()
    received = (x_edge_token or "").strip()
    if not expected or not hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="X-Edge-Token invalide")

# Flux 1 : Ajout d'un objet (Provisioning)
@router.post("/devices/add")
async def add_device(
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    """
    Le Serveur Central reçoit un POST /api/devices/add contenant l'ID de l'objet et la zone cible.
    """
    id_objet = payload.get("id_objet")
    id_salle = payload.get("id_salle") # La zone cible est représentée par l'id_salle
    
    if not id_objet or not id_salle:
        raise HTTPException(status_code=400, detail="id_objet et id_salle requis")
    
    obj = db.query(models.Objet).filter(models.Objet.id_objet == id_objet).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Objet non trouvé en BDD")
    
    # Mise à jour de la salle (zone) si nécessaire
    if obj.id_salle != id_salle:
        obj.id_salle = id_salle
        db.commit()
        db.refresh(obj)
    
    # Action Edge : Orchestrator provisionne le Edge Node
    success = orchestrator.provision(obj)
    return {"success": success, "id_objet": id_objet, "zone": obj.salle.num_etage if obj.salle else None}

# Flux 2 : Suppression d'un objet (Deprovisioning)
@router.delete("/devices/remove/{device_id}")
async def remove_device(
    device_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    obj = db.query(models.Objet).filter(models.Objet.id_objet == device_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Objet non trouvé")
    
    num_etage = obj.salle.num_etage if obj.salle else None
    
    # Action Edge : Orchestrator deprovisionne le Edge Node
    success = orchestrator.deprovision(device_id, num_etage)
    
    # Suppression BDD (Optionnel selon le flux métier, ici on suit le rapport)
    # Note: Dans le système actuel, on préfère garder l'objet mais le retirer du Edge.
    # Si le rapport veut un DELETE physique :
    # db.delete(obj)
    # db.commit()
    
    return {"success": success, "device_id": device_id}

# Flux 3 : Changement d'emplacement physique (Roaming / Migration)
@router.put("/devices/move")
async def move_device(
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    id_objet = payload.get("id_objet")
    id_salle_neuve = payload.get("id_salle")
    
    obj = db.query(models.Objet).filter(models.Objet.id_objet == id_objet).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Objet non trouvé")
    
    ancien_etage = obj.salle.num_etage if obj.salle else None
    
    # Mise à jour BDD
    obj.id_salle = id_salle_neuve
    db.commit()
    db.refresh(obj)
    
    # Action Edge : Orchestrator gère le move (Détachement -> Attachement)
    success = orchestrator.move(obj, ancien_etage)
    return {"success": success, "id_objet": id_objet, "nouvel_etage": obj.salle.num_etage if obj.salle else None}

# Flux 4 : Suivi du Statut et Remontée d'Alerte
@router.post("/edge_notifications/status_change")
async def edge_status_change(
    payload: Dict[str, Any] = Body(...),
    x_edge_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db)
):
    _verify_edge_token(x_edge_token)
    
    id_objet = payload.get("id_objet")
    nouveau_statut = payload.get("statut") # "En ligne" -> "Disponible", "Hors ligne" -> "Panne"
    
    obj = db.query(models.Objet).filter(models.Objet.id_objet == id_objet).first()
    if not obj:
        return {"ignored": True, "reason": "objet introuvable"}
    
    # Mapping des statuts du rapport vers le système existant
    if nouveau_statut == "Hors ligne":
        status_to_set = "Panne"
    elif nouveau_statut == "En ligne":
        status_to_set = "Disponible"
    else:
        status_to_set = nouveau_statut
        
    if obj.statut != status_to_set:
        obj.statut = status_to_set
        if status_to_set == "Panne":
            raise_or_rearm_alert(db, id_objet=id_objet, message=payload.get("message") or "Alerte Edge Node", source="IoT")
        else:
            auto_resolve_alerts_for_object(db, id_objet, source="IoT")
        
        db.commit()
        clear_search_cache()
        publish_status_change(id_objet, status_to_set, source="edge-notification")
        
    return {"ok": True, "statut": status_to_set}

# Flux 5 : Requête Utilisateur (Localisation et Statut)
@router.get("/devices/status")
async def get_all_devices_status(
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    objets = db.query(models.Objet).all()
    results = []
    
    for obj in objets:
        # On tente de récupérer l'info fraîche depuis le Edge
        fresh_info = orchestrator.get_device_status_from_edge(obj.id_objet)
        
        results.append({
            "id_objet": obj.id_objet,
            "nom_model": obj.nom_model,
            "statut_bdd": obj.statut,
            "etage": obj.salle.num_etage if obj.salle else None,
            "fresh_info": fresh_info # Contient IP dynamique, last heartbeat, etc.
        })
        
    return results
