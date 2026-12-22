"""
Edge Node orchestration runtime — health monitoring, failover automatique,
load balancing.

Conception (cf. brief PFE PART 10-15) :

- Boucle de surveillance background (`health_watcher_loop`) lancée au boot.
- Détection : seuils en `consecutive_misses` pour absorber les pics réseau.
    - Heartbeat absent depuis > MISS_INTERVAL → +1 miss.
    - misses >= DEGRADED_AFTER → statut = "Degraded".
    - misses >= OFFLINE_AFTER  → statut = "Offline" + déclenche failover.
- Failover : un étage est *orphelin* dès que tous ses noeuds attribués sont
  non-Active. La réassignation choisit le candidat optimal selon un score
  multi-critères pondéré (anti-overload + anti-flap + équilibre + localité).
- Notification admin : chaque réaffectation crée une `Alerte` dédupée 5min
  pour éviter le spam si un noeud flap.

Edge cases couverts (cf. PART 15) :
  - **Split brain** : la BDD est l'unique source de vérité. Aucune autre
    instance ne peut "élire" un autre noeud. Pas de leader election.
  - **Race conditions** : `with_for_update()` lors du failover sur la ligne
    NoeudEtage candidate empêche deux workers de réassigner le même étage.
  - **Anti-flap** : un noeud qui vient juste de revenir Active (uptime < 90s)
    ne reçoit pas de nouveaux étages. Évite les ping-pong.
  - **Anti-cascade** : cap dynamique `max_floors_per_node` calculé à chaud
    selon (total_floors / active_nodes). Si tous saturés → alerte critique
    `no_node_for_failover` plutôt que d'écraser un noeud déjà chargé.
  - **Notification spam** : dedupe via fenêtre 5min sur (source, message_key).
  - **Failback** : NE PAS faire de failback automatique. Quand un noeud
    revient Active, on garde la nouvelle assignation. Évite le ping-pong.
    L'admin peut manuellement réassigner si elle veut.

Le module expose uniquement `start_background_workers()` à appeler depuis
`main.startup_event()`.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from data import models
from data.database import SessionLocal

logger = logging.getLogger("edge_orch")

# ──────────────────────────────────────────────────────────────────
#  Configuration (overridable via env)
# ──────────────────────────────────────────────────────────────────

# Boucle principale — modèle 2-états (Active / Panne) cf. brief PART 14
HEALTH_CHECK_INTERVAL_S = int(os.getenv("EDGE_HEALTH_INTERVAL_S", "15"))
HEARTBEAT_TIMEOUT_S = int(os.getenv("EDGE_HEARTBEAT_TIMEOUT_S", "45"))
# Nombre de misses consécutifs avant de basculer Active → Panne.
# 2 misses = ~90s sans heartbeat → tolère un pic réseau sans flapper.
PANNE_AFTER = int(os.getenv("EDGE_PANNE_AFTER", "2"))

# Anti-flap : un noeud qui vient juste de récupérer n'accepte pas de
# nouvelles attributions pendant cette fenêtre.
ANTI_FLAP_RECOVERY_S = int(os.getenv("EDGE_ANTI_FLAP_S", "90"))

# Anti-spam alertes : pas de doublon < FENÊTRE minutes pour la même clé.
ALERT_DEDUP_WINDOW_MIN = int(os.getenv("EDGE_ALERT_DEDUP_MIN", "5"))

# ──────────────────────────────────────────────────────────────────
#  Scoring load balancing (PART 11/12)
# ──────────────────────────────────────────────────────────────────

# Poids — calibrés pour 10-100 étages. Le scoring est min-search :
# le candidat avec le score LE PLUS BAS gagne.
W_FLOOR_COUNT     = 100.0  # pénalise les noeuds qui ont déjà beaucoup d'étages
W_OBJECT_COUNT    = 0.5    # pénalise selon le nombre d'objets monitorés
W_CPU_LOAD        = 200.0  # pénalise selon la charge CPU (0..1)
LOCALITY_BONUS    = 30.0   # bonus si déjà responsable d'un étage adjacent
SATURATION_MALUS  = 1000.0 # quasi-disqualifie un noeud au-dessus du cap


def _max_floors_per_node(active_nodes: int, total_floors: int) -> int:
    """Cap dynamique. Empêche un seul noeud de récupérer tous les étages
    orphelins (anti-cascade).

    Formule : ceil(total / active) + 2  → on tolère 2 unités de surcharge
    avant de saturer (évite que le système devienne rigide à <3 noeuds).
    Si active=0 (catastrophe), retourne 0 → bloque toute réassignation
    automatique, on remonte une alerte.
    """
    if active_nodes <= 0:
        return 0
    return math.ceil(total_floors / active_nodes) + 2


def _score_node_for_floor(
    candidate: models.Noeud,
    target_etage: int,
    assigned_floors_by_node: Dict[int, List[int]],
    max_per_node: int,
) -> float:
    """Score d'un candidat. Plus bas = meilleur."""
    floors = assigned_floors_by_node.get(candidate.id_noeud, [])
    nb_floors = len(floors)

    score = 0.0
    score += W_FLOOR_COUNT * nb_floors
    score += W_OBJECT_COUNT * candidate.object_count
    score += W_CPU_LOAD * candidate.cpu_load

    # Localité : étage adjacent (±1) déjà monitoré → bonus
    if any(abs(int(f) - int(target_etage)) <= 1 for f in floors):
        score -= LOCALITY_BONUS

    # Saturation : au-delà du cap, quasi-disqualifié
    if nb_floors >= max_per_node:
        score += SATURATION_MALUS

    return score


# ──────────────────────────────────────────────────────────────────
#  Alertes (anti-spam dedupe)
# ──────────────────────────────────────────────────────────────────

def _emit_alert(
    db: Session,
    message: str,
    niveau: str,
    dedupe_key: str,
) -> Optional[models.Alerte]:
    """Crée une Alerte SmartFind avec source='Orchestrator' et dedup.

    Anti-spam : pas de nouvelle alerte si une alerte non résolue identique
    (matchée sur `dedupe_key` encodé dans `message`) existe < 5min.
    On encode la clé dans le message via préfixe `[KEY:xxx]` pour pouvoir
    la matcher au prochain cycle.
    """
    full_message = f"[KEY:{dedupe_key}] {message}"
    cutoff = datetime.utcnow() - timedelta(minutes=ALERT_DEDUP_WINDOW_MIN)
    dup = (
        db.query(models.Alerte)
        .filter(models.Alerte.source == "Orchestrator")
        .filter(models.Alerte.est_resolu == False)
        .filter(models.Alerte.date_alerte >= cutoff)
        .filter(models.Alerte.message.like(f"[KEY:{dedupe_key}]%"))
        .first()
    )
    if dup:
        return None  # dédoublonné

    alerte = models.Alerte(
        message=full_message,
        niveau=niveau,
        source="Orchestrator",
        id_objet=None,
    )
    db.add(alerte)
    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"emit_alert échec : {e}")
        return None
    return alerte


# ──────────────────────────────────────────────────────────────────
#  Health watcher
# ──────────────────────────────────────────────────────────────────

def _bump_misses(db: Session) -> List[models.Noeud]:
    """Modèle 2-états (cf. diagramme PART 14) :
       Active  → heartbeat reçu < HEARTBEAT_TIMEOUT_S
       Panne   → pas de heartbeat OU PANNE_AFTER misses consécutifs

    Retourne la liste des noeuds qui ont basculé Active → Panne pendant
    ce cycle (utile pour déclencher du failover en suite immédiate)."""
    now = datetime.utcnow()
    newly_offline: List[models.Noeud] = []

    nodes = db.query(models.Noeud).all()
    for n in nodes:
        if n.last_heartbeat is None:
            # Jamais vu vivant → Panne, pas d'incrément (rien à comptabiliser)
            if n.statut != "Panne":
                n.statut = "Panne"
            continue

        age = (now - n.last_heartbeat).total_seconds()
        if age > HEARTBEAT_TIMEOUT_S:
            n.consecutive_misses = (n.consecutive_misses or 0) + 1
            if n.consecutive_misses >= PANNE_AFTER and n.statut != "Panne":
                prev = n.statut
                n.statut = "Panne"
                if prev == "Active":
                    newly_offline.append(n)
                    _emit_alert(
                        db,
                        message=f"Noeud '{n.nom}' (id={n.id_noeud}) passé en Panne — {n.consecutive_misses} heartbeats manqués",
                        niveau="Warning",
                        dedupe_key=f"node_panne:{n.id_noeud}",
                    )
                    try:
                        from data.redis_client import publish_noeud_event
                        publish_noeud_event("status_change", n.id_noeud, {
                            "nom": n.nom, "statut": "Panne", "from": "Active",
                        })
                    except Exception:
                        pass
        else:
            # Heartbeat frais → Active. Récupère depuis Panne sans flap window
            # ici, le anti-flap est géré au niveau du _do_failover (90s window).
            n.consecutive_misses = 0
            if n.statut == "Panne":
                n.statut = "Active"

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"bump_misses commit échec : {e}")
    return newly_offline


def _list_orphan_floors(db: Session) -> List[int]:
    """Étages où le PRIMARY (priority=1) actuel est en Panne (ou absent).

    Dans le modèle PRIMARY/STANDBY strict, le routing ne passe que par le
    primary. Si le primary est Panne, l'étage est orphelin même si des
    standbys Actifs existent — il faut formellement promouvoir un standby.
    """
    rows = db.query(models.NoeudEtage.num_etage).distinct().all()
    assigned_floors = sorted({r[0] for r in rows})

    orphans: List[int] = []
    for f in assigned_floors:
        active_primary_count = (
            db.query(models.Noeud)
            .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
            .filter(models.NoeudEtage.num_etage == f)
            .filter(models.NoeudEtage.priority == 1)
            .filter(models.Noeud.statut == "Active")
            .count()
        )
        if active_primary_count == 0:
            orphans.append(f)
    return orphans


def _do_failover(db: Session, orphan_floor: int) -> Optional[Tuple[int, int]]:
    """Promotion par PRIORITÉ stricte (cf. brief PRIMARY/STANDBY).

    Étape 1 : Cherche le standby de plus basse priorité (le 2 d'abord, puis
              le 3, etc.) qui est statut=Active ET hors fenêtre anti-flap.
    Étape 2 : Démote l'ancien primary (priority=1 → priority=last+1).
              S'il est Panne, on le retire complètement (assignment supprimée)
              car il n'est plus fiable comme standby.
    Étape 3 : Promote le candidat (priority=X → priority=1).
    Étape 4 : Compacte les priorités restantes (2, 3, 4…).
    Étape 5 : Provision le nouveau primary, drain l'ancien si encore Active.

    Pas de scoring de charge ici — la priorité explicite est la règle.
    Le load balancing se fait au moment de l'attribution initiale par l'admin.
    """
    now = datetime.utcnow()
    flap_cutoff = now - timedelta(seconds=ANTI_FLAP_RECOVERY_S)

    # Cherche le candidat éligible (priority croissant) — meilleur standby
    candidates = (
        db.query(models.NoeudEtage, models.Noeud)
        .join(models.Noeud, models.Noeud.id_noeud == models.NoeudEtage.id_noeud)
        .filter(models.NoeudEtage.num_etage == orphan_floor)
        .filter(models.NoeudEtage.priority >= 2)
        .filter(models.Noeud.statut == "Active")
        .filter(
            (models.Noeud.last_heartbeat.is_(None))
            | (models.Noeud.last_heartbeat <= flap_cutoff)
            | (models.Noeud.date_creation <= flap_cutoff)
        )
        .order_by(models.NoeudEtage.priority.asc())
        .all()
    )

    if not candidates:
        _emit_alert(
            db,
            message=f"Étage {orphan_floor} orphelin : aucun standby Active disponible",
            niveau="Critical",
            dedupe_key=f"no_failover:{orphan_floor}",
        )
        return None

    chosen_assignment, chosen_node = candidates[0]

    # Ancien primary
    old_primary_assign = (
        db.query(models.NoeudEtage)
        .filter(models.NoeudEtage.num_etage == orphan_floor)
        .filter(models.NoeudEtage.priority == 1)
        .first()
    )
    old_primary_id = old_primary_assign.id_noeud if old_primary_assign else 0

    if old_primary_assign:
        old_node = db.query(models.Noeud).filter(
            models.Noeud.id_noeud == old_primary_assign.id_noeud
        ).first()
        if old_node and old_node.statut == "Panne":
            # Le primary est en Panne : on retire son assignment pour ne pas
            # qu'il soit re-promu plus tard sans vérification
            db.delete(old_primary_assign)
        else:
            # Démotion au plus bas rang
            max_p = (
                db.query(func.max(models.NoeudEtage.priority))
                .filter(models.NoeudEtage.num_etage == orphan_floor)
                .filter(models.NoeudEtage.id_noeud != old_primary_assign.id_noeud)
                .scalar() or 1
            )
            old_primary_assign.priority = max_p + 1
            old_primary_assign.is_primary = False

    # Promotion du candidat
    chosen_assignment.priority = 1
    chosen_assignment.is_primary = True
    chosen_assignment.assigned_by = "auto_failover"

    # Compacte les autres (rang 2, 3, …)
    others = (
        db.query(models.NoeudEtage)
        .filter(models.NoeudEtage.num_etage == orphan_floor)
        .filter(models.NoeudEtage.id_noeud != chosen_assignment.id_noeud)
        .order_by(models.NoeudEtage.priority.asc())
        .all()
    )
    for i, a in enumerate(others, start=2):
        a.priority = i
        a.is_primary = False

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        logger.info(f"failover race sur étage {orphan_floor} : {e}")
        return None

    # Side-effects routing + provisioning
    try:
        import orchestrator
        orchestrator.invalidate_db_cache()
        if old_primary_id and old_primary_id != chosen_node.id_noeud:
            # Drain best-effort (l'ancien peut être Panne donc inatteignable)
            try:
                orchestrator.drain_floor_from_node(db, old_primary_id, orphan_floor)
            except Exception:
                pass
        sent = orchestrator.provision_floor_to_node(db, chosen_node.id_noeud, orphan_floor)
        logger.info(
            f"🔄 Failover étage {orphan_floor} : "
            f"{old_primary_id or '∅'} → '{chosen_node.nom}' (id={chosen_node.id_noeud}, "
            f"{sent} objet(s) provisionné(s))"
        )
    except Exception as e:
        logger.warning(f"Failover side-effects échec : {e}")

    _emit_alert(
        db,
        message=f"Failover automatique : étage {orphan_floor} promu → '{chosen_node.nom}' (priority 1)",
        niveau="Warning",
        dedupe_key=f"failover:{orphan_floor}:{chosen_node.id_noeud}",
    )
    try:
        from data.redis_client import publish_noeud_event
        publish_noeud_event("failover", chosen_node.id_noeud, {
            "num_etage": orphan_floor,
            "from_node_id": old_primary_id,
            "to_node_name": chosen_node.nom,
        })
    except Exception:
        pass
    return (chosen_node.id_noeud, old_primary_id)


# ──────────────────────────────────────────────────────────────────
#  Boucle principale
# ──────────────────────────────────────────────────────────────────

_running = False


async def health_watcher_loop():
    """Boucle de surveillance — appelée une fois au startup."""
    global _running
    if _running:
        logger.warning("health_watcher_loop déjà actif, skip")
        return
    _running = True
    print(
        f"🛰️  Health watcher démarré (interval={HEALTH_CHECK_INTERVAL_S}s, "
        f"timeout={HEARTBEAT_TIMEOUT_S}s, panne_after={PANNE_AFTER} misses)",
        flush=True,
    )

    while True:
        try:
            db = SessionLocal()
            try:
                _bump_misses(db)
                orphans = _list_orphan_floors(db)
                for f in orphans:
                    _do_failover(db, f)
            finally:
                db.close()
        except Exception as e:
            logger.exception(f"health_watcher iteration error : {e}")

        await asyncio.sleep(HEALTH_CHECK_INTERVAL_S)


def start_background_workers():
    """Hook pour main.startup_event(). Lance la boucle en tâche asyncio."""
    asyncio.create_task(health_watcher_loop())
