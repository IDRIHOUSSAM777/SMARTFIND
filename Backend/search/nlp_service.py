import re
import time
import unicodedata
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Set, Tuple

try:
    import spacy
except Exception:
    spacy = None

try:
    from rapidfuzz import fuzz, process
    try:
        from rapidfuzz.distance import JaroWinkler as _JaroWinkler  # noqa: F401
        _HAS_JARO = True
    except Exception:
        _HAS_JARO = False
except Exception:
    _HAS_JARO = False

    class _FuzzFallback:
        @classmethod
        def _ratio(cls, a: str, b: str) -> float:
            if not a or not b:
                return 0.0
            return SequenceMatcher(None, a, b).ratio() * 100

        @classmethod
        def token_set_ratio(cls, a: str, b: str) -> float:
            from itertools import product
            parts_a = set(a.split())
            parts_b = set(b.split())
            if not parts_a or not parts_b:
                return 0.0
            return max(cls._ratio(i, j) for i, j in product(parts_a, parts_b))

        @classmethod
        def partial_ratio(cls, a: str, b: str) -> float:
            if not a or not b:
                return 0.0
            if len(a) <= len(b):
                short, long = a, b
            else:
                short, long = b, a
            best = 0.0
            for i in range(len(long) - len(short) + 1):
                sub = long[i : i + len(short)]
                best = max(best, cls._ratio(short, sub))
            return best

        @classmethod
        def WRatio(cls, a: str, b: str) -> float:
            return max(cls._ratio(a, b), cls.partial_ratio(a, b), cls.token_set_ratio(a, b))

    class _ProcessFallback:
        @classmethod
        def extractOne(cls, query: str, choices: List[str], scorer=None, score_cutoff: float = 0.0) -> Optional[Tuple[str, float]]:
            if not choices or not query:
                return None
            scorer_func = scorer if scorer else _FuzzFallback.WRatio
            best_match = None
            best_score = -1.0
            for choice in choices:
                score = scorer_func(query, choice)
                if score > best_score and score >= score_cutoff:
                    best_score = score
                    best_match = choice
            return (best_match, best_score, 0) if best_match else None

    fuzz = _FuzzFallback()
    process = _ProcessFallback()


import json
import os
from sqlalchemy.orm import Session
from data import models
from search.phonetic import phonetic_key, phonetic_match

# Load NLP settings from external config file
NLP_RULES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nlp_rules.json")

try:
    with open(NLP_RULES_PATH, "r", encoding="utf-8") as f:
        nlp_rules = json.load(f)
except FileNotFoundError:
    print(f"⚠️ NLP RULES FILE NOT FOUND AT {NLP_RULES_PATH}. USING EMPTY DEFAULTS.")
    nlp_rules = {"TYPE_KEYWORDS": {}, "TYPE_INTENT_PATTERNS": {}, "NOISE_TERMS": []}

TYPE_KEYWORDS = {k: set(v) for k, v in nlp_rules.get("TYPE_KEYWORDS", {}).items()}


def _strip_accents_preserve_regex(pattern: str) -> str:
    """
    Strip Latin accents from a regex pattern without altering its
    metacharacters. `normalize_text` is too aggressive (it lowercases AND
    collapses spaces), so we only NFKD-decompose and drop combining marks.
    Arabic text and regex syntax (`\\b`, `\\s`, `(...)?`, etc.) are untouched.

    Rationale: intent patterns are matched against `normalize_text(query)`
    which strips accents. A pattern like `\\bnumériser\\b` would never
    fire because the query has `numeriser` (no accent). After stripping
    accents from the pattern itself it becomes `\\bnumeriser\\b` and fires
    correctly. Lowercasing is unnecessary because we compile with re.IGNORECASE.
    """
    if not pattern:
        return pattern
    stripped = "".join(
        c for c in unicodedata.normalize("NFKD", pattern)
        if not unicodedata.combining(c)
    )
    return stripped


TYPE_INTENT_PATTERNS = {
    k: [re.compile(_strip_accents_preserve_regex(pattern), re.IGNORECASE) for pattern in v]
    for k, v in nlp_rules.get("TYPE_INTENT_PATTERNS", {}).items()
}
NOISE_TERMS = set(nlp_rules.get("NOISE_TERMS", []))
LANGUAGE_SYNONYMS: Dict[str, List[str]] = nlp_rules.get("LANGUAGE_SYNONYMS", {})
FEATURE_SYNONYMS: Dict[str, List[str]] = nlp_rules.get("FEATURE_SYNONYMS", {})

STATUS_KEYWORDS = {
    "Disponible": {"disponible", "dispo", "libre", "available", "free", "ready", "متاح", "فارغ"},
    "Occupé": {"occupe", "occupé", "busy", "reserved", "reserve", "used", "محجوز", "مشغول"},
    "Panne": {"panne", "hs", "error", "critical", "broken", "down", "معطل", "عطل"},
}

REGEX_ROOM = re.compile(
    # Capture jusqu'à 4 mots après « salle / room / قاعة / غرفة ».
    # On accepte les espaces et tirets et on s'arrête sur la ponctuation, un
    # mot-clé d'étage, ou la fin de la chaîne. Permet de matcher des noms de
    # salles multi-mots comme « salle de conférence », « salle d'accueil ».
    r"(?:salle|salles|room|rooms|قاعة|غرفة)\s+([\w'\-]+(?:\s+[\w'\-]+){0,3}?)"
    r"(?=\s*(?:[.,;!?]|au\s|du\s|de\s+l|\b(?:etage|étage|floor|niveau)\b|$))",
    re.IGNORECASE,
)
REGEX_IP = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
REGEX_MAC = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")

# ──────────────────────────────────────────────────────────────────
# Extraction du numéro d'étage depuis le texte libre.
# Couvre FR (étage 2, 1er étage, premier étage, deuxième, RDC, niveau 1),
# EN (floor 2, 1st floor, first floor, ground floor) et AR (الطابق الأول
# — basique). Retourne un int ou None.
# ──────────────────────────────────────────────────────────────────

# Ordinaux FR ↔ nombre (normalisé = sans accents grâce à normalize_text).
_ORDINAL_WORDS_FR = {
    "premier": 1, "premiere": 1,
    "deuxieme": 2, "second": 2, "seconde": 2,
    "troisieme": 3,
    "quatrieme": 4,
    "cinquieme": 5,
    "sixieme": 6,
    "septieme": 7,
    "huitieme": 8,
    "neuvieme": 9,
    "dixieme": 10,
    "onzieme": 11,
    "douzieme": 12,
}
_ORDINAL_WORDS_EN = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "ground": 0,
}
# Variantes orthographiques fréquentes du mot-clé « étage ». On accepte :
#   - les formes correctes : etage, étage, niveau, floor, story
#   - les plurielles : etages, floors
#   - les fautes/abréviations très répandues : etge (pas de 'a'),
#     ettage (double 't'), tage (sans 'e'), etag (sans 'e' final),
#     flo / flor (sans 'o' ou pluriel court). C'est ce qui fait passer
#     « imprmnt etge1 » (cas saisie rapide) à 1 au lieu de 0 résultat.
_FLOOR_KW_VARIANTS = [
    "etage", "etages", "étage", "étages",
    "etag", "etags", "étag", "étags",
    "etg", "etgs",                  # variante très courte (saisie expresse)
    "etge", "etges", "étge",        # voyelle 'a' manquante
    "ettage", "ettages",            # double 't'
    "tage", "tages",                # 'e' initial manquant
    "floor", "floors", "flor", "flors", "fl",
    "story", "storey", "stories",
    "niveau", "niveaux", "nivo", "nivos", "niv",
    "طابق",
]
_FLOOR_KEYWORDS_RE = r"(?:" + "|".join(_FLOOR_KW_VARIANTS) + r")"

_GROUND_FLOOR_RE = re.compile(
    r"\b(?:rdc|r\.d\.c\.?|rez[\s\-]?de[\s\-]?chauss[ée]e|ground[\s\-]?floor|ground[\s\-]?level)\b",
    re.IGNORECASE,
)
# Patterns compilés. `\s*` (pas `\s+`) tolère les formes collées comme
# « etage1 » ou « etge1 ». La frontière `\b` après le chiffre + suffixe
# optionnel évite les faux positifs sur « etage2500 » (digit suit).
_FLOOR_AFTER_KW_RE = re.compile(
    rf"\b{_FLOOR_KEYWORDS_RE}\s*(\d{{1,2}})(?:er|eme|ere|ème|ère|st|nd|rd|th)?\b",
    re.IGNORECASE,
)
_FLOOR_BEFORE_KW_RE = re.compile(
    rf"\b(\d{{1,2}})(?:er|eme|ere|ème|ère|st|nd|rd|th)?\s*{_FLOOR_KEYWORDS_RE}\b",
    re.IGNORECASE,
)


def extract_floor_number(norm_query: str) -> Optional[int]:
    """
    Renvoie le numéro d'étage extrait de la requête, ou None.

    Important : `norm_query` doit être déjà passé par `normalize_text` (donc
    minuscules + sans accents). Les patterns ci-dessous sont écrits en
    conséquence (ex : `etage` matche `étage` une fois normalisé).

    Exemples couverts :
        "etage 2"                    → 2
        "étage 2"                    → 2
        "1er étage" / "1er etage"    → 1
        "2eme etage" / "2ème étage"  → 2
        "premier étage"              → 1
        "deuxième étage" / "second"  → 2
        "first floor" / "1st floor"  → 1
        "ground floor" / "rdc"       → 0
        "niveau 3"                   → 3

    Anti-faux-positifs :
        "première salle"   → None  (pas étage)
        "imprimante 2500"  → None  (pas étage)
        "M404"             → None  (pas étage)
    """
    if not norm_query:
        return None
    n = normalize_text(norm_query)

    # 1. Étage 0 explicite : "RDC", "rez-de-chaussée", "ground floor".
    if _GROUND_FLOOR_RE.search(n):
        return 0

    # 2. Mot-clé d'étage SUIVI d'un nombre : "étage 2", "floor 3", "niveau 1".
    m = _FLOOR_AFTER_KW_RE.search(n)
    if m:
        try:
            return int(m.group(1))
        except (TypeError, ValueError):
            pass

    # 3. Nombre + suffixe ordinal SUIVI du mot-clé : "1er étage", "2nd floor".
    m = _FLOOR_BEFORE_KW_RE.search(n)
    if m:
        try:
            return int(m.group(1))
        except (TypeError, ValueError):
            pass

    # 4. Ordinal textuel SUIVI du mot-clé : "premier étage", "first floor".
    for word, val in _ORDINAL_WORDS_FR.items():
        if re.search(rf"\b{word}\s+{_FLOOR_KEYWORDS_RE}\b", n):
            return val
    for word, val in _ORDINAL_WORDS_EN.items():
        if re.search(rf"\b{word}\s+{_FLOOR_KEYWORDS_RE}\b", n):
            return val

    return None

REGEX_ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")

ARABIC_NORMALIZE_MAP = {
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ئ": "ي",
    "ؤ": "و",
    "ة": "ه",
    "ـ": "",
}
ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")


def normalize_arabic(value: str) -> str:
    """Normalise les variantes d'Alif, Ya, Ta Marbouta, supprime tatweel et diacritiques."""
    if not value:
        return value
    value = ARABIC_DIACRITICS_RE.sub("", value)
    return "".join(ARABIC_NORMALIZE_MAP.get(c, c) for c in value)


def detect_language(value: Optional[str]) -> str:
    """Retourne 'ar', 'latin' ou 'mixed' selon la composition du texte."""
    if not value:
        return "latin"
    arabic_chars = len(REGEX_ARABIC.findall(value))
    latin_chars = sum(1 for c in value if "a" <= c.lower() <= "z")
    if arabic_chars and latin_chars:
        return "mixed"
    if arabic_chars:
        return "ar"
    return "latin"


def normalize_text(value: Optional[str]) -> str:
    if not value: return ""
    text = normalize_arabic(str(value))
    stripped = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    collapsed = re.sub(r"\s+", " ", stripped)
    return collapsed.lower().strip()

def split_words(value: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9\u0600-\u06FF]+", normalize_text(value), flags=re.UNICODE) if w]

def clean_noise_terms(terms: List[str]) -> List[str]:
    cleaned = []
    seen = set()
    for term in terms:
        norm = normalize_text(term)
        if not norm or norm in NOISE_TERMS or (len(norm) < 2 and not norm.isdigit()) or norm in seen:
            continue
        seen.add(norm)
        cleaned.append(norm)
    return cleaned


class NLPParser:
    def __init__(self):
        self.nlp = None
        if spacy is not None:
            try:
                self.nlp = spacy.load("fr_core_news_sm")
            except Exception:
                pass

        self.type_alias_to_canonical: Dict[str, str] = {}

        def _register_alias(key: str, canonical: str) -> None:
            """Enregistre un alias normalisé + ses variantes d'apostrophe.

            Les utilisateurs tapent souvent les locutions avec apostrophe SANS
            l'apostrophe (clavier mobile, saisie rapide) : « point d'acces »
            devient « point dacces » ou « pointdacces ». On enregistre les
            trois formes pour que l'inférence par sous-chaîne fonctionne dans
            tous les cas (`alias in norm_query`).
            """
            k = normalize_text(key)
            if not k:
                return
            self.type_alias_to_canonical.setdefault(k, canonical)
            # Variante 1 : apostrophe → espace (puis espaces collapsés)
            if "'" in k or "’" in k:
                spaced = re.sub(r"[’']", " ", k)
                spaced = re.sub(r"\s+", " ", spaced).strip()
                if spaced and spaced != k:
                    self.type_alias_to_canonical.setdefault(spaced, canonical)
                # Variante 2 : apostrophe supprimée sans espace (d'acces → dacces)
                no_apo = re.sub(r"[’']", "", k)
                if no_apo and no_apo != k:
                    self.type_alias_to_canonical.setdefault(no_apo, canonical)
                # Variante 3 : pour les alias multi-mots avec apostrophe collée
                # (« point d'acces » → « pointdacces »), on supprime aussi
                # l'apostrophe ET l'espace adjacent pour matcher les saisies
                # collées.
                glued = re.sub(r"\s*[’']\s*", "", k)
                if glued and glued != k:
                    self.type_alias_to_canonical.setdefault(glued, canonical)
            # Variante 4 : tirets → espaces (« wi-fi » ≡ « wi fi » ≡ « wifi »)
            if "-" in k:
                dashed_space = k.replace("-", " ")
                dashed_glued = k.replace("-", "")
                self.type_alias_to_canonical.setdefault(dashed_space, canonical)
                self.type_alias_to_canonical.setdefault(dashed_glued, canonical)

        for canonical, aliases in TYPE_KEYWORDS.items():
            _register_alias(canonical, canonical)
            for alias in aliases:
                _register_alias(alias, canonical)

        self.intent_patterns = TYPE_INTENT_PATTERNS

        # Multilingual reverse index: every translation → canonical (French) form.
        # LANGUAGE_SYNONYMS["imprimante"] = ["printer", "طابعة", "impresora", ...]
        self.multilingual_to_canonical: Dict[str, str] = {}
        self.canonical_to_translations: Dict[str, List[str]] = {}
        for canonical, variants in LANGUAGE_SYNONYMS.items():
            canon_norm = normalize_text(canonical)
            if not canon_norm:
                continue
            translations = []
            for variant in [canonical, *variants]:
                v_norm = normalize_text(variant)
                if not v_norm:
                    continue
                self.multilingual_to_canonical.setdefault(v_norm, canon_norm)
                if v_norm not in translations:
                    translations.append(v_norm)
            self.canonical_to_translations[canon_norm] = translations

        self.feature_synonyms: Dict[str, List[str]] = {
            normalize_text(k): [normalize_text(v) for v in variants if normalize_text(v)]
            for k, variants in FEATURE_SYNONYMS.items()
            if normalize_text(k)
        }
        self._vocab_cache_at = 0.0
        self._vocab_cache_terms: List[str] = []
        
        # Use centralized Redis for vocab cache
        from data.redis_client import redis_client
        self.redis_client = redis_client
        import logging
        self.logger = logging.getLogger(__name__)

    def extract_tokens(self, query: str) -> List[str]:
        query = (query or "").strip()
        if not query: return []

        if self.nlp:
            doc = self.nlp(query)
            terms = []
            for token in doc:
                if token.is_space or token.is_punct or token.is_stop: continue
                if token.like_num:
                    terms.append(token.text.lower())
                    continue
                lemma = (token.lemma_ or token.text).lower().strip()
                if not lemma: continue
                chunks = split_words(lemma)
                if chunks: terms.extend(chunks)
                else: terms.append(normalize_text(lemma))
            if terms: return terms
        return split_words(query)

    def load_available_types(self, db: Session) -> List[str]:
        rows = db.query(models.Objet.type_objet).filter(models.Objet.type_objet.isnot(None)).distinct().all()
        return [str(row[0]).strip() for row in rows if row and row[0]]

    def load_available_marques(self, db: Session) -> List[str]:
        rows = db.query(models.Objet.nom_marque).filter(models.Objet.nom_marque.isnot(None)).distinct().all()
        return [str(row[0]).strip() for row in rows if row and row[0]]

    def load_available_fonctions(self, db: Session) -> List[str]:
        rows = db.query(models.Fonctionnalite.nom).filter(models.Fonctionnalite.nom.isnot(None)).distinct().all()
        return [str(row[0]).strip() for row in rows if row and row[0]]

    def load_available_salles(self, db: Session) -> List[str]:
        rows = db.query(models.Salle.nom_salle).filter(models.Salle.nom_salle.isnot(None)).distinct().all()
        return [str(row[0]).strip() for row in rows if row and row[0]]

    def load_domain_vocabulary(self, db: Session) -> List[str]:
        cache_key = "nlp_domain_vocabulary"
        
        # 1. Check Redis Cache First
        if self.redis_client:
            try:
                cached_vocab = self.redis_client.get(cache_key)
                if cached_vocab:
                    return json.loads(cached_vocab)
            except Exception as e:
                self.logger.error(f"⚠️ Redis GET error for NLP vocabulary: {e}")

        # 2. Check InMemory Cache (Fallback)
        now = time.time()
        if self._vocab_cache_terms and (now - self._vocab_cache_at) < 45: 
            return self._vocab_cache_terms
            
        # 3. Build from Database
        terms: Set[str] = set()
        def add_term(val):
            norm = normalize_text(val)
            if not norm: return
            if len(norm) >= 2: terms.add(norm)
            for chunk in split_words(norm):
                if len(chunk) >= 3: terms.add(chunk)

        for col in [models.Objet.type_objet, models.Objet.nom_marque, models.Objet.nom_model, models.Objet.description]:
            for r in db.query(col).filter(col.isnot(None)).distinct().limit(400).all(): add_term(r[0] if r else None)
        for r in db.query(models.Salle.nom_salle).filter(models.Salle.nom_salle.isnot(None)).distinct().limit(200).all(): add_term(r[0] if r else None)
        for r in db.query(models.Fonctionnalite.nom).filter(models.Fonctionnalite.nom.isnot(None)).distinct().limit(200).all(): add_term(r[0] if r else None)
        for alias in self.type_alias_to_canonical.keys():
            if alias and len(alias) >= 3: terms.add(alias)
        
        self._vocab_cache_terms = sorted(terms)
        self._vocab_cache_at = now
        
        # 4. Save to Redis
        if self.redis_client:
            try:
                self.redis_client.set(cache_key, json.dumps(self._vocab_cache_terms), ex=3600) # Cache for 1 hour
            except Exception as e:
                self.logger.error(f"⚠️ Redis SET error for NLP vocabulary: {e}")

        return self._vocab_cache_terms

    def resolve_to_available_type(self, canonical_type: str, available_types: List[str]) -> str:
        if not canonical_type or not available_types: return canonical_type
        target = normalize_text(canonical_type)
        norm_map = {normalize_text(t): t for t in available_types}
        if target in norm_map: return norm_map[target]
        for v_norm, v_orig in norm_map.items():
            if target and (target in v_norm or v_norm in target): return v_orig
        best = process.extractOne(target, list(norm_map.keys()), scorer=fuzz.WRatio, score_cutoff=80)
        return norm_map[best[0]] if best else canonical_type

    def infer_type_from_intent(self, norm_query: str, available_types: List[str]) -> Optional[str]:
        if not norm_query: return None
        for canonical, patterns in self.intent_patterns.items():
            if patterns and any(p.search(norm_query) for p in patterns):
                return self.resolve_to_available_type(canonical, available_types)
        return None

    def infer_type_from_terms(self, terms: List[str], available_types: List[str], norm_query: str) -> Optional[str]:
        for alias, canonical in self.type_alias_to_canonical.items():
            if alias and alias in norm_query: return self.resolve_to_available_type(canonical, available_types)
            
        norm_map = {normalize_text(t): t for t in available_types}
        all_keys = list(norm_map.keys()) + list(self.type_alias_to_canonical.keys())
        best_type, best_score = None, 0.0
        
        for term in terms:
            n_term = normalize_text(term)
            if not n_term or n_term in NOISE_TERMS: continue
            if n_term in self.type_alias_to_canonical: return self.resolve_to_available_type(self.type_alias_to_canonical[n_term], available_types)
            if n_term in norm_map: return norm_map[n_term]
            
            best = process.extractOne(n_term, all_keys, scorer=fuzz.WRatio, score_cutoff=83)
            if best and float(best[1]) > best_score:
                best_score = float(best[1])
                matched_key = best[0]
                if matched_key in norm_map:
                    best_type = norm_map[matched_key]
                else:
                    best_type = self.resolve_to_available_type(self.type_alias_to_canonical[matched_key], available_types)
        return best_type

    def best_value_from_query(self, terms: List[str], norm_query: str, values: List[str], score_cutoff: float = 88.0) -> Optional[str]:
        if not values: return None
        norm_map = {normalize_text(v): v for v in values if normalize_text(v)}
        if not norm_map: return None
        for v_norm, v_orig in norm_map.items():
            if len(v_norm) >= 3 and v_norm in norm_query: return v_orig
        best_value, best_score = None, 0.0
        for term in terms:
            n_term = normalize_text(term)
            if not n_term or n_term in NOISE_TERMS: continue
            if n_term in norm_map: return norm_map[n_term]
            if n_term.isdigit() or len(n_term) < 3: continue
            scorer_func = getattr(fuzz, 'ratio', getattr(fuzz, '_ratio', fuzz.WRatio))
            best = process.extractOne(n_term, list(norm_map.keys()), scorer=scorer_func, score_cutoff=score_cutoff)
            if best and float(best[1]) > best_score:
                best_score = float(best[1])
                best_value = norm_map.get(best[0])
        return best_value

    def resolve_salle_name(self, raw_val: str, avail_salles: List[str]) -> str:
        if not raw_val: return "NON_EXISTENT_SALLE"
        norm_val = normalize_text(raw_val)
        norm_map = {normalize_text(v): v for v in avail_salles}
        
        if norm_val in norm_map: return norm_map[norm_val]
        if "salle " + norm_val in norm_map: return norm_map["salle " + norm_val]
        if "salle" + norm_val in norm_map: return norm_map["salle" + norm_val]
        
        for v_norm, v_orig in norm_map.items():
            if norm_val in v_norm.split() or norm_val in v_norm.split("-"):
                return v_orig
                
        if len(norm_val) >= 3:
            best = process.extractOne(norm_val, list(norm_map.keys()), scorer=fuzz.WRatio, score_cutoff=85)
            if best: return norm_map[best[0]]
            
        return "NON_EXISTENT_SALLE"

    def extract_filters(self, query: str, tokens: List[str], avail_types: List[str], avail_marques: List[str], avail_fonctions: List[str], avail_salles: List[str] = []) -> Tuple[Dict, List[str]]:
        filters = {}
        norm_query = normalize_text(query)
        norm_tokens = [normalize_text(t) for t in tokens if normalize_text(t)]
        token_set = set(norm_tokens)

        for status, kws in STATUS_KEYWORDS.items():
            if any(kw in norm_query for kw in kws) or any(kw in token_set for kw in kws):
                filters["statut"] = status
                break

        # ── Détection de l'étage dans le texte libre ──────────────────
        # Doit tourner AVANT la salle parce que « salle 101 » ne doit pas
        # capturer « 101 » comme un étage, et inversement « salle 1 au
        # premier étage » doit isoler les deux signaux.
        num_etage = extract_floor_number(norm_query)
        if num_etage is not None:
            filters["num_etage"] = num_etage
            # Texte à exclure de la recherche plein-texte plus tard (on
            # ne veut pas que « étage » pollue le ranking BM25).
            filters["etage_text_raw"] = "etage"

        m_room = REGEX_ROOM.search(query)
        if m_room and m_room.group(1):
            captured = m_room.group(1).strip()
            exact_salle = self.resolve_salle_name(captured, avail_salles)
            # FIX : `resolve_salle_name` renvoie "NON_EXISTENT_SALLE" quand
            # aucun match n'est trouvé. Avant, on le stockait quand même
            # comme `salle_text`, ce qui filtrait sur cette chaîne fictive
            # et donnait 0 résultat. Désormais, on ignore et on laisse
            # le fallback global tenter sa chance.
            if exact_salle and exact_salle != "NON_EXISTENT_SALLE":
                filters["salle_text"] = exact_salle
                filters["salle_text_raw"] = m_room.group(0)

        cleaned_terms = clean_noise_terms(norm_tokens)

        if not filters.get("salle_text"):
            inferred_salle = self.best_value_from_query(cleaned_terms or norm_tokens, norm_query, avail_salles, 85)
            if inferred_salle:
                filters["salle_text"] = inferred_salle
                filters["salle_text_raw"] = inferred_salle

        inferred_type = self.infer_type_from_intent(norm_query, avail_types)
        if not inferred_type: inferred_type = self.infer_type_from_terms(cleaned_terms or norm_tokens, avail_types, norm_query)
        if inferred_type: filters["type_objet"] = inferred_type

        inferred_marque = self.best_value_from_query(cleaned_terms or norm_tokens, norm_query, avail_marques, 90)
        if inferred_marque: filters["nom_marque"] = inferred_marque

        inferred_fonction = self.best_value_from_query(cleaned_terms or norm_tokens, norm_query, avail_fonctions, 90)
        if inferred_fonction: filters["fonction"] = inferred_fonction

        return filters, cleaned_terms

    @staticmethod
    def fuzzy_score(a: str, b: str, **_kwargs) -> float:
        """
        Score de similarité [0, 100] combinant plusieurs algorithmes :
          - WRatio (ratio + partial + token_set, robuste mais généraliste)
          - Jaro-Winkler (avantage aux préfixes identiques — les fautes portent
            rarement sur la première lettre)
          - Bonus phonétique (+12) si les deux chaînes partagent la même empreinte.

        La combinaison maximale est retournée, offrant ainsi une tolérance
        meilleure que n'importe quel algorithme isolé.
        """
        if not a or not b:
            return 0.0
        base = float(fuzz.WRatio(a, b))
        if _HAS_JARO:
            try:
                jw = float(_JaroWinkler.normalized_similarity(a, b)) * 100.0
                base = max(base, jw)
            except Exception:
                pass
        if phonetic_match(a, b):
            base = min(100.0, base + 12.0)
        return base

    def is_safe_autocorrect(self, source: str, candidate: str, score: float) -> bool:
        """
        Décide si la correction `source → candidate` est sûre (≃ pas de
        faux positif évident).

        Règles :
          - Longueur minimale : 3 caractères de chaque côté.
          - Premier caractère identique — exception : très haute similarité
            (≥ 92) avec longueurs proches, qui rattrape les fautes du tout
            début (« mprimante » → « imprimante »).
          - Score minimal et différence de longueur maximale dépendent de la
            longueur du source.
          - Cas spécial : saisie tronquée (`numeris` préfixe de `numeriseur`)
            → accepté dès que le score est ≥ 80.
          - **Garde-fou Levenshtein** : indépendamment du `score` agrégé
            (qui peut être gonflé par Jaro-Winkler quand seuls les 1-2 premiers
            caractères matchent), on exige un *ratio* (Levenshtein normalisé)
            minimal. Sans cela, `organiser → ordinateur` passerait (JW=82
            grâce au préfixe `or`) alors qu'ils n'ont que 53 % de caractères
            en commun. Le seuil de ratio dépend de la longueur :
              - ≥ 4 lettres : ratio ≥ 65
              - ≥ 7 lettres : ratio ≥ 70
            Le cas « saisie tronquée » (préfixe strict) est exempté.
        """
        if not source or not candidate: return False
        if source == candidate: return True
        if len(source) < 3 or len(candidate) < 3: return False
        len_diff = abs(len(source) - len(candidate))

        # Garde-fou spécificité : si la source contient déjà le candidate
        # comme sous-chaîne ET que la source est significativement plus
        # longue (≥ 2 caractères en plus), l'utilisateur a tapé une forme
        # PLUS SPÉCIFIQUE. Ne PAS la généraliser. Bloque :
        #   « scanjet » → « scan »   (modèle HP, pas un scanner générique)
        #   « laserjet » → « laser » (modèle HP, pas un type laser)
        #   « visiotest » → « visio »
        if candidate in source and len(source) >= len(candidate) + 2:
            return False

        # Saisie tronquée : exempté du contrôle Levenshtein.
        # ATTENTION : la troncature est UNIDIRECTIONNELLE — seulement quand
        # la SOURCE est un préfixe strict du CANDIDATE (utilisateur a tapé
        # une forme incomplète, ex. « numeris » → « numeriseur »).
        is_truncation = (
            len(source) >= 4
            and len(candidate) > len(source)
            and candidate.startswith(source)
        )
        if is_truncation and score >= 80.0:
            return True

        # Première lettre identique normalement requise. Exception : faute
        # de frappe sur l'initiale (`emprimante` → `imprimante`) — on
        # accepte si le score est très élevé ET la longueur ~identique.
        # Seuil 88 (au lieu de 92) pour rattraper les 1-char substitutions
        # qui ont WRatio≈90.
        if source[0] != candidate[0]:
            if score < 88.0 or len_diff > 2:
                return False

        # Seuils de score agrégé selon longueur.
        if len(source) <= 3: min_score, max_diff = 88.0, 4
        elif len(source) <= 6: min_score, max_diff = 78.0, 4
        else: min_score, max_diff = 72.0, 6
        if score < min_score or len_diff > max_diff: return False

        # Garde-fou Levenshtein : doit aussi avoir une similarité brute
        # raisonnable, pas seulement un préfixe partagé. Bloque
        # `organiser → ordinateur`, `prefere → projecteur`, `pro → projo`, etc.
        if not is_truncation:
            try:
                pure_ratio = float(fuzz.ratio(source, candidate))
            except Exception:
                pure_ratio = score
            # Plus la source est courte, plus on exige de similarité brute :
            # un mot de 3 caractères peut matcher par hasard avec partial_ratio.
            if len(source) <= 4: ratio_min = 80.0
            elif len(source) <= 6: ratio_min = 70.0
            else: ratio_min = 70.0
            if pure_ratio < ratio_min:
                return False

        return True

    def autocorrect_terms(self, terms: List[str], vocabulary: List[str]) -> Tuple[List[str], Dict[str, str]]:
        if not terms or not vocabulary: return terms, {}
        corrected = []
        corrections = {}
        for term in terms:
            norm = normalize_text(term)
            if not norm: continue
            if norm in NOISE_TERMS or norm.isdigit() or len(norm) < 3 or norm in vocabulary:
                corrected.append(norm)
                continue
            # 1. Cross-language direct translation (ex: "printer" -> "imprimante", "طابعة" -> "imprimante")
            canonical = self.multilingual_to_canonical.get(norm)
            if canonical and canonical != norm:
                corrections[norm] = canonical
                corrected.append(canonical)
                continue
            # 2. Fuzzy typo correction against domain vocabulary (ex: "emprimante" -> "imprimante")
            best = process.extractOne(norm, vocabulary, scorer=self.fuzzy_score, score_cutoff=80)
            if best:
                candidate = normalize_text(best[0])
                if self.is_safe_autocorrect(norm, candidate, float(best[1] or 0.0)):
                    corrections[norm] = candidate
                    corrected.append(candidate)
                    continue
            # 3. Fuzzy translation (ex: "printr" -> "printer" -> "imprimante")
            translated = self.translate_to_canonical(norm)
            if translated and translated != norm:
                corrections[norm] = translated
                corrected.append(translated)
                continue
            # 4. Phonetic fallback (ex: "projeckteur" -> "projecteur")
            # Cas typique où Levenshtein rejette (>4 éd.) mais le son est identique.
            src_key = phonetic_key(norm)
            if src_key:
                for vocab_term in vocabulary:
                    if phonetic_key(vocab_term) == src_key and len(vocab_term) >= 4:
                        corrections[norm] = vocab_term
                        corrected.append(vocab_term)
                        break
                else:
                    corrected.append(norm)
                continue
            corrected.append(norm)
        return corrected, corrections

    def translate_to_canonical(self, term: str) -> Optional[str]:
        """Retourne la forme canonique FR d'un terme quelle que soit sa langue (FR/EN/AR).

        Lookup direct d'abord, puis fuzzy match avec garde-fous :
          - source de longueur ≥ 4 (en dessous, trop de faux positifs)
          - candidat fuzzy au moins aussi long que source ÷ 1.5 (évite que
            « dacces » matche « ac » via partial_ratio=100)
          - même initiale (les fautes portent rarement sur la 1ʳᵉ lettre,
            sauf cas extrême déjà géré par `is_safe_autocorrect`)
          - score ≥ 90 (au lieu de 85) pour réduire les faux amis.

        Sans ces gardes, WRatio amplifie le partial_ratio jusqu'à ~90 pour
        un mot court substring du mot long, et on aurait par exemple
        `translate_to_canonical("dacces") = "climatiseur"` (parce que « ac »
        ⊂ « dacces ») — corruption silencieuse de la requête utilisateur.
        """
        if not term:
            return None
        n = normalize_text(term)
        if not n:
            return None
        if n in self.multilingual_to_canonical:
            return self.multilingual_to_canonical[n]
        # Fuzzy fallback — désactivé pour les chaînes trop courtes.
        if len(n) < 4:
            return None
        keys = list(self.multilingual_to_canonical.keys())
        if not keys:
            return None
        # Filtre préalable : on ignore les candidats trop courts par rapport
        # à la source pour éviter le piège partial_ratio « ac in dacces ».
        min_len_candidate = max(3, int(len(n) / 1.5))
        viable_keys = [k for k in keys if len(k) >= min_len_candidate and k[:1] == n[:1]]
        if not viable_keys:
            return None
        best = process.extractOne(n, viable_keys, scorer=fuzz.WRatio, score_cutoff=90)
        if best:
            return self.multilingual_to_canonical.get(best[0])
        return None

    def expand_terms(self, terms: List[str]) -> List[str]:
        """Ajoute à chaque terme: sa canonique de type, ses traductions multilingues, et ses synonymes de feature."""
        expanded = []
        seen = set()
        def push(val):
            n = normalize_text(val)
            if n and n not in seen:
                seen.add(n)
                expanded.append(n)
        for term in terms:
            n_term = normalize_text(term)
            push(n_term)
            if canonical := self.type_alias_to_canonical.get(n_term):
                push(canonical)
            # Multilingual expansion: translate to canonical FR and add every language variant
            canonical_lang = self.multilingual_to_canonical.get(n_term) or self.translate_to_canonical(n_term)
            if canonical_lang:
                push(canonical_lang)
                for sibling in self.canonical_to_translations.get(canonical_lang, []):
                    push(sibling)
            # Feature synonyms (recto-verso, couleur, wifi, ...)
            for feature, variants in self.feature_synonyms.items():
                if n_term == feature or n_term in variants:
                    push(feature)
                    for v in variants:
                        push(v)
                    break
        return expanded
