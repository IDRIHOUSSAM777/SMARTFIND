from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime

# --- IoT ---
class HeartbeatSchema(BaseModel):
    mac_adresse: str
    statut: str

# --- Fonctionnalités ---
class FonctionnaliteBase(BaseModel):
    id: int
    nom: str
    class Config:
        from_attributes = True

# --- Objets ---
class ObjetBase(BaseModel):
    nom_model: str
    type_objet: str
    nom_marque: str
    mac_adresse: Optional[str] = None

class ObjetCreate(ObjetBase):
    id_salle: int
    ip_adress: Optional[str] = None
    pos_x: Optional[float] = None
    pos_y: Optional[float] = None
    description: Optional[str] = None
    fonctionnalites: List[str] = [] # Liste de noms (ex: ["Wifi", "Scanner"])

class ObjetUpdate(BaseModel):
    nom_model: Optional[str] = None
    statut: Optional[str] = None
    description: Optional[str] = None
    nom_marque: Optional[str] = None
    type_objet: Optional[str] = None
    mac_adresse: Optional[str] = None
    ip_adress: Optional[str] = None
    id_salle: Optional[int] = None
    pos_x: Optional[float] = None
    pos_y: Optional[float] = None
    fonctionnalites: Optional[List[str]] = None
    supports_wol: Optional[bool] = None
    power_state: Optional[str] = None

class ObjetResponse(ObjetBase):
    id_objet: int
    id_salle: Optional[int]
    ip_adress: Optional[str]
    pos_x: Optional[float]
    pos_y: Optional[float]
    statut: str
    url_photo: Optional[str]
    date_integration: Optional[datetime] = None
    fonctionnalites: List[FonctionnaliteBase] = [] # Objets complets
    distance_m: Optional[float] = None
    waiting_count: int = 0
    popularity_score: Optional[float] = None
    relevance_score: Optional[float] = None
    supports_wol: bool = False
    power_state: str = "unknown"
    last_wake_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class WakeResponse(BaseModel):
    message: str
    mac_adresse: str
    power_state: str
    triggered_at: datetime

# --- Utilisateurs ---
class UserCreate(BaseModel):
    email: str
    password: str
    nom: str
    prenom: str

class AdminUserCreate(BaseModel):
    email: str
    nom: str
    prenom: str


class VerifyEmailRequest(BaseModel):
    email: str
    code: str

class ResendOTPRequest(BaseModel):
    email: str


class SignupConfirmRequest(BaseModel):
    """Étape 2 du signup : confirme l'OTP et crée le compte.
    Les infos personnelles sont renvoyées en bloc avec le code."""
    email: str
    password: str
    nom: str
    prenom: str
    code: str

class ForgotPasswordRequest(BaseModel):
    email: str

class ResetPasswordRequest(BaseModel):
    email: str
    code: str
    new_password: str

class UserUpdate(BaseModel):
    nom: Optional[str] = None
    prenom: Optional[str] = None
    current_password: Optional[str] = None
    password: Optional[str] = None
    # OTP requis uniquement quand `password` est renseigné — la mise à jour de
    # nom/prenom seuls reste accessible sans vérification email.
    code: Optional[str] = None


class RequestPasswordOTPRequest(BaseModel):
    """Demande l'envoi d'un code de vérification email avant changement de mot de passe."""
    current_password: str

class UserResponse(BaseModel):
    id_utilisateur: int
    email: str
    nom: str
    prenom: str
    status: str
    created_by_admin: bool

    
    class Config:
        from_attributes = True

class Token(BaseModel):
    access_token: str
    token_type: str

# --- Historique ---


# --- Alertes ---
class AlerteCreate(BaseModel):
    message: str
    niveau: str = "Warning"

class AlerteResponse(BaseModel):
    id_alerte: int
    message: str
    niveau: str
    source: str
    date_alerte: datetime
    est_resolu: bool
    status: str = "active"  # « active » | « resolved »

    # Pour afficher les noms au lieu des ID (Plus lisible)
    nom_objet: str
    nom_signaleur: Optional[str] = "Système IoT"
    id_objet: Optional[int] = None

    class Config:
        from_attributes = True

class HistoriqueResponse(BaseModel):
    id_historique: int
    date_his: datetime
    requete_search: str
    class Config:
        from_attributes = True


class CategoryResponse(BaseModel):
    nom: str
    count: int  # Nombre d'objets DISTINCT dans cette catégorie (type ou fonction).
    # `kinds` indique les "façons" dont cette catégorie est représentée :
    #   ["type"]            → uniquement un type natif (ex: "Routeur")
    #   ["fonction"]        → uniquement une fonctionnalité (ex: "Bluetooth")
    #   ["type", "fonction"] → les deux ; un Scanner natif ET une imprimante
    #                          avec fonction Scanner partagent le nom
    kinds: List[str] = []

    class Config:
        from_attributes = True
# --- Equipment Details & Reservation Queue ---
class EquipmentLocation(BaseModel):
    building: Optional[str] = None
    floor: Optional[int] = None
    room: Optional[str] = None


class EquipmentDetailsResponse(BaseModel):
    id: int
    name: str # Aliased for Equipment.jsx
    type: Optional[str] = None # Aliased for Equipment.jsx
    marque: Optional[str] = None # Aliased for Equipment.jsx
    
    # Old field names for compatibility (EditEquipment.jsx, etc.)
    nom_model: str 
    type_objet: str
    nom_marque: str
    id_salle: Optional[int] = None
    
    status: str
    mac_adresse: Optional[str] = None
    ip_adress: Optional[str] = None
    localisation: EquipmentLocation
    distance_m: Optional[float] = None
    description: Optional[str] = None
    url_photo: Optional[str] = None
    date_integration: Optional[datetime] = None
    fonctionnalites: List[str] = []
    supports_wol: bool = False
    power_state: str = "unknown"
    last_wake_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- Favoris ---
class FavoriResponse(BaseModel):
    id_objet: int
    nom_model: str
    nom_marque: Optional[str] = None
    type_objet: Optional[str] = None
    statut: str
    url_photo: Optional[str] = None
    date_ajout: datetime

    class Config:
        from_attributes = True


# --- Actions utilisateur → équipement ---
class ActionSpec(BaseModel):
    """Spec d'une action disponible, exposée au frontend pour rendu dynamique."""
    key: str
    label_fr: str
    input_kind: str  # none | file | url | text
    accept: Optional[str] = None
    max_size: Optional[int] = None
    placeholder: Optional[str] = None
    optional: Optional[bool] = None
    returns: str = "none"  # none | file | session_url


class TaskStatusResponse(BaseModel):
    id_task: int
    id_objet: int
    action: str
    status: str  # pending | dispatched | running | success | failed | timeout
    payload_path: Optional[str] = None
    payload_text: Optional[str] = None
    result_path: Optional[str] = None
    result_url: Optional[str] = None
    error: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ActionDispatchResponse(BaseModel):
    """Retour immédiat après POST /objets/{id}/action."""
    task_id: int
    status: str
    message: str
    auto_wake: Optional[dict] = None
    result_url: Optional[str] = None  # rempli si action synchrone (visio)


class AgentCallback(BaseModel):
    """Payload envoyé par l'agent local quand une tâche se termine."""
    task_id: int
    status: str  # success | failed | running
    result_url: Optional[str] = None
    error: Optional[str] = None



# ─────────────────────────────────────────────────────────────────────
#  Noeud / Edge Node — schemas pour /admin/nodes
# ─────────────────────────────────────────────────────────────────────

class NoeudAssignmentResponse(BaseModel):
    num_etage: int
    is_primary: bool
    assigned_by: str
    assigned_at: datetime

    class Config:
        from_attributes = True


class NoeudResponse(BaseModel):
    id_noeud: int
    nom: str
    description: Optional[str] = None
    mac_adresse: Optional[str] = None
    ip_adress: str
    port: int
    statut: str  # Active | Degraded | Offline | Panne
    cpu_load: float
    object_count: int
    last_heartbeat: Optional[datetime] = None
    consecutive_misses: int
    etat_ressources: Optional[str] = None
    date_creation: datetime
    assignments: List[NoeudAssignmentResponse] = []

    class Config:
        from_attributes = True


class NoeudCreate(BaseModel):
    """Création d'un noeud + attribution étage principal + étages secondaires
    optionnels.

    `port` et `token` sont AUTO-générés côté serveur (séquence Postgres pour
    le port, secrets.token_urlsafe pour le token). Si fournis par le client
    ils sont ignorés — l'admin n'a pas besoin de les saisir.

    `mac_adresse` est OBLIGATOIRE — identifiant matériel unique du noeud.
    Format validé côté endpoint : 6 paires hex séparées par `:` ou `-`.
    """
    nom: str
    ip_adress: str
    mac_adresse: str   # OBLIGATOIRE — validé format + unicité
    description: Optional[str] = None
    primary_etage: Optional[int] = None  # None autorisé uniquement pour seed
    additional_etages: List[int] = []
    # Compatibilité ascendante : acceptés mais IGNORÉS par l'endpoint.
    port: Optional[int] = None
    token: Optional[str] = None


class NoeudUpdate(BaseModel):
    """Modification d'infos du noeud sans toucher aux assignments.

    Pour changer les attributions, utiliser POST/DELETE /admin/nodes/{id}/floors.
    `port` et `token` ne sont PAS modifiables après création — gérés par
    l'orchestrateur uniquement.
    """
    nom: Optional[str] = None
    description: Optional[str] = None
    ip_adress: Optional[str] = None
    mac_adresse: Optional[str] = None


class AssignFloorRequest(BaseModel):
    num_etage: int
    is_primary: bool = False


class FloorAttributionEntry(BaseModel):
    """Vue 'par étage' utilisée par la page Floor Attribution."""
    num_etage: int
    nom_etage: Optional[str] = None
    noeuds: List[NoeudResponse] = []
    redundancy: int  # nombre de noeuds Active monitorant cet étage
    health: str      # OK | Degraded | At-Risk | Orphan


class FloorAttributionResponse(BaseModel):
    floors: List[FloorAttributionEntry]
    orphan_count: int
    total_nodes: int
    active_nodes: int


class NodeHeartbeatPayload(BaseModel):
    """Payload envoyé par chaque Edge Node toutes les 15-30s sur
    POST /admin/nodes/{id}/heartbeat avec X-Edge-Token."""
    cpu_load: Optional[float] = None      # 0..1
    object_count: Optional[int] = None
    etat_ressources: Optional[str] = None  # JSON string libre
