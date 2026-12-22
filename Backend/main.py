import os
import secrets
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from data.rate_limit import limiter
from data.database import engine as db_engine, Base, SessionLocal
from data import models
import asyncio
from datetime import datetime, timedelta
from search.ping_service import check_ip_active, check_device_alive
from data.redis_client import clear_search_cache, redis_client, publish_status_change, set_statut_cache
from data.alert_service import raise_or_rearm_alert, auto_resolve_alerts_for_object
from data.usage_service import (
    rollover_period,
    rollover_previous_month,
    USAGE_ROLLOVER_KEY,
    USAGE_TRACKING_STARTED_KEY,
)

# Cadence du watcher TTL (cf. rapport §7.3.2). Doit être < HEARTBEAT_TTL (90s)
# pour détecter une panne dans les 30s qui suivent l'expiration de la clé Redis.
HEARTBEAT_WATCHER_INTERVAL = 30

# Imports des Routers
from routers import users, objets, search, alertes, iot, public, admin, favoris, realtime, power, actions as device_actions, chat, stats, edge as edge_router, central_api, nodes as nodes_router

# Création des tables
Base.metadata.create_all(bind=db_engine)

# Auto-migration pour la nouvelle colonne 'vu_par_admin'
with db_engine.connect() as conn:
    try:
        from sqlalchemy import text
        conn.execute(text("ALTER TABLE utilisateurs ADD COLUMN IF NOT EXISTS vu_par_admin BOOLEAN DEFAULT FALSE;"))
        conn.commit()
        print("✅ Base de données à jour (vu_par_admin)")
    except Exception as e:
        print(f"ℹ️ Migration ignorée ou déjà faite : {e}")

# Migration additive pour les colonnes Wake-on-LAN (create_all ne met pas à jour
# les tables existantes). Idempotent grâce à IF NOT EXISTS.
def _ensure_wol_columns():
    from sqlalchemy import text
    statements = [
        "ALTER TABLE objets ADD COLUMN IF NOT EXISTS supports_wol BOOLEAN DEFAULT FALSE",
        "ALTER TABLE objets ADD COLUMN IF NOT EXISTS power_state VARCHAR DEFAULT 'unknown'",
        "ALTER TABLE objets ADD COLUMN IF NOT EXISTS last_wake_at TIMESTAMP NULL",
    ]
    with db_engine.begin() as conn:
        for sql in statements:
            try:
                conn.execute(text(sql))
            except Exception as e:
                print(f"⚠️ ALTER objets a échoué ({sql}) : {e}")

_ensure_wol_columns()

# Migration additive : colonnes "vu" et "status" sur la table alertes.
# - "vu"     : flag de lecture côté admin
# - "status" : libellé explicite « active » | « resolved » (sync avec est_resolu)
def _ensure_alerte_columns():
    from sqlalchemy import text
    statements = [
        "ALTER TABLE alertes ADD COLUMN IF NOT EXISTS vu BOOLEAN DEFAULT FALSE",
        "ALTER TABLE alertes ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'active'",
        # Backfill : aligne `status` sur la valeur historique de `est_resolu`.
        # Idempotent — n'écrase rien si la colonne contient déjà la bonne valeur.
        "UPDATE alertes SET status = 'resolved' WHERE est_resolu = TRUE  AND (status IS NULL OR status <> 'resolved')",
        "UPDATE alertes SET status = 'active'   WHERE est_resolu = FALSE AND (status IS NULL OR status <> 'active')",
        "CREATE INDEX IF NOT EXISTS ix_alertes_status ON alertes (status)",
    ]
    with db_engine.begin() as conn:
        for sql in statements:
            try:
                conn.execute(text(sql))
            except Exception as e:
                print(f"⚠️ ALTER alertes a échoué ({sql[:60]}...) : {e}")

_ensure_alerte_columns()


# Migration additive : point de sortie/escalier par étage (cf. RankingEngine,
# distance walking-effort routée). Idempotent.
def _ensure_etage_exit_columns():
    from sqlalchemy import text
    statements = [
        "ALTER TABLE etages ADD COLUMN IF NOT EXISTS exit_x FLOAT NULL",
        "ALTER TABLE etages ADD COLUMN IF NOT EXISTS exit_y FLOAT NULL",
    ]
    with db_engine.begin() as conn:
        for sql in statements:
            try:
                conn.execute(text(sql))
            except Exception as e:
                print(f"⚠️ ALTER etages a échoué ({sql}) : {e}")

_ensure_etage_exit_columns()


# Migration additive : timestamp de dernière utilisation (transition → Occupé).
# Alimenté par `data.usage_service.record_usage_event`.
def _ensure_usage_columns():
    from sqlalchemy import text
    with db_engine.begin() as conn:
        try:
            conn.execute(text("ALTER TABLE objets ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMP NULL"))
        except Exception as e:
            print(f"⚠️ ALTER objets.last_used_at a échoué : {e}")

_ensure_usage_columns()


# Migration additive : séquence Postgres pour l'allocation automatique des
# ports Edge Node. Démarre à 9001 et n'est jamais décrémentée — un port
# alloué à un noeud supprimé NE SERA JAMAIS réutilisé pour éviter les
# collisions avec d'éventuels caches DNS / clients qui auraient encore
# l'ancien mapping.
#
# Au boot, on aligne la séquence sur max(port)+1 si des noeuds existaient
# déjà avec des ports manuels (back-compat).
def _ensure_noeuds_port_sequence():
    from sqlalchemy import text
    try:
        with db_engine.begin() as conn:
            conn.execute(text("""
                CREATE SEQUENCE IF NOT EXISTS noeuds_port_seq
                AS INTEGER START WITH 9001 INCREMENT BY 1 MINVALUE 9001
            """))
            row = conn.execute(text("SELECT COALESCE(MAX(port), 9000) FROM noeuds")).first()
            current_max = (row[0] or 9000) if row else 9000
            seqrow = conn.execute(text("SELECT last_value, is_called FROM noeuds_port_seq")).first()
            seq_last = seqrow[0] if seqrow else 9000
            target_next = max(current_max, seq_last) + 1
            conn.execute(text(f"SELECT setval('noeuds_port_seq', {target_next - 1}, true)"))
    except Exception as e:
        print(f"ℹ️  Migration séquence port noeuds : {e}")

_ensure_noeuds_port_sequence()


# Migration additive : colonne `priority` sur noeud_etages.
# Backfill : is_primary=true → priority=1, is_primary=false → priority=2,3,...
# ordonnée par assigned_at. Idempotent.
def _ensure_noeud_etage_priority():
    from sqlalchemy import text
    with db_engine.begin() as conn:
        try:
            conn.execute(text("ALTER TABLE noeud_etages ADD COLUMN IF NOT EXISTS priority INTEGER"))
            # Backfill : primaires → 1
            conn.execute(text("""
                UPDATE noeud_etages SET priority = 1
                WHERE priority IS NULL AND is_primary = TRUE
            """))
            # Backfill : standbys → 2,3,4… par ordre chronologique par étage
            conn.execute(text("""
                WITH ranked AS (
                    SELECT id, ROW_NUMBER() OVER (
                        PARTITION BY num_etage ORDER BY assigned_at ASC, id ASC
                    ) + 1 AS new_priority
                    FROM noeud_etages
                    WHERE priority IS NULL AND is_primary = FALSE
                )
                UPDATE noeud_etages ne
                SET priority = r.new_priority
                FROM ranked r WHERE ne.id = r.id
            """))
            # NOT NULL après backfill
            conn.execute(text("""
                UPDATE noeud_etages SET priority = 2 WHERE priority IS NULL
            """))
            conn.execute(text("ALTER TABLE noeud_etages ALTER COLUMN priority SET NOT NULL"))
            conn.execute(text("ALTER TABLE noeud_etages ALTER COLUMN priority SET DEFAULT 2"))
            # Index pour (num_etage, priority) — utilisé par le routing
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_noeud_etage_priority "
                "ON noeud_etages (num_etage, priority)"
            ))
        except Exception as e:
            print(f"ℹ️  Migration priority noeud_etages : {e}")

_ensure_noeud_etage_priority()


# Migration additive : modèle 2-états (Active / Panne) pour les noeuds.
# Convertit les valeurs historiques (Offline/Degraded) si la table existait
# déjà avec l'ancien modèle 4-états, puis recrée la CheckConstraint avec
# la nouvelle whitelist. Idempotent — safe à relancer.
def _ensure_noeud_status_simplified():
    from sqlalchemy import text
    with db_engine.begin() as conn:
        try:
            # 1. UPDATE des anciens statuts vers le modèle 2-états
            conn.execute(text("""
                UPDATE noeuds SET statut = 'Panne'
                WHERE statut IN ('Offline', 'Degraded')
            """))
            # 2. Drop l'ancienne contrainte si elle existe avec le vieux nom
            conn.execute(text("""
                ALTER TABLE noeuds DROP CONSTRAINT IF EXISTS ck_noeud_statut_valid
            """))
            # 3. Recrée la contrainte 2-états
            conn.execute(text("""
                ALTER TABLE noeuds ADD CONSTRAINT ck_noeud_statut_valid
                CHECK (statut IN ('Active', 'Panne'))
            """))
        except Exception as e:
            # Si la table n'existe pas encore (premier boot avant create_all
            # qui a lieu plus haut), on no-op. Cf. note d'ordre des migrations.
            print(f"ℹ️  Migration noeud statut (2-états) : {e}")

_ensure_noeud_status_simplified()


# Migration additive : tables d'orchestration Edge Nodes. `create_all` les
# créera sur base vierge. Sur base existante c'est un no-op. On ajoute un
# seed minimal "Node A / Node B" si la table est vide pour que l'admin
# trouve déjà 2 noeuds prêts à être attribués au premier boot (cf. PART 1).
def _seed_default_nodes():
    from data import models as _m
    from data.database import SessionLocal as _Session
    db = _Session()
    try:
        existing = db.query(_m.Noeud).count()
        if existing > 0:
            return  # déjà initialisé, on ne touche pas

        # MAC par défaut pour les 2 noeuds seed (préfixe 52:54:00 = QEMU/KVM
        # virtio — convention pour différencier les VMs des appareils physiques).
        defaults = [
            {"nom": "Node A", "description": "Edge Node par défaut (seed system_init)",
             "ip_adress": "127.0.0.1", "port": 9001, "token": secrets.token_urlsafe(32),
             "mac_adresse": "52:54:00:00:00:01"},
            {"nom": "Node B", "description": "Edge Node par défaut (seed system_init)",
             "ip_adress": "127.0.0.1", "port": 9002, "token": secrets.token_urlsafe(32),
             "mac_adresse": "52:54:00:00:00:02"},
        ]
        for d in defaults:
            db.add(_m.Noeud(**d, statut="Panne", created_by_admin=False))
        db.commit()
        print(f"🌱 Seed initial : {len(defaults)} noeuds par défaut créés (sans étage).")
    except Exception as e:
        db.rollback()
        print(f"⚠️ Seed noeuds par défaut échoué : {e}")
    finally:
        db.close()

_seed_default_nodes()


# Backfill du vocabulaire persistant à partir des objets existants. Idempotent
# (INSERT ... ON CONFLICT DO NOTHING). Tourne une seule fois par démarrage —
# pas un hot-path. Garantit qu'après une première montée du serveur sur une
# base déjà peuplée, les `vocab_types` / `vocab_marques` reflètent la réalité.
def _backfill_vocab_tables():
    from sqlalchemy import text
    db = SessionLocal()
    try:
        # Types : SELECT DISTINCT objet.type_objet → INSERT IGNORE.
        rows = db.query(models.Objet.type_objet).filter(models.Objet.type_objet.isnot(None)).distinct().all()
        for (nom,) in rows:
            if not nom:
                continue
            try:
                db.execute(
                    text("INSERT INTO vocab_types (nom, date_added) VALUES (:n, NOW()) ON CONFLICT (nom) DO NOTHING"),
                    {"n": nom},
                )
            except Exception as e:
                print(f"⚠️ Backfill vocab_types ({nom}) : {e}")

        rows = db.query(models.Objet.nom_marque).filter(models.Objet.nom_marque.isnot(None)).distinct().all()
        for (nom,) in rows:
            if not nom:
                continue
            try:
                db.execute(
                    text("INSERT INTO vocab_marques (nom, date_added) VALUES (:n, NOW()) ON CONFLICT (nom) DO NOTHING"),
                    {"n": nom},
                )
            except Exception as e:
                print(f"⚠️ Backfill vocab_marques ({nom}) : {e}")

        db.commit()
    except Exception as e:
        db.rollback()
        print(f"⚠️ Backfill vocab impossible : {e}")
    finally:
        db.close()

_backfill_vocab_tables()

app = FastAPI(title="SmartFind API")

# Rate limiter partagé (stocke l'état dans Redis en prod via REDIS_URL si défini)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# --- BACKGROUND MONITORING (PING) ---
def _ping_whitelist() -> set:
    """Liste blanche des id_objet à pinger, parsée depuis l'env var
    `PING_OBJECT_IDS` (séparés par virgule, ex. "36,38"). Si la variable est
    absente ou vide, on retourne un set vide → la tâche n'enverra aucun ping,
    ce qui évite que tous les objets seedés bascule en Panne quand leurs IPs
    fictives ne répondent pas.

    Pour la démo PFE : `PING_OBJECT_IDS=36,38` cible uniquement les 2 vrais
    appareils (imprimante test, Hikvision DS-Test) qui tournent sur le LAN
    universitaire avec une vraie IP joignable."""
    raw = os.getenv("PING_OBJECT_IDS", "").strip()
    if not raw:
        return set()
    ids = set()
    for piece in raw.split(","):
        piece = piece.strip()
        if piece.isdigit():
            ids.add(int(piece))
    return ids


# Cadence + seuil de tolérance du Ping Monitor.
# Pourquoi 30s d'intervalle et 40s de seuil :
#   - Un objet qui ne répond pas à UN ping (30s écoulés) n'est pas
#     immédiatement marqué en Panne — bruit réseau, micro-latence Wi-Fi.
#   - Au prochain cycle (60s après dernière réussite), le seuil de 40s est
#     dépassé → bascule en Panne. Effet : 2 pings ratés consécutifs.
#   - 40s ≥ 30s pour qu'un simple cycle manqué ne suffise PAS.
PING_INTERVAL_SEC = 30
PING_PANNE_THRESHOLD_SEC = 40

# Mémoire intra-process : dernier moment où chaque objet a répondu OK au
# probe HTTP /health. Exposée au niveau module pour que les routers (admin
# qui résout une alerte, admin qui force le statut à Disponible/Occupé)
# puissent RÉ-AMORCER la grâce et empêcher la ping_task de re-créer
# instantanément une alerte alors que le device est peut-être encore down.
_PING_LAST_SUCCESS: dict[int, datetime] = {}

# Objets explicitement mis en sourdine par l'admin (clic « Résoudre ») :
# le ping monitor ne ré-armera PLUS aucune alerte pour ces objets tant que
# le device n'a pas effectivement répondu à un probe /health au moins une
# fois. Au premier succès, l'objet sort automatiquement du muet.
#
# Pourquoi : sans ça, si l'admin résout une alerte alors que le device est
# encore physiquement down (Termux killed, prise débranchée…), une nouvelle
# alerte est recréée au cycle suivant → l'UI semble cassée du point de vue
# admin (« je viens de la résoudre et elle revient »). Avec ce mute, le
# clic « Résoudre » est respecté comme une décision admin définitive
# jusqu'à ce que le device se manifeste à nouveau.
_PING_MUTED_UNTIL_RECOVERY: set[int] = set()


def reset_ping_grace(id_objet: int) -> None:
    """Acquitte définitivement le ping monitor pour `id_objet` jusqu'à ce
    que le device se manifeste.

    Utilisé après une intervention admin (résolution d'alerte, changement
    manuel de statut vers Disponible/Occupé). Effet combiné :
      1. `last_success` remis à `now` → grâce immédiate de 40 s.
      2. `_PING_MUTED_UNTIL_RECOVERY` armé → tant que le device n'a pas
         répondu à un probe HTTP /health, aucune alerte n'est ré-armée.
    Au premier `is_active=True`, le mute est automatiquement levé.
    """
    _PING_LAST_SUCCESS[id_objet] = datetime.utcnow()
    _PING_MUTED_UNTIL_RECOVERY.add(id_objet)


async def ping_devices_background_task():
    """
    Tâche d'arrière-plan qui ping les appareils whitelistés toutes les
    `PING_INTERVAL_SEC` secondes. Bascule un objet en `Panne` quand il n'a
    plus répondu depuis `PING_PANNE_THRESHOLD_SEC` secondes — soit ~2 pings
    consécutifs ratés avec l'intervalle de 30s.

    ⚠️ Restreinte à une whitelist d'IDs (`PING_OBJECT_IDS` env var). Sans
    whitelist, la tâche tourne à vide — c'est volontaire pour ne pas
    écraser les statuts des dizaines d'objets de démo dont les IPs ne sont
    pas réellement joignables.
    """
    whitelist = _ping_whitelist()
    if not whitelist:
        print("⏸️  Ping Monitor : PING_OBJECT_IDS vide → désactivé (aucun ping envoyé)")
        return

    print(
        f"🚀 Démarrage du Ping Monitor — IDs surveillés : {sorted(whitelist)} "
        f"(interval={PING_INTERVAL_SEC}s, seuil Panne={PING_PANNE_THRESHOLD_SEC}s)"
    )
    await asyncio.sleep(5)

    # Mémoire intra-process : dernier moment où chaque objet a répondu OK.
    # On accorde une grâce initiale en posant `now` au boot : un objet
    # encore en démarrage n'est pas immédiatement déclaré Panne tant que
    # PING_PANNE_THRESHOLD_SEC ne s'est pas écoulé sans réponse.
    # NB : on réutilise le dict module-level `_PING_LAST_SUCCESS` pour
    # permettre aux routers admin de réamorcer la grâce via reset_ping_grace().
    last_success = _PING_LAST_SUCCESS

    while True:
        try:
            db = SessionLocal()
            now = datetime.utcnow()

            # Filtre SQL strict sur la whitelist — aucun risque de toucher
            # un autre objet par erreur.
            objets_avec_ip = (
                db.query(models.Objet)
                .filter(
                    models.Objet.id_objet.in_(whitelist),
                    models.Objet.ip_adress.isnot(None),
                    models.Objet.ip_adress != "",
                )
                .all()
            )

            # Initialise la grâce pour tout nouvel objet (ou au 1er cycle).
            for objet in objets_avec_ip:
                last_success.setdefault(objet.id_objet, now)

            # On retient les transitions pour les diffuser APRÈS db.commit
            # (sinon le WebSocket reçoit un event avant que la DB n'ait
            # persisté, et un client qui re-fetcherait au même instant
            # verrait l'ancien statut).
            transitions = []  # liste de (id_objet, new_statut, source)

            for objet in objets_avec_ip:
                # Probe applicatif HTTP /health au lieu d'ICMP : on veut
                # détecter l'arrêt du SCRIPT TERMUX qui simule l'appareil,
                # pas seulement que le téléphone est en Wi-Fi.
                # Le script (cf. exemple imprimante Termux) écoute sur le
                # port 9000 et expose /health → si le user fait Ctrl+C, le
                # port se ferme immédiatement → check_device_alive retourne
                # False → silent timer démarre → bascule en Panne au seuil.
                is_active = await check_device_alive(objet.ip_adress, port=9000)
                oid = objet.id_objet

                if is_active:
                    last_success[oid] = now
                    # Le device répond → on lève tout mute admin éventuel.
                    # À partir d'ici, si le device retombe en silence, le
                    # ping monitor pourra à nouveau lever des alertes.
                    if oid in _PING_MUTED_UNTIL_RECOVERY:
                        _PING_MUTED_UNTIL_RECOVERY.discard(oid)
                        print(f"🔔 [PING] [{oid}] {objet.nom_model} → recovery détecté, mute admin levé")
                    if objet.statut in ["Panne", "Signalé"]:
                        objet.statut = "Disponible"
                        objet.last_heartbeat = now
                        transitions.append((oid, "Disponible", "ping-recovery"))
                        # Auto-résolution des alertes IoT ouvertes pour cet
                        # objet : l'objet est redevenu sain, on n'a plus besoin
                        # de la signaler à l'admin.
                        auto_resolve_alerts_for_object(db, oid, source="IoT")
                        print(f"✅ [PING] [{oid}] {objet.nom_model} ({objet.ip_adress}) → Disponible (alertes IoT auto-résolues)")
                else:
                    silent = (now - last_success[oid]).total_seconds()
                    if silent >= PING_PANNE_THRESHOLD_SEC:
                        was_healthy = objet.statut in ["Disponible", "Occupé"]
                        if was_healthy:
                            objet.statut = "Panne"
                            transitions.append((oid, "Panne", "ping-timeout"))

                        # Si l'admin a explicitement résolu une alerte
                        # précédente pour cet objet (clic « Résoudre » →
                        # Disponible/Occupé), on respecte cette décision
                        # tant que le device n'a pas redonné signe de vie.
                        # Le mute est levé automatiquement au 1er probe OK.
                        muted = oid in _PING_MUTED_UNTIL_RECOVERY
                        if muted:
                            continue

                        # On garantit qu'une alerte IoT est ouverte pour cet
                        # objet TANT QU'IL EST SILENCIEUX — y compris si :
                        #   - l'objet était DÉJÀ Panne avant que le monitor
                        #     démarre (restart serveur),
                        #   - un autre chemin a déjà flippé le statut
                        #     (Edge webhook plus rapide).
                        # raise_or_rearm_alert gère l'anti-doublon : il ne
                        # crée PAS un nouveau row si une alerte non-résolue
                        # existe déjà — il ré-arme l'existante.
                        # mark_unread=was_healthy : badge admin pop UNIQUEMENT
                        # sur transition franche (sinon on spam le badge à
                        # chaque cycle de 30s tant que le device reste down).
                        raise_or_rearm_alert(
                            db,
                            id_objet=oid,
                            message=(
                                f"L'objet '{objet.nom_model}' ({objet.ip_adress}) "
                                f"ne répond plus depuis {silent:.0f}s — Panne détectée par ping monitor."
                            ),
                            niveau="Critical",
                            source="IoT",
                            mark_unread=was_healthy,
                        )
                        if was_healthy:
                            print(
                                f"❌ [PING] [{oid}] {objet.nom_model} ({objet.ip_adress}) "
                                f"silencieux depuis {silent:.0f}s ≥ {PING_PANNE_THRESHOLD_SEC}s → Panne (alerte admin créée)"
                            )

            db.commit()
            db.close()

            # Propagation des transitions vers les caches + WebSocket. C'est
            # CRUCIAL : sans ça, le snapshot Redis `statut:{id}` reste sur
            # l'ancienne valeur, et l'UI affiche un statut différent selon
            # qu'elle interroge la DB (search) ou le snapshot Redis (autres
            # endpoints). publish_status_change fait à la fois set_statut_cache
            # (Redis snapshot) ET publish sur channel:statuts (WebSocket).
            for oid, new_statut, source in transitions:
                publish_status_change(oid, new_statut, source=source)

            clear_search_cache()

        except Exception as e:
            print(f"⚠️ Erreur dans le Ping Monitor: {str(e)}")

        await asyncio.sleep(PING_INTERVAL_SEC)


async def heartbeat_ttl_watcher():
    """
    Watcher Redis (rapport §7.3.2 Protocole 1) : pour chaque objet pourvu d'une
    MAC, vérifie l'existence de la clé "heartbeat:{mac}". Si elle a expiré
    (TTL dépassé) alors que l'objet est marqué Disponible/Occupé, on bascule
    son statut en Panne, on crée une alerte (anti-doublon) et on diffuse le
    changement sur Pub/Sub.
    """
    print("🚀 Démarrage du Heartbeat TTL Watcher...")
    await asyncio.sleep(5)

    while True:
        try:
            db = SessionLocal()
            # On traite TOUS les objets pour le monitoring. 
            # Si un objet n'a ni MAC ni IP, il ne peut pas recevoir de heartbeat,
            # donc il doit passer en Panne s'il était par défaut à Disponible.
            objets_iot = db.query(models.Objet).all()

            transitions = []
            rearm_only = []
            recoveries = []
            for objet in objets_iot:
                mac = (objet.mac_adresse or "").strip()
                alive = False
                
                if mac:
                    key = f"heartbeat:{mac}"
                    try:
                        alive = redis_client.exists(key) == 1
                    except Exception as e:
                        print(f"⚠️ Redis exists() échoué pour {key}: {str(e)}")
                        continue
                else:
                    # Sans MAC, l'objet ne peut pas participer au protocole Heartbeat standard.
                    # On le considère mort (False) pour qu'il bascule en Panne s'il est "Disponible".
                    alive = False

                if not alive:
                    if objet.statut in ("Disponible", "Occupé"):
                        # Transition franche → Panne + (création OU ré-armement) d'alerte
                        objet.statut = "Panne"
                        transitions.append(objet.id_objet)
                        raise_or_rearm_alert(
                            db,
                            id_objet=objet.id_objet,
                            message="Heartbeat absent : objet considéré hors-ligne (TTL Redis expiré)",
                        )
                        print(f"❌ [HEARTBEAT-TTL] {objet.nom_model} ({objet.mac_adresse}) → Panne")
                    elif objet.statut == "Panne":
                        # Toujours en Panne : on rafraîchit la date de l'alerte
                        # existante toutes les 5 min mais SANS rallumer le badge
                        # (mark_unread=False). L'admin a déjà vu l'alerte — pas
                        # la peine de le harceler tant que rien de nouveau n'arrive.
                        existante = (
                            db.query(models.Alerte)
                            .filter(
                                models.Alerte.id_objet == objet.id_objet,
                                models.Alerte.est_resolu == False,
                                models.Alerte.source == "IoT",
                                models.Alerte.vu == True,
                            )
                            .order_by(models.Alerte.id_alerte.desc())
                            .first()
                        )
                        if existante and (datetime.utcnow() - (existante.date_alerte or datetime.utcnow())).total_seconds() > 300:
                            raise_or_rearm_alert(
                                db,
                                id_objet=objet.id_objet,
                                message="Objet toujours hors-ligne (rappel automatique)",
                                mark_unread=False,
                            )
                            rearm_only.append(objet.id_objet)
                else:
                    # Heartbeat présent : si l'objet était en Panne, l'auto-recovery
                    # le ramène Disponible et clôt les alertes IoT ouvertes.
                    if objet.statut == "Panne":
                        objet.statut = "Disponible"
                        recoveries.append(objet.id_objet)
                        auto_resolve_alerts_for_object(db, objet.id_objet, source="IoT")
                        print(f"✅ [HEARTBEAT-TTL] {objet.nom_model} ({objet.mac_adresse}) → Disponible (auto-recovery)")

            if transitions or rearm_only or recoveries:
                db.commit()
                clear_search_cache()
                for id_objet in transitions:
                    publish_status_change(id_objet, "Panne", source="heartbeat-ttl")
                for id_objet in recoveries:
                    publish_status_change(id_objet, "Disponible", source="heartbeat-recovery")
            db.close()
        except Exception as e:
            print(f"⚠️ Erreur dans le Heartbeat TTL Watcher : {str(e)}")

        await asyncio.sleep(HEARTBEAT_WATCHER_INTERVAL)


async def usage_rollover_scheduler():
    """
    Rollover mensuel des compteurs d'utilisation Redis → Postgres.

    Tourne en continu, dort jusqu'au 1er du mois prochain à 00h05 UTC, puis
    appelle `rollover_previous_month`. Idempotent grâce à la contrainte
    UNIQUE de `usage_stats_monthly`.
    """
    print("🚀 Démarrage du Rollover Scheduler (compteurs d'utilisation)...")

    while True:
        now = datetime.utcnow()
        # Calcule le prochain 1er du mois à 00h05 UTC.
        if now.month == 12:
            next_run = datetime(now.year + 1, 1, 1, 0, 5, 0)
        else:
            next_run = datetime(now.year, now.month + 1, 1, 0, 5, 0)

        delay = max(60, (next_run - now).total_seconds())
        print(f"⏰ Prochain rollover usage_stats : {next_run.isoformat()}Z (dans {int(delay)}s)")
        await asyncio.sleep(delay)

        try:
            db = SessionLocal()
            try:
                rollover_previous_month(db)
            finally:
                db.close()
        except Exception as e:
            print(f"⚠️ Rollover usage_stats échoué : {e}")


def _catch_up_usage_rollover() -> None:
    """
    Au démarrage, vérifie qu'aucun mois n'a été oublié et rattrape les
    archives manquantes.

    Cas typique : le serveur a été éteint pendant la fenêtre du 1er du mois,
    le scheduler a manqué son rendez-vous → on rattrape ici, idempotent.
    """
    try:
        last_run_iso = redis_client.get(USAGE_ROLLOVER_KEY)
        now = datetime.utcnow()

        if not last_run_iso:
            # Premier démarrage : initialise la sentinelle. Pose aussi la
            # date d'activation du tracking (utilisée par /periods pour
            # marquer le premier mois comme partiel s'il a démarré en
            # cours de mois).
            redis_client.set(USAGE_ROLLOVER_KEY, now.isoformat())
            redis_client.set(USAGE_TRACKING_STARTED_KEY, now.isoformat(), nx=True)
            return

        last_run = datetime.fromisoformat(last_run_iso)
        # Si le mois courant > celui du dernier rollover, il y a un retard.
        if (now.year, now.month) > (last_run.year, last_run.month):
            print(f"⚠️ Rollover en retard (dernier : {last_run.isoformat()}Z) — rattrapage...")
            db = SessionLocal()
            try:
                # Rattrape mois par mois entre last_run+1 et now-1 (mois courant exclu).
                cursor_year, cursor_month = last_run.year, last_run.month
                while (cursor_year, cursor_month) < (now.year, now.month):
                    rollover_period(db, cursor_year, cursor_month)
                    if cursor_month == 12:
                        cursor_year, cursor_month = cursor_year + 1, 1
                    else:
                        cursor_month += 1
            finally:
                db.close()
            redis_client.set(USAGE_ROLLOVER_KEY, now.isoformat())
            print("✅ Rattrapage rollover terminé")
    except Exception as e:
        print(f"⚠️ Catch-up rollover échoué : {e}")


def _preload_statuts_into_redis() -> None:
    """Précharge `statut:{id}` dans Redis pour chaque objet existant — garantit
    la cohérence du snapshot Redis même après un redémarrage serveur (rapport §7.3.3)."""
    try:
        db = SessionLocal()
        objets = db.query(models.Objet.id_objet, models.Objet.statut).all()
        for id_objet, statut in objets:
            set_statut_cache(id_objet, statut or "Disponible")
        db.close()
        print(f"🔄 Statuts préchargés dans Redis : {len(objets)} objets")
    except Exception as e:
        print(f"⚠️ Preload statuts échoué : {e}")


async def _edge_cold_start():
    """Au démarrage : provisionne tous les objets de la BDD vers leurs Edge
    Nodes respectifs. No-op si EDGE_NODE_FLOORS n'est pas configuré.

    Tourne une seule fois après le boot, en thread non-bloquant pour ne
    pas retarder l'application si un Edge ne répond pas.
    """
    try:
        import orchestrator
        if not orchestrator.is_enabled():
            return
        # Petit délai pour laisser le temps aux services partenaires de
        # se stabiliser après un redémarrage simultané (Docker compose).
        await asyncio.sleep(2)
        db = SessionLocal()
        try:
            # joinedload(salle) pour que `_serialize_objet` ait num_etage
            # sans déclencher une requête par objet.
            from sqlalchemy.orm import joinedload
            objets_all = db.query(models.Objet).options(joinedload(models.Objet.salle)).all()
            # 1) Pré-remplit le DEVICE_LOCATION_REGISTRY interne — ainsi
            #    le routage Flux 5 (status) marche même si un Edge est down
            #    au démarrage (l'Edge sera réessayé à la prochaine requête).
            orchestrator.populate_registry_from_db(objets_all)
            # 2) Bulk provisioning vers les Edges (best effort).
            summary = orchestrator.bulk_provision_all(objets_all)
            print(f"🛰️  Edge cold-start : {summary}")
        finally:
            db.close()
    except Exception as e:
        print(f"⚠️ Edge cold-start a échoué : {e}")


@app.on_event("startup")
async def startup_event():
    # _preload_statuts_into_redis()
    print("🚀 Server started (Redis preloading skipped for debug)")

    # Rattrapage du rollover si on a manqué un (ou plusieurs) mois.
    _catch_up_usage_rollover()

    # Lance le scheduler mensuel des stats d'utilisation.
    asyncio.create_task(usage_rollover_scheduler())

    # Edge Nodes : annonce le parc complet à chaque Edge. Tourne en
    # arrière-plan, ne bloque pas le boot. No-op si pas de config.
    asyncio.create_task(_edge_cold_start())

    # Edge orchestrator : health monitoring + failover automatique +
    # load balancing dynamique. Cf. data/edge_orchestrator.py
    if os.getenv("EDGE_ORCHESTRATOR_DISABLED", "").strip() not in ("1", "true", "True", "yes"):
        from data import edge_orchestrator as _eo
        _eo.start_background_workers()

    # Ping Monitor ciblé : `PING_OBJECT_IDS=36,38` dans Backend/.env active
    # le monitoring ICMP UNIQUEMENT pour ces id_objet (les vrais appareils
    # de démo branchés sur le LAN). Sans cette env var, la fonction
    # s'auto-désactive et n'envoie aucun ping.
    asyncio.create_task(ping_devices_background_task())

    # Toggle de désactivation : utile en démo / capture d'écran pour empêcher
    # le watcher de basculer les objets en "Panne" parce que les agents IoT
    # ne tournent pas. Reset à blanc → comportement normal.
    if os.getenv("HEARTBEAT_WATCHER_DISABLED", "").strip() in ("1", "true", "True", "yes"):
        print("⏸️  Heartbeat TTL Watcher DÉSACTIVÉ (HEARTBEAT_WATCHER_DISABLED=1)")
        return

    # Le ping ICMP reste désactivé : le watcher TTL ci-dessous le remplace
    # pour les objets équipés d'une MAC (Protocole 1 du rapport).
    # asyncio.create_task(heartbeat_ttl_watcher())

# --- CONFIGURATION DU CORS (LIAISON FRONT-BACK) ---
# Origines explicites (localhost) + regex pour toutes les IPs LAN privées
# (10.x, 172.16-31.x, 192.168.x) sur n'importe quel port — utile pour la
# démo sur le réseau du PFE où l'IP du Mac change selon le Wi-Fi.
origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://0.0.0.0:5173",
    " http://192.168.75.206:8000 " ,
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    # IPs LAN privées RFC1918 (4 segments) + port optionnel.
    # 10.x.x.x | 172.16-31.x.x | 192.168.x.x
    allow_origin_regex=r"^http://(10\.\d+\.\d+\.\d+|172\.(1[6-9]|2[0-9]|3[01])\.\d+\.\d+|192\.168\.\d+\.\d+)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if not os.path.exists("uploads"):
    os.makedirs("uploads")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

# --- INCLUSION DES ROUTERS ---
app.include_router(users.router)
app.include_router(objets.router)
app.include_router(search.router)
app.include_router(alertes.router)
app.include_router(iot.router)
app.include_router(public.router)
app.include_router(admin.router)
app.include_router(favoris.router)
app.include_router(realtime.router)
app.include_router(power.router)
app.include_router(device_actions.router)
app.include_router(chat.router)
app.include_router(stats.router)
app.include_router(edge_router.router)
app.include_router(central_api.router)
app.include_router(nodes_router.router)
app.include_router(nodes_router.floor_router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
