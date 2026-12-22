import math
import os
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from typing import Dict, List, Optional
from data import models
from search.nlp_service import normalize_text

# Match tier bonuses — used by SmartSearchEngine to prioritize exact > synonym > fuzzy.
# Tuned so that an exact hit always beats a synonym hit regardless of availability bonus (100),
# and a synonym hit always beats a fuzzy/trigram hit.
MATCH_TIER_BONUS = {
    "exact": 500.0,
    "synonym": 250.0,
    "fuzzy": 100.0,
    "trigram": 40.0,
}

class RankingEngine:
    # ── Modèle de distance « walking-effort » avec routage par escaliers ─
    # Pour un wayfinder en intérieur, la distance pertinente n'est pas la
    # ligne droite 3D mais l'effort de marche réel.
    #
    # Modèle :
    #   - Même étage  →  distance 2D directe (ligne droite sur le plan)
    #   - Étages ≠    →  routage par les escaliers de chaque étage :
    #         dist(user → sortie_etage_user)        # marche horizontale
    #       + |Δétage| × FLOOR_HEIGHT_METERS        # escaliers (3 m / étage)
    #       + dist(sortie_etage_objet → objet)      # marche horizontale
    #
    # Le « point de sortie » d'un étage est stocké sur Etage.exit_x/exit_y.
    # S'il manque (étage non configuré), on retombe sur le modèle Manhattan
    # plus grossier : 2D + Δétage × pénalité_walk pour rester utile sans
    # configuration préalable.
    #
    # Surchargeable via FLOOR_HEIGHT_METERS (alias historiques :
    # METERS_PER_FLOOR, FLOOR_WALK_PENALTY_METERS).
    DEFAULT_FLOOR_HEIGHT_METERS = 3.0
    DEFAULT_FALLBACK_PENALTY_METERS = 100.0

    @staticmethod
    def _floor_height_meters() -> float:
        """Hauteur (mètres) d'un étage utilisée pour la marche en escaliers."""
        raw = (
            os.getenv("FLOOR_HEIGHT_METERS")
            or os.getenv("METERS_PER_FLOOR")
        )
        if raw is None:
            return RankingEngine.DEFAULT_FLOOR_HEIGHT_METERS
        try:
            value = float(raw)
            return value if value > 0 else RankingEngine.DEFAULT_FLOOR_HEIGHT_METERS
        except (TypeError, ValueError):
            return RankingEngine.DEFAULT_FLOOR_HEIGHT_METERS

    @staticmethod
    def _fallback_penalty_meters() -> float:
        """Pénalité walking-effort par étage utilisée quand aucun point de
        sortie n'est défini (mode dégradé pour ne pas casser le ranking)."""
        raw = os.getenv("FLOOR_WALK_PENALTY_METERS")
        if raw is None:
            return RankingEngine.DEFAULT_FALLBACK_PENALTY_METERS
        try:
            value = float(raw)
            return value if value > 0 else RankingEngine.DEFAULT_FALLBACK_PENALTY_METERS
        except (TypeError, ValueError):
            return RankingEngine.DEFAULT_FALLBACK_PENALTY_METERS

    @staticmethod
    def _exit_point(etages_index, num_etage):
        """Renvoie (exit_x, exit_y) pour `num_etage` ou None si non défini."""
        if not etages_index or num_etage is None:
            return None
        etage = etages_index.get(num_etage)
        if etage is None:
            return None
        ex = getattr(etage, "exit_x", None)
        ey = getattr(etage, "exit_y", None)
        if ex is None or ey is None:
            return None
        try:
            return float(ex), float(ey)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def distance_from_user(
        obj,
        user_x: Optional[float] = None,
        user_y: Optional[float] = None,
        user_etage: Optional[int] = None,
        etages_index: Optional[dict] = None,
    ) -> float:
        """
        Distance de marche utilisateur → objet, en mètres.

        Mode routé (recommandé, exige `etages_index` + Etage.exit_x/exit_y) :
            d = dist_2D(user, sortie_etage_user)
              + |Δétage| × hauteur_étage
              + dist_2D(sortie_etage_objet, objet)

        Si la position utilisateur, les coordonnées de salle, ou un point de
        sortie sont absents, on dégrade gracieusement :
            - Mêmes étages ou étage inconnu : distance 2D directe.
            - Étages ≠ et sortie indisponible : 2D + |Δétage| × pénalité_walk
              (ancien modèle Manhattan, 25 m / étage par défaut).

        Renvoie `float("inf")` quand rien de calculable (pas de salle ou
        position utilisateur manquante) — interprété comme « inconnu ».

        Exemples (hauteur_étage = 3 m, sorties définies) :
            étage 1 → 2 : d_user→sortie1 + 3   + d_sortie2→objet
            étage 1 → 3 : d_user→sortie1 + 6   + d_sortie3→objet
            étage 1 → N : d_user→sortie1 + (N-1)×3 + d_sortieN→objet

        Le coût ESCALIERS est strictement proportionnel au nombre d'étages
        traversés : généralisable à un bâtiment de 2 ou 50 étages.
        """
        salle = getattr(obj, "salle", None)
        if not salle:
            return float("inf")
        if user_x is None or user_y is None:
            return float("inf")
        obj_x = getattr(salle, "coord_x", None)
        obj_y = getattr(salle, "coord_y", None)
        if obj_x is None or obj_y is None:
            return float("inf")

        obj_x = float(obj_x)
        obj_y = float(obj_y)
        ux = float(user_x)
        uy = float(user_y)

        obj_etage = getattr(salle, "num_etage", None)

        # 1) Étages inconnus ou identiques → distance 2D directe.
        if user_etage is None or obj_etage is None or int(obj_etage) == int(user_etage):
            return math.hypot(obj_x - ux, obj_y - uy)

        # 2) Étages différents → routage par les sorties d'étage.
        floor_diff = abs(int(obj_etage) - int(user_etage))
        floor_height = RankingEngine._floor_height_meters()
        stairs_distance = floor_diff * floor_height

        user_exit = RankingEngine._exit_point(etages_index, int(user_etage))
        obj_exit = RankingEngine._exit_point(etages_index, int(obj_etage))

        if user_exit is not None and obj_exit is not None:
            d_user_to_exit = math.hypot(user_exit[0] - ux, user_exit[1] - uy)
            d_exit_to_obj = math.hypot(obj_x - obj_exit[0], obj_y - obj_exit[1])
            return d_user_to_exit + stairs_distance + d_exit_to_obj

        # 3) Aucun point de sortie configuré → fallback Manhattan walking.
        dist_2d = math.hypot(obj_x - ux, obj_y - uy)
        return dist_2d + floor_diff * RankingEngine._fallback_penalty_meters()

    @staticmethod
    def availability_score(status: Optional[str]) -> float:
        norm = normalize_text(status)
        if "dispon" in norm or norm == "available": return 100.0
        if "occup" in norm or "reserve" in norm or "busy" in norm: return 45.0
        if "panne" in norm or "signal" in norm or "error" in norm: return 10.0
        return 30.0

    @staticmethod
    def status_rank(status: Optional[str]) -> int:
        """Rang de tri (0 = priorité maximale) pour la hiérarchie utilisateur :
        Disponible < Occupé < Quarantaine < Signalé < Panne < (autre).

        Utilisé comme premier critère de la clé lexicographique du tri par
        défaut — un Disponible bat toujours un Occupé, peu importe la
        pertinence textuelle."""
        norm = normalize_text(status)
        if "dispon" in norm or norm == "available":
            return 0
        if "occup" in norm or "reserve" in norm or "busy" in norm:
            return 1
        if "quarantaine" in norm or "quarantine" in norm:
            return 2
        if "signal" in norm:
            return 3
        if "panne" in norm or "error" in norm:
            return 4
        return 5

    @staticmethod
    def sql_availability_score():
        from sqlalchemy import case
        return case(
            (models.Objet.statut.ilike("%dispon%"), 100.0),
            (models.Objet.statut.ilike("%avail%"), 100.0),
            (models.Objet.statut.ilike("%occup%"), 45.0),
            (models.Objet.statut.ilike("%reserv%"), 45.0),
            (models.Objet.statut.ilike("%busy%"), 45.0),
            (models.Objet.statut.ilike("%panne%"), 10.0),
            (models.Objet.statut.ilike("%signal%"), 10.0),
            (models.Objet.statut.ilike("%error%"), 10.0),
            else_=30.0
        )

    @staticmethod
    def distance_score(distance_value: float) -> float:
        """
        Bonus de proximité recalé sur les deltas réalistes en intérieur.
        Horizon par défaut : 200 unités (surchargeable via DISTANCE_SCORE_MAX).
        Mapping : d=0 → 100, d=DISTANCE_SCORE_MAX → 0, linéaire.
        """
        if not math.isfinite(distance_value):
            return 0.0
        horizon = float(os.getenv("DISTANCE_SCORE_MAX", "200"))
        if horizon <= 0:
            return 0.0
        clamped = min(max(distance_value, 0.0), horizon)
        return max(0.0, 100.0 * (1.0 - clamped / horizon))

    @staticmethod
    def load_waiting_counts(db: Session, object_ids: List[int]) -> Dict[int, int]:
        return {}

    @staticmethod
    def load_popularity_counts(db: Session, object_ids: List[int]) -> Dict[int, int]:
        return {}

    @staticmethod
    def sql_popularity_score():
        from sqlalchemy import literal
        return literal(0.0)

    @staticmethod
    def sql_waiting_score():
        from sqlalchemy import literal
        return literal(0.0)

    @staticmethod
    def load_postgres_text_ranks(db: Session, object_ids: List[int], query_clean: str) -> Dict[int, float]:
        if not object_ids or not query_clean: return {}
        engine = db.get_bind()
        if not engine or engine.dialect.name != "postgresql": return {}
        
        document = func.concat_ws(" ",
            func.coalesce(models.Objet.nom_model, ""),
            func.coalesce(models.Objet.type_objet, ""),
            func.coalesce(models.Objet.nom_marque, ""),
            func.coalesce(models.Objet.description, "")
        )
        ts_rank = func.ts_rank_cd(func.to_tsvector("simple", document), func.plainto_tsquery("simple", query_clean)).label("text_rank")
        try:
            rows = db.query(models.Objet.id_objet, ts_rank).filter(models.Objet.id_objet.in_(object_ids)).all()
            return {int(oid): float(rank or 0.0) for oid, rank in rows}
        except SQLAlchemyError:
            return {}

    @staticmethod
    def build_haystack(obj: models.Objet) -> str:
        fonctionnalites = " ".join([f.nom for f in (obj.fonctionnalites or []) if f and f.nom])
        salle_nom = obj.salle.nom_salle if obj.salle and obj.salle.nom_salle else ""
        return f"{obj.type_objet or ''} {obj.nom_marque or ''} {obj.nom_model or ''} {obj.description or ''} {salle_nom} {fonctionnalites}".lower().strip()

    @staticmethod
    def sql_text_rank(query_clean: str):
        if not query_clean:
            from sqlalchemy import literal
            return literal(0.0)

        document = func.concat_ws(" ",
            func.coalesce(models.Objet.nom_model, ""),
            func.coalesce(models.Objet.type_objet, ""),
            func.coalesce(models.Objet.nom_marque, ""),
            func.coalesce(models.Objet.description, "")
        )
        return func.ts_rank_cd(func.to_tsvector("simple", document), func.plainto_tsquery("simple", query_clean))

    @staticmethod
    def sql_trgm_similarity(query_clean: str):
        """
        Similarité trigramme Postgres (extension pg_trgm, index GIN déjà en place).
        Retourne un score 0..1 utilisable en ORDER BY / filtrage pour le fallback fuzzy.
        """
        if not query_clean:
            from sqlalchemy import literal
            return literal(0.0)
        document = func.concat_ws(" ",
            func.coalesce(models.Objet.nom_model, ""),
            func.coalesce(models.Objet.type_objet, ""),
            func.coalesce(models.Objet.nom_marque, ""),
        )
        return func.similarity(document, query_clean)
