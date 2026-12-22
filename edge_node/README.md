# SmartFind Edge Node

Service standalone à déployer sur chaque VM gérant une zone (étage) du bâtiment.

## Démarrage

```bash
EDGE_NODE_TOKEN=mon_token_secret \
CENTRAL_URL=http://<central-ip>:8000 \
python -m edge_node.main --port 9001 --zone 1
```

## Test local sans VMs

Lance 2 instances simulant 2 étages :

```bash
# Terminal 1 — Étage 1
EDGE_NODE_TOKEN=test CENTRAL_URL=http://127.0.0.1:8000 \
  python -m edge_node.main --port 9001 --zone 1

# Terminal 2 — Étage 2
EDGE_NODE_TOKEN=test CENTRAL_URL=http://127.0.0.1:8000 \
  python -m edge_node.main --port 9002 --zone 2
```

Côté central, dans `Backend/.env` :

```
EDGE_NODE_FLOORS={"1": "http://127.0.0.1:9001", "2": "http://127.0.0.1:9002"}
EDGE_NODE_TOKEN=test
```

## API exposée

| Méthode | Path | Usage |
|---|---|---|
| `GET` | `/health` | Diag — renvoie `{status, zone, objets_count, alive, lost}` |
| `POST` | `/provision/bulk` | Cold-start : remplace toute la liste — body `{"objets": [...]}` |
| `POST` | `/provision/objet` | Ajout incrémental d'un objet |
| `DELETE` | `/provision/objet/{id}` | Retrait d'un objet |
| `POST` | `/heartbeat/{mac}` | Reçu de l'objet physique — met à jour `last_seen` |
| `POST` | `/execute/{id}/{action}` | Exécution d'une commande proxifiée par le central |

## Webhook sortant

Quand un heartbeat dépasse `HEARTBEAT_TTL_SECONDS` (90s par défaut), ou
quand un objet revient en vie, l'Edge envoie :

```http
POST <CENTRAL_URL>/edge/webhook
X-Edge-Token: <token>

{
  "event": "heartbeat_lost" | "heartbeat_recovered",
  "id_objet": 42,
  "mac": "48:9b:e0:3e:dd:11",
  "edge_zone": 1,
  "message": "..." (optionnel)
}
```
