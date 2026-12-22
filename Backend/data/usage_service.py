"""
Service de comptage d'utilisation des équipements.

Architecture en deux couches :
  - HOT  (Redis)    : compteurs du mois en cours, atomiques, sans I/O DB.
  - WARM (Postgres) : archive `usage_stats_monthly`, une ligne par
                      (objet, année, mois), historique long terme.

Frontière entre les deux : le rollover mensuel (1er du mois à 00h05) qui
transfère les compteurs Redis vers Postgres puis purge Redis. Idempotent
grâce à la contrainte UNIQUE de `usage_stats_monthly`.

Clés Redis :
    usage:counter:{YYYY-MM}:{id_objet}    INTEGER  compteur atomique
    usage:zset:{YYYY-MM}                  ZSET     pour le Top-N temps réel
    usage:first_used:{YYYY-MM}:{id}       ISO ts   première transition du mois
    usage:last_used:{YYYY-MM}:{id}        ISO ts   dernière transition du mois
    usage:rollover:last_run               ISO ts   dernier rollover réussi
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from data import models
from data.redis_client import redis_client


# ─── Format des clés Redis ────────────────────────────────────────────────────
USAGE_COUNTER_KEY = "usage:counter:{period}:{id_objet}"
USAGE_ZSET_KEY = "usage:zset:{period}"
USAGE_FIRST_KEY = "usage:first_used:{period}:{id_objet}"
USAGE_LAST_KEY = "usage:last_used:{period}:{id_objet}"
USAGE_ROLLOVER_KEY = "usage:rollover:last_run"
USAGE_TRACKING_STARTED_KEY = "usage:tracking:started_at"


def _period_key(now: Optional[datetime] = None) -> str:
    """Format YYYY-MM utilisé comme suffixe de toutes les clés Redis."""
    now = now or datetime.utcnow()
    return f"{now.year:04d}-{now.month:02d}"


# ─────────────────────────────────────────────────────────────────────────────
# Hot path : enregistrement d'un événement
# ─────────────────────────────────────────────────────────────────────────────
def record_usage_event(db: Session, id_objet: int, source: str = "system") -> None:
    """
    Enregistre une transition vers "Occupé". À appeler par TOUS les chemins
    qui basculent un objet en Occupé (action utilisateur, heartbeat IoT,
    webhook, mutation admin manuelle).

    Effets :
      1. INCR  Redis usage:counter:{period}:{id}  (compteur atomique)
      2. ZINCRBY Redis usage:zset:{period}        (Top-N temps réel)
      3. SETNX usage:first_used:{period}:{id}     (première fois ce mois)
      4. SET   usage:last_used:{period}:{id}      (dernière fois)
      5. UPDATE objets.last_used_at = NOW()       (ranking de recherche)

    Robustesse : si Redis tombe, l'UPDATE Postgres reste tenté ; si tout tombe,
    on ne propage pas l'erreur — l'opération métier (ex: lancement d'action)
    ne doit PAS échouer parce qu'on n'a pas pu compter.
    """
    period = _period_key()
    now = datetime.utcnow()
    iso_now = now.isoformat()

    try:
        pipe = redis_client.pipeline()
        pipe.incr(USAGE_COUNTER_KEY.format(period=period, id_objet=id_objet))
        pipe.zincrby(USAGE_ZSET_KEY.format(period=period), 1, str(id_objet))
        pipe.set(USAGE_FIRST_KEY.format(period=period, id_objet=id_objet), iso_now, nx=True)
        pipe.set(USAGE_LAST_KEY.format(period=period, id_objet=id_objet), iso_now)
        pipe.execute()
    except Exception as e:
        print(f"⚠️ record_usage_event Redis échoué (objet #{id_objet}, source={source}) : {e}")

    # Update objets.last_used_at — utile au ranking même si Redis est down
    try:
        db.execute(
            text("UPDATE objets SET last_used_at = :now WHERE id_objet = :id"),
            {"now": now, "id": id_objet},
        )
        db.commit()
    except Exception as e:
        db.rollback()
        print(f"⚠️ record_usage_event UPDATE last_used_at échoué : {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Lectures
# ─────────────────────────────────────────────────────────────────────────────
def get_current_top_n(limit: int = 10) -> List[Dict]:
    """Top N du mois en cours, lu depuis Redis ZSET (O(log N))."""
    period = _period_key()
    try:
        rows = redis_client.zrevrange(
            USAGE_ZSET_KEY.format(period=period),
            0,
            limit - 1,
            withscores=True,
        )
        return [
            {"id_objet": int(member), "usage_count": int(score)}
            for member, score in rows
        ]
    except Exception as e:
        print(f"⚠️ get_current_top_n Redis échoué : {e}")
        return []


def get_historical_top_n(db: Session, year: int, month: int, limit: int = 10) -> List[Dict]:
    """Top N d'un mois fermé, lu depuis Postgres avec join sur Objet."""
    rows = (
        db.query(models.UsageStatsMonthly, models.Objet)
        .join(models.Objet, models.UsageStatsMonthly.id_objet == models.Objet.id_objet)
        .filter(
            models.UsageStatsMonthly.period_year == year,
            models.UsageStatsMonthly.period_month == month,
        )
        .order_by(models.UsageStatsMonthly.usage_count.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id_objet": stat.id_objet,
            "usage_count": stat.usage_count,
            "first_used_at": stat.first_used_at,
            "last_used_at": stat.last_used_at,
            "nom_model": obj.nom_model,
            "nom_marque": obj.nom_marque,
            "type_objet": obj.type_objet,
        }
        for stat, obj in rows
    ]


def get_object_history(db: Session, id_objet: int, limit: int = 12) -> List[Dict]:
    """Historique des N derniers mois (par défaut 12) pour un objet."""
    rows = (
        db.query(models.UsageStatsMonthly)
        .filter(models.UsageStatsMonthly.id_objet == id_objet)
        .order_by(
            models.UsageStatsMonthly.period_year.desc(),
            models.UsageStatsMonthly.period_month.desc(),
        )
        .limit(limit)
        .all()
    )
    return [
        {
            "period_year": r.period_year,
            "period_month": r.period_month,
            "usage_count": r.usage_count,
            "first_used_at": r.first_used_at,
            "last_used_at": r.last_used_at,
        }
        for r in rows
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Rollover mensuel : Redis → Postgres
# ─────────────────────────────────────────────────────────────────────────────
def rollover_period(db: Session, year: int, month: int) -> Dict:
    """
    Archive les compteurs Redis d'un mois donné vers Postgres puis purge Redis.

    Idempotent — UPSERT sur la contrainte UNIQUE (id_objet, period_year, period_month).
    Si Redis ne contient plus de clés pour cette période (déjà archivé), retourne
    un résultat vide sans erreur.
    """
    period = f"{year:04d}-{month:02d}"
    counter_pattern = f"usage:counter:{period}:*"

    archived = 0
    failed = 0
    done_ids = []  # objets dont les compteurs peuvent être purgés sans perte
    counter_keys = list(redis_client.scan_iter(match=counter_pattern, count=500))

    for key in counter_keys:
        try:
            id_objet = int(key.split(":")[-1])
        except ValueError:
            print(f"⚠️ rollover clé ignorée (format inattendu) : {key}")
            failed += 1
            continue
        try:
            count = int(redis_client.get(key) or 0)
            if count <= 0:
                done_ids.append(id_objet)
                continue

            first_raw = redis_client.get(USAGE_FIRST_KEY.format(period=period, id_objet=id_objet))
            last_raw = redis_client.get(USAGE_LAST_KEY.format(period=period, id_objet=id_objet))
            first_used = datetime.fromisoformat(first_raw) if first_raw else None
            last_used = datetime.fromisoformat(last_raw) if last_raw else None

            # Savepoint par objet : un échec (ex. objet supprimé → FK) n'annule
            # pas les autres insertions de la transaction.
            with db.begin_nested():
                db.execute(
                    text(
                        """
                        INSERT INTO usage_stats_monthly
                            (id_objet, period_year, period_month, usage_count,
                             first_used_at, last_used_at, archived_at)
                        VALUES
                            (:id_objet, :year, :month, :count,
                             :first, :last, NOW())
                        ON CONFLICT (id_objet, period_year, period_month)
                        DO UPDATE SET
                            usage_count = EXCLUDED.usage_count,
                            first_used_at = EXCLUDED.first_used_at,
                            last_used_at = EXCLUDED.last_used_at,
                            archived_at = NOW()
                        """
                    ),
                    {
                        "id_objet": id_objet,
                        "year": year,
                        "month": month,
                        "count": count,
                        "first": first_used,
                        "last": last_used,
                    },
                )
            archived += 1
            done_ids.append(id_objet)
        except Exception as e:
            failed += 1
            print(f"⚠️ rollover archive {key} : {e}")

    db.commit()

    # Purge Redis : uniquement les compteurs effectivement archivés. Les clés
    # en échec restent dans Redis pour une nouvelle tentative (pas de perte).
    purged = 0
    for id_objet in done_ids:
        for key in (
            f"usage:counter:{period}:{id_objet}",
            USAGE_FIRST_KEY.format(period=period, id_objet=id_objet),
            USAGE_LAST_KEY.format(period=period, id_objet=id_objet),
        ):
            try:
                purged += int(redis_client.delete(key) or 0)
            except Exception as e:
                print(f"⚠️ rollover purge {key} : {e}")
    if failed == 0:
        try:
            redis_client.delete(USAGE_ZSET_KEY.format(period=period))
        except Exception as e:
            print(f"⚠️ rollover purge zset : {e}")

    print(f"✅ Rollover {period} terminé : {archived} objets archivés, {failed} en échec (conservés), {purged} clés Redis purgées")
    return {"period": period, "archived": archived, "failed": failed, "purged": purged}


def rollover_previous_month(db: Session) -> Dict:
    """Helper : archive le mois précédent (cas standard du cron mensuel)."""
    now = datetime.utcnow()
    if now.month == 1:
        target_year, target_month = now.year - 1, 12
    else:
        target_year, target_month = now.year, now.month - 1

    result = rollover_period(db, target_year, target_month)
    try:
        redis_client.set(USAGE_ROLLOVER_KEY, now.isoformat())
    except Exception as e:
        print(f"⚠️ rollover sentinel set échoué : {e}")
    return result
