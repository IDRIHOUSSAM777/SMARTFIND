"""
Orchestrator — Aiguilleur dynamique central → Edge Nodes.

Architecture cible (cf. memory/project_edge_nodes_architecture.md) :
- Le serveur central NE STOCKE PAS la cartographie zone → Edge en BDD.
  Tout est piloté par variables d'environnement (infrastructure pure).
- Les Edge Nodes sont les ouvriers : ils écoutent les heartbeats de leurs
  objets et exécutent les commandes.
- Le central reste stateless quant aux objets — la BDD reste la source
  unique de vérité métier.

Configuration attendue (variables d'environnement) :

    EDGE_NODE_FLOORS='{"0": "http://10.0.0.10:9001",
                       "1": "http://10.0.0.11:9001",
                       "2": "http://10.0.0.12:9001"}'
    EDGE_NODE_TOKEN=<secret partagé>
    EDGE_NODE_TIMEOUT=5            # secondes (défaut)

Si `EDGE_NODE_FLOORS` est absent ou vide, toutes les fonctions de ce
module sont des no-ops : le système se comporte comme avant la migration
(rétro-compatibilité totale, pour pouvoir activer progressivement).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────
#  Configuration — chargée au boot, relisible via reload_config()
# ──────────────────────────────────────────────────────────────────

_FLOORS_MAP: Dict[int, str] = {}
_DEVICE_LOCATION_REGISTRY: Dict[int, int] = {} # id_objet -> num_etage
_TOKEN: str = ""
_TIMEOUT: float = 5.0


def reload_config() -> None:
    """Recharge la config depuis l'environnement. À appeler après un
    changement de var env (rare en prod) ou pour les tests."""
    global _FLOORS_MAP, _TOKEN, _TIMEOUT

    raw = os.getenv("EDGE_NODE_FLOORS", "").strip()
    parsed: Dict[int, str] = {}
    if raw:
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                logger.warning(f"EDGE_NODE_FLOORS doit être un objet JSON, pas {type(data).__name__}")
            else:
                for k, v in data.items():
                    try:
                        parsed[int(k)] = str(v).rstrip("/")
                    except (TypeError, ValueError):
                        logger.warning(f"EDGE_NODE_FLOORS : clé invalide '{k}' (entier attendu)")
        except json.JSONDecodeError as e:
            logger.error(f"EDGE_NODE_FLOORS JSON invalide : {e}")

    _FLOORS_MAP = parsed
    _TOKEN = os.getenv("EDGE_NODE_TOKEN", "").strip()
    try:
        _TIMEOUT = float(os.getenv("EDGE_NODE_TIMEOUT", "5"))
    except ValueError:
        _TIMEOUT = 5.0

    if _FLOORS_MAP:
        logger.info(f"🛰️  Edge Nodes configurés : {len(_FLOORS_MAP)} zone(s) → {_FLOORS_MAP}")
    else:
        logger.info("🛰️  Aucun Edge Node configuré (EDGE_NODE_FLOORS vide) — orchestrator en mode no-op.")


reload_config()


def is_enabled() -> bool:
    """True si au moins un Edge Node est configuré (BDD ou env).

    On regarde la BDD en cache pour éviter une requête à chaque dispatch.
    Si la cache est vide (premier appel), on tombe sur le fallback env.
    """
    if _FLOORS_MAP:
        return True
    try:
        from data.database import SessionLocal
        from data import models
        db = SessionLocal()
        try:
            return db.query(models.Noeud).count() > 0
        finally:
            db.close()
    except Exception:
        return False


def resolve_edge_url(num_etage: Optional[int]) -> Optional[str]:
    """Renvoie l'URL de base du Edge Node responsable d'un étage donné.

    Stratégie de résolution :
      1. **BDD** (source de vérité depuis l'architecture dynamique) : on
         interroge la table `noeud_etages` et on prend le primary actif ;
         à défaut, n'importe quel autre noeud actif assigné à l'étage.
      2. **Cache** 5 s pour éviter de hammerer la BDD à chaque dispatch.
      3. **Fallback env** (`EDGE_NODE_FLOORS`) — utile pour la migration
         progressive : si aucun noeud BDD n'est attribué, on retombe sur
         la config statique. Comportement rétro-compatible.

    Retourne `None` si aucun Edge n'est joignable → le dispatcher tombera
    sur l'appel direct au device (legacy / démo locale).
    """
    if num_etage is None:
        return None
    try:
        key = int(num_etage)
    except (TypeError, ValueError):
        return None

    # 1. BDD (cache TTL 5s)
    url_db = _resolve_edge_url_from_db(key)
    if url_db:
        return url_db

    # 2. Fallback env legacy
    return _FLOORS_MAP.get(key)


# ──────────────────────────────────────────────────────────────────
#  Résolution BDD-aware (Phase 3)
# ──────────────────────────────────────────────────────────────────

import time as _time
import threading as _threading

# Cache (num_etage → (url, expires_at)). Réécrit toutes les 5 s.
# Lecture concurrente : un dict CPython est thread-safe pour get/set
# de clés indépendantes, et on accepte un léger TOCTOU sur l'expiration
# (au pire on relit la BDD un cycle de plus).
_DB_URL_CACHE: Dict[int, tuple] = {}
_DB_URL_CACHE_TTL = 5.0  # secondes
_DB_URL_CACHE_LOCK = _threading.Lock()


def _resolve_edge_url_from_db(num_etage: int) -> Optional[str]:
    """Routing strict en mode PRIMARY/STANDBY :
       SEUL le primary (priority=1) ACTIF reçoit le trafic.

    Si le primary est en Panne, on retourne None — le failover va se
    déclencher dans le cycle suivant du health watcher, qui promouvera
    automatiquement le standby de priority=2 en priority=1. Pas de
    routing vers un standby tant qu'il n'est pas formellement promu.
    """
    now = _time.monotonic()
    cached = _DB_URL_CACHE.get(num_etage)
    if cached and cached[1] > now:
        return cached[0]

    try:
        from data.database import SessionLocal
        from data import models
        db = SessionLocal()
        try:
            q = (
                db.query(models.Noeud)
                .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
                .filter(models.NoeudEtage.num_etage == num_etage)
                .filter(models.NoeudEtage.priority == 1)   # PRIMARY uniquement
                .filter(models.Noeud.statut == "Active")
                .first()
            )
            url = None
            if q is not None:
                ip = (q.ip_adress or "").strip()
                if ip:
                    url = f"http://{ip}:{q.port or 9001}"
            with _DB_URL_CACHE_LOCK:
                _DB_URL_CACHE[num_etage] = (url, now + _DB_URL_CACHE_TTL)
            return url
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"resolve_edge_url BDD échec étage {num_etage} : {e}")
        return None


def _active_primary_for_floor(db_session, num_etage: int):
    """Renvoie (Noeud, url) du primary actif d'un étage, ou (None, None)."""
    try:
        from data import models
        node = (
            db_session.query(models.Noeud)
            .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
            .filter(models.NoeudEtage.num_etage == num_etage)
            .filter(models.NoeudEtage.priority == 1)
            .filter(models.Noeud.statut == "Active")
            .first()
        )
        if not node:
            return None, None
        ip = (node.ip_adress or "").strip()
        if not ip:
            return None, None
        return node, f"http://{ip}:{node.port or 9001}"
    except Exception as e:
        logger.warning(f"_active_primary_for_floor échec : {e}")
        return None, None


def provision_object(db_session, obj) -> bool:
    """Pousse un seul objet au primary actif de son étage. Hook lifecycle :
    appelé après POST /objets/."""
    try:
        from data import models
        salle = getattr(obj, "salle", None) or db_session.query(models.Salle).filter(
            models.Salle.id_salle == obj.id_salle
        ).first()
        if not salle or salle.num_etage is None:
            return False
        node, url = _active_primary_for_floor(db_session, int(salle.num_etage))
        if not node:
            logger.info(f"provision_object {obj.id_objet} : pas de primary actif étage {salle.num_etage}")
            return False
        ok = _post(url, "/provision/objet", _serialize_objet(obj), token=(node.token or "").strip())
        if ok:
            logger.info(f"➕ Objet {obj.id_objet} provisionné → {node.nom} (étage {salle.num_etage})")
        return ok
    except Exception as e:
        logger.warning(f"provision_object échec : {e}")
        return False


def deprovision_object(db_session, id_objet: int, num_etage: Optional[int]) -> bool:
    """Retire un objet du primary actif de son étage. Hook lifecycle :
    appelé avant DELETE /objets/{id}."""
    if num_etage is None:
        return False
    try:
        node, url = _active_primary_for_floor(db_session, int(num_etage))
        if not node:
            return False
        ok = _delete(url, f"/provision/objet/{id_objet}", token=(node.token or "").strip())
        if ok:
            logger.info(f"➖ Objet {id_objet} dé-provisionné de {node.nom} (étage {num_etage})")
        return ok
    except Exception as e:
        logger.warning(f"deprovision_object échec : {e}")
        return False


def move_object(db_session, obj, old_num_etage: Optional[int]) -> bool:
    """Bascule un objet d'un étage à un autre : drain depuis l'ancien primary,
    push vers le nouveau. Hook lifecycle : appelé après PUT /objets/{id}
    si l'étage de l'objet a changé.
    """
    try:
        from data import models
        salle = getattr(obj, "salle", None) or db_session.query(models.Salle).filter(
            models.Salle.id_salle == obj.id_salle
        ).first()
        new_etage = int(salle.num_etage) if salle and salle.num_etage is not None else None
        if old_num_etage == new_etage:
            return False  # rien à faire
        ok_drain = True
        if old_num_etage is not None:
            ok_drain = deprovision_object(db_session, obj.id_objet, old_num_etage)
        ok_push = False
        if new_etage is not None:
            ok_push = provision_object(db_session, obj)
        return ok_drain and ok_push
    except Exception as e:
        logger.warning(f"move_object échec : {e}")
        return False


def drain_floor_from_node(db_session, id_noeud: int, num_etage: int) -> int:
    """Envoie un DELETE /provision/objet/{id} pour chaque objet de
    `num_etage` à l'Edge `id_noeud`. Utilisé quand un noeud cesse d'être
    primary (swap, retrait, démotion par failover).

    Retourne le nombre de drains effectués (best-effort).
    """
    try:
        from data import models
        node = db_session.query(models.Noeud).filter(models.Noeud.id_noeud == id_noeud).first()
        if not node:
            return 0
        ip = (node.ip_adress or "").strip()
        if not ip:
            return 0
        url = f"http://{ip}:{node.port or 9001}"
        node_token = (node.token or "").strip()

        objets = (
            db_session.query(models.Objet)
            .join(models.Salle, models.Salle.id_salle == models.Objet.id_salle)
            .filter(models.Salle.num_etage == num_etage)
            .all()
        )
        if not objets:
            return 0

        drained = 0
        for obj in objets:
            try:
                if _delete(url, f"/provision/objet/{obj.id_objet}", token=node_token):
                    drained += 1
            except Exception as e:
                logger.warning(f"drain objet {obj.id_objet} → {url} échec : {e}")
        logger.info(f"💧 Drainé {drained}/{len(objets)} objet(s) de l'étage {num_etage} depuis noeud {node.nom}")
        return drained
    except Exception as e:
        logger.warning(f"drain_floor_from_node échec : {e}")
        return 0


def invalidate_db_cache():
    """À appeler après tout changement d'assignation pour forcer la
    relecture immédiate (admin modifie un noeud → router prêt à router
    sans attendre 5 s)."""
    with _DB_URL_CACHE_LOCK:
        _DB_URL_CACHE.clear()


def resolve_edge_url_and_token(num_etage: Optional[int]) -> tuple:
    """Comme resolve_edge_url mais renvoie aussi le token du noeud cible.
    Critique pour le dispatcher : chaque noeud a son propre token
    auto-généré, le dispatcher doit utiliser le bon, pas le token global.

    Retourne (url, token) ou (None, None) si pas de primary actif.
    """
    if num_etage is None:
        return (None, None)
    try:
        key = int(num_etage)
    except (TypeError, ValueError):
        return (None, None)
    try:
        from data.database import SessionLocal
        from data import models
        db = SessionLocal()
        try:
            node = (
                db.query(models.Noeud)
                .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
                .filter(models.NoeudEtage.num_etage == key)
                .filter(models.NoeudEtage.priority == 1)
                .filter(models.Noeud.statut == "Active")
                .first()
            )
            if not node:
                return (None, None)
            ip = (node.ip_adress or "").strip()
            if not ip:
                return (None, None)
            return (f"http://{ip}:{node.port or 9001}", (node.token or "").strip())
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"resolve_edge_url_and_token échec : {e}")
        return (None, None)


def provision_floor_to_node(db_session, id_noeud: int, num_etage: int) -> int:
    """Envoie tous les objets de `num_etage` au Edge identifié par `id_noeud`
    via /provision/objet. Utilisé après :
      - création d'un noeud + assignation d'étage (admin)
      - failover automatique (orchestrateur)
      - assignation manuelle d'un étage à un noeud existant

    Retourne le nombre d'objets effectivement provisionnés (0 si Edge
    injoignable ou pas d'objets sur l'étage).
    """
    try:
        from data import models
        node = db_session.query(models.Noeud).filter(models.Noeud.id_noeud == id_noeud).first()
        if not node:
            logger.warning(f"provision_floor_to_node : noeud {id_noeud} introuvable")
            return 0
        ip = (node.ip_adress or "").strip()
        if not ip:
            return 0
        url = f"http://{ip}:{node.port or 9001}"
        node_token = (node.token or "").strip()

        # Récupère les objets de l'étage cible (via la salle)
        objets = (
            db_session.query(models.Objet)
            .join(models.Salle, models.Salle.id_salle == models.Objet.id_salle)
            .filter(models.Salle.num_etage == num_etage)
            .all()
        )
        if not objets:
            return 0

        sent = 0
        for obj in objets:
            try:
                payload = _serialize_objet(obj)
                ok = _post(url, "/provision/objet", payload, token=node_token)
                if ok:
                    sent += 1
            except Exception as e:
                logger.warning(f"provision objet {obj.id_objet} → {url} échec : {e}")
        logger.info(f"📡 Provisionné {sent}/{len(objets)} objet(s) de l'étage {num_etage} vers noeud {node.nom} ({url})")
        return sent
    except Exception as e:
        logger.warning(f"provision_floor_to_node échec : {e}")
        return 0


def all_edge_urls() -> Dict[int, str]:
    """Snapshot de la cartographie BDD ∪ env (BDD prioritaire). Utile
    pour le cold-start bulk provisioning. Lit la BDD à chaque appel —
    pas un hot-path (appelé seulement au démarrage)."""
    result: Dict[int, str] = dict(_FLOORS_MAP)
    try:
        from data.database import SessionLocal
        from data import models
        db = SessionLocal()
        try:
            rows = (
                db.query(models.Noeud, models.NoeudEtage.num_etage)
                .join(models.NoeudEtage, models.NoeudEtage.id_noeud == models.Noeud.id_noeud)
                .all()
            )
            for n, num in rows:
                ip = (n.ip_adress or "").strip()
                if ip and num is not None:
                    result[int(num)] = f"http://{ip}:{n.port or 9001}"
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"all_edge_urls BDD échec : {e}")
    return result


# ──────────────────────────────────────────────────────────────────
#  Sérialisation Objet → payload Edge
# ──────────────────────────────────────────────────────────────────

def _serialize_objet(obj) -> Dict[str, Any]:
    """Représentation minimale d'un objet pour le Edge Node. Volontairement
    réduite : le Edge n'a besoin que de l'identité, du MAC, de l'IP, et du
    type pour le heartbeat + le routage de commandes."""
    salle = getattr(obj, "salle", None)
    return {
        "id_objet":    obj.id_objet,
        "nom_model":   obj.nom_model,
        "type_objet":  obj.type_objet,
        "nom_marque":  obj.nom_marque,
        "mac_adresse": obj.mac_adresse,
        "ip_adress":   obj.ip_adress,
        "id_salle":    obj.id_salle,
        "num_etage":   getattr(salle, "num_etage", None) if salle else None,
        "supports_wol": bool(getattr(obj, "supports_wol", False)),
    }


# ──────────────────────────────────────────────────────────────────
#  Appels HTTP vers les Edge Nodes
# ──────────────────────────────────────────────────────────────────

def _headers(token: Optional[str] = None) -> Dict[str, str]:
    """En-têtes pour les appels Edge. `token` (le token spécifique du nœud
    cible) prime sur le _TOKEN global legacy. Chaque nœud ayant son propre
    token auto-généré en BDD, c'est celui-là qu'il faut envoyer — pas le
    token env-var qui ne matchera jamais."""
    h = {"Content-Type": "application/json"}
    effective = (token or "").strip() or _TOKEN
    if effective:
        h["X-Edge-Token"] = effective
    return h


def _post(url: str, path: str, payload: Any, token: Optional[str] = None) -> bool:
    """POST best-effort vers un Edge Node. Renvoie True si 2xx, False
    sinon. N'attrape JAMAIS d'exception au point de bloquer l'appelant —
    une panne d'Edge ne doit pas casser une opération métier."""
    full = f"{url.rstrip('/')}{path}"
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.post(full, json=payload, headers=_headers(token))
        if 200 <= resp.status_code < 300:
            return True
        logger.warning(f"⚠️  Edge {full} → HTTP {resp.status_code} : {resp.text[:200]}")
        return False
    except httpx.RequestError as e:
        logger.warning(f"⚠️  Edge {full} injoignable : {e}")
        return False
    except Exception as e:  # défense en profondeur
        logger.error(f"⚠️  Edge {full} erreur inattendue : {e}")
        return False


def _delete(url: str, path: str, token: Optional[str] = None) -> bool:
    full = f"{url.rstrip('/')}{path}"
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.delete(full, headers=_headers(token))
        if 200 <= resp.status_code < 300 or resp.status_code == 404:
            # 404 = idempotent (déjà absent) → succès
            return True
        logger.warning(f"⚠️  Edge {full} DELETE → HTTP {resp.status_code} : {resp.text[:200]}")
        return False
    except httpx.RequestError as e:
        logger.warning(f"⚠️  Edge {full} DELETE injoignable : {e}")
        return False


# ──────────────────────────────────────────────────────────────────
#  API publique — appelée par les routers et le startup hook
# ──────────────────────────────────────────────────────────────────

def provision(obj) -> bool:
    """Annonce un nouvel objet au Edge Node de sa zone.
    No-op si pas de config Edge ou si l'objet n'a pas de salle/étage."""
    if not is_enabled():
        return True
    salle = getattr(obj, "salle", None)
    num_etage = getattr(salle, "num_etage", None) if salle else None
    url = resolve_edge_url(num_etage)
    if not url:
        logger.debug(f"provision({obj.id_objet}) : pas d'Edge pour étage {num_etage}")
        return True  # gracieux — pas d'Edge configuré pour cette zone
    
    ok = _post(url, "/provision/objet", _serialize_objet(obj))
    if ok:
        _DEVICE_LOCATION_REGISTRY[obj.id_objet] = num_etage
    return ok


def deprovision(id_objet: int, num_etage: Optional[int]) -> bool:
    """Retire un objet du Edge Node de sa (ancienne) zone.
    On passe explicitement num_etage car l'objet sera supprimé de la BDD
    juste après — on ne peut plus relire sa salle après coup."""
    if not is_enabled():
        return True
    url = resolve_edge_url(num_etage)
    if not url:
        return True
    ok = _delete(url, f"/provision/objet/{id_objet}")
    if ok:
        _DEVICE_LOCATION_REGISTRY.pop(id_objet, None)
    return ok


def move(obj, ancien_num_etage: Optional[int]) -> bool:
    """Bascule un objet d'une zone à une autre. L'ordre est important :
    on retire de l'ancien Edge AVANT de provisionner le nouveau, pour
    éviter qu'un heartbeat double-déclenche un changement de statut."""
    if not is_enabled():
        return True
    salle = getattr(obj, "salle", None)
    nouveau_num = getattr(salle, "num_etage", None) if salle else None
    if ancien_num_etage == nouveau_num:
        # Pas de changement de zone : rien à faire.
        return True
    ok_d = deprovision(obj.id_objet, ancien_num_etage) if ancien_num_etage is not None else True
    ok_p = provision(obj)
    return ok_d and ok_p


def bulk_provision_all(db_objets: List[Any]) -> Dict[str, int]:
    """Cold start : groupe les objets par zone et envoie un payload bulk
    à chaque Edge Node. Renvoie un récap {zone -> nombre d'objets envoyés}.

    Si un Edge est down, on log et on continue — les autres zones sont
    quand même provisionnées."""
    if not is_enabled():
        return {}

    by_zone: Dict[int, List[Dict[str, Any]]] = {}
    for o in db_objets:
        salle = getattr(o, "salle", None)
        num_etage = getattr(salle, "num_etage", None) if salle else None
        if num_etage is None:
            continue
        try:
            key = int(num_etage)
        except (TypeError, ValueError):
            continue
        by_zone.setdefault(key, []).append(_serialize_objet(o))

    summary: Dict[str, int] = {}
    for num, items in by_zone.items():
        url = resolve_edge_url(num)
        if not url:
            logger.warning(f"bulk_provision : étage {num} a {len(items)} objet(s) mais aucun Edge configuré")
            continue
        ok = _post(url, "/provision/bulk", {"objets": items})
        if ok:
            for item in items:
                _DEVICE_LOCATION_REGISTRY[item["id_objet"]] = num
        summary[str(num)] = len(items) if ok else 0
        logger.info(f"🛰️  Étage {num} → {url} : {len(items)} objet(s) {'OK' if ok else 'KO'}")
    return summary


def get_device_status_from_edge(id_objet: int) -> Optional[Dict[str, Any]]:
    """Flux 5 : Requête Utilisateur (Localisation et Statut).
    Interroge le Edge Node responsable pour récupérer les infos fraîches."""
    num_etage = _DEVICE_LOCATION_REGISTRY.get(id_objet)
    if num_etage is None:
        return None

    url = resolve_edge_url(num_etage)
    if not url:
        return None

    full = f"{url.rstrip('/')}/status/{id_objet}"
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.get(full, headers=_headers())
        if resp.status_code == 200:
            return resp.json()
        return None
    except Exception as e:
        logger.warning(f"⚠️ Erreur status Edge {full} : {e}")
        return None


def populate_registry_from_db(db_objets: List[Any]) -> int:
    """Au cold start, remplit `_DEVICE_LOCATION_REGISTRY` à partir d'un
    snapshot BDD. Ainsi, même si un Edge est injoignable au boot, le central
    sait déjà à quelle zone est rattaché chaque objet et peut router les
    requêtes Flux 5 dès le premier appel.

    Renvoie le nombre d'entrées chargées."""
    count = 0
    for o in db_objets:
        salle = getattr(o, "salle", None)
        num_etage = getattr(salle, "num_etage", None) if salle else None
        if num_etage is None:
            continue
        try:
            _DEVICE_LOCATION_REGISTRY[o.id_objet] = int(num_etage)
            count += 1
        except (TypeError, ValueError):
            continue
    if count:
        logger.info(f"🗂️  Registre local pré-rempli : {count} objet(s)")
    return count


def device_registry_snapshot() -> Dict[int, int]:
    """Snapshot lecture seule du registre id_objet → num_etage."""
    return dict(_DEVICE_LOCATION_REGISTRY)


def aggregate_devices_status() -> Dict[str, Any]:
    """Flux 5 (agrégé) : interroge en parallèle chaque Edge Node pour chaque
    objet de son registre local, et renvoie un récap unifié.

    Réponse :
        {
            "edge_count": N,
            "device_count": M,
            "devices": [
                {"id_objet": …, "num_etage": …, "edge": {...}, "online": bool},
                …
            ],
            "offline_edges": [num_etage, …]    # Edges qui n'ont pas répondu
        }
    """
    snapshot = device_registry_snapshot()
    devices: List[Dict[str, Any]] = []
    offline_zones: set = set()

    for id_objet, num_etage in snapshot.items():
        url = resolve_edge_url(num_etage)
        if not url:
            offline_zones.add(num_etage)
            devices.append({
                "id_objet": id_objet, "num_etage": num_etage,
                "edge": None, "online": False, "reason": "edge_url_missing",
            })
            continue
        try:
            with httpx.Client(timeout=_TIMEOUT) as client:
                resp = client.get(
                    f"{url.rstrip('/')}/status/{id_objet}",
                    headers=_headers(),
                )
            if resp.status_code == 200:
                payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                devices.append({
                    "id_objet": id_objet, "num_etage": num_etage,
                    "edge": payload, "online": bool(payload.get("alive", payload.get("online", False))),
                })
            else:
                devices.append({
                    "id_objet": id_objet, "num_etage": num_etage,
                    "edge": None, "online": False, "reason": f"http_{resp.status_code}",
                })
        except Exception as e:
            offline_zones.add(num_etage)
            devices.append({
                "id_objet": id_objet, "num_etage": num_etage,
                "edge": None, "online": False, "reason": f"unreachable: {e!s}",
            })

    return {
        "edge_count": len(all_edge_urls()),
        "device_count": len(snapshot),
        "devices": devices,
        "offline_edges": sorted(offline_zones),
    }


def route_command(obj, action: str, payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Proxy une commande vers le Edge Node de la zone courante de l'objet.
    Renvoie le JSON de réponse du Edge (ou None si erreur).

    Usage : appeler avec un Objet déjà rechargé depuis la BDD à l'instant T,
    pour respecter le principe « la BDD dicte la zone à chaque commande ».
    """
    if not is_enabled():
        return None
    salle = getattr(obj, "salle", None)
    num_etage = getattr(salle, "num_etage", None) if salle else None
    url = resolve_edge_url(num_etage)
    if not url:
        return None
    full = f"{url.rstrip('/')}/execute/{obj.id_objet}/{action}"
    body = payload or {}
    body.setdefault("id_objet", obj.id_objet)
    body.setdefault("mac_adresse", obj.mac_adresse)
    body.setdefault("ip_adress", obj.ip_adress)
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.post(full, json=body, headers=_headers())
        if 200 <= resp.status_code < 300:
            try:
                return resp.json()
            except ValueError:
                return {"raw": resp.text}
        logger.warning(f"⚠️  route_command {full} → HTTP {resp.status_code}")
        return None
    except httpx.RequestError as e:
        logger.warning(f"⚠️  route_command {full} injoignable : {e}")
        return None


# ──────────────────────────────────────────────────────────────────
#  Helpers fire-and-forget (non bloquants pour les requêtes admin)
# ──────────────────────────────────────────────────────────────────

def provision_async(obj) -> None:
    """Pousse un objet au PRIMARY actif de son étage, en thread daemon.

    Lit la BDD pour résoudre le primary courant (priority=1, statut=Active)
    — ne pas confondre avec l'ancien `provision()` qui broadcastait à tous
    les Edges d'une zone. Modèle PRIMARY/STANDBY : un seul Edge reçoit
    l'objet, celui qui est actif.
    """
    if not is_enabled():
        return

    def _run():
        from data.database import SessionLocal
        db = SessionLocal()
        try:
            # On re-query l'objet par id pour avoir la session courante
            from data import models
            fresh = db.query(models.Objet).filter(
                models.Objet.id_objet == obj.id_objet
            ).first()
            if fresh:
                provision_object(db, fresh)
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True).start()


def deprovision_async(id_objet: int, num_etage: Optional[int]) -> None:
    """Retire l'objet du PRIMARY actif de son étage (best-effort)."""
    if not is_enabled():
        return

    def _run():
        from data.database import SessionLocal
        db = SessionLocal()
        try:
            deprovision_object(db, id_objet, num_etage)
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True).start()


def move_async(obj, ancien_num_etage: Optional[int]) -> None:
    """Drain + re-provisionne quand un objet change d'étage."""
    if not is_enabled():
        return

    def _run():
        from data.database import SessionLocal
        db = SessionLocal()
        try:
            from data import models
            fresh = db.query(models.Objet).filter(
                models.Objet.id_objet == obj.id_objet
            ).first()
            if fresh:
                move_object(db, fresh, ancien_num_etage)
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True).start()
