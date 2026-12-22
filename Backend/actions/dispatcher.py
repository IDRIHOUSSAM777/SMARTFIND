"""
Dispatcher : envoie une action à l'agent local de l'équipement.

Stratégie :
  - Visio (organiser_meeting)    → généré en interne (URL Jitsi), aucun agent requis
  - Autres types (imprimer, scan, …) → POST HTTP à http://{obj.ip_adress}:9000/execute

L'agent répond soit synchrone (exécution rapide) soit asynchrone en appelant
notre callback POST /objets/agent/callback avec le résultat final.
"""
from __future__ import annotations

import os
import platform
import subprocess
import time
import uuid
from datetime import datetime
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from data import models


def _ping_once(ip: str, timeout_sec: int = 1) -> bool:
    """Un seul ping ICMP, bloquant. Renvoie True si l'IP répond.
    Compatible macOS/Linux (-c, -W) et Windows (-n, -w en ms)."""
    if not ip:
        return False
    is_win = platform.system().lower() == "windows"
    if is_win:
        cmd = ["ping", "-n", "1", "-w", str(timeout_sec * 1000), ip]
    else:
        cmd = ["ping", "-c", "1", "-W", str(timeout_sec), ip]
    try:
        r = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout_sec + 1,
        )
        return r.returncode == 0
    except Exception:
        return False


def _wait_for_ping(
    ip: str,
    *,
    attempts: int = 3,
    initial_delay: float = 5.0,
    retry_delay: float = 3.0,
) -> bool:
    """Attend que l'IP réponde à un ping. Donne d'abord ~5s à la cible
    pour booter, puis retry plusieurs fois. Renvoie True dès que ça passe."""
    if not ip:
        return False
    time.sleep(initial_delay)
    for i in range(attempts):
        if _ping_once(ip):
            return True
        if i < attempts - 1:
            time.sleep(retry_delay)
    return False


# Port fixe sur lequel l'agent écoute ; choix arbitraire, hors well-known ports.
AGENT_PORT = int(os.getenv("DEVICE_AGENT_PORT", "9000"))
AGENT_TIMEOUT = float(os.getenv("DEVICE_AGENT_TIMEOUT", "10.0"))

# Port HTTP exposé par le serveur Flask de la caméra IP (endpoint /video_feed).
# Override possible via env CAMERA_STREAM_PORT.
CAMERA_STREAM_PORT = int(os.getenv("CAMERA_STREAM_PORT", "5000"))
CAMERA_STREAM_PATH = os.getenv("CAMERA_STREAM_PATH", "/video_feed")

# Token partagé par tous les agents en démo. En prod on aurait une clé par objet.
AGENT_SHARED_TOKEN = (os.getenv("DEVICE_AGENT_TOKEN") or "").strip()

# URL publique du backend (utilisée par l'agent pour télécharger payload + callback).
# En démo locale le backend tourne sur le même réseau que l'agent.
BACKEND_PUBLIC_BASE = os.getenv("BACKEND_PUBLIC_BASE", "http://127.0.0.1:8000")


def _jitsi_room_url(title: Optional[str]) -> str:
    """Génère une URL Jitsi unique. Le nom de salle inclut un UUID pour éviter
    les collisions — le titre éventuel est prépend\u00e9 pour l'humain."""
    slug = (title or "").strip().lower().replace(" ", "-")
    slug = "".join(c for c in slug if c.isalnum() or c == "-")[:40]
    room = f"smartfind-{slug}-{uuid.uuid4().hex[:8]}" if slug else f"smartfind-{uuid.uuid4().hex[:12]}"
    return f"https://meet.jit.si/{room}"


def dispatch_task(task: models.DeviceTask, objet: models.Objet, db: Session) -> dict:
    """
    Envoie la tâche à l'agent (ou la résout localement pour visio / power_on).

    Renvoie un dict :
      {"sync": bool, "result_url": Optional[str], "error": Optional[str]}
      - sync=True  → tâche terminée en synchrone, lire result_url/error
      - sync=False → agent a accepté, statut final viendra via callback
    """
    # ── view_stream : passe par le pipeline Edge normal ─────────────────────
    # Auparavant on shortait directement (construire URL :5000/video_feed sans
    # toucher l'agent). Mais ça by-passait l'Edge Node → le routing distribué
    # n'était pas démontrable. Désormais view_stream est traité comme imprimer :
    # central → Edge → agent caméra → renvoie son propre result_url (MJPEG).
    # ── Lampe intelligente : logs dédiés [LAMP ACTION] ──────────────────────
    if task.action in ("allumer", "eteindre"):
        print(f"[LAMP ACTION] task_id={task.id_task} objet={objet.id_objet} ip={objet.ip_adress} action={task.action}")

    if task.action == "view_stream":
        print(f"[CAMERA ACTION] task_id={task.id_task} objet={objet.id_objet} ip={objet.ip_adress}")
        if not objet.ip_adress:
            task.status = "failed"
            task.error = "Adresse IP manquante : impossible de joindre la caméra."
            task.completed_at = datetime.utcnow()
            db.commit()
            print(f"[CAMERA ERROR] {task.error}")
            return {"sync": True, "result_url": None, "error": task.error}
        # → tombe dans le pipeline standard plus bas (Edge forward).

    # ── Cas spécial Visio : pas d'agent, on génère l'URL ici ────────────────
    if task.action == "organiser_meeting":
        url = _jitsi_room_url(task.payload_text)
        task.status = "success"
        task.result_url = url
        task.completed_at = datetime.utcnow()
        db.commit()
        return {"sync": True, "result_url": url, "error": None}

    # ── Cas spécial Power ON : Wake-on-LAN, pas d'agent ─────────────────────
    # On NE FORWARDE PAS à l'agent : un agent qui tourne sur l'objet ne peut
    # pas réveiller son propre hôte (paradoxe). Le Magic Packet doit être émis
    # depuis le serveur central — ou bientôt depuis le Edge Node de la zone.
    #
    # Stratégie de validation :
    #   1. Pré-check : MAC obligatoire, IP fortement recommandée (sinon on ne
    #      peut pas confirmer l'allumage).
    #   2. Envoi du Magic Packet via auto_wake_if_needed.
    #   3. Post-check : ping de l'IP après ~5s (typique délai de boot WoL).
    #      - Ping OK   → success (confirmation effective).
    #      - Ping KO   → failed avec message explicite (l'écran ne répond pas).
    #      - Pas d'IP  → status "warning-like" : packet envoyé mais on rapporte
    #        que la confirmation est impossible (failed côté UI pour être franc).
    if task.action == "power_on":
        if not objet.mac_adresse:
            task.status = "failed"
            task.error = "Adresse MAC manquante : impossible d'envoyer un Magic Packet WoL."
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

        # Active WoL implicitement si la MAC est présente — l'admin a coché
        # « Power ON » volontairement, on n'attend pas qu'il flippe le flag.
        if not objet.supports_wol:
            objet.supports_wol = True
            db.commit()

        # Garde mémoire de l'état avant l'envoi (pour le message d'erreur).
        ip_to_check = (objet.ip_adress or "").strip()
        already_on = objet.power_state == "on"

        try:
            from routers.power import auto_wake_if_needed
            wake_info = auto_wake_if_needed(objet, db)
            # wake_info est None si déjà ON ou si send_magic_packet a échoué.
        except Exception as e:
            task.status = "failed"
            task.error = f"Échec WoL : {e}"
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

        # Cas A : déjà allumé avant l'action → success idempotent
        if wake_info is None and already_on:
            task.status = "success"
            task.error = None
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": None}

        # Cas B : send_magic_packet a échoué (exception réseau dans auto_wake)
        if wake_info is None:
            task.status = "failed"
            task.error = "Magic Packet non envoyé (vérifiez supports_wol et la connectivité réseau)."
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

        # Cas C : packet envoyé. On vérifie maintenant que l'écran répond.
        # Sans IP, impossible de confirmer → on rollback power_state et on
        # rapporte un échec franc (mieux que de mentir à l'admin).
        if not ip_to_check:
            objet.power_state = "unknown"
            db.commit()
            task.status = "failed"
            task.error = (
                "Magic Packet envoyé, mais aucune adresse IP n'est configurée — "
                "impossible de confirmer que l'écran s'est allumé."
            )
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

        # Ping bloquant (sync) — on accepte de bloquer la requête HTTP le
        # temps que l'écran ait le temps de booter. Première tentative à 5s,
        # puis 2 retries à 3s d'intervalle (max ~11s total).
        if not _wait_for_ping(ip_to_check, attempts=3, initial_delay=5.0, retry_delay=3.0):
            objet.power_state = "unknown"
            db.commit()
            task.status = "failed"
            task.error = (
                f"Magic Packet envoyé à {objet.mac_adresse}, mais "
                f"{ip_to_check} ne répond pas — l'écran ne s'est pas allumé "
                "(MAC erronée, WoL désactivé dans le BIOS, ou écran absent)."
            )
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

        # Cas D : ping OK → confirmation que l'écran est en ligne.
        task.status = "success"
        task.error = None
        task.completed_at = datetime.utcnow()
        db.commit()
        return {"sync": True, "result_url": None, "error": None}

    # ── Routage dynamique via Edge Node (si configuré) ─────────────────────
    # Conforme au rapport d'architecture (Flux 4 / commande utilisateur) :
    # quand un Edge Node est configuré pour la zone de l'objet, le serveur
    # central NE contacte PAS l'agent local directement — il forward au Edge,
    # qui connaît l'IP locale du device via les heartbeats. Si pas d'Edge
    # configuré (mode legacy ou démo), fallback sur l'appel direct à l'agent.
    try:
        import orchestrator
        salle = getattr(objet, "salle", None)
        num_etage = getattr(salle, "num_etage", None) if salle else None
        # Récupère URL ET token du noeud Edge cible — chaque noeud a son
        # propre token auto-généré, le dispatcher DOIT utiliser ce token-là
        # (pas le token global env var) sinon l'Edge répond 401.
        edge_url, edge_token = (
            orchestrator.resolve_edge_url_and_token(num_etage)
            if orchestrator.is_enabled() else (None, None)
        )
    except Exception:
        edge_url, edge_token = None, None

    if edge_url:
        payload_url = (
            f"{BACKEND_PUBLIC_BASE}/{task.payload_path.lstrip('/')}"
            if task.payload_path else None
        )
        body = {
            "task_id": task.id_task,
            "action": task.action,
            "payload_url": payload_url,
            "payload_text": task.payload_text,
            "callback_url": f"{BACKEND_PUBLIC_BASE}/objets/agent/callback",
            "type_objet": objet.type_objet,
            "id_objet": objet.id_objet,
            "mac_adresse": objet.mac_adresse,
            "ip_adress": objet.ip_adress,
        }
        # Fallback sur env var seulement si le noeud n'a pas de token en BDD
        if not edge_token:
            edge_token = os.getenv("EDGE_NODE_TOKEN", "").strip()
        edge_headers = {"Content-Type": "application/json"}
        if edge_token:
            edge_headers["X-Edge-Token"] = edge_token
        edge_endpoint = f"{edge_url.rstrip('/')}/execute/{objet.id_objet}/{task.action}"

        # Trace explicite pour debug (visible dans uvicorn console)
        tag = "[CAMERA DISPATCH]" if task.action == "view_stream" else "[DISPATCH]"
        print(f"{tag} → {edge_endpoint}")
        print(f"{tag} payload_url = {payload_url}")
        print(f"{tag} token preview = {edge_token[:8]}…" if edge_token else f"{tag} NO TOKEN")
        try:
            with httpx.Client(timeout=AGENT_TIMEOUT) as client:
                resp = client.post(edge_endpoint, json=body, headers=edge_headers)
            data = {}
            try:
                data = resp.json() or {}
            except Exception:
                pass
            if 200 <= resp.status_code < 300:
                # L'Edge a accepté. Comme l'agent, il peut répondre synchrone
                # ou demander un callback. On respecte la même convention.
                # Fallback : les anciens Edge enveloppent la réponse du device
                # dans `device_response`. Si result_url n'est pas au top-level,
                # on le cherche aussi dans device_response.
                device_resp = data.get("device_response")
                if not isinstance(device_resp, dict):
                    device_resp = {}
                effective_result_url = data.get("result_url") or device_resp.get("result_url")
                effective_error = data.get("error") or device_resp.get("error")
                effective_sync = data.get("sync")
                if effective_sync is None:
                    effective_sync = device_resp.get("sync")

                if effective_sync is True or data.get("ok") is True:
                    task.status = "success"
                    task.result_url = effective_result_url
                    task.error = effective_error
                    task.completed_at = datetime.utcnow()
                else:
                    task.status = "dispatched"
                db.commit()
                if task.action == "view_stream" and task.result_url:
                    print(f"[STREAM URL] {task.result_url}")
                return {
                    "sync": bool(effective_sync or data.get("ok")),
                    "result_url": effective_result_url,
                    "error": effective_error,
                }
            task.status = "failed"
            task.error = f"Edge {edge_endpoint} → HTTP {resp.status_code} : {resp.text[:160]}"
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}
        except httpx.TimeoutException:
            task.status = "timeout"
            task.error = f"Edge Node injoignable ({edge_endpoint}) — timeout"
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}
        except Exception as e:
            task.status = "failed"
            task.error = f"Échec proxy Edge : {e}"
            task.completed_at = datetime.utcnow()
            db.commit()
            return {"sync": True, "result_url": None, "error": task.error}

    # ── Cas général legacy : HTTP direct vers l'agent du device ─────────────
    # Utilisé seulement si EDGE_NODE_FLOORS n'est pas configuré, ou si aucun
    # Edge n'est mappé sur la zone de l'objet (rétro-compat).
    if not objet.ip_adress:
        task.status = "failed"
        task.error = "Équipement non provisionné (aucune IP configurée)"
        task.completed_at = datetime.utcnow()
        db.commit()
        return {"sync": True, "result_url": None, "error": task.error}

    agent_url = f"http://{objet.ip_adress}:{AGENT_PORT}/execute"
    payload_download_url = (
        f"{BACKEND_PUBLIC_BASE}/{task.payload_path.lstrip('/')}"
        if task.payload_path else None
    )
    body = {
        "task_id": task.id_task,
        "action": task.action,
        "payload_url": payload_download_url,
        "payload_text": task.payload_text,
        "callback_url": f"{BACKEND_PUBLIC_BASE}/objets/agent/callback",
        "type_objet": objet.type_objet,
    }
    headers = {"X-Agent-Token": AGENT_SHARED_TOKEN}

    try:
        with httpx.Client(timeout=AGENT_TIMEOUT) as client:
            resp = client.post(agent_url, json=body, headers=headers)
        if resp.status_code >= 500:
            raise httpx.HTTPStatusError(
                f"Agent HTTP {resp.status_code}", request=resp.request, response=resp
            )
        data = {}
        try:
            data = resp.json() or {}
        except Exception:
            pass

        # L'agent peut répondre synchrone ou demander un traitement asynchrone.
        if data.get("sync") is True:
            task.status = "success" if resp.status_code < 400 else "failed"
            task.result_url = data.get("result_url")
            task.error = data.get("error")
            task.completed_at = datetime.utcnow()
        else:
            # Statut intermédiaire : l'agent a accusé réception, on attend callback
            task.status = "dispatched"
        db.commit()
        return {
            "sync": bool(data.get("sync")),
            "result_url": data.get("result_url"),
            "error": data.get("error"),
        }
    except httpx.TimeoutException:
        task.status = "timeout"
        task.error = f"Agent injoignable ({objet.ip_adress}:{AGENT_PORT}) — timeout"
        task.completed_at = datetime.utcnow()
        db.commit()
        return {"sync": True, "result_url": None, "error": task.error}
    except Exception as e:
        task.status = "failed"
        task.error = f"Échec dispatch : {e}"
        task.completed_at = datetime.utcnow()
        db.commit()
        return {"sync": True, "result_url": None, "error": task.error}
