"""
Endpoints admin : statistiques d'utilisation des équipements.

  GET  /admin/stats/usage/current             → Top N du mois en cours (Redis)
  GET  /admin/stats/usage/{year}/{month}      → Top N d'un mois fermé (Postgres)
  GET  /admin/stats/usage/object/{id}/history → Historique mensuel d'un objet
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

import auth
from data import models, usage_service
from data.database import get_db
from data.redis_client import redis_client


router = APIRouter(prefix="/admin/stats/usage", tags=["Stats Usage (Admin)"])


_FR_MONTHS = [
    "", "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


def _fr_month_label(year: int, month: int) -> str:
    if 1 <= month <= 12:
        return f"{_FR_MONTHS[month]} {year}"
    return f"{year:04d}-{month:02d}"


@router.get("/periods")
def list_available_periods(
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """
    Liste des périodes pour le sélecteur du Top-10.

    - `current` : mois en cours, toujours présent. `started_at` indique depuis
      quand les données sont collectées (date d'activation du tracking si on
      est dans le 1er mois, sinon le 1er du mois). `is_partial` = True si on
      ne couvre pas le mois entier.
    - `archived` : uniquement les mois qui ont des lignes en base. Trié du
      plus récent au plus ancien. `is_partial` est True quand `tracking_started_at`
      tombe dans cette période et après le 1er du mois.

    On ne renvoie pas les mois vides : pas de bruit dans le dropdown.
    """
    now = datetime.utcnow()

    # Date d'activation du tracking (posée à l'install par main._catch_up_usage_rollover)
    tracking_started: datetime | None = None
    try:
        raw = redis_client.get(usage_service.USAGE_TRACKING_STARTED_KEY)
        if raw:
            tracking_started = datetime.fromisoformat(raw)
    except Exception:
        tracking_started = None

    # Période courante
    current_started = (
        tracking_started
        if (tracking_started
            and tracking_started.year == now.year
            and tracking_started.month == now.month)
        else now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    )
    current_partial = bool(
        tracking_started
        and tracking_started.year == now.year
        and tracking_started.month == now.month
        and tracking_started.day > 1
    )
    current = {
        "key": "current",
        "year": now.year,
        "month": now.month,
        "label": f"Mois en cours — {_fr_month_label(now.year, now.month)}",
        "started_at": current_started.isoformat() + "Z",
        "is_partial": current_partial,
    }

    # Périodes archivées (DISTINCT depuis usage_stats_monthly)
    rows = (
        db.query(
            models.UsageStatsMonthly.period_year,
            models.UsageStatsMonthly.period_month,
            func.count(models.UsageStatsMonthly.id_objet).label("objects"),
            func.sum(models.UsageStatsMonthly.usage_count).label("total"),
        )
        .group_by(
            models.UsageStatsMonthly.period_year,
            models.UsageStatsMonthly.period_month,
        )
        .order_by(
            models.UsageStatsMonthly.period_year.desc(),
            models.UsageStatsMonthly.period_month.desc(),
        )
        .all()
    )

    archived = []
    for year, month, objects, total in rows:
        is_partial = bool(
            tracking_started
            and tracking_started.year == year
            and tracking_started.month == month
            and tracking_started.day > 1
        )
        started_at = (
            tracking_started.isoformat() + "Z"
            if is_partial and tracking_started
            else datetime(year, month, 1).isoformat() + "Z"
        )
        archived.append({
            "key": f"{year:04d}-{month:02d}",
            "year": year,
            "month": month,
            "label": _fr_month_label(year, month),
            "is_partial": is_partial,
            "started_at": started_at,
            "total_objects": int(objects or 0),
            "total_usages": int(total or 0),
        })

    return {"current": current, "archived": archived}


@router.get("/current")
def get_current_usage_top(
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Top N du mois en cours. Lecture O(log N) sur la ZSET Redis."""
    raw = usage_service.get_current_top_n(limit=limit)
    if not raw:
        return {"period": "current", "results": []}

    ids = [r["id_objet"] for r in raw]
    objets = {
        o.id_objet: o
        for o in db.query(models.Objet).filter(models.Objet.id_objet.in_(ids)).all()
    }

    results = []
    for r in raw:
        obj = objets.get(r["id_objet"])
        if not obj:
            continue
        results.append({
            "id_objet": obj.id_objet,
            "nom_model": obj.nom_model,
            "nom_marque": obj.nom_marque,
            "type_objet": obj.type_objet,
            "url_photo": obj.url_photo,
            "statut": obj.statut,
            "usage_count": r["usage_count"],
        })

    return {"period": "current", "results": results}


@router.get("/{year}/{month}")
def get_historical_usage_top(
    year: int,
    month: int,
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Top N d'un mois fermé, lu depuis l'archive `usage_stats_monthly`."""
    if not 1 <= month <= 12:
        raise HTTPException(400, "Mois invalide (1-12)")
    if not 2020 <= year <= 2100:
        raise HTTPException(400, "Année invalide")

    results = usage_service.get_historical_top_n(db, year, month, limit)
    return {"period": f"{year:04d}-{month:02d}", "results": results}


@router.get("/object/{id_objet}/history")
def get_object_usage_history(
    id_objet: int,
    limit: int = Query(12, ge=1, le=60),
    db: Session = Depends(get_db),
    current_user: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Historique mensuel d'un objet (12 derniers mois par défaut)."""
    objet = db.query(models.Objet).filter(models.Objet.id_objet == id_objet).first()
    if not objet:
        raise HTTPException(404, "Objet introuvable")

    history = usage_service.get_object_history(db, id_objet, limit)
    return {
        "id_objet": id_objet,
        "nom_model": objet.nom_model,
        "nom_marque": objet.nom_marque,
        "type_objet": objet.type_objet,
        "history": history,
    }
