import json
import redis
import os
from datetime import datetime

# Configuration Redis
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
REDIS_DB = int(os.getenv("REDIS_DB", 0))

# Instance globale
redis_client = redis.Redis(
    host=REDIS_HOST,
    port=REDIS_PORT,
    db=REDIS_DB,
    decode_responses=True
)

# Canal Pub/Sub pour la diffusion temps réel des changements de statut
CHANNEL_STATUTS = "channel:statuts"

# TTL (secondes) appliqué aux clés statut:{id}. Le statut est re-publié à chaque
# changement, donc ce TTL sert uniquement de filet de sécurité contre les clés
# orphelines si un objet disparaît de la base sans notification.
STATUT_KEY_TTL = 24 * 3600


def set_statut_cache(id_objet: int, statut: str) -> None:
    """Écrit la clé Redis `statut:{id_objet}` — exploitée par le rapport §7.3.3
    comme snapshot direct du statut courant sans traverser la DB."""
    try:
        redis_client.setex(f"statut:{id_objet}", STATUT_KEY_TTL, statut)
    except Exception as e:
        print(f"⚠️ Redis setex statut:{id_objet} échoué : {str(e)}")


def publish_status_change(id_objet: int, statut: str, source: str = "system", extra: dict | None = None):
    """
    Double-écriture : snapshot Redis `statut:{id}` + publication Pub/Sub.
    Les WebSocket clients (admin dashboard, etc.) reçoivent ces messages en temps réel.
    """
    set_statut_cache(id_objet, statut)
    try:
        payload = {
            "id_objet": id_objet,
            "statut": statut,
            "source": source,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        if extra:
            payload.update(extra)
        redis_client.publish(CHANNEL_STATUTS, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_status_change: {str(e)}")


def publish_event(channel: str, payload: dict):
    """
    Publication générique sur un canal arbitraire (alertes, actions WoT, etc.).
    """
    try:
        redis_client.publish(channel, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_event ({channel}): {str(e)}")


def publish_alert_event(action: str, id_objet: int | None, id_alerte: int | None = None,
                        message: str | None = None, niveau: str | None = None):
    """
    Diffuse un événement d'alerte sur le même canal que les statuts. Le
    front-end écoute ce canal et incrémente le badge "Alertes" instantanément
    sans attendre le prochain poll de /admin/alertes/unread_count.

    action ∈ {"created", "rearmed", "resolved"}
    """
    try:
        payload = {
            "event": "alert",
            "action": action,
            "id_objet": id_objet,
            "id_alerte": id_alerte,
            "message": message,
            "niveau": niveau,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        redis_client.publish(CHANNEL_STATUTS, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_alert_event: {str(e)}")

def publish_objet_event(action: str, id_objet: int | None, extra: dict | None = None):
    """Diffuse un événement de cycle de vie d'objet (created / updated / deleted).
    Le front admin écoute ce canal et rafraîchit listes + stats instantanément
    sans poll. Publié sur le même CHANNEL_STATUTS que les statuts.
    """
    try:
        payload = {
            "event": "objet",
            "action": action,           # "created" | "updated" | "deleted"
            "id_objet": id_objet,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        if extra:
            payload.update(extra)
        redis_client.publish(CHANNEL_STATUTS, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_objet_event: {str(e)}")


def publish_user_event(action: str, id_user: int | None, extra: dict | None = None):
    """Cycle de vie utilisateur : signup pending / approved / rejected / deleted.
    Permet au front admin de voir les nouvelles demandes apparaître sans refresh.
    """
    try:
        payload = {
            "event": "user",
            "action": action,           # "signup_pending" | "approved" | "rejected" | "deleted" | "created"
            "id_user": id_user,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        if extra:
            payload.update(extra)
        redis_client.publish(CHANNEL_STATUTS, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_user_event: {str(e)}")


def publish_noeud_event(action: str, id_noeud: int | None, extra: dict | None = None):
    """Cycle de vie des Edge Nodes : created / deleted / status_change / assigned.
    Le front admin rafraîchit la liste des nœuds + matrice d'attribution
    instantanément.
    """
    try:
        payload = {
            "event": "noeud",
            "action": action,           # "created" | "deleted" | "status_change" | "assigned" | "unassigned" | "failover"
            "id_noeud": id_noeud,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        if extra:
            payload.update(extra)
        redis_client.publish(CHANNEL_STATUTS, json.dumps(payload))
    except Exception as e:
        print(f"⚠️ Pub/Sub erreur publish_noeud_event: {str(e)}")


def clear_search_cache():
    """
    Supprime toutes les clés de cache liées à la recherche.
    À appeler dès qu'un statut d'objet, une réservation ou l'inventaire change.
    Invalide aussi les statistiques BM25 (N, avgdl, doc_freq) et le vocabulaire NLP.
    """
    try:
        keys = redis_client.keys("search:*")
        if keys:
            redis_client.delete(*keys)
            print(f"🧹 Cache de recherche vidé ({len(keys)} clés supprimées)")

        # Stats BM25 (N, avgdl, doc_freq) — doivent refléter le corpus courant
        redis_client.delete("bm25:corpus_stats:v2")

        # Vocabulaire NLP (types/marques/salles/fonctionnalités)
        redis_client.delete("nlp_domain_vocabulary")

        # Catégories — anciennes clés (legacy) et nouvelles (v3 = type strict)
        redis_client.delete(
            "categories_list",
            "categories_list_admin",
            "categories_list_user",
            "categories_list_admin_v2",
            "categories_list_user_v2",
            "categories_list_admin_v3",
            "categories_list_user_v3",
        )
        
        # Semantic search embeddings
        redis_client.delete("semantic:embeddings:v1")
    except Exception as e:
        print(f"⚠️ Erreur lors du nettoyage du cache Redis: {str(e)}")
