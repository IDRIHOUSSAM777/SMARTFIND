"""
Endpoints reçus du côté Serveur Central, **émis par les Edge Nodes**.

Architecture cible (cf. memory/project_edge_nodes_architecture.md) :
- Les Edge Nodes possèdent leur propre Heartbeat watcher local.
- Quand un objet timeout (ou récupère), ils notifient le central via
  un webhook HTTP signé par `EDGE_NODE_TOKEN`.
- Le central met à jour le statut en BDD et rebroadcast en WebSocket
  pour le frontend (logique déjà en place via `data/redis_client`).

Endpoints :
    POST /edge/webhook         — événement IoT (heartbeat absent / présent)
    GET  /edge/health          — diag : « le central est-il joignable ? »
"""
from __future__ import annotations
import hmac

import logging
import os
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from sqlalchemy.orm import Session

import auth
import orchestrator
from data import models
from data.alert_service import auto_resolve_alerts_for_object, raise_or_rearm_alert
from data.database import get_db
from data.redis_client import clear_search_cache, publish_status_change

router = APIRouter(prefix="/edge", tags=["Edge Nodes"])
logger = logging.getLogger(__name__)


def _verify_edge_token(x_edge_token: Optional[str]) -> None:
    """Auth simple : un token partagé entre central et Edge Nodes.
    Configuration : `EDGE_NODE_TOKEN` côté central + côté chaque Edge."""
    expected = (os.getenv("EDGE_NODE_TOKEN") or "").strip()
    # Fail-closed : sans token configuré, aucun webhook n'est accepté.
    if not expected:
        logger.warning("🔒 EDGE_NODE_TOKEN absent — webhook Edge refusé")
        raise HTTPException(status_code=503, detail="EDGE_NODE_TOKEN non configuré")
    received = (x_edge_token or "").strip()
    if not hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="X-Edge-Token invalide")


@router.get("/health")
def edge_health():
    """Ping endpoint — un Edge peut vérifier que le central est up."""
    return {"status": "ok"}


@router.get("/registry")
def edge_registry(
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Introspection : snapshot du DEVICE_LOCATION_REGISTRY interne
    (id_objet → num_etage) + cartographie EDGE_ROUTING_TABLE.
    Réservé à l'admin pour debug / monitoring."""
    return {
        "enabled": orchestrator.is_enabled(),
        "edge_routing_table": orchestrator.all_edge_urls(),
        "device_location_registry": orchestrator.device_registry_snapshot(),
    }


@router.get("/devices/status")
def edge_devices_status_aggregated(
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Flux 5 du rapport d'architecture : interroge tous les Edge Nodes
    pour chaque objet de leur zone et renvoie un récap unifié."""
    return orchestrator.aggregate_devices_status()


@router.post("/webhook")
def edge_webhook(
    payload: dict = Body(...),
    x_edge_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """
    Reçoit un événement d'un Edge Node.

    Payload attendu :
    {
        "event":     "heartbeat_lost" | "heartbeat_recovered",
        "id_objet":  int,
        "mac":       "xx:xx:xx:xx:xx:xx",  (optionnel)
        "message":   "…",                  (optionnel — surcharge le défaut)
        "edge_zone": int                   (optionnel — pour traçabilité)
    }
    """
    _verify_edge_token(x_edge_token)

    event = (payload.get("event") or "").strip().lower()
    id_objet = payload.get("id_objet")
    if not isinstance(id_objet, int):
        raise HTTPException(status_code=400, detail="id_objet entier requis")

    obj = db.query(models.Objet).filter(models.Objet.id_objet == id_objet).first()
    if not obj:
        # On accepte sans broncher : peut-être que l'objet vient d'être
        # supprimé en BDD et que le Edge n'a pas encore reçu le dé-provisioning.
        logger.info(f"edge/webhook : objet {id_objet} introuvable, on ignore")
        return {"ignored": True, "reason": "objet introuvable"}

    if event == "heartbeat_lost":
        # Bascule en Panne si actuellement sain ; sinon on s'assure tout
        # de même qu'une alerte IoT est ouverte (cas : objet déjà Panne
        # après reboot serveur, ou autre chemin l'ayant flippé avant
        # nous — l'admin doit malgré tout être notifié).
        was_healthy = obj.statut in ("Disponible", "Occupé")
        if was_healthy:
            obj.statut = "Panne"
        raise_or_rearm_alert(
            db,
            id_objet=obj.id_objet,
            message=payload.get("message") or "Heartbeat absent (Edge Node)",
            source="IoT",
            mark_unread=was_healthy,
        )
        db.commit()
        if was_healthy:
            clear_search_cache()
            publish_status_change(obj.id_objet, "Panne", source="edge-webhook")
            return {"ok": True, "transition": "Panne"}
        return {"ok": True, "alert_armed": True, "current_statut": obj.statut}

    if event == "heartbeat_recovered":
        if obj.statut == "Panne":
            obj.statut = "Disponible"
            auto_resolve_alerts_for_object(db, obj.id_objet, source="IoT")
            db.commit()
            clear_search_cache()
            publish_status_change(obj.id_objet, "Disponible", source="edge-webhook-recovery")
            return {"ok": True, "transition": "Disponible"}
        return {"ok": True, "noop": True, "current_statut": obj.statut}

    if event == "motion_detected":
        # Événement transitoire — on ne touche pas au statut de l'objet en BDD
        # (motion n'est pas un état persistant). On rebroadcast simplement
        # sur le bus WS pour que le frontend affiche un bandeau temps réel.
        publish_status_change(
            obj.id_objet,
            obj.statut,
            source="edge-webhook-motion",
            extra={
                "motion": True,
                "edge_zone": payload.get("edge_zone"),
                "message": payload.get("message") or "Mouvement détecté",
            },
        )
        return {"ok": True, "broadcast": "motion_detected"}

    raise HTTPException(status_code=400, detail=f"event inconnu : {event!r}")
