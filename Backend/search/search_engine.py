import logging
import math
from typing import Optional, List
from sqlalchemy import func, or_, case, literal
from sqlalchemy.orm import Session, joinedload
from data import models
from search.nlp_service import (
    NLPParser,
    REGEX_IP,
    REGEX_MAC,
    normalize_text,
    split_words,
    clean_noise_terms,
    detect_language,
)
from search.ranking_service import RankingEngine, MATCH_TIER_BONUS
from search.bm25 import bm25_scorer
from search.semantic_service import semantic_service

logger = logging.getLogger(__name__)

# Poids du score BM25 dans le score final. Un BM25 « solide » (pertinence forte,
# plusieurs tokens en commun) atteint ~10 ; on l'amplifie à ~250 points pour
# rivaliser avec les bonus de palier (exact=500, synonym=250) et dominer quand
# la correspondance textuelle est réelle.
BM25_WEIGHT = 25.0

# Poids sémantique : le score de similarité cosinus [0.0–1.0] est multiplié par
# ce facteur. Max ~150 pts — suffisant pour faire remonter un « bon » match
# sémantique sans jamais écraser un match exact (tier_bonus=500).
SEMANTIC_WEIGHT = 150.0


class SmartSearchEngine:
    """
    Pipeline:
      1. NLP parse (tokenize + filter extraction + intent inference)
      2. Multilingual normalization/translation -> canonical FR terms
      3. Autocorrect typos against domain vocabulary
      4. Query expansion (synonyms + cross-language + feature variants)
      5. SQL retrieval: FTS + ILIKE (entity filters + text match)
      6. Composite scoring in SQL (text_rank, availability, popularity, waiting)
      7. Tiered Python bonus (exact > synonym > fuzzy) + distance / floor boost
      8. pg_trgm fallback when retrieval is empty
    """

    def __init__(self):
        logger.info("⚡ Chargement du Moteur de Recherche (Architecture Multilingue + Tiered Ranking)")
        self.nlp = NLPParser()

    # ─────────────────────────────────────────────────────────────────
    # Tier classification
    # ─────────────────────────────────────────────────────────────────
    @staticmethod
    def _classify_tier(haystack: str, original_terms, synonym_terms, fuzzy_terms) -> str:
        if not haystack:
            return "trigram"
        for t in original_terms:
            if t and len(t) >= 2 and t in haystack:
                return "exact"
        for t in synonym_terms:
            if t and len(t) >= 2 and t in haystack:
                return "synonym"
        for t in fuzzy_terms:
            if t and len(t) >= 2 and t in haystack:
                return "fuzzy"
        return "trigram"

    # ─────────────────────────────────────────────────────────────────
    # Scoring a row set (shared by main query and trigram fallback)
    # ─────────────────────────────────────────────────────────────────
    def _score_rows(
        self,
        rows,
        *,
        raw_query: str = "",
        query_clean: str,
        normalized_query: str,
        expanded_terms,
        original_terms,
        synonym_terms,
        fuzzy_terms,
        sort_by_distance: bool,
        max_distance,
        user_x,
        user_y,
        user_etage,
        etages_index=None,
        category_filter: Optional[str] = None,
        debug: bool = False,
    ):
        scored = []

        # Tokens utilisés pour BM25 : on retient les termes étendus de longueur ≥ 2,
        # dédupliqués. C'est aussi ce qui pondère la pertinence textuelle.
        bm25_tokens = list({t for t in (expanded_terms or []) if t and len(t) >= 2})

        for row in rows:
            obj = row.Objet if hasattr(row, "Objet") else row
            sql_score = float(getattr(row, "sql_score", 0.0) or 0.0)

            haystack = RankingEngine.build_haystack(obj) if query_clean else ""

            # ─── Pertinence textuelle : BM25 (Okapi) — re-ranking chirurgical ───
            bm25_raw = bm25_scorer.score(bm25_tokens, obj) if bm25_tokens else 0.0
            bm25_contrib = bm25_raw * BM25_WEIGHT

            # ─── Bonus de phrase entière littérale (les 3 mots collés dans le haystack) ───
            phrase_bonus = 80.0 if (query_clean and normalized_query and normalized_query in haystack) else 0.0

            # ─── Palier de correspondance (exact > synonym > fuzzy > trigram) ───
            tier = (
                self._classify_tier(haystack, original_terms, synonym_terms, fuzzy_terms)
                if query_clean
                else "exact"
            )
            tier_bonus = MATCH_TIER_BONUS.get(tier, 0.0)

            # ─── Bonus contextuel : même étage que l'utilisateur ───
            floor_bonus = 0.0
            if user_etage is not None and obj.salle and obj.salle.num_etage is not None:
                if obj.salle.num_etage == user_etage:
                    floor_bonus = 25.0

            dist = RankingEngine.distance_from_user(obj, user_x, user_y, user_etage, etages_index)
            distance_bonus = RankingEngine.distance_score(dist) if sort_by_distance else 0.0

            # Filtre max_distance : n'est appliqué que si la distance est
            # calculable. dist=inf signifie "position user inconnue" — dans ce
            # cas on garde l'objet plutôt que de tout masquer silencieusement.
            if (
                max_distance is not None
                and not sort_by_distance
                and math.isfinite(dist)
                and dist > max_distance
            ):
                continue

            # ─── Score sémantique (similarité cosinus via sentence-transformers) ───
            # Active uniquement quand la requête brute est fournie et que les embeddings
            # sont disponibles ; sinon 0.0 (pas d'impact sur le score).
            semantic_sim = semantic_service.score(raw_query, obj) if raw_query else 0.0
            semantic_contrib = semantic_sim * SEMANTIC_WEIGHT

            score = (
                sql_score
                + bm25_contrib
                + phrase_bonus
                + tier_bonus
                + floor_bonus
                + distance_bonus
                + semantic_contrib
            )

            obj.relevance_score = score
            obj.match_tier = tier
            # inf = distance inconnue (coords manquantes ou user non localisé) →
            # on renvoie None pour que le frontend affiche "—" au lieu de "inf m".
            obj.distance_m = dist if math.isfinite(dist) else None

            # ─── Native Match : où la catégorie matche-t-elle l'objet ? ───
            # 0 = match natif (type_objet = catégorie demandée)
            # 1 = match indirect (uniquement via fonctionnalité)
            # 2 = pas de catégorie demandée → neutre
            obj.native_rank = 2
            if category_filter:
                cat_norm = (category_filter or "").strip().lower()
                obj_type_norm = (obj.type_objet or "").strip().lower()
                obj.native_rank = 0 if cat_norm and cat_norm == obj_type_norm else 1

            if debug:
                obj._score_breakdown = {
                    "sql_composite": round(sql_score, 2),
                    "bm25_raw": round(bm25_raw, 3),
                    "bm25_weighted": round(bm25_contrib, 2),
                    "phrase_bonus": phrase_bonus,
                    "tier": tier,
                    "tier_bonus": tier_bonus,
                    "floor_bonus": floor_bonus,
                    "distance_bonus": round(distance_bonus, 2),
                    "distance_m": None if not math.isfinite(dist) else round(dist, 2),
                    "semantic_similarity": round(semantic_sim, 4),
                    "semantic_contrib": round(semantic_contrib, 2),
                    "total": round(score, 2),
                }

            scored.append((obj, dist))
        return scored

    # ─────────────────────────────────────────────────────────────────
    # Trigram (pg_trgm) fallback — runs when main SQL returns nothing
    # ─────────────────────────────────────────────────────────────────
    def _trigram_fallback(self, db: Session, query_clean: str, normalized_query: str):
        if not query_clean:
            return []
        try:
            sim = RankingEngine.sql_trgm_similarity(query_clean).label("trgm_sim")
            # Score: availability + similarity*300 so a decent near-miss doesn't outrank a real match.
            avail = RankingEngine.sql_availability_score()
            composite = (avail + sim * 300.0).label("sql_score")
            # Seuil bas (0.10) : on est en *dernier recours* — mieux vaut
            # remonter un voisin trigramme imparfait que renvoyer 0 résultat.
            # Le ré-ranking Python (tier=trigram=40) pénalise déjà ces hits
            # pour qu'ils restent en bas si un vrai match émerge ailleurs.
            rows = (
                db.query(models.Objet, sim, composite.label("sql_score"))
                .options(joinedload(models.Objet.salle), joinedload(models.Objet.fonctionnalites))
                .outerjoin(models.Salle)
                .filter(sim > 0.10)
                .order_by(sim.desc())
                .limit(30)
                .all()
            )
            return rows
        except Exception as e:
            logger.warning(f"Trigram fallback unavailable (pg_trgm?): {e}")
            return []

    # ─────────────────────────────────────────────────────────────────
    # Main entry point — identical signature to previous implementation
    # ─────────────────────────────────────────────────────────────────
    def search(
        self,
        db: Session,
        query: str = None,
        filtre_etage_id: int = None,
        filtre_salle_id: int = None,
        filtre_type: str = None,
        filtre_marque: str = None,
        filtre_statut: str = None,
        filtre_fonction: str = None,
        filtre_category: str = None,
        sort_by_distance: bool = False,
        max_distance: float = None,
        sort_by: str = None,
        user_x: Optional[float] = None,
        user_y: Optional[float] = None,
        user_etage: Optional[int] = None,
        allowed_statuses: Optional[List[str]] = None,
        debug: bool = False,
    ):
        raw_query = (query or "").strip()
        lang = detect_language(raw_query) if raw_query else "latin"

        # Fast-path: IP / MAC address shortcuts
        if raw_query:
            if REGEX_IP.match(raw_query):
                return db.query(models.Objet).filter(models.Objet.ip_adress == raw_query).all()
            if REGEX_MAC.match(raw_query):
                return db.query(models.Objet).filter(models.Objet.mac_adresse == raw_query).all()

        # ── 1. NLP pipeline ───────────────────────────────────────────
        tokens = self.nlp.extract_tokens(raw_query)
        available_types = self.nlp.load_available_types(db)
        available_marques = self.nlp.load_available_marques(db)
        available_fonctions = self.nlp.load_available_fonctions(db)
        available_salles = self.nlp.load_available_salles(db)

        nlp_filters, cleaned_terms = self.nlp.extract_filters(
            raw_query, tokens, available_types, available_marques, available_fonctions, available_salles
        )
        vocabulary = self.nlp.load_domain_vocabulary(db)

        # Track the raw (user-typed, normalized) terms BEFORE correction/translation — used for tier=exact.
        original_terms = list(cleaned_terms)

        corrected_terms, corrections = self.nlp.autocorrect_terms(cleaned_terms, vocabulary)
        expanded_terms = self.nlp.expand_terms(corrected_terms)

        normalized_query = normalize_text(raw_query)
        if not expanded_terms and normalized_query:
            fallback_terms = clean_noise_terms(split_words(normalized_query))
            original_terms = fallback_terms
            expanded_terms = self.nlp.expand_terms(fallback_terms)

        # Split expansion into tiers for later scoring:
        #   synonym_terms = terms added by expansion OR translation (i.e. not the user's literal word but known synonyms)
        #   fuzzy_terms   = corrected typos (the user wrote X, we matched against Y)
        original_set = set(original_terms)
        corrected_set = set(corrected_terms)
        synonym_terms = [t for t in expanded_terms if t not in original_set and t not in corrected_set]
        fuzzy_terms = list((corrected_set - original_set) | set(corrections.values()))

        # Type inference fallback (when no explicit filter)
        if not filtre_type and not nlp_filters.get("type_objet"):
            inferred = self.nlp.infer_type_from_terms(
                expanded_terms or tokens, available_types, normalized_query
            )
            if inferred:
                nlp_filters["type_objet"] = inferred

        target_type = filtre_type if filtre_type else nlp_filters.get("type_objet")
        target_marque = filtre_marque if filtre_marque else nlp_filters.get("nom_marque")
        target_fonction = filtre_fonction if filtre_fonction else nlp_filters.get("fonction")

        # ── Graceful degrade for inferred-but-absent types ────────────────
        # Si l'NLP infère un type qui N'EXISTE PAS en base (ex : « visio »,
        # « lampe », « camera » alors qu'aucun objet de ce type n'a été
        # provisionné), appliquer un filtre SQL strict garantirait 0 résultat.
        # Dans ce cas, on garde l'INTENT pour l'expansion de termes (le texte
        # « camera » sera quand même cherché dans nom_model/description) mais
        # on RELÂCHE le filtre de type, en laissant la pertinence textuelle
        # + le fallback trigram s'occuper du reste. Seules les inférences
        # NLP sont concernées — un `filtre_type` explicite (clic catégorie)
        # reste strict, car l'utilisateur a explicitement choisi.
        inferred_type_absent_from_db = False
        if target_type and not filtre_type:
            avail_norm = {normalize_text(t) for t in available_types}
            if normalize_text(target_type) not in avail_norm:
                inferred_type_absent_from_db = True
                logger.info(
                    f"[Search] Inferred type '{target_type}' absent from DB — "
                    f"dropping strict type filter, keeping text expansion"
                )
                target_type = None

        # ── 1.1 Goal Detection (Types & Functions) ─────────────────
        # Identify which terms in the query are 'Goals' (Roles/Features).
        # If the user provides multiple, they likely want a multifunction device.
        goal_keywords = set()
        
        # Add explicit filters if passed via API or identified by NLP
        if target_type: goal_keywords.add(target_type.lower())
        if target_fonction: goal_keywords.add(target_fonction.lower())
        
        # Add any term that matches a known type or functionality in the DB.
        # On itère sur les termes AUTOCORRIGÉS (`corrected_terms`) — pas sur
        # `expanded_terms` (qui injecterait des synonymes mal orthographiés du
        # type « wi-fi » vs « wifi », et causerait du AND-filtering trop strict).
        # `corrected_terms` rattrape les fautes (« imprimant » → « imprimante »)
        # tout en restant fidèle à l'intention utilisateur. La couverture par
        # synonymes reste assurée par le SQL de retrieval.
        avail_types_lower = {at.lower() for at in available_types}
        avail_fonctions_lower = {af.lower() for af in available_fonctions}
        # On garde l'ORDRE pour pouvoir identifier le « premier type » comme
        # type principal plus loin.
        ordered_terms_for_goals = list(corrected_terms or original_terms)

        # Détecte les fragments de noms de modèles (« M404 », « X1 »,
        # « LBP6230dw »…) : alphanumérique mixte ou tokens accompagnés d'un
        # chiffre dans la requête. Ces tokens ne doivent JAMAIS forcer un
        # filtre fonctionnalité strict — l'utilisateur cherche un modèle
        # spécifique, pas une capability.
        def _looks_like_model_fragment(token: str) -> bool:
            if not token:
                return False
            has_digit = any(c.isdigit() for c in token)
            has_alpha = any(c.isalpha() for c in token)
            return has_digit and has_alpha

        # Y a-t-il un fragment de modèle dans la requête ? Si oui, on
        # désactive le matching par sous-chaîne (trop bruité dans ce contexte).
        query_has_model_fragment = any(
            _looks_like_model_fragment(t) for t in ordered_terms_for_goals
        )

        # Pour permettre à un mot-clé partiel comme « couleur » de matcher
        # une fonction nommée « Impression couleur », on retient aussi les
        # tokens qui apparaissent comme sous-chaîne dans une fonction.
        # MAIS : avec un seuil de longueur (≥ 5) pour éviter le piège où des
        # fragments génériques de 3 lettres comme « pro » (← « LaserJet Pro »)
        # se retrouvent à matcher « Projection HD » et imposent un filtre
        # `EXISTS fonctionnalite.nom ILIKE '%pro%'` qui exclut les modèles
        # légitimes (cas HP LaserJet Pro M404).
        SUBSTRING_GOAL_MIN_LEN = 5
        for t in ordered_terms_for_goals:
            t_norm = t.lower()
            if len(t_norm) < 3:
                continue
            if t_norm in avail_types_lower or t_norm in avail_fonctions_lower:
                # Match exact (token == nom de type OU nom de fonction) — sûr.
                goal_keywords.add(t_norm)
                continue
            # Match par sous-chaîne d'une fonctionnalité : on resserre.
            # Conditions cumulatives :
            #   - le token fait au moins SUBSTRING_GOAL_MIN_LEN caractères
            #   - la requête ne contient PAS de fragment de modèle (sinon
            #     l'utilisateur cherche un nom précis, pas une capability)
            #   - le token n'est lui-même PAS un fragment de modèle
            if (
                len(t_norm) >= SUBSTRING_GOAL_MIN_LEN
                and not query_has_model_fragment
                and not _looks_like_model_fragment(t_norm)
                and any(t_norm in af for af in avail_fonctions_lower)
            ):
                goal_keywords.add(t_norm)
            # Mots-clés « multifonction » : reconnaît les variantes morphologiques
            # (multifonction, multifonctionnel, multifonctionnelle, multifonctions,
            # multi-fonction, multifunction, multifunctional, mfp, all-in-one).
            # On utilise startswith pour absorber les suffixes -el / -elle / -s.
            mf_roots = ("multifonction", "multifunction", "multifontion")
            if any(t_norm.startswith(root) for root in mf_roots) or t_norm in ("mfp", "all-in-one"):
                goal_keywords.add("__multifunction__")

        # Détection de phrases multi-fonctions sur la requête entière.
        # On vérifie deux choses :
        #   (a) phrases littérales — pour les requêtes propres
        #   (b) co-occurrence d'un quantificateur (« plusieurs », « multiple »,
        #       « multi ») et d'un mot-fonction (« fonction », « fonctionnalité »…)
        #       dans `expanded_terms`. Cette voie utilise les tokens AUTOCORRIGÉS,
        #       donc « pleusieurs » → « plusieurs » et « imprimente » → « imprimante »
        #       sont déjà rattrapés et la détection survit aux fautes.
        rq_norm = normalize_text(raw_query or "")
        multi_phrase_patterns = (
            "plusieurs fonctionnalite",
            "plusieurs fonction",
            "multiple feature",
            "multiple function",
            "offre plusieurs",
            "multi fonction",        # cas « multi fonction » (espace)
            "multi function",
            "tout en un",
            "all-in-one",
            "all in one",
        )
        if any(p in rq_norm for p in multi_phrase_patterns):
            goal_keywords.add("__multifunction__")

        # Co-occurrence quantifieur + mot-fonction sur les termes corrigés.
        exp_set = {t.lower() for t in (expanded_terms or [])}
        quantifier_set = {"plusieurs", "multiple", "many", "several", "multi", "divers", "differentes", "different"}
        fonction_set = {"fonction", "fonctions", "fonctionnalite", "fonctionnalites", "feature", "features", "function", "functions", "possibilite", "possibilites"}
        if exp_set & quantifier_set and exp_set & fonction_set:
            goal_keywords.add("__multifunction__")

        is_strict_refinement = len(goal_keywords) > 1

        # Type principal pour la logique de filtrage strict : on prend le PREMIER
        # token de l'utilisateur (après autocorrection) qui matche un type connu.
        # Empêche le NLP de « voler » la place de type principal au profit d'un
        # mot secondaire : ex. « imprimante scanner » → primary = imprimante
        # (premier mot), même si le NLP a inféré target_type=Scanner.
        primary_goal_norm = ""
        for t in ordered_terms_for_goals:
            tn = t.lower()
            if tn in avail_types_lower:
                primary_goal_norm = tn
                break

        # Remove filter words from text-search so they're not double-counted
        terms_to_exclude = []
        if nlp_filters.get("salle_text_raw"):
            terms_to_exclude.extend(normalize_text(nlp_filters.get("salle_text_raw")).split())
        if nlp_filters.get("etage_text_raw"):
            terms_to_exclude.extend(normalize_text(nlp_filters.get("etage_text_raw")).split())

        # ── Logic Inconsistency Fix ──────────────────────────────────
        # If the same keyword matched both a Type and a Function (e.g. "Scanner"),
        # we prioritize the Type and drop the Function filter to avoid empty results
        # for dedicated hardware that doesn't have redundant functionality tags.
        if target_type and target_fonction and target_type.lower() == target_fonction.lower():
            target_fonction = None

        if target_type:
            terms_to_exclude.append(normalize_text(target_type))
            for k, v in self.nlp.type_alias_to_canonical.items():
                if v == target_type:
                    terms_to_exclude.extend(k.split())
        if target_marque:
            terms_to_exclude.extend(normalize_text(target_marque).split())
        if target_fonction:
            terms_to_exclude.extend(normalize_text(target_fonction).split())

        from search.nlp_service import STATUS_KEYWORDS
        for kws in STATUS_KEYWORDS.values():
            terms_to_exclude.extend(kws)

        filtered_terms = [t for t in expanded_terms if t not in terms_to_exclude]
        query_clean = " ".join(t for t in filtered_terms if len(t) >= 2).strip()

        # ── 2. Build SQL query ────────────────────────────────────────
        sql = db.query(models.Objet).options(
            joinedload(models.Objet.salle),
            joinedload(models.Objet.fonctionnalites),
        )

        target_etage = filtre_etage_id if filtre_etage_id is not None else nlp_filters.get("num_etage")
        target_statut = filtre_statut if filtre_statut is not None else nlp_filters.get("statut")
        target_salle_text = nlp_filters.get("salle_text")

        joined_salle = False
        if (
            target_etage is not None
            or filtre_salle_id is not None
            or sort_by_distance
            or max_distance is not None
            or target_salle_text
        ):
            sql = sql.outerjoin(models.Salle)
            joined_salle = True

        joined_fonc = False
        if target_etage is not None:
            sql = sql.filter(models.Salle.num_etage == target_etage)
        if target_salle_text:
            sql = sql.filter(models.Salle.nom_salle == target_salle_text)
        if filtre_salle_id is not None:
            sql = sql.filter(models.Salle.id_salle == filtre_salle_id)

        # Broadened Type Filter: Matches against type_objet OR any Functionality name
        if target_type:
            if not joined_fonc:
                sql = sql.outerjoin(models.Objet.fonctionnalites)
                joined_fonc = True
            sql = sql.filter(
                or_(
                    models.Objet.type_objet.ilike(f"%{target_type}%"),
                    models.Fonctionnalite.nom.ilike(f"%{target_type}%")
                )
            )

        if target_marque:
            sql = sql.filter(models.Objet.nom_marque.ilike(f"%{target_marque}%"))
        if filtre_statut:
            sql = sql.filter(models.Objet.statut == filtre_statut)
        
        if allowed_statuses:
            sql = sql.filter(models.Objet.statut.in_(allowed_statuses))

        
        # Explicit Function Filter (Only if requested via 'fonction' parameter)
        if target_fonction:
            if not joined_fonc:
                sql = sql.outerjoin(models.Objet.fonctionnalites)
                joined_fonc = True
            sql = sql.filter(models.Fonctionnalite.nom.ilike(f"%{target_fonction}%"))

        # Catégorie stricte : un objet appartient à une catégorie uniquement si
        # son `type_objet` correspond. Une imprimante multifonction avec
        # capacité scan n'apparaît PAS dans la catégorie « Scanner ».
        if filtre_category:
            sql = sql.filter(models.Objet.type_objet.ilike(f"%{filtre_category}%"))


        # ── 3. Strict Multi-Goal / Multifunction Filtering ──────────
        # If the user provides multiple objectives (e.g. "scanner wifi"),
        # we enforce that the object must satisfy ALL of them.
        if is_strict_refinement:
            # Le « type principal » utilisé pour décider quels goals sont
            # primaires vs secondaires est calculé plus haut à partir de l'ORDRE
            # des tokens utilisateur — pas du `target_type` inféré par le NLP,
            # qui peut piocher n'importe quel mot-type même s'il vient en 2e.
            primary_type_norm = primary_goal_norm or (target_type or "").lower()

            for goal in goal_keywords:
                if goal == "__multifunction__":
                    # « Multifonction » signifie >= 2 fonctionnalités, pas 1.
                    # Sous-requête : ids des objets ayant au moins 2 entrées
                    # dans la table d'association objet ↔ fonctionnalité.
                    multi_func_ids = (
                        db.query(models.association_objet_fonction.c.id_objet)
                        .group_by(models.association_objet_fonction.c.id_objet)
                        .having(func.count(models.association_objet_fonction.c.id_fonction) >= 2)
                        .subquery()
                    )
                    sql = sql.filter(models.Objet.id_objet.in_(
                        db.query(multi_func_ids.c.id_objet)
                    ))
                    continue

                # Le goal correspond-il au type principal ? (ex. user a tapé
                # « imprimante imprimante » ou « imprimante printer ») → on
                # accepte type OU fonctionnalité.
                is_primary_goal = (
                    primary_type_norm
                    and (goal == primary_type_norm or goal in primary_type_norm or primary_type_norm in goal)
                )

                if primary_type_norm and not is_primary_goal:
                    # Type principal fixé + goal SECONDAIRE → doit être une
                    # FONCTIONNALITÉ de l'objet (pas un type différent).
                    # Empêche « imprimante scanner » de remonter un objet
                    # de type=Scanner ayant une fonction « Imprimer » :
                    # l'utilisateur veut une imprimante qui scanne, pas
                    # un scanner qui imprime.
                    sql = sql.filter(
                        models.Objet.fonctionnalites.any(
                            models.Fonctionnalite.nom.ilike(f"%{goal}%")
                        )
                    )
                else:
                    # Pas de type principal OU le goal EST le type principal.
                    # Comportement permissif : type OU fonctionnalité.
                    stmt = or_(
                        models.Objet.type_objet.ilike(f"%{goal}%"),
                        models.Objet.fonctionnalites.any(
                            models.Fonctionnalite.nom.ilike(f"%{goal}%")
                        ),
                    )
                    sql = sql.filter(stmt)

        if joined_fonc:
            sql = sql.distinct()

        has_entity_filters = any([
            target_etage is not None,
            target_salle_text,
            filtre_salle_id is not None,
            target_type,
            target_marque,
            target_statut,
            target_fonction,
            filtre_category,
        ])

        if query_clean:
            if not joined_salle:
                sql = sql.outerjoin(models.Salle)
                joined_salle = True

            document = func.concat_ws(
                " ",
                func.coalesce(models.Objet.nom_model, ""),
                func.coalesce(models.Objet.type_objet, ""),
                func.coalesce(models.Objet.nom_marque, ""),
                func.coalesce(models.Objet.description, ""),
                func.coalesce(models.Salle.nom_salle, ""),
            )
            fts_condition = document.op("@@")(func.plainto_tsquery("simple", query_clean))

            fallback_conditions = []
            for term in expanded_terms:
                if len(term) >= 2:
                    like_term = f"%{term}%"
                    fallback_conditions.extend([
                        models.Objet.nom_model.ilike(like_term),
                        models.Objet.type_objet.ilike(like_term),
                        models.Objet.nom_marque.ilike(like_term),
                        models.Objet.description.ilike(like_term),
                        models.Salle.nom_salle.ilike(like_term),
                    ])

            if not has_entity_filters:
                if fallback_conditions:
                    sql = sql.filter(or_(fts_condition, *fallback_conditions))
                else:
                    sql = sql.filter(fts_condition)

        # ── 3. Composite scoring in SQL ───────────────────────────────
        text_rank_col = RankingEngine.sql_text_rank(query_clean)
        avail_col = RankingEngine.sql_availability_score()
        pop_col = RankingEngine.sql_popularity_score()
        wait_col = RankingEngine.sql_waiting_score()

        pop_bonus = case((pop_col * 2 > 30, 30.0), else_=pop_col * 2.0)
        wait_penalty = case((wait_col * 5 > 40, 40.0), else_=wait_col * 5.0)

        composite_score = text_rank_col * 100.0 + avail_col + pop_bonus - wait_penalty

        sql = sql.add_columns(
            text_rank_col.label("text_rank"),
            avail_col.label("availability_score"),
            pop_col.label("pop_count"),
            wait_col.label("wait_count"),
            composite_score.label("sql_score"),
        )

        if sort_by == "distance" or sort_by_distance:
            sql = sql.order_by(composite_score.desc()).limit(200)
        elif sort_by == "popularity":
            sql = sql.order_by(pop_col.desc(), composite_score.desc()).limit(50)
        else:
            sql = sql.order_by(composite_score.desc()).limit(50)

        rows = sql.all()

        # ── 4. pg_trgm fallback when retrieval is empty ───────────────
        used_fallback = False
        if not rows and query_clean and not has_entity_filters:
            logger.info(f"[Search] No FTS/ILIKE hit for '{raw_query}' (lang={lang}) — trying pg_trgm fallback")
            rows = self._trigram_fallback(db, query_clean, normalized_query)
            used_fallback = True

        if not rows:
            return []

        # ── 5. BM25 + Semantic stats (lazy build, cached 1 h dans Redis + 120 s RAM) ──
        if query_clean:
            bm25_scorer.build(db)
            semantic_service.build(db)  # builds corpus embeddings if not cached

        # Pré-charge l'index des étages (avec leurs points de sortie) pour
        # routage walking-effort. Une seule requête, partagée par toutes les
        # évaluations de distance qui suivent.
        etages_index = None
        if user_x is not None and user_y is not None and user_etage is not None:
            etages_index = {
                e.num_etage: e for e in db.query(models.Etage).all()
            }

        # ── 6. Python-side scoring : BM25 + semantic + palier + contexte ────
        scored_results = self._score_rows(
            rows,
            raw_query=raw_query,
            query_clean=query_clean,
            normalized_query=normalized_query,
            expanded_terms=expanded_terms,
            original_terms=original_terms,
            synonym_terms=synonym_terms,
            fuzzy_terms=fuzzy_terms,
            sort_by_distance=sort_by_distance,
            max_distance=max_distance,
            user_x=user_x,
            user_y=user_y,
            user_etage=user_etage,
            etages_index=etages_index,
            category_filter=filtre_category,
            debug=debug,
        )

        if used_fallback:
            # Penalise trigram-only hits so they sort below any real match that follows.
            for obj, _ in scored_results:
                obj.match_tier = "trigram"

        # ── 6. Tri hiérarchique principal ─────────────────────────────
        # Health  ➔  Specialization  ➔  Floor proximity  ➔  Walking distance  ➔  Text accuracy
        # 1. Statut       (Disponible > Occupé > Quarantaine > Signalé > Panne)
        # 2. Native       (type natif > catégorie via fonctionnalité > neutre)
        # 3. Floor diff   |Δétage| — étage 0 → 1 → 2 → ... ; CRITIQUE pour qu'un
        #                 objet à l'étage adjacent passe avant un objet 2 étages
        #                 plus loin, indépendamment de la distance 2D (sans cela,
        #                 FLOOR_HEIGHT_METERS=3 ne fait que ~3m de différence sur
        #                 ~50m de marche horizontale → quasi-tie → id_objet décide,
        #                 ordre apparemment aléatoire).
        # 4. Distance     (proche > éloigné, walking-effort routée — tie-break
        #                 INTRA-étage ou entre étages à floor_diff identique)
        # 5. Relevance    (BM25 + sémantique + tier_bonus, ultime tie-breaker)
        # 6. id_objet     (stabilité — évite les permutations entre requêtes)
        def master_sort_key(x):
            obj, d = x[0], x[1]

            s_order = RankingEngine.status_rank(obj.statut)

            # Spécialisation : si une catégorie est explicitement demandée,
            # on utilise `native_rank` calculé dans _score_rows
            # (0=type natif, 1=via fonctionnalité, 2=non applicable).
            # Sinon, on retombe sur la détection floue via target_type
            # (NLP infère parfois un type sans que l'utilisateur n'ait
            # cliqué sur une catégorie).
            if filtre_category:
                native_order = getattr(obj, "native_rank", 2)
            elif target_type:
                t_norm = normalize_text(target_type)
                o_norm = normalize_text(obj.type_objet or "")
                native_order = 0 if (t_norm and (t_norm in o_norm or o_norm in t_norm)) else 1
            else:
                native_order = 0  # neutre : tout le monde est à égalité ici

            # Distance d'étage (en nombre d'étages, pas en mètres). Vaut 99 quand
            # l'utilisateur n'a pas d'étage de référence ou que l'objet n'a pas
            # de salle — dans ce cas, ce critère est neutre (tout le monde à 99).
            obj_etage = obj.salle.num_etage if obj.salle and obj.salle.num_etage is not None else None
            if user_etage is not None and obj_etage is not None:
                floor_diff = abs(int(obj_etage) - int(user_etage))
            else:
                floor_diff = 99

            dt = d if math.isfinite(d) else float("inf")

            return (
                s_order,
                native_order,
                floor_diff,
                dt,
                -getattr(obj, "relevance_score", 0.0),
                obj.id_objet or 0,
            )

        scored_results.sort(key=master_sort_key)

        final_res = [item[0] for item in scored_results][:50]

        # Log for verification (5 premiers résultats avec leur clé de tri)
        for i, r in enumerate(final_res[:5]):
            logger.info(
                f"📍 [Rank {i}] {r.nom_model} "
                f"(Type: {r.type_objet}, Status: {r.statut}, "
                f"native: {getattr(r, 'native_rank', '-')}, "
                f"dist: {getattr(r, 'distance_m', '-')})"
            )

        logger.info(f"🔍 [Search] '{raw_query}' returned {len(final_res)} results (Inclusive: {joined_fonc})")
        return final_res

    def suggest(self, db: Session, query: str, limit: int = 8):
        query = (query or "").strip().lower()
        if len(query) < 2:
            return []

        vocab = self.nlp.load_domain_vocabulary(db)

        # Les noms de salles servent au parsing de requête (« imprimante dans
        # la salle de réunion ») mais N'ONT PAS leur place dans les suggestions
        # de recherche : on cherche un ÉQUIPEMENT, pas une salle. On les
        # exclut donc du dropdown.
        from search.nlp_service import normalize_text
        salle_names = {normalize_text(s) for s in self.nlp.load_available_salles(db) if s}
        # On exclut aussi les fragments qui commencent par « salle » (ex.
        # « salle de pause », « salle d'archives ») et le mot « salle » seul,
        # pour que taper « salle » ne propose pas une liste de salles.
        def is_room_label(v):
            if not v:
                return True
            n = normalize_text(v)
            if n in salle_names:
                return True
            if n == "salle" or n.startswith("salle "):
                return True
            return False

        vocab_filtered = [v for v in vocab if not is_room_label(v)]

        suggestions = []
        for v in vocab_filtered:
            if v.startswith(query):
                suggestions.append({"label": v, "score": 100})
            elif query in v:
                suggestions.append({"label": v, "score": 80})

        from search.nlp_service import fuzz, process
        best_match = process.extractOne(query, vocab_filtered, scorer=fuzz.WRatio, score_cutoff=70)
        if best_match:
            suggestions.append({"label": best_match[0], "score": best_match[1]})
        for v in vocab_filtered:
            score = fuzz.WRatio(query, v)
            if score >= 70 and not any(s["label"] == v for s in suggestions):
                suggestions.append({"label": v, "score": score})

        seen, final = set(), []
        for s in sorted(suggestions, key=lambda x: x["score"], reverse=True):
            if s["label"] not in seen:
                seen.add(s["label"])
                final.append(s["label"])

        return final[:limit]


engine = SmartSearchEngine()
