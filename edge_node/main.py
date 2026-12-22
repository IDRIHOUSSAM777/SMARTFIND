"""
Edge Node — Ouvrier d'une zone (étage).

Rôle :
- Reçoit la liste de ses objets via /provision/* depuis le serveur central.
- Surveille leurs heartbeats (clé locale en mémoire + TTL).
- Notifie le central par webhook quand un objet timeout / récupère.
- Exécute les commandes proxifiées par le central via /execute/{id}/{action}.

Pas de BDD locale, pas de Redis : tout est en mémoire process. Si le
Edge crashe, le central refait un bulk provisioning au redémarrage.

Démarrage :
    EDGE_NODE_TOKEN=<token> CENTRAL_URL=http://<central>:8000 \
    python -m edge_node.main --port 9001 --zone 1

Pour tester en local sans VMs : lancer 2 instances sur 2 ports différents :
    EDGE_NODE_TOKEN=test CENTRAL_URL=http://127.0.0.1:8000 \
        python -m edge_node.main --port 9001 --zone 1 &
    EDGE_NODE_TOKEN=test CENTRAL_URL=http://127.0.0.1:8000 \
        python -m edge_node.main --port 9002 --zone 2 &
"""
from __future__ import annotations
import hmac

import argparse
import asyncio
import logging
import os
import time
from typing import Any, Dict, Optional

import httpx
from fastapi import Body, Depends, FastAPI, Header, HTTPException

logger = logging.getLogger("edge_node")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")


# ──────────────────────────────────────────────────────────────────
#  État local — purement en mémoire
# ──────────────────────────────────────────────────────────────────

ZONE: int = -1                            # numéro d'étage (CLI) — legacy
TOKEN: str = ""                           # X-Edge-Token attendu
CENTRAL_URL: str = ""                     # URL du serveur central
HEARTBEAT_TTL_SECONDS: int = 90           # même cadence que le central historique

# Identité de cet Edge Node côté central — utilisée pour envoyer ses
# propres heartbeats. La MAC est l'identifiant stable, fixée par l'admin
# au moment de la création du noeud dans la console.
EDGE_MAC: str = ""                        # ex. "52:54:00:8c:66:95"
EDGE_HEARTBEAT_INTERVAL_S: int = 30       # envoie un pouls toutes les 30s

# objets[id_objet] = {dict envoyé par le central + last_seen: timestamp ou None}
objets: Dict[int, Dict[str, Any]] = {}
# alive_states[id_objet] = "alive" | "lost"  (pour ne notifier qu'aux transitions)
alive_states: Dict[int, str] = {}


# ──────────────────────────────────────────────────────────────────
#  FastAPI app
# ──────────────────────────────────────────────────────────────────

app = FastAPI(title="SmartFind Edge Node", version="0.1.0")


def _verify_token(x_edge_token: Optional[str]) -> None:
    if not TOKEN or not hmac.compare_digest((x_edge_token or "").strip().encode("utf-8"), TOKEN.encode("utf-8")):
        raise HTTPException(status_code=401, detail="X-Edge-Token invalide")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "zone": ZONE,
        "objets_count": len(objets),
        "alive": sum(1 for s in alive_states.values() if s == "alive"),
        "lost": sum(1 for s in alive_states.values() if s == "lost"),
    }


@app.post("/provision/bulk")
def provision_bulk(
    payload: dict = Body(...),
    x_edge_token: Optional[str] = Header(default=None),
):
    """Cold-start : MERGE les objets reçus dans le registre existant.

    Important : NE wipe PAS — sinon quand plusieurs zones pointent vers le
    même Edge (config démo `EDGE_NODE_FLOORS={"0":...,"1":...,"2":...}`),
    chaque bulk effacerait le précédent. On préserve les ids déjà connus
    et on update / ajoute seulement ceux reçus.
    """
    _verify_token(x_edge_token)
    items = payload.get("objets") or []
    added = 0
    for item in items:
        oid = item.get("id_objet")
        if isinstance(oid, int):
            prev_seen = objets.get(oid, {}).get("last_seen")
            objets[oid] = {**item, "last_seen": prev_seen}
            alive_states.setdefault(oid, "lost")
            added += 1
    logger.info(f"📦 bulk : +{added} objet(s) (total={len(objets)}) — zone du Edge={ZONE}")
    return {"ok": True, "received": added, "total": len(objets)}


@app.post("/provision/objet")
def provision_one(
    payload: dict = Body(...),
    x_edge_token: Optional[str] = Header(default=None),
):
    """Ajout incrémental d'un objet."""
    _verify_token(x_edge_token)
    oid = payload.get("id_objet")
    if not isinstance(oid, int):
        raise HTTPException(status_code=400, detail="id_objet entier requis")
    objets[oid] = {**payload, "last_seen": objets.get(oid, {}).get("last_seen")}
    alive_states.setdefault(oid, "lost")
    logger.info(f"➕ provision objet {oid} ({payload.get('nom_model')})")
    return {"ok": True, "id_objet": oid}


@app.delete("/provision/objet/{id_objet}")
def deprovision_one(
    id_objet: int,
    x_edge_token: Optional[str] = Header(default=None),
):
    _verify_token(x_edge_token)
    objets.pop(id_objet, None)
    alive_states.pop(id_objet, None)
    logger.info(f"➖ déprovision objet {id_objet}")
    return {"ok": True}


@app.post("/heartbeat/{mac}")
def heartbeat(
    mac: str,
    x_edge_token: Optional[str] = Header(default=None),
):
    """Reçu directement de l'objet physique (ou de son agent local).
    On retrouve l'objet par son MAC et on met à jour `last_seen`."""
    _verify_token(x_edge_token)
    mac_norm = mac.lower().strip()
    found = None
    for oid, obj in objets.items():
        if (obj.get("mac_adresse") or "").lower() == mac_norm:
            found = oid
            obj["last_seen"] = time.time()
            break
    if found is None:
        return {"ok": False, "reason": "mac_inconnu"}

    # Transition lost → alive : webhook au central
    if alive_states.get(found) == "lost":
        alive_states[found] = "alive"
        _send_webhook("heartbeat_recovered", found)
    return {"ok": True, "id_objet": found}


@app.post("/execute/{id_objet}/{action}")
def execute_command(
    id_objet: int,
    action: str,
    payload: dict = Body(default={}),
    x_edge_token: Optional[str] = Header(default=None),
):
    """Forwarde la commande au device physique (téléphone Termux ou autre
    appareil) à `http://{ip_adress}:9000/execute` avec le protocole SmartFind.

    Le payload du central contient déjà : task_id, payload_url, payload_text,
    callback_url, type_objet — on transmet tel quel, on enrichit avec `action`.
    """
    _verify_token(x_edge_token)
    obj = objets.get(id_objet)
    if not obj:
        raise HTTPException(status_code=404, detail="objet inconnu sur ce Edge Node")

    ip = (obj.get("ip_adress") or obj.get("ip") or "").strip()
    if not ip:
        logger.warning(f"⚠️ Objet {id_objet} sans ip_adress — impossible de forwarder")
        return {"ok": False, "error": "ip_adress manquant en BDD pour cet objet"}

    device_url = f"http://{ip}:9000/execute"
    body = dict(payload)
    body["action"] = action
    headers = {
        "Content-Type": "application/json",
        "X-Agent-Token": (os.getenv("DEVICE_AGENT_TOKEN") or "").strip(),
    }

    if action in ("allumer", "eteindre"):
        logger.info(f"[EDGE LAMP FORWARD] id_objet={id_objet} ip={ip} action={action} task_id={body.get('task_id')}")
    logger.info(f"⚡ Forward → {device_url} | action={action} task_id={body.get('task_id')}")

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(device_url, json=body, headers=headers)
        if resp.status_code >= 400:
            logger.error(f"❌ Device {device_url} → HTTP {resp.status_code} : {resp.text[:200]}")
            return {
                "ok": False,
                "error": f"device HTTP {resp.status_code}",
                "device_response": resp.text[:200],
            }
        logger.info(f"✅ Device {device_url} → {resp.status_code}")
        try:
            device_response = resp.json()
        except Exception:
            device_response = resp.text

        # Propage result_url / sync / error de la réponse du device au top-level
        # pour que le dispatcher central puisse les lire directement.
        out = {
            "ok": True,
            "executed_on_zone": ZONE,
            "id_objet": id_objet,
            "action": action,
            "device_response": device_response,
        }
        if isinstance(device_response, dict):
            if device_response.get("result_url"):
                out["result_url"] = device_response["result_url"]
            if device_response.get("sync") is not None:
                out["sync"] = device_response["sync"]
            if device_response.get("error"):
                out["error"] = device_response["error"]
            if action == "view_stream" and device_response.get("result_url"):
                logger.info(f"📺 Stream URL → {device_response['result_url']}")
        return out
    except httpx.RequestError as e:
        logger.error(f"❌ Device {device_url} injoignable : {e}")
        return {"ok": False, "error": f"device injoignable ({device_url}) : {e}"}


# ──────────────────────────────────────────────────────────────────
#  Heartbeat watcher local
# ──────────────────────────────────────────────────────────────────

async def _heartbeat_watcher():
    """Toutes les 30s, vérifie quels objets ont dépassé le TTL et émet
    des webhooks de transition vers le central."""
    while True:
        try:
            now = time.time()
            for oid, obj in list(objets.items()):
                last = obj.get("last_seen")
                state = alive_states.get(oid, "lost")
                if last is None:
                    continue  # pas encore vu — on attend le premier heartbeat
                age = now - last
                if age > HEARTBEAT_TTL_SECONDS and state == "alive":
                    alive_states[oid] = "lost"
                    _send_webhook("heartbeat_lost", oid,
                                  message=f"Pas de heartbeat depuis {int(age)}s")
        except Exception as e:
            logger.error(f"watcher loop error : {e}")
        await asyncio.sleep(30)


def _send_webhook(event: str, id_objet: int, message: Optional[str] = None) -> None:
    if not CENTRAL_URL:
        logger.warning("CENTRAL_URL non défini — webhook non envoyé")
        return
    obj = objets.get(id_objet, {})
    body = {
        "event": event,
        "id_objet": id_objet,
        "mac": obj.get("mac_adresse"),
        "edge_zone": ZONE,
    }
    if message:
        body["message"] = message
    headers = {"Content-Type": "application/json"}
    if TOKEN:
        headers["X-Edge-Token"] = TOKEN
    url = f"{CENTRAL_URL.rstrip('/')}/edge/webhook"
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(url, json=body, headers=headers)
        logger.info(f"📡 webhook {event} objet {id_objet} → {resp.status_code}")
    except Exception as e:
        logger.warning(f"webhook {event} échec : {e}")


async def _self_heartbeat_loop():
    """Pulse vers le central toutes les EDGE_HEARTBEAT_INTERVAL_S secondes.

    Identifie ce noeud par sa MAC (EDGE_MAC env var) — la MAC est l'identité
    stable connue au boot. Si la MAC n'est pas configurée, ce loop est désactivé
    silencieusement (mode "Edge orphelin" sans supervision côté central).
    """
    if not EDGE_MAC:
        logger.warning("⚠️ EDGE_MAC non défini — ce noeud n'enverra PAS de heartbeat au central")
        return
    if not CENTRAL_URL:
        logger.warning("⚠️ CENTRAL_URL non défini — heartbeat central désactivé")
        return

    endpoint = f"{CENTRAL_URL.rstrip('/')}/admin/nodes/heartbeat-by-mac/{EDGE_MAC}"
    logger.info(f"💓 Heartbeat central → {endpoint} toutes les {EDGE_HEARTBEAT_INTERVAL_S}s")

    while True:
        try:
            # Calcule charge actuelle = nb d'objets monitorés (proxy de l'object_count)
            payload = {
                "cpu_load": 0.0,  # TODO: psutil.cpu_percent() / 100 si dispo
                "object_count": len(objets),
            }
            headers = {"Content-Type": "application/json"}
            if TOKEN:
                headers["X-Edge-Token"] = TOKEN

            with httpx.Client(timeout=5.0) as client:
                resp = client.post(endpoint, json=payload, headers=headers)
            if resp.status_code == 200:
                logger.debug(f"💓 heartbeat OK — {resp.json()}")
            elif resp.status_code == 404:
                logger.error(
                    f"❌ Heartbeat refusé (404) — la MAC {EDGE_MAC} n'est pas enregistrée "
                    f"comme noeud dans le central. Créer le noeud via la console admin."
                )
            elif resp.status_code == 401:
                logger.error(
                    f"❌ Heartbeat refusé (401) — X-Edge-Token invalide. "
                    f"Vérifier que EDGE_NODE_TOKEN matche le token stocké côté central."
                )
            else:
                logger.warning(f"⚠️ heartbeat HTTP {resp.status_code} : {resp.text[:160]}")
        except httpx.RequestError as e:
            logger.warning(f"⚠️ heartbeat central injoignable : {e}")
        except Exception as e:
            logger.exception(f"heartbeat exception : {e}")

        await asyncio.sleep(EDGE_HEARTBEAT_INTERVAL_S)


@app.on_event("startup")
async def _startup():
    asyncio.create_task(_heartbeat_watcher())     # watcher local des objets
    asyncio.create_task(_self_heartbeat_loop())   # pulse vers central
    logger.info(
        f"🛰️  Edge Node démarré — zone={ZONE} central={CENTRAL_URL or '∅'} "
        f"mac={EDGE_MAC or '(non défini)'}"
    )


# ──────────────────────────────────────────────────────────────────
#  CLI
# ──────────────────────────────────────────────────────────────────

def main():
    global ZONE, TOKEN, CENTRAL_URL, EDGE_MAC

    parser = argparse.ArgumentParser(description="SmartFind Edge Node")
    parser.add_argument("--port", type=int, default=9001)
    parser.add_argument("--host", type=str, default="0.0.0.0")
    parser.add_argument("--zone", type=int, default=0, help="Étage géré (legacy, optionnel)")
    parser.add_argument("--mac", type=str, default="", help="MAC du noeud (identité côté central)")
    args = parser.parse_args()

    ZONE = args.zone
    TOKEN = os.getenv("EDGE_NODE_TOKEN", "").strip()
    if not TOKEN:
        raise SystemExit("EDGE_NODE_TOKEN must be set (same value as the central backend).")
    CENTRAL_URL = os.getenv("CENTRAL_URL", "http://127.0.0.1:8000").strip()
    EDGE_MAC = (args.mac or os.getenv("EDGE_NODE_MAC", "")).strip().lower().replace("-", ":")

    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
