"""
Centralisation de la gestion des alertes.

Tous les chemins qui font basculer un objet en Panne / Critical doivent passer
par `raise_or_rearm_alert` pour garantir que :
  - une alerte non-résolue existe bien
  - elle est marquée non-vue (vu=False) dès qu'une nouvelle anomalie survient,
    même si l'alerte précédente avait déjà été consultée
  - sa date_alerte reflète l'occurrence la plus récente
  - un événement Pub/Sub est émis pour rafraîchir le badge front-end en temps réel

Et `auto_resolve_alerts_for_object` ferme automatiquement les alertes IoT
ouvertes lorsqu'un objet redevient sain — évite l'accumulation de bruit
dans la liste Alertes.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from data import models
from data.redis_client import publish_alert_event


def raise_or_rearm_alert(
    db: Session,
    id_objet: int,
    message: str,
    niveau: str = "Critical",
    source: str = "IoT",
    mark_unread: bool = True,
) -> models.Alerte:
    """Crée une nouvelle alerte ou ré-arme l'alerte existante (anti-doublon).

    `mark_unread=True` (défaut) : remet `vu=False` — pour les vraies nouvelles
    occurrences (transition franche vers Panne, signalement utilisateur, …).
    `mark_unread=False` : conserve le `vu` existant — pour les rappels passifs
    (objet toujours hors-ligne, refresh de date_alerte) afin de ne pas faire
    réapparaître le badge rouge si l'admin a déjà consulté la page.
    """
    existante = (
        db.query(models.Alerte)
        .filter(
            models.Alerte.id_objet == id_objet,
            models.Alerte.est_resolu == False,
            models.Alerte.source == source,
        )
        .order_by(models.Alerte.id_alerte.desc())
        .first()
    )

    if existante:
        if mark_unread:
            existante.vu = False
        existante.date_alerte = datetime.utcnow()
        existante.message = message[:480]
        existante.niveau = niveau
        existante.status = "active"  # ré-arme : statut explicite reste « active »
        publish_alert_event(
            "rearmed",
            id_objet=id_objet,
            id_alerte=existante.id_alerte,
            message=existante.message,
            niveau=niveau,
        )
        return existante

    nouvelle = models.Alerte(
        message=message[:480],
        niveau=niveau,
        source=source,
        id_objet=id_objet,
        status="active",
    )
    db.add(nouvelle)
    db.flush()  # nécessaire pour récupérer l'id avant le commit
    publish_alert_event(
        "created",
        id_objet=id_objet,
        id_alerte=nouvelle.id_alerte,
        message=nouvelle.message,
        niveau=niveau,
    )
    return nouvelle


def auto_resolve_alerts_for_object(
    db: Session,
    id_objet: int,
    source: Optional[str] = None,
) -> int:
    """Ferme les alertes ouvertes d'un objet.

    - `source=None` (défaut désormais) : ferme TOUTES les sources d'alertes
      ouvertes pour cet objet (IoT, Utilisateur, …). Utilisé quand l'admin
      résout explicitement, ou quand l'objet bascule en état sain.
    - `source="X"` : ne ferme que les alertes de la source `X`. Utile pour
      l'auto-recovery IoT (heartbeat de retour) qui ne doit pas écraser
      un signalement utilisateur encore non traité par l'admin.

    Renvoie le nombre d'alertes effectivement résolues.

    Pour chaque alerte fermée, publie un évènement Pub/Sub `resolved` —
    le frontend qui écoute `channel:statuts` peut mettre à jour le badge
    et la liste en temps réel sans refetch.
    """
    q = (
        db.query(models.Alerte)
        .filter(
            models.Alerte.id_objet == id_objet,
            models.Alerte.est_resolu == False,
        )
    )
    if source is not None:
        q = q.filter(models.Alerte.source == source)

    rows = q.all()
    count = 0
    for a in rows:
        a.est_resolu = True
        a.status = "resolved"
        a.vu = True
        publish_alert_event("resolved", id_objet=id_objet, id_alerte=a.id_alerte)
        count += 1
    return count
