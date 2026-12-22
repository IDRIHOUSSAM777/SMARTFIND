from sqlalchemy import (
    Table, Column, Integer, BigInteger, SmallInteger, String, ForeignKey,
    DateTime, Boolean, Float, Index, UniqueConstraint, CheckConstraint,
)
from sqlalchemy.orm import relationship
from datetime import datetime
from data.database import Base

# 1. TABLE D'ASSOCIATION (Doit être définie avant son utilisation)
association_objet_fonction = Table(
    "association_objet_fonction",
    Base.metadata,
    Column("id_objet", Integer, ForeignKey("objets.id_objet"), primary_key=True),
    Column("id_fonction", Integer, ForeignKey("fonctionnalites.id"), primary_key=True)
)

class Etage(Base):
    __tablename__ = "etages"
    num_etage = Column(Integer, primary_key=True, index=True)
    nom_building = Column(String)
    hauteur_metres = Column(Float)
    plan_2d_url = Column(String, nullable=True)

    # Point de sortie / entrée de l'étage (escaliers, ascenseur). Sert au
    # calcul de distance walking-effort : un utilisateur passe par
    # exit(etage_user) → escaliers → exit(etage_objet) pour rejoindre un
    # objet d'un autre étage. Coordonnées dans le même repère que Salle.
    exit_x = Column(Float, nullable=True)
    exit_y = Column(Float, nullable=True)

    salles = relationship("Salle", back_populates="etage")

class Salle(Base):
    __tablename__ = "salles"
    id_salle = Column(Integer, primary_key=True, index=True)
    nom_salle = Column(String)
    coord_x = Column(Float) # Position X du bord supérieur gauche
    coord_y = Column(Float) # Position Y du bord supérieur gauche
    largeur = Column(Float, default=20.0) # Largeur de la salle (en pourcentage ou mètres)
    longueur = Column(Float, default=20.0) # Hauteur de la salle
    num_etage = Column(Integer, ForeignKey("etages.num_etage"), index=True) # Index jointure
    
    etage = relationship("Etage", back_populates="salles")
    objets = relationship("Objet", back_populates="salle")

class Fonctionnalite(Base):
    __tablename__ = "fonctionnalites"
    id = Column(Integer, primary_key=True, index=True)
    nom = Column(String, unique=True, index=True)

    objets = relationship("Objet", secondary=association_objet_fonction, back_populates="fonctionnalites")


# Vocabulaires persistants — historisent les types et marques rencontrés au
# fil des créations d'objets. Survivent à la suppression du dernier objet
# d'un type/marque donné, ce qui permet au frontend de garder ces filtres
# affichés (UX prévisible) sans avoir à requêter `SELECT DISTINCT` à chaque
# fois. La taxonomie ne fait que grandir — cohérent avec un wayfinder où on
# a rarement besoin de "désapprendre" un type d'équipement.
class VocabType(Base):
    __tablename__ = "vocab_types"
    id = Column(Integer, primary_key=True, index=True)
    nom = Column(String, unique=True, index=True, nullable=False)
    date_added = Column(DateTime, default=datetime.utcnow)


class VocabMarque(Base):
    __tablename__ = "vocab_marques"
    id = Column(Integer, primary_key=True, index=True)
    nom = Column(String, unique=True, index=True, nullable=False)
    date_added = Column(DateTime, default=datetime.utcnow)


class Alerte(Base):
    __tablename__ = "alertes"
    
    id_alerte = Column(Integer, primary_key=True, index=True)
    message = Column(String) # Ex: "Bourrage papier", "Surchauffe"
    niveau = Column(String, default="Warning") # Info, Warning, Critical
    source = Column(String) # "Utilisateur" ou "IoT"
    date_alerte = Column(DateTime, default=datetime.utcnow)
    est_resolu = Column(Boolean, default=False) # True quand l'admin a traité le problème
    vu = Column(Boolean, default=False, index=True) # True dès que l'admin consulte la page Alerts
    # Statut explicite (« active » | « resolved ») — synchronisé en permanence
    # avec `est_resolu` (booléen), ajouté pour conserver l'historique avec un
    # libellé clair côté UI sans casser les requêtes existantes qui filtrent
    # sur `est_resolu`.
    status = Column(String, default="active", index=True)

    # Clés étrangères
    id_objet = Column(Integer, ForeignKey("objets.id_objet"), index=True)
    id_utilisateur = Column(Integer, ForeignKey("utilisateurs.id_utilisateur"), nullable=True) # Null si c'est l'IoT
    
    objet = relationship("Objet", back_populates="alertes")
    utilisateur = relationship("Utilisateur")


class Objet(Base):
    __tablename__ = "objets"
    id_objet = Column(Integer, primary_key=True, index=True)
    nom_model = Column(String, index=True)
    nom_marque = Column(String, index=True)
    type_objet = Column(String, index=True)
    description = Column(String, nullable=True)
    # IoT & Réseau
    mac_adresse = Column(String, unique=True, index=True)
    ip_adress = Column(String, nullable=True)
    pos_x = Column(Float, nullable=True)
    pos_y = Column(Float, nullable=True)
    statut = Column(String, default="Disponible", index=True) # Disponible, Occupé, Panne
    last_heartbeat = Column(DateTime, default=datetime.utcnow)
    date_integration = Column(DateTime, default=datetime.utcnow, nullable=True)

    # Gestion alimentation physique (Wake-on-LAN)
    supports_wol = Column(Boolean, default=False)  # L'équipement accepte les Magic Packets
    power_state = Column(String, default="unknown")  # on | sleep | unknown
    last_wake_at = Column(DateTime, nullable=True)  # Dernier réveil déclenché par l'app

    # Dernière transition vers "Occupé" — alimenté par data.usage_service.
    # Utilisé pour la fraîcheur dans le ranking de recherche et le tableau
    # de bord admin. Pas un compteur : juste un timestamp.
    last_used_at = Column(DateTime, nullable=True, index=True)

    url_photo = Column(String, nullable=True)

    # Clé étrangère indexée pour la performance
    id_salle = Column(Integer, ForeignKey("salles.id_salle"), index=True)

    salle = relationship("Salle", back_populates="objets")
    fonctionnalites = relationship("Fonctionnalite", secondary=association_objet_fonction, back_populates="objets")
    alertes = relationship("Alerte", back_populates="objet")
    favoris_par = relationship("Favori", back_populates="objet", cascade="all, delete-orphan")
    
    # OPTIMISATION MAJEURE : Index Composite pour la recherche Full-Text
    __table_args__ = (
        Index(
            'idx_objets_full_search',
            'nom_model', 'type_objet', 'nom_marque',
            postgresql_ops={
                'nom_model': 'gin_trgm_ops',
                'type_objet': 'gin_trgm_ops',
                'nom_marque': 'gin_trgm_ops'
            },
            postgresql_using='gin'
        ),
    )

class Utilisateur(Base):
    __tablename__ = "utilisateurs"
    id_utilisateur = Column(Integer, primary_key=True, index=True)
    nom = Column(String)
    prenom = Column(String)
    email = Column(String, unique=True, index=True)
    hashed_password = Column(String)
    code_verification = Column(String, nullable=True)
    otp_expires_at = Column(DateTime, nullable=True)
    otp_attempts = Column(Integer, default=0)
    est_verifie = Column(Boolean, default=False)
    status = Column(String, default="pending") # pending, active, refused, disabled
    created_by_admin = Column(Boolean, default=False)
    vu_par_admin = Column(Boolean, default=False, index=True)
    historiques = relationship("Historique", back_populates="utilisateur")
    favoris = relationship("Favori", back_populates="utilisateur", cascade="all, delete-orphan")



class Favori(Base):
    __tablename__ = "favoris"
    id_utilisateur = Column(Integer, ForeignKey("utilisateurs.id_utilisateur"), primary_key=True)
    id_objet = Column(Integer, ForeignKey("objets.id_objet"), primary_key=True)
    date_ajout = Column(DateTime, default=datetime.utcnow)

    utilisateur = relationship("Utilisateur", back_populates="favoris")
    objet = relationship("Objet", back_populates="favoris_par")

class Historique(Base):
    __tablename__ = "historiques"
    id_historique = Column(Integer, primary_key=True, index=True)
    date_his = Column(DateTime, default=datetime.utcnow)
    requete_search = Column(String)
    id_utilisateur = Column(Integer, ForeignKey("utilisateurs.id_utilisateur"), index=True)

    utilisateur = relationship("Utilisateur", back_populates="historiques")


class DeviceTask(Base):
    """
    Tâche envoyée à un équipement interactif (Imprimante, Scanner, Projecteur,
    Écran, Visio). Persistée pour historique, debug et polling côté frontend.

    Cycle de vie :
        pending → dispatched → running → success | failed | timeout

    payload_path : fichier téléversé par l'utilisateur (PDF, image), relatif à uploads/.
    result_path  : fichier retourné par l'agent (ex: PDF scanné).
    result_url   : lien généré côté backend (ex: URL Jitsi pour la visio).
    """
    __tablename__ = "device_tasks"

    id_task = Column(Integer, primary_key=True, index=True)
    id_objet = Column(Integer, ForeignKey("objets.id_objet"), index=True, nullable=False)
    id_utilisateur = Column(Integer, ForeignKey("utilisateurs.id_utilisateur"), index=True, nullable=True)
    action = Column(String, index=True, nullable=False)
    status = Column(String, default="pending", index=True)
    payload_path = Column(String, nullable=True)
    payload_text = Column(String, nullable=True)
    result_path = Column(String, nullable=True)
    result_url = Column(String, nullable=True)
    error = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    completed_at = Column(DateTime, nullable=True)

    objet = relationship("Objet")
    utilisateur = relationship("Utilisateur")


class UsageStatsMonthly(Base):
    """
    Archive mensuelle des compteurs d'utilisation. Une ligne par
    (objet, année, mois). Alimentée par la tâche planifiée
    `data.usage_service.rollover_previous_month()` le 1er de chaque mois.

    Source d'événements : transitions vers "Occupé" (auto-action utilisateur,
    heartbeat IoT, webhook). Le compteur live du mois en cours vit dans Redis
    (`usage:counter:{YYYY-MM}:{id_objet}`) ; cette table conserve uniquement
    l'historique des mois fermés.

    Idempotence : la contrainte UNIQUE (id_objet, period_year, period_month)
    permet de relancer le rollover sans créer de doublons (UPSERT).
    """
    __tablename__ = "usage_stats_monthly"

    id_stat = Column(BigInteger, primary_key=True, index=True)
    id_objet = Column(
        Integer,
        ForeignKey("objets.id_objet", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_year = Column(SmallInteger, nullable=False)
    period_month = Column(SmallInteger, nullable=False)
    usage_count = Column(Integer, nullable=False, default=0)
    first_used_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    archived_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    objet = relationship("Objet")

    __table_args__ = (
        UniqueConstraint(
            "id_objet", "period_year", "period_month",
            name="uq_usage_stats_monthly_object_period",
        ),
        # Top-N rapide pour une période (admin : top du mois X)
        Index(
            "idx_usage_stats_period_count",
            "period_year", "period_month", "usage_count",
        ),
        # Historique d'un objet (12 derniers mois)
        Index(
            "idx_usage_stats_object_period",
            "id_objet", "period_year", "period_month",
        ),
        CheckConstraint(
            "period_month BETWEEN 1 AND 12",
            name="ck_usage_stats_month_valid",
        ),
    )


# ─────────────────────────────────────────────────────────────────────
#  Noeud — Edge Node enregistré en BDD (remplace EDGE_NODE_FLOORS env).
#
#  Conforme au diagramme de classes (id_noeud, mac_adresse, ip_adress,
#  statut, description, etat_ressources) + colonnes opérationnelles
#  nécessaires à la supervision / failover / load balancing.
#
#  Lecture / écriture concurrente : la sélection d'un noeud cible pour
#  un failover doit prendre un SELECT … FOR UPDATE sur la ligne candidate
#  pour éviter qu'un autre worker l'élise simultanément.
# ─────────────────────────────────────────────────────────────────────
class Noeud(Base):
    __tablename__ = "noeuds"

    id_noeud = Column(Integer, primary_key=True, index=True)

    # Identité / réseau (cf. diagramme de classes)
    nom = Column(String, unique=True, nullable=False, index=True)   # "Node A"
    mac_adresse = Column(String, unique=True, nullable=True)
    ip_adress = Column(String, nullable=False)                       # ex. "192.168.75.81"
    port = Column(Integer, nullable=False, default=9001)
    token = Column(String, nullable=False)                           # X-Edge-Token partagé

    # État opérationnel
    statut = Column(String, nullable=False, default="Panne")         # Active | Panne (modèle simplifié 2-états)
    description = Column(String, nullable=True)
    etat_ressources = Column(String, nullable=True)                  # JSON libre (cpu, mem, uptime)

    # Health monitoring
    cpu_load = Column(Float, nullable=False, default=0.0)            # 0..1 normalisé
    object_count = Column(Integer, nullable=False, default=0)
    last_heartbeat = Column(DateTime, nullable=True)
    consecutive_misses = Column(Integer, nullable=False, default=0)

    # Audit
    created_by_admin = Column(Boolean, nullable=False, default=True)
    date_creation = Column(DateTime, nullable=False, default=datetime.utcnow)

    # Relations
    assignments = relationship(
        "NoeudEtage",
        back_populates="noeud",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint(
            "statut IN ('Active', 'Panne')",
            name="ck_noeud_statut_valid",
        ),
    )


class NoeudEtage(Base):
    """Attribution N-N entre Noeuds et Étages — modèle PRIMARY/STANDBY.

    priority : entier strictement croissant, 1 = primary actif, 2 = secondaire
    standby, 3 = tertiaire standby, etc. UN SEUL noeud avec priority=1 par
    étage (contrainte applicative, pas BDD car réordonnancement transactionnel).

    is_primary : conservé pour rétro-compat affichage. Toujours synchronisé
    avec (priority == 1). Source de vérité = priority.

    assigned_by : "admin" / "auto_failover" / "auto_promote" / "system_init".
    Trace l'origine — différencie les promotions auto des choix admin.
    """
    __tablename__ = "noeud_etages"

    id = Column(Integer, primary_key=True, index=True)
    id_noeud = Column(
        Integer,
        ForeignKey("noeuds.id_noeud", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    num_etage = Column(Integer, nullable=False, index=True)
    priority = Column(Integer, nullable=False, default=1)  # 1 = primary actif
    is_primary = Column(Boolean, nullable=False, default=False)  # dérivé pour compat
    assigned_by = Column(String, nullable=False, default="admin")
    assigned_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    noeud = relationship("Noeud", back_populates="assignments")

    __table_args__ = (
        UniqueConstraint("id_noeud", "num_etage", name="uq_noeud_etage_pair"),
        Index("idx_noeud_etage_floor", "num_etage"),
        Index("idx_noeud_etage_noeud", "id_noeud"),
        Index("idx_noeud_etage_priority", "num_etage", "priority"),
    )
