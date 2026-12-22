"""
Edge Nodes — Console de supervision (Admin).

Endpoints :
    GET    /admin/nodes                      → liste complète + assignments
    POST   /admin/nodes                      → création (admin)
    GET    /admin/nodes/{id}                 → détail
    PUT    /admin/nodes/{id}                 → MAJ infos (pas les attributions)
    DELETE /admin/nodes/{id}                 → suppression (avec garde anti-orphan)

    POST   /admin/nodes/{id}/floors          → attribuer un étage à ce noeud
    DELETE /admin/nodes/{id}/floors/{n}      → retirer un étage (anti-orphan)
    POST   /admin/nodes/{id}/floors/{n}/promote  → marquer is_primary=true

    GET    /admin/floor-attribution          → vue "par étage" : matrice +
                                                redondance + health + orphans

    POST   /admin/nodes/{id}/heartbeat       → heartbeat émis par le Edge
                                                (auth via X-Edge-Token, pas JWT)

Règle CRITIQUE (PART 9 du brief) :
    Aucune opération ne doit laisser un étage avec 0 noeud attribué une fois
    que l'étage a été assigné au moins une fois. La garde s'applique à :
      - DELETE /admin/nodes/{id}
      - DELETE /admin/nodes/{id}/floors/{n}
      - PUT (si jamais on étendait l'API pour réassigner — pour l'instant non).
"""
from __future__ import annotations
import hmac

import json
import logging
import re
import secrets
from datetime import datetime
from typing import List, Optional

# Regex MAC : 6 paires de hex séparées par ':' ou '-'.
# Accepte AA:BB:CC:DD:EE:FF, aa-bb-cc-dd-ee-ff, etc.
_MAC_PATTERN = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")


def _normalize_mac(raw: str) -> str:
    """Format canonique : lowercase, séparateur ':'.
    Lève HTTPException 400 si le format est invalide."""
    if not raw or not raw.strip():
        raise HTTPException(status_code=400, detail="L'adresse MAC est obligatoire")
    cleaned = raw.strip()
    if not _MAC_PATTERN.match(cleaned):
        raise HTTPException(
            status_code=400,
            detail="Format MAC invalide — attendu : XX:XX:XX:XX:XX:XX (hex)",
        )
    # Normalise : remplace '-' par ':' et lowercase
    return cleaned.replace("-", ":").lower()

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, status
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

import auth
from data import models, schemas
from data.database import get_db
from data.redis_client import publish_noeud_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/nodes", tags=["Edge Nodes (Admin)"])

def _node_token_ok(n, x_edge_token) -> bool:
    """Compare en temps constant ; un noeud sans token n'est jamais accepté."""
    expected = (n.token or "").strip()
    received = (x_edge_token or "").strip()
    return bool(expected) and hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8"))


# Router séparé pour /admin/floor-attribution — évite la collision avec
# /admin/nodes/{id_noeud}.
floor_router = APIRouter(prefix="/admin/floor-attribution", tags=["Edge Nodes (Admin)"])

# ─────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────

_VALID_STATUTS = {"Active", "Panne"}


def _load_node(db: Session, id_noeud: int) -> models.Noeud:
    n = (
        db.query(models.Noeud)
        .options(selectinload(models.Noeud.assignments))
        .filter(models.Noeud.id_noeud == id_noeud)
        .first()
    )
    if not n:
        raise HTTPException(status_code=404, detail="Noeud introuvable")
    return n


def _existing_floors(db: Session) -> List[int]:
    """Étages présents en BDD (table etages OU dérivés des salles).

    On ne se base PAS uniquement sur la table `etages` car certains
    déploiements peuplent surtout `salles.num_etage`. On prend l'union.
    """
    from_etages = {row[0] for row in db.query(models.Etage.num_etage).distinct().all() if row[0] is not None}
    from_salles = {row[0] for row in db.query(models.Salle.num_etage).distinct().all() if row[0] is not None}
    return sorted(from_etages | from_salles)


def _current_active_primary(db: Session, num_etage: int) -> Optional[models.Noeud]:
    """Retourne le noeud qui monitore activement cet étage (priority=1 ET Active).
    None si aucun (étage orphelin)."""
    return (
        db.query(models.Noeud)
        .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
        .filter(models.NoeudEtage.num_etage == num_etage)
        .filter(models.NoeudEtage.priority == 1)
        .filter(models.Noeud.statut == "Active")
        .first()
    )


def _next_priority(db: Session, num_etage: int) -> int:
    """Plus haute priorité existante + 1, minimum 2 (priority=1 réservé au primary)."""
    row = (
        db.query(func.max(models.NoeudEtage.priority))
        .filter(models.NoeudEtage.num_etage == num_etage)
        .first()
    )
    current_max = (row[0] or 0)
    return max(2, current_max + 1)


def _floors_monitored_by_others(
    db: Session, id_noeud: int, floors: List[int]
) -> List[int]:
    """Parmi `floors`, ceux qui ont AU MOINS UN AUTRE noeud monitorant.
    Retourne les étages qui restent couverts si on retire le noeud `id_noeud`.
    """
    if not floors:
        return []
    rows = (
        db.query(models.NoeudEtage.num_etage)
        .filter(
            models.NoeudEtage.num_etage.in_(floors),
            models.NoeudEtage.id_noeud != id_noeud,
        )
        .distinct()
        .all()
    )
    return [r[0] for r in rows]


def _orphan_floors_after(
    db: Session, id_noeud: int, removed_floors: Optional[List[int]] = None
) -> List[int]:
    """Étages qui deviendraient orphelins si on retirait `removed_floors` du
    noeud `id_noeud` (ou tous ses étages si `removed_floors=None`, cas DELETE
    complet).
    """
    if removed_floors is None:
        removed_floors = [
            a.num_etage
            for a in db.query(models.NoeudEtage)
            .filter(models.NoeudEtage.id_noeud == id_noeud)
            .all()
        ]
    if not removed_floors:
        return []
    safe = set(_floors_monitored_by_others(db, id_noeud, removed_floors))
    return [f for f in removed_floors if f not in safe]


def _normalize_node_status(n: models.Noeud) -> models.Noeud:
    """Rafraîchit `statut` à la lecture (modèle 2-états cf. PART 14).

    Évite d'afficher "Active" pour un noeud qui n'a plus émis depuis longtemps,
    au cas où le watcher de fond serait désactivé. Pas de commit — read-only.
    """
    if n.last_heartbeat is None:
        if n.statut != "Panne":
            n.statut = "Panne"
        return n
    age = (datetime.utcnow() - n.last_heartbeat).total_seconds()
    if age > 90 and n.statut == "Active":
        n.statut = "Panne"
    return n


# ─────────────────────────────────────────────────────────────────────
#  CRUD principal
# ─────────────────────────────────────────────────────────────────────

@router.get("", response_model=List[schemas.NoeudResponse])
def list_nodes(
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Liste complète des noeuds + leurs attributions."""
    nodes = (
        db.query(models.Noeud)
        .options(selectinload(models.Noeud.assignments))
        .order_by(models.Noeud.id_noeud.asc())
        .all()
    )
    for n in nodes:
        _normalize_node_status(n)
    return nodes


@router.post("", response_model=schemas.NoeudResponse, status_code=status.HTTP_201_CREATED)
def create_node(
    payload: schemas.NoeudCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Création + attribution étage principal + secondaires (optionnels).

    Garanties :
      - Pas de doublon de nom (UniqueConstraint BDD + check explicite).
      - L'étage principal est marqué is_primary=true.
      - Les étages additionnels sont is_primary=false.
      - Validation : l'étage cible doit exister (au moins une salle).
    """
    nom_clean = (payload.nom or "").strip()
    if not nom_clean:
        raise HTTPException(status_code=400, detail="Le nom du noeud est requis")
    if db.query(models.Noeud).filter(models.Noeud.nom == nom_clean).first():
        raise HTTPException(status_code=409, detail=f"Un noeud nommé '{nom_clean}' existe déjà")

    # MAC obligatoire + format strict + unicité
    mac_clean = _normalize_mac(payload.mac_adresse or "")
    if db.query(models.Noeud).filter(models.Noeud.mac_adresse == mac_clean).first():
        raise HTTPException(
            status_code=409,
            detail=f"Un noeud avec la MAC '{mac_clean}' existe déjà",
        )

    # Validation étages : doivent exister dans le bâtiment
    existing_floors = set(_existing_floors(db))
    requested = set(payload.additional_etages)
    if payload.primary_etage is not None:
        requested.add(payload.primary_etage)
    unknown = sorted(requested - existing_floors)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Étages inconnus en BDD : {unknown}",
        )

    # Port auto via séquence Postgres (jamais réutilisé) + token cryptographique.
    # On consomme la séquence dans une sous-transaction puis on l'ajoute à
    # l'objet à insérer. Si l'INSERT plante, on perd cette valeur de port —
    # acceptable (ce sont juste des entiers, pas critique).
    try:
        next_port = db.execute(text("SELECT nextval('noeuds_port_seq')")).scalar()
    except Exception:
        # Fallback si la séquence n'existe pas encore (cas extrême)
        max_port = db.query(func.max(models.Noeud.port)).scalar() or 9000
        next_port = int(max_port) + 1
    # Token prévisible pour la démo : `test{id_noeud}`. Posé après flush
    # car l'id_noeud n'est attribué qu'à l'insert. On insère d'abord avec
    # un placeholder aléatoire (unique) puis on le remplace dans la même
    # transaction. Avantage : facile à reproduire côté Edge (env var
    # EDGE_NODE_TOKEN=test2 / test3 / test4 …) sans manipuler des tokens
    # aléatoires de 32 caractères.
    placeholder_token = secrets.token_urlsafe(32)

    n = models.Noeud(
        nom=nom_clean,
        description=(payload.description or "").strip() or None,
        ip_adress=payload.ip_adress.strip(),
        port=int(next_port),
        token=placeholder_token,
        mac_adresse=mac_clean,  # déjà normalisé + validé + dédupliqué
        statut="Panne",  # passe Active au premier heartbeat
        created_by_admin=True,
    )
    db.add(n)
    try:
        db.flush()  # récupère id_noeud sans commit
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"Contrainte d'unicité violée : {e.orig}")

    # Remplace le placeholder par le token final test{id_noeud}.
    n.token = f"test{n.id_noeud}"

    # Étage principal — le noeud devient PRIMARY (priority=1) si l'étage
    # n'a pas déjà un primary actif ; sinon il est ajouté en standby au
    # rang suivant. C'est l'application de la règle "anti-orphan promotion".
    seen = set()
    if payload.primary_etage is not None:
        existing_primary = _current_active_primary(db, payload.primary_etage)
        if existing_primary is None:
            # Étage orphelin → ce noeud devient primary direct
            db.add(models.NoeudEtage(
                id_noeud=n.id_noeud,
                num_etage=payload.primary_etage,
                priority=1,
                is_primary=True,
                assigned_by="admin",
            ))
        else:
            # Étage déjà couvert → on demande primary mais existant garde,
            # ce noeud devient le standby de plus haute priorité disponible
            db.add(models.NoeudEtage(
                id_noeud=n.id_noeud,
                num_etage=payload.primary_etage,
                priority=_next_priority(db, payload.primary_etage),
                is_primary=False,
                assigned_by="admin",
            ))
        seen.add(payload.primary_etage)

    # Étages secondaires — toujours standby, sauf si étage orphelin
    for f in payload.additional_etages:
        if f in seen:
            continue
        seen.add(f)
        existing_primary = _current_active_primary(db, f)
        if existing_primary is None:
            # Auto-promotion : standby sur étage orphelin → primary direct
            db.add(models.NoeudEtage(
                id_noeud=n.id_noeud,
                num_etage=f,
                priority=1,
                is_primary=True,
                assigned_by="auto_promote",
            ))
        else:
            db.add(models.NoeudEtage(
                id_noeud=n.id_noeud,
                num_etage=f,
                priority=_next_priority(db, f),
                is_primary=False,
                assigned_by="admin",
            ))

    db.commit()
    db.refresh(n)
    logger.info(f"🆕 Noeud créé : id={n.id_noeud} nom='{n.nom}' étages={sorted(seen)}")

    # Provisionne les objets en ARRIÈRE-PLAN. Pourquoi background_task :
    #
    # provision_floor_to_node fait des appels HTTP synchrones vers l'Edge
    # avec un timeout de 5 s par objet. Si l'Edge n'est pas encore démarré
    # (cas typique à la création — l'admin enregistre d'abord le noeud puis
    # provisionne le PC physique), un étage avec 20 objets bloque le HTTP
    # response du backend pendant ~100 s. Le frontend reste alors coincé
    # sur "Création…" indéfiniment.
    #
    # En déportant en BackgroundTasks, la réponse HTTP part en <50 ms et
    # le provisioning continue en tâche de fond. Si l'Edge n'est pas
    # joignable, les warnings se logguent silencieusement et le prochain
    # cold-start (au restart backend OU au prochain heartbeat de l'Edge)
    # redéclenchera le provisioning.
    new_node_id = n.id_noeud
    etages_to_provision = [e for e in seen if e is not None]

    def _bg_provision(node_id: int, etages: list):
        from data.database import SessionLocal
        import orchestrator
        bg_db = SessionLocal()
        try:
            orchestrator.invalidate_db_cache()
            for etage in etages:
                try:
                    orchestrator.provision_floor_to_node(bg_db, node_id, etage)
                except Exception as e:
                    logger.warning(f"BG provisioning échec noeud {node_id} étage {etage} : {e}")
        finally:
            bg_db.close()

    background_tasks.add_task(_bg_provision, new_node_id, etages_to_provision)

    publish_noeud_event("created", n.id_noeud, {"nom": n.nom})
    return n


@router.get("/{id_noeud}", response_model=schemas.NoeudResponse)
def get_node(
    id_noeud: int,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    n = _load_node(db, id_noeud)
    _normalize_node_status(n)
    return n


@router.put("/{id_noeud}", response_model=schemas.NoeudResponse)
def update_node(
    id_noeud: int,
    payload: schemas.NoeudUpdate,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """MAJ des champs identité / réseau. Ne touche PAS aux attributions.
    Pour réassigner, utiliser /floors.

    Side-effects critiques quand l'IP change :
      - Invalidation du cache de routing (sinon les actions vont vers la
        vieille IP pendant 5s).
      - Re-provisioning des objets sur les étages où ce noeud est primary
        (l'Edge à la nouvelle IP démarre vide en RAM).
      - Reset des métriques heartbeat (last_heartbeat=NULL, statut=Panne)
        — le nouveau processus Edge doit redéclarer son pouls pour passer
        Active. Sinon on aurait un Active fantôme pointant vers nulle part.

    Side-effects quand la MAC change :
      - Le Edge tournant sur l'ancienne MAC échouera son heartbeat-by-mac
        (404). L'admin doit relancer le service Edge avec la nouvelle MAC.
      - Pas de drain spécial — la MAC ne sert pas au routage des actions.
    """
    n = _load_node(db, id_noeud)
    old_ip = (n.ip_adress or "").strip()
    old_mac = (n.mac_adresse or "").strip().lower()
    old_port = n.port

    if payload.nom is not None:
        new_name = payload.nom.strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="Nom vide invalide")
        if new_name != n.nom:
            clash = db.query(models.Noeud).filter(
                models.Noeud.nom == new_name,
                models.Noeud.id_noeud != id_noeud,
            ).first()
            if clash:
                raise HTTPException(status_code=409, detail=f"Nom '{new_name}' déjà pris")
            n.nom = new_name

    if payload.description is not None:
        n.description = payload.description.strip() or None
    if payload.ip_adress is not None:
        n.ip_adress = payload.ip_adress.strip()
    if payload.mac_adresse is not None:
        new_mac = _normalize_mac(payload.mac_adresse)
        if new_mac != old_mac:
            clash = db.query(models.Noeud).filter(
                models.Noeud.mac_adresse == new_mac,
                models.Noeud.id_noeud != id_noeud,
            ).first()
            if clash:
                raise HTTPException(status_code=409, detail=f"MAC '{new_mac}' déjà utilisée par un autre noeud")
            n.mac_adresse = new_mac

    new_ip = (n.ip_adress or "").strip()
    new_mac = (n.mac_adresse or "").strip().lower()
    ip_changed = new_ip != old_ip
    mac_changed = new_mac != old_mac

    # Si l'IP change : on ne sait pas si le Edge tourne déjà sur la nouvelle
    # IP. On force le noeud à Panne pour que l'admin ne croie pas que tout
    # va bien. Au prochain heartbeat-by-mac sur la nouvelle IP, le noeud
    # passera Active (cf. recovery dans _apply_heartbeat) et re-provisioning
    # auto.
    if ip_changed:
        n.statut = "Panne"
        n.last_heartbeat = None
        n.consecutive_misses = 0
        n.object_count = 0
        n.cpu_load = 0.0

    db.commit()
    db.refresh(n)

    # Side-effects en aval
    try:
        import orchestrator
        orchestrator.invalidate_db_cache()
    except Exception:
        pass

    # Publish event pour le frontend (rafraîchissement live)
    try:
        from data.redis_client import publish_noeud_event
        publish_noeud_event("updated", n.id_noeud, {
            "nom": n.nom, "ip_adress": new_ip, "mac_adresse": new_mac,
            "ip_changed": ip_changed, "mac_changed": mac_changed,
        })
    except Exception:
        pass

    return n


@router.delete("/{id_noeud}")
def delete_node(
    id_noeud: int,
    force: bool = False,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Suppression d'un noeud avec gestion automatique anti-orphan.

    Pour chaque étage où ce noeud était PRIMARY :
      - Si un standby existe → auto-promotion (priority=1)
      - Sinon → étage devient orphelin

    Refuse globalement (409) si au moins un étage deviendrait orphelin sans
    standby disponible, sauf si `force=true`.
    """
    n = _load_node(db, id_noeud)

    # Analyse étage par étage
    assignments_primary = [a for a in n.assignments if a.priority == 1]
    floors_with_standby: List[int] = []
    floors_orphan: List[int] = []
    for a in assignments_primary:
        standby_exists = (
            db.query(models.NoeudEtage)
            .filter(models.NoeudEtage.num_etage == a.num_etage)
            .filter(models.NoeudEtage.id_noeud != id_noeud)
            .count() > 0
        )
        (floors_with_standby if standby_exists else floors_orphan).append(a.num_etage)

    if floors_orphan and not force:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "would_orphan_floors",
                "message": "Cette suppression laisserait des étages sans monitoring.",
                "orphan_floors": floors_orphan,
            },
        )

    # Auto-promotion des standbys avant suppression
    promotions: List[dict] = []
    for f in floors_with_standby:
        next_candidate = (
            db.query(models.NoeudEtage)
            .filter(models.NoeudEtage.num_etage == f)
            .filter(models.NoeudEtage.id_noeud != id_noeud)
            .order_by(models.NoeudEtage.priority.asc())
            .first()
        )
        if next_candidate:
            next_candidate.priority = 1
            next_candidate.is_primary = True
            next_candidate.assigned_by = "auto_promote"
            promotions.append({"num_etage": f, "promoted_id_noeud": next_candidate.id_noeud})
            # Recompact les autres
            others = (
                db.query(models.NoeudEtage)
                .filter(models.NoeudEtage.num_etage == f)
                .filter(models.NoeudEtage.id_noeud != id_noeud)
                .filter(models.NoeudEtage.id_noeud != next_candidate.id_noeud)
                .order_by(models.NoeudEtage.priority.asc())
                .all()
            )
            for i, a in enumerate(others, start=2):
                a.priority = i
                a.is_primary = False

    db.delete(n)
    db.commit()
    logger.info(f"🗑️  Noeud {id_noeud} supprimé — promotions auto : {promotions}, orphelins : {floors_orphan}")

    # Provisionne les noeuds promus
    try:
        import orchestrator
        orchestrator.invalidate_db_cache()
        for p in promotions:
            orchestrator.provision_floor_to_node(db, p["promoted_id_noeud"], p["num_etage"])
    except Exception as e:
        logger.warning(f"delete_node provisioning échec : {e}")

    publish_noeud_event("deleted", id_noeud, {
        "auto_promotions": promotions, "orphan_floors": floors_orphan,
    })
    return {
        "deleted": True, "id_noeud": id_noeud,
        "auto_promotions": promotions,
        "orphan_floors_created": floors_orphan,
    }


# ─────────────────────────────────────────────────────────────────────
#  Attributions d'étages
# ─────────────────────────────────────────────────────────────────────

@router.post("/{id_noeud}/floors", response_model=schemas.NoeudResponse)
def assign_floor(
    id_noeud: int,
    payload: schemas.AssignFloorRequest,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Attribue un étage à ce noeud avec gestion automatique de la priorité :

    - Si l'étage n'a AUCUN primary actif (orphelin) : le noeud devient PRIMARY
      (priority=1) immédiatement et reçoit le provisioning des objets.
    - Sinon : le noeud devient STANDBY au rang `next_priority` (2, 3, …)
      sans provisioning.
    - Si `payload.is_primary=true` explicite et étage déjà couvert : on
      promeut ce noeud en priority=1, l'ancien primary est dépromote en
      priority=2 (swap). Drain + re-provisioning.

    Idempotent : si déjà attribué, on met à jour la priorité si demandée.
    """
    n = _load_node(db, id_noeud)
    existing_floors = set(_existing_floors(db))
    if payload.num_etage not in existing_floors:
        raise HTTPException(status_code=400, detail=f"Étage {payload.num_etage} inconnu en BDD")

    existing_assign = next((a for a in n.assignments if a.num_etage == payload.num_etage), None)
    current_primary = _current_active_primary(db, payload.num_etage)
    needs_provisioning = False
    old_primary_to_drain: Optional[int] = None

    if payload.is_primary:
        # Promotion explicite en primary
        if current_primary and current_primary.id_noeud != id_noeud:
            # Swap : ancien primary devient standby (priority=2, autres décalés)
            db.query(models.NoeudEtage).filter(
                models.NoeudEtage.num_etage == payload.num_etage,
                models.NoeudEtage.priority >= 2,
            ).update({"priority": models.NoeudEtage.priority + 1})
            old_assign = (
                db.query(models.NoeudEtage)
                .filter(models.NoeudEtage.id_noeud == current_primary.id_noeud)
                .filter(models.NoeudEtage.num_etage == payload.num_etage)
                .first()
            )
            if old_assign:
                old_assign.priority = 2
                old_assign.is_primary = False
                old_primary_to_drain = current_primary.id_noeud
        target_priority = 1
        target_is_primary = True
        needs_provisioning = True
    elif current_primary is None:
        # Anti-orphan auto-promotion
        target_priority = 1
        target_is_primary = True
        needs_provisioning = True
    else:
        # Standby au prochain rang
        target_priority = _next_priority(db, payload.num_etage) if existing_assign is None else existing_assign.priority
        target_is_primary = False

    if existing_assign:
        was_primary = existing_assign.priority == 1
        existing_assign.priority = target_priority
        existing_assign.is_primary = target_is_primary
        if target_is_primary and not was_primary:
            needs_provisioning = True
    else:
        db.add(models.NoeudEtage(
            id_noeud=id_noeud,
            num_etage=payload.num_etage,
            priority=target_priority,
            is_primary=target_is_primary,
            assigned_by="admin" if payload.is_primary else ("auto_promote" if current_primary is None else "admin"),
        ))

    db.commit()
    db.refresh(n)

    # Side-effects : drain + provisioning
    try:
        import orchestrator
        orchestrator.invalidate_db_cache()
        if old_primary_to_drain is not None:
            orchestrator.drain_floor_from_node(db, old_primary_to_drain, payload.num_etage)
        if needs_provisioning:
            orchestrator.provision_floor_to_node(db, id_noeud, payload.num_etage)
    except Exception as e:
        logger.warning(f"Provisioning assign-floor échec : {e}")
    publish_noeud_event("assigned", id_noeud, {
        "num_etage": payload.num_etage, "is_primary": target_is_primary,
    })
    return n


@router.delete("/{id_noeud}/floors/{num_etage}")
def unassign_floor(
    id_noeud: int,
    num_etage: int,
    force: bool = False,
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Retire un étage d'un noeud avec gestion intelligente :

    - Si le noeud est PRIMARY et qu'il existe un standby → auto-promotion
      du standby de plus haute priorité en PRIMARY (priority=1), drain
      des objets côté ancien, provisioning côté nouveau.
    - Si le noeud est PRIMARY et qu'AUCUN standby n'existe → refus (409
      `would_orphan_floor`) sauf si `force=true`.
    - Si le noeud est standby → retrait simple, les autres restent.
    """
    assignment = (
        db.query(models.NoeudEtage)
        .filter(
            models.NoeudEtage.id_noeud == id_noeud,
            models.NoeudEtage.num_etage == num_etage,
        )
        .first()
    )
    if not assignment:
        raise HTTPException(status_code=404, detail="Attribution introuvable")

    was_primary = assignment.priority == 1
    promoted_node_id: Optional[int] = None

    if was_primary:
        # Trouver le prochain candidat (priority=2 le plus bas, statut Active)
        next_candidate = (
            db.query(models.NoeudEtage)
            .join(models.Noeud, models.Noeud.id_noeud == models.NoeudEtage.id_noeud)
            .filter(models.NoeudEtage.num_etage == num_etage)
            .filter(models.NoeudEtage.id_noeud != id_noeud)
            .order_by(models.NoeudEtage.priority.asc())
            .first()
        )
        if next_candidate is None:
            if not force:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "would_orphan_floor",
                        "message": f"L'étage {num_etage} doit rester surveillé par au moins un noeud.",
                        "num_etage": num_etage,
                    },
                )
        else:
            # Promotion : ce standby devient primary
            next_candidate.priority = 1
            next_candidate.is_primary = True
            next_candidate.assigned_by = "auto_promote"
            promoted_node_id = next_candidate.id_noeud
            # Recalibre les priorités restantes (compacte 2, 3, …)
            others = (
                db.query(models.NoeudEtage)
                .filter(models.NoeudEtage.num_etage == num_etage)
                .filter(models.NoeudEtage.id_noeud != id_noeud)
                .filter(models.NoeudEtage.id_noeud != next_candidate.id_noeud)
                .order_by(models.NoeudEtage.priority.asc())
                .all()
            )
            for i, a in enumerate(others, start=2):
                a.priority = i
                a.is_primary = False

    db.delete(assignment)
    db.commit()
    logger.info(f"➖ Étage {num_etage} retiré du noeud {id_noeud} (was_primary={was_primary}, promoted={promoted_node_id})")

    # Side effects
    try:
        import orchestrator
        orchestrator.invalidate_db_cache()
        if was_primary:
            # Drain l'ancien primary (l'objet n'est plus à lui)
            orchestrator.drain_floor_from_node(db, id_noeud, num_etage)
            if promoted_node_id is not None:
                orchestrator.provision_floor_to_node(db, promoted_node_id, num_etage)
    except Exception as e:
        logger.warning(f"unassign_floor side-effects échec : {e}")

    publish_noeud_event("unassigned", id_noeud, {
        "num_etage": num_etage, "promoted_id_noeud": promoted_node_id,
    })
    return {
        "removed": True, "num_etage": num_etage, "id_noeud": id_noeud,
        "was_primary": was_primary, "promoted_id_noeud": promoted_node_id,
        "now_orphan": was_primary and promoted_node_id is None,
    }


# ─────────────────────────────────────────────────────────────────────
#  Vue 'Floor Attribution' (PART 8)
# ─────────────────────────────────────────────────────────────────────

@floor_router.get("", response_model=schemas.FloorAttributionResponse)
def floor_attribution(
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Matrice des étages × noeuds. Retourne :
      - pour chaque étage : la liste de ses noeuds + redondance + health
      - le nombre d'étages orphelins
      - un récap global (total / active)
    """
    floors = _existing_floors(db)
    nodes = (
        db.query(models.Noeud)
        .options(selectinload(models.Noeud.assignments))
        .all()
    )
    for n in nodes:
        _normalize_node_status(n)

    by_floor = {f: [] for f in floors}
    for n in nodes:
        for a in n.assignments:
            if a.num_etage in by_floor:
                by_floor[a.num_etage].append(n)

    etage_names = {
        e.num_etage: getattr(e, "nom_etage", None) or f"Étage {e.num_etage}"
        for e in db.query(models.Etage).all()
    }

    entries = []
    orphan_count = 0
    for f in floors:
        ns = by_floor[f]
        active = [n for n in ns if n.statut == "Active"]
        redundancy = len(active)
        if not ns:
            health = "Orphan"
            orphan_count += 1
        elif redundancy == 0:
            # Tous les noeuds attribués sont en Panne → à risque
            health = "At-Risk"
        else:
            # Au moins un Active → OK (redondance = nb de noeuds actifs)
            health = "OK"

        entries.append(schemas.FloorAttributionEntry(
            num_etage=f,
            nom_etage=etage_names.get(f, f"Étage {f}"),
            noeuds=ns,
            redundancy=redundancy,
            health=health,
        ))

    return schemas.FloorAttributionResponse(
        floors=entries,
        orphan_count=orphan_count,
        total_nodes=len(nodes),
        active_nodes=sum(1 for n in nodes if n.statut == "Active"),
    )


# ─────────────────────────────────────────────────────────────────────
#  Heartbeat depuis l'Edge — pas de JWT, juste X-Edge-Token
# ─────────────────────────────────────────────────────────────────────

@floor_router.get("/status-banner")
def first_boot_banner(
    db: Session = Depends(get_db),
    current_admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """Endpoint léger pour le frontend admin — renvoie l'info à afficher
    en bannière sur le dashboard (PART 2 du brief PFE) :

        {
          "show_banner": true,
          "total_nodes": 2,
          "orphan_floors": [0, 1, 2],
          "message": "Vous avez 2 noeuds mais 3 étages non monitorés"
        }

    `show_banner` est true SSI au moins un étage est orphelin OU au moins un
    noeud n'a aucune attribution (cas seed initial). L'admin peut ainsi
    afficher le bandeau "Configure Floor Attribution" tant qu'il reste du
    travail d'attribution à faire.
    """
    floors = _existing_floors(db)
    nodes = (
        db.query(models.Noeud)
        .options(selectinload(models.Noeud.assignments))
        .all()
    )
    for n in nodes:
        _normalize_node_status(n)

    assigned_floors = {a.num_etage for n in nodes for a in n.assignments}
    orphan_floors = [f for f in floors if f not in assigned_floors]
    nodes_without_assignments = [n.nom for n in nodes if not n.assignments]

    show = bool(orphan_floors or nodes_without_assignments)
    message_parts = []
    if nodes_without_assignments:
        message_parts.append(
            f"{len(nodes_without_assignments)} noeud(s) sans étage attribué : "
            + ", ".join(nodes_without_assignments)
        )
    if orphan_floors:
        message_parts.append(f"{len(orphan_floors)} étage(s) non monitoré(s) : {orphan_floors}")

    return {
        "show_banner": show,
        "total_nodes": len(nodes),
        "active_nodes": sum(1 for n in nodes if n.statut == "Active"),
        "orphan_floors": orphan_floors,
        "nodes_without_assignments": nodes_without_assignments,
        "message": " · ".join(message_parts) if message_parts else "Tous les étages sont monitorés.",
    }


def _apply_heartbeat(n: models.Noeud, payload: schemas.NodeHeartbeatPayload, db: Session) -> dict:
    """Logique commune : applique un heartbeat sur un Noeud déjà résolu.
    Réutilisée par les 2 endpoints (par id et par MAC).

    Edge restart recovery (cf. brief) : si le noeud transite Panne → Active,
    on déclenche un re-provisioning de TOUS ses étages PRIMARY. Le Edge
    redémarré peut avoir perdu son état RAM ; on lui re-pousse les objets
    pour qu'il puisse les monitorer immédiatement.

    Publie aussi un événement WebSocket pour rafraîchir l'UI admin en live.
    """
    was_panne = (n.statut == "Panne")
    n.last_heartbeat = datetime.utcnow()
    n.consecutive_misses = 0
    if payload.cpu_load is not None:
        n.cpu_load = max(0.0, min(1.0, payload.cpu_load))
    if payload.object_count is not None:
        n.object_count = max(0, payload.object_count)
    if payload.etat_ressources is not None:
        n.etat_ressources = payload.etat_ressources
    if was_panne:
        n.statut = "Active"
    db.commit()

    # Auto-recovery : re-pousse les objets de chaque étage où ce noeud est
    # primary dans 2 cas :
    #   1. Le noeud transite Panne → Active (cas restart Edge)
    #   2. Le noeud rapporte object_count=0 alors qu'il devrait monitorer
    #      des objets (cas RAM vidée mais heartbeats jamais coupés)
    # Best-effort, idempotent côté Edge (provision_bulk fait du MERGE).
    primary_floors = [a.num_etage for a in n.assignments if a.priority == 1]
    edge_reported_count = payload.object_count or 0

    # Calcul des objets attendus pour ce noeud
    expected_count = 0
    if primary_floors:
        from sqlalchemy import func as _func
        expected_count = (
            db.query(_func.count(models.Objet.id_objet))
            .join(models.Salle, models.Salle.id_salle == models.Objet.id_salle)
            .filter(models.Salle.num_etage.in_(primary_floors))
            .scalar() or 0
        )

    needs_resync = was_panne or (expected_count > 0 and edge_reported_count == 0)

    if needs_resync and primary_floors:
        try:
            import orchestrator
            for etage in primary_floors:
                orchestrator.provision_floor_to_node(db, n.id_noeud, etage)
            reason = "panne→active" if was_panne else f"object_count mismatch ({edge_reported_count}/{expected_count})"
            logger.info(
                f"♻️  Edge recovery '{n.nom}' [{reason}] : re-provision étages {primary_floors}"
            )
        except Exception as e:
            logger.warning(f"Edge recovery échec pour noeud {n.id_noeud} : {e}")

    if was_panne:
        publish_noeud_event("status_change", n.id_noeud, {
            "nom": n.nom, "statut": "Active", "from": "Panne",
        })

    return {"ok": True, "id_noeud": n.id_noeud, "nom": n.nom, "statut": n.statut}


@router.post("/heartbeat-by-mac/{mac}")
def receive_heartbeat_by_mac(
    mac: str,
    payload: schemas.NodeHeartbeatPayload,
    x_edge_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Endpoint principal pour les Edge Nodes — auth + résolution par MAC.

    Avantage vs id_noeud : la MAC est l'identité stable et naturelle d'un
    Edge Node, connue au boot via env var. L'Edge n'a pas besoin de connaître
    son `id_noeud` (qui est interne au central et change selon la BDD).

    Sécurité : le token X-Edge-Token doit matcher celui stocké côté central
    lors de la création du noeud. Sans token valide → 401, même si la MAC
    correspond à un noeud existant (anti-spoofing).
    """
    try:
        mac_clean = _normalize_mac(mac)
    except HTTPException:
        raise HTTPException(status_code=400, detail="Format MAC invalide dans l'URL")

    n = db.query(models.Noeud).filter(models.Noeud.mac_adresse == mac_clean).first()
    if not n:
        raise HTTPException(status_code=404, detail=f"Aucun noeud enregistré avec la MAC {mac_clean}")
    if not _node_token_ok(n, x_edge_token):
        raise HTTPException(status_code=401, detail="X-Edge-Token invalide")

    return _apply_heartbeat(n, payload, db)


@router.post("/{id_noeud}/heartbeat")
def receive_heartbeat(
    id_noeud: int,
    payload: schemas.NodeHeartbeatPayload,
    x_edge_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Variante legacy par id_noeud — gardée pour compat. Préférer
    /admin/nodes/heartbeat-by-mac/{mac} qui ne dépend pas de l'id interne."""
    n = db.query(models.Noeud).filter(models.Noeud.id_noeud == id_noeud).first()
    if not n:
        raise HTTPException(status_code=404, detail="Noeud inconnu")
    if not _node_token_ok(n, x_edge_token):
        raise HTTPException(status_code=401, detail="X-Edge-Token invalide")
    return _apply_heartbeat(n, payload, db)
