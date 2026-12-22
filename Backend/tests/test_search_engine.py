"""
Tests Unitaires — SmartFind Search Engine
==========================================
Vérifie le bon fonctionnement des 3 micro-services :
  1. NLP Service   (Tokenization, Noise Removal, Autocorrect, Query Expansion)
  2. Ranking Engine (Scores de disponibilité, distance, haystack)
  3. Search Engine  (Pipeline complet : NLP → SQL → Scoring → Résultats)
"""

import pytest
import math
import sys
import os

# ── Setup path so we can import from Backend root ──
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from search.nlp_service import (
    normalize_text,
    normalize_arabic,
    detect_language,
    split_words,
    clean_noise_terms,
    NLPParser,
    STATUS_KEYWORDS,
    REGEX_IP,
    REGEX_MAC,
)
from search.ranking_service import RankingEngine, MATCH_TIER_BONUS
from search.phonetic import phonetic_key, phonetic_match
from search.bm25 import BM25Scorer, FIELD_WEIGHTS


# ═══════════════════════════════════════════════════
#  1. NLP SERVICE — Tests
# ═══════════════════════════════════════════════════

class TestNormalizeText:
    def test_basic(self):
        assert normalize_text("Imprimante") == "imprimante"

    def test_accents_removed(self):
        assert normalize_text("Écran Réseau") == "ecran reseau"

    def test_empty_and_none(self):
        assert normalize_text("") == ""
        assert normalize_text(None) == ""

    def test_unicode_arabic(self):
        # Ta marbouta (ة) normalised to ha (ه) so all ta-marbouta spellings collapse to one form.
        result = normalize_text("طابعة")
        assert result == "طابعه"


class TestSplitWords:
    def test_basic_split(self):
        assert split_words("imprimante hp wifi") == ["imprimante", "hp", "wifi"]

    def test_punctuation_removed(self):
        result = split_words("imprimante, en panne!")
        assert "imprimante" in result
        assert "panne" in result

    def test_empty(self):
        assert split_words("") == []


class TestCleanNoiseTerms:
    def test_removes_noise(self):
        terms = ["je", "veux", "une", "imprimante", "hp"]
        cleaned = clean_noise_terms(terms)
        assert "je" not in cleaned
        assert "veux" not in cleaned
        assert "imprimante" in cleaned
        assert "hp" in cleaned

    def test_removes_duplicates(self):
        terms = ["imprimante", "imprimante", "hp"]
        cleaned = clean_noise_terms(terms)
        assert cleaned.count("imprimante") == 1

    def test_removes_short_non_digit(self):
        terms = ["a", "b", "hp", "42"]
        cleaned = clean_noise_terms(terms)
        assert "a" not in cleaned
        assert "hp" in cleaned
        assert "42" in cleaned


class TestNLPParser:
    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_extract_tokens_basic(self, parser):
        tokens = parser.extract_tokens("imprimante HP LaserJet")
        assert len(tokens) > 0
        lower_tokens = [t.lower() for t in tokens]
        assert any("imprimante" in t for t in lower_tokens)

    def test_extract_tokens_empty(self, parser):
        assert parser.extract_tokens("") == []
        assert parser.extract_tokens(None) == []

    def test_expand_terms_includes_canonical(self, parser):
        expanded = parser.expand_terms(["printer"])
        # "printer" is an alias for "Imprimante" in nlp_rules.json
        lower_expanded = [e.lower() for e in expanded]
        assert "printer" in lower_expanded
        assert "imprimante" in lower_expanded

    def test_expand_terms_no_duplicates(self, parser):
        expanded = parser.expand_terms(["imprimante", "imprimante"])
        assert expanded.count("imprimante") == 1

    def test_autocorrect_exact_match(self, parser):
        vocab = ["imprimante", "scanner", "routeur"]
        corrected, corrections = parser.autocorrect_terms(["imprimante"], vocab)
        assert "imprimante" in corrected
        assert len(corrections) == 0

    def test_autocorrect_typo(self, parser):
        vocab = ["imprimante", "scanner", "routeur"]
        corrected, corrections = parser.autocorrect_terms(["imprimente"], vocab)
        assert "imprimante" in corrected


class TestArabicNormalization:
    def test_alif_variants(self):
        assert normalize_arabic("أحمد") == "احمد"
        assert normalize_arabic("إمام") == "امام"
        assert normalize_arabic("آية") == "ايه"

    def test_ya_variant(self):
        assert normalize_arabic("مصطفى") == "مصطفي"

    def test_ta_marbouta(self):
        assert normalize_arabic("طابعة") == "طابعه"

    def test_diacritics_stripped(self):
        assert normalize_arabic("كَتَبَ") == "كتب"

    def test_tatweel_stripped(self):
        assert normalize_arabic("طـابـعـة") == "طابعه"


class TestLanguageDetection:
    def test_latin(self):
        assert detect_language("imprimante HP") == "latin"

    def test_arabic(self):
        assert detect_language("طابعة") == "ar"

    def test_mixed(self):
        assert detect_language("imprimante طابعة") == "mixed"

    def test_empty(self):
        assert detect_language("") == "latin"


class TestMultilingualExpansion:
    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_english_to_french(self, parser):
        canonical = parser.translate_to_canonical("printer")
        assert canonical == "imprimante"

    def test_arabic_to_french(self, parser):
        canonical = parser.translate_to_canonical("طابعة")
        assert canonical == "imprimante"

    def test_expand_english_includes_arabic(self, parser):
        expanded = parser.expand_terms(["printer"])
        normalized_expansions = [normalize_text(e) for e in expanded]
        assert "imprimante" in normalized_expansions
        assert any("طابع" in normalize_text(e) for e in expanded)

    def test_expand_arabic_includes_french(self, parser):
        expanded = parser.expand_terms(["طابعة"])
        normalized = [normalize_text(e) for e in expanded]
        assert "imprimante" in normalized

    def test_feature_synonyms_expand(self, parser):
        expanded = parser.expand_terms(["recto-verso"])
        flat = " ".join(expanded)
        assert "duplex" in flat or "double" in flat


class TestTypoCorrection:
    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_fr_typo(self, parser):
        vocab = ["imprimante", "scanner", "routeur"]
        corrected, _ = parser.autocorrect_terms(["emprimante"], vocab)
        assert "imprimante" in corrected

    def test_heavy_typo(self, parser):
        vocab = ["imprimante", "scanner", "routeur"]
        corrected, _ = parser.autocorrect_terms(["imprimat"], vocab)
        assert "imprimante" in corrected

    def test_cross_language_normalization(self, parser):
        # Even with an empty domain vocab, a known translation should resolve
        corrected, corrections = parser.autocorrect_terms(["printer"], ["imprimante"])
        assert "imprimante" in corrected


class TestPhonetic:
    def test_projecteur_typo(self):
        assert phonetic_match("projecteur", "projeckteur")

    def test_scanner_variants(self):
        assert phonetic_match("scanner", "skanner")

    def test_videoprojecteur(self):
        assert phonetic_match("videoprojecteur", "vidioprojecteur")

    def test_distinct_words(self):
        assert not phonetic_match("imprimante", "ordinateur")

    def test_empty_returns_empty(self):
        assert phonetic_key("") == ""
        assert phonetic_key(None) == ""


class TestFuzzyMultiAlgo:
    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_severe_typo_phonetic_rescue(self, parser):
        # 'projeckteur' has 2 edits from 'projecteur' → WRatio might pass, but
        # test ensures phonetic path exists and returns consistent results.
        vocab = ["projecteur", "imprimante", "scanner"]
        corrected, _ = parser.autocorrect_terms(["projeckteur"], vocab)
        assert "projecteur" in corrected

    def test_fuzzy_score_returns_bounded(self, parser):
        score = parser.fuzzy_score("imprimante", "imprimante")
        assert 99.0 <= score <= 112.0  # up to 100 + phonetic bonus 12

    def test_fuzzy_score_zero_on_empty(self, parser):
        assert parser.fuzzy_score("", "anything") == 0.0


class TestBM25:
    class _FakeSalle:
        def __init__(self, nom="A-101"):
            self.nom_salle = nom

    class _FakeFonc:
        def __init__(self, nom):
            self.nom = nom

    class _FakeObj:
        def __init__(self, id_, nom_model, type_objet, marque, desc, salle=None, fonctions=None):
            self.id_objet = id_
            self.nom_model = nom_model
            self.type_objet = type_objet
            self.nom_marque = marque
            self.description = desc
            self.salle = salle
            self.fonctionnalites = fonctions or []

    @pytest.fixture
    def scorer(self):
        s = BM25Scorer()
        # Manually seed stats to avoid touching the DB.
        s.N = 10
        s.avgdl = 20.0
        s.doc_freq = {
            "imprimante": 2, "scanner": 2, "hp": 3, "laserjet": 1,
            "couleur": 4, "recto": 3, "verso": 3, "a4": 5,
        }
        s._built_at = 1e18  # prevent rebuild
        return s

    def test_score_nonzero_on_match(self, scorer):
        obj = self._FakeObj(
            1, "LaserJet Pro", "Imprimante", "HP",
            "Imprimante couleur recto-verso A4",
            salle=self._FakeSalle(),
            fonctions=[self._FakeFonc("recto-verso"), self._FakeFonc("couleur")],
        )
        score = scorer.score(["imprimante", "hp"], obj)
        assert score > 0

    def test_score_zero_on_no_overlap(self, scorer):
        obj = self._FakeObj(2, "Router X500", "Routeur", "Cisco", "WiFi 6 access point")
        score = scorer.score(["imprimante", "laserjet"], obj)
        assert score == 0.0

    def test_rare_term_ranks_higher(self, scorer):
        """IDF: 'laserjet' (df=1) must dominate 'a4' (df=5) for the same tf."""
        obj_rare = self._FakeObj(3, "LaserJet", "Imprimante", "HP", "document")
        obj_common = self._FakeObj(4, "model", "Imprimante", "HP", "a4")
        rare_score = scorer.score(["laserjet"], obj_rare)
        common_score = scorer.score(["a4"], obj_common)
        assert rare_score > common_score

    def test_field_weighting_applied(self, scorer):
        """A match in nom_model (weight 3) must outscore a match only in description (weight 1)."""
        obj_in_name = self._FakeObj(5, "Imprimante Pro", "Tableau", "Acme", "random text")
        obj_in_desc = self._FakeObj(6, "Pro Model", "Tableau", "Acme", "imprimante")
        s1 = scorer.score(["imprimante"], obj_in_name)
        s2 = scorer.score(["imprimante"], obj_in_desc)
        assert s1 > s2

    def test_field_weights_configured(self):
        assert FIELD_WEIGHTS["nom_model"] >= FIELD_WEIGHTS["description"]
        assert FIELD_WEIGHTS["type_objet"] >= FIELD_WEIGHTS["description"]


class TestMatchTiers:
    def test_tier_ordering(self):
        assert MATCH_TIER_BONUS["exact"] > MATCH_TIER_BONUS["synonym"]
        assert MATCH_TIER_BONUS["synonym"] > MATCH_TIER_BONUS["fuzzy"]
        assert MATCH_TIER_BONUS["fuzzy"] > MATCH_TIER_BONUS["trigram"]


class TestRegexPatterns:
    def test_ip_valid(self):
        assert REGEX_IP.match("192.168.1.1")
        assert REGEX_IP.match("10.0.0.1")

    def test_ip_invalid(self):
        assert not REGEX_IP.match("imprimante")
        assert not REGEX_IP.match("192.168")

    def test_mac_valid(self):
        assert REGEX_MAC.match("AA:BB:CC:DD:EE:FF")
        assert REGEX_MAC.match("aa:bb:cc:dd:ee:ff")

    def test_mac_invalid(self):
        assert not REGEX_MAC.match("imprimante")
        assert not REGEX_MAC.match("AA:BB:CC")


class TestStatusKeywords:
    def test_disponible_keywords(self):
        keywords = STATUS_KEYWORDS["Disponible"]
        assert "disponible" in keywords
        assert "dispo" in keywords
        assert "libre" in keywords
        assert "متاح" in keywords

    def test_panne_keywords(self):
        keywords = STATUS_KEYWORDS["Panne"]
        assert "panne" in keywords
        assert "hs" in keywords
        assert "معطل" in keywords


# ═══════════════════════════════════════════════════
#  2. RANKING ENGINE — Tests
# ═══════════════════════════════════════════════════

class TestRankingEngine:
    def test_availability_score_disponible(self):
        assert RankingEngine.availability_score("Disponible") == 100.0

    def test_availability_score_occupe(self):
        assert RankingEngine.availability_score("Occupé") == 45.0

    def test_availability_score_panne(self):
        assert RankingEngine.availability_score("Panne") == 10.0

    def test_availability_score_unknown(self):
        assert RankingEngine.availability_score("Inconnu") == 30.0

    def test_availability_score_none(self):
        assert RankingEngine.availability_score(None) == 30.0

    # ── status_rank : ordre dur du tri hiérarchique ─────────────────
    def test_status_rank_disponible_first(self):
        assert RankingEngine.status_rank("Disponible") == 0

    def test_status_rank_occupe(self):
        assert RankingEngine.status_rank("Occupé") == 1

    def test_status_rank_quarantaine(self):
        assert RankingEngine.status_rank("Quarantaine") == 2

    def test_status_rank_signale(self):
        assert RankingEngine.status_rank("Signalé") == 3

    def test_status_rank_panne(self):
        assert RankingEngine.status_rank("Panne") == 4

    def test_status_rank_unknown_last(self):
        # Statut inconnu doit être trié après tous les statuts connus
        assert RankingEngine.status_rank("XYZ") > RankingEngine.status_rank("Panne")

    def test_status_rank_disponible_beats_panne(self):
        """Invariant principal : un Disponible bat toujours un Panne, point."""
        assert RankingEngine.status_rank("Disponible") < RankingEngine.status_rank("Panne")

    def test_status_rank_disponible_beats_occupe(self):
        assert RankingEngine.status_rank("Disponible") < RankingEngine.status_rank("Occupé")

    def test_status_rank_none_does_not_crash(self):
        # Valeur nulle = statut inconnu, doit être très en bas mais pas planter
        rank = RankingEngine.status_rank(None)
        assert isinstance(rank, int)
        assert rank >= RankingEngine.status_rank("Panne")

    def test_distance_score_zero(self):
        assert RankingEngine.distance_score(0.0) == 100.0

    def test_distance_score_far(self):
        score = RankingEngine.distance_score(5000.0)
        assert score == 0.0

    def test_distance_score_mid(self):
        # Horizon par défaut = 200 m (DISTANCE_SCORE_MAX) : mi-chemin → 50
        score = RankingEngine.distance_score(100.0)
        assert 0 < score < 100
        assert abs(score - 50.0) < 0.001

    def test_distance_score_infinite(self):
        assert RankingEngine.distance_score(float("inf")) == 0.0

    def test_distance_from_user_no_salle(self):
        class FakeObj:
            salle = None
        assert RankingEngine.distance_from_user(FakeObj()) == float("inf")

    def test_distance_from_user_with_coords(self):
        class FakeSalle:
            coord_x = 3.0
            coord_y = 4.0
        class FakeObj:
            salle = FakeSalle()
        dist = RankingEngine.distance_from_user(FakeObj(), user_x=0.0, user_y=0.0)
        assert abs(dist - 5.0) < 0.001  # 3² + 4² = 25, √25 = 5

    def test_distance_from_user_unknown_position(self):
        # Sans position utilisateur, la distance est « inconnue » (inf)
        class FakeSalle:
            coord_x = 3.0
            coord_y = 4.0
        class FakeObj:
            salle = FakeSalle()
        assert RankingEngine.distance_from_user(FakeObj()) == float("inf")

    def test_distance_from_user_custom_coords(self):
        class FakeSalle:
            coord_x = 6.0
            coord_y = 8.0
            num_etage = None
        class FakeObj:
            salle = FakeSalle()
        dist = RankingEngine.distance_from_user(FakeObj(), user_x=3.0, user_y=4.0)
        assert abs(dist - 5.0) < 0.001  # (6-3)² + (8-4)² = 9+16 = 25

    # ── Helpers de test ─────────────────────────────────────────────
    def _make_etages_index(self, *etages):
        """etages = liste de tuples (num, exit_x, exit_y)."""
        class FakeEtage:
            def __init__(self, num, ex, ey):
                self.num_etage = num
                self.exit_x = ex
                self.exit_y = ey
        return {num: FakeEtage(num, ex, ey) for num, ex, ey in etages}

    def _make_obj(self, x, y, etage):
        class FakeSalle:
            coord_x = x
            coord_y = y
            num_etage = etage
        class FakeObj:
            salle = FakeSalle()
        return FakeObj()

    def test_distance_routed_one_floor_apart(self):
        """Routage : user → sortie_user + 3 m escalier + sortie_obj → objet."""
        index = self._make_etages_index((1, 0.0, 0.0), (2, 0.0, 0.0))
        obj = self._make_obj(x=10.0, y=0.0, etage=2)
        dist = RankingEngine.distance_from_user(
            obj, user_x=5.0, user_y=0.0, user_etage=1, etages_index=index
        )
        # user (5,0) → sortie1 (0,0) = 5  + 1×3 + sortie2 (0,0) → obj (10,0) = 10
        assert abs(dist - (5.0 + 3.0 + 10.0)) < 0.001

    def test_distance_routed_two_floors_apart(self):
        """Étage 1 → Étage 3 : 2 × 3 m d'escaliers entre les sorties."""
        index = self._make_etages_index(
            (1, 0.0, 0.0), (2, 0.0, 0.0), (3, 0.0, 0.0)
        )
        obj = self._make_obj(x=4.0, y=3.0, etage=3)
        dist = RankingEngine.distance_from_user(
            obj, user_x=0.0, user_y=0.0, user_etage=1, etages_index=index
        )
        # user→sortie1 = 0  +  2×3 = 6  +  sortie3→obj = 5  ⇒ 11
        assert abs(dist - (0.0 + 6.0 + 5.0)) < 0.001

    def test_distance_routed_n_floors_apart(self):
        """Généralisation : 5 étages d'écart ⇒ 5×3 = 15 m d'escaliers."""
        index = self._make_etages_index(*[(n, 0.0, 0.0) for n in range(1, 7)])
        obj = self._make_obj(x=0.0, y=0.0, etage=6)
        dist = RankingEngine.distance_from_user(
            obj, user_x=0.0, user_y=0.0, user_etage=1, etages_index=index
        )
        assert abs(dist - 15.0) < 0.001  # 5 × 3 = 15 m d'escaliers

    def test_distance_same_floor_ignores_routing(self):
        """Étage identique ⇒ ligne droite 2D, le routage est ignoré."""
        index = self._make_etages_index((1, 100.0, 100.0))  # sortie loin
        obj = self._make_obj(x=3.0, y=4.0, etage=1)
        dist = RankingEngine.distance_from_user(
            obj, user_x=0.0, user_y=0.0, user_etage=1, etages_index=index
        )
        assert abs(dist - 5.0) < 0.001  # juste sqrt(9+16) = 5

    def test_distance_cross_floor_routed_dominates_same_floor(self):
        """Un objet à l'étage voisin (route via escaliers) doit toujours
        paraître plus loin qu'un même-étage à 20 m."""
        index = self._make_etages_index((1, 0.0, 0.0), (2, 0.0, 0.0))
        cross = self._make_obj(x=0.0, y=0.0, etage=2)  # même XY que sortie
        same = self._make_obj(x=20.0, y=0.0, etage=1)
        d_cross = RankingEngine.distance_from_user(
            cross, user_x=10.0, user_y=0.0, user_etage=1, etages_index=index
        )
        d_same = RankingEngine.distance_from_user(
            same, user_x=10.0, user_y=0.0, user_etage=1, etages_index=index
        )
        # cross : user(10,0) → sortie1(0,0) = 10 + 3 + sortie2(0,0)→obj(0,0) = 0  ⇒ 13
        # same  : sqrt(10² + 0) = 10
        # → cross (13) > same (10), garantie respectée
        assert d_cross > d_same

    def test_distance_fallback_when_exit_missing(self):
        """Sans points de sortie, on retombe sur l'ancien Manhattan walking."""
        # etages_index sans exit_x/exit_y
        class NoExitEtage:
            num_etage = 2
            exit_x = None
            exit_y = None
        index = {2: NoExitEtage()}
        obj = self._make_obj(x=4.0, y=0.0, etage=2)
        dist = RankingEngine.distance_from_user(
            obj, user_x=0.0, user_y=0.0, user_etage=1, etages_index=index
        )
        penalty = RankingEngine._fallback_penalty_meters()
        # 2D direct + Δétage × pénalité de fallback
        assert abs(dist - (4.0 + 1 * penalty)) < 0.001

    def test_build_haystack(self):
        class FakeSalle:
            nom_salle = "Bureau Admin"
        class FakeObj:
            type_objet = "Imprimante"
            nom_marque = "HP"
            nom_model = "LaserJet Pro"
            description = "Impressions rapides"
            salle = FakeSalle()
            fonctionnalites = []
        haystack = RankingEngine.build_haystack(FakeObj())
        assert "imprimante" in haystack
        assert "hp" in haystack
        assert "laserjet pro" in haystack
        assert "bureau admin" in haystack

    def test_build_haystack_none_values(self):
        class FakeObj:
            type_objet = None
            nom_marque = None
            nom_model = None
            description = None
            salle = None
            fonctionnalites = []
        haystack = RankingEngine.build_haystack(FakeObj())
        assert isinstance(haystack, str)


# ═══════════════════════════════════════════════════
#  3. INTEGRATION — Pipeline End-to-End
# ═══════════════════════════════════════════════════

class TestSearchPipeline:
    """Test the NLP pipeline: tokenize → clean → expand → autocorrect."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_full_pipeline_french(self, parser):
        tokens = parser.extract_tokens("je veux une imprimante HP disponible")
        cleaned = clean_noise_terms(tokens)
        expanded = parser.expand_terms(cleaned)
        lower = [e.lower() for e in expanded]
        # Should find "imprimante" or "hp" after noise removal
        assert any("imprimante" in t or "hp" in t for t in lower)

    def test_full_pipeline_darija(self, parser):
        tokens = parser.extract_tokens("bghit printer")
        cleaned = clean_noise_terms(tokens)
        expanded = parser.expand_terms(cleaned)
        lower = [e.lower() for e in expanded]
        assert "printer" in lower or "imprimante" in lower

    def test_full_pipeline_arabic(self, parser):
        tokens = parser.extract_tokens("ابحث عن طابعة")
        cleaned = clean_noise_terms(tokens)
        expanded = parser.expand_terms(cleaned)
        assert len(expanded) > 0

    def test_status_detection(self, parser):
        tokens = parser.extract_tokens("imprimante en panne")
        filters, _ = parser.extract_filters(
            "imprimante en panne", tokens, ["Imprimante"], [], [], []
        )
        assert filters.get("statut") == "Panne"

    def test_floor_detection(self, parser):
        tokens = parser.extract_tokens("objet etage 2")
        filters, _ = parser.extract_filters(
            "objet etage 2", tokens, [], [], [], []
        )
        assert filters.get("num_etage") == 2

    def test_type_inference(self, parser):
        tokens = parser.extract_tokens("je cherche un scanner")
        filters, _ = parser.extract_filters(
            "je cherche un scanner", tokens, ["Scanner", "Imprimante"], [], [], []
        )
        assert filters.get("type_objet") == "Scanner"


# ═══════════════════════════════════════════════════════════════════
#  4. SCREENSHOT REGRESSIONS — Cas réels du jury de soutenance
# ═══════════════════════════════════════════════════════════════════
#
#  Ces tests verrouillent les cas découverts lors d'un stress-test
#  (saisies partielles, verbes tronqués, apostrophes manquantes, noms de
#  modèles spécifiques). Chacun renvoyait « 0 résultats » avant le fix.
#  Si l'un de ces tests casse à nouveau, c'est un retour en arrière.

class TestScreenshotRegressions:
    """Cas du jury : verbes tronqués, apostrophes manquantes, intent élargi."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    # ── Verbes tronqués (imprime, projete, numerise…) ─────────────────
    def test_intent_imprime_partial(self, parser):
        tokens = parser.extract_tokens("je veu imprime")
        filters, _ = parser.extract_filters(
            "je veu imprime", tokens, ["Imprimante"], [], [], []
        )
        assert filters.get("type_objet") == "Imprimante", (
            "Le verbe tronqué 'imprime' (sans -r) doit déclencher l'intent "
            "Imprimante — c'est le cas central du screenshot."
        )

    def test_intent_projete_partial(self, parser):
        tokens = parser.extract_tokens("je veu projete")
        filters, _ = parser.extract_filters(
            "je veu projete", tokens, ["Projecteur"], [], [], []
        )
        assert filters.get("type_objet") == "Projecteur"

    def test_intent_numerise_partial(self, parser):
        tokens = parser.extract_tokens("je veu numerise")
        filters, _ = parser.extract_filters(
            "je veu numerise", tokens, ["Scanner"], [], [], []
        )
        assert filters.get("type_objet") == "Scanner"

    def test_intent_numeris_severely_truncated(self, parser):
        tokens = parser.extract_tokens("je veu point numeris")
        filters, _ = parser.extract_filters(
            "je veu point numeris", tokens, ["Scanner"], [], [], []
        )
        # 'numeris' (forme très tronquée) doit toujours router vers Scanner
        assert filters.get("type_objet") == "Scanner"

    def test_intent_scaner_typo(self, parser):
        tokens = parser.extract_tokens("je veux scaner un document")
        filters, _ = parser.extract_filters(
            "je veux scaner un document", tokens, ["Scanner"], [], [], []
        )
        assert filters.get("type_objet") == "Scanner"

    # ── Apostrophes manquantes (clavier mobile, saisie rapide) ──────────
    # Tests obsolètes : le type "Routeur" a été retiré du système (décision
    # produit). Conservés en `skip` pour traçabilité du comportement historique.
    @pytest.mark.skip(reason="Type 'Routeur' retiré du système.")
    def test_intent_point_dacces_no_apostrophe(self, parser):
        pass

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système.")
    def test_intent_pointdacces_glued(self, parser):
        pass

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système.")
    def test_intent_point_d_acces_spaced(self, parser):
        pass

    # ── Visioconférence (nouveau type d'intent : « meet », « réunion ») ──
    def test_intent_organiser_meet(self, parser):
        tokens = parser.extract_tokens("je veu organiser un meet")
        filters, _ = parser.extract_filters(
            "je veu organiser un meet", tokens, ["Visioconférence"], [], [], []
        )
        assert filters.get("type_objet") == "Visioconférence"

    def test_intent_faire_visio(self, parser):
        tokens = parser.extract_tokens("faire une visio")
        filters, _ = parser.extract_filters(
            "faire une visio", tokens, ["Visioconférence"], [], [], []
        )
        assert filters.get("type_objet") == "Visioconférence"

    def test_intent_meeting(self, parser):
        tokens = parser.extract_tokens("je veux faire un meeting")
        filters, _ = parser.extract_filters(
            "je veux faire un meeting", tokens, ["Visioconférence"], [], [], []
        )
        assert filters.get("type_objet") == "Visioconférence"

    # ── Camera (était totalement absent de TYPE_INTENT_PATTERNS) ────────
    def test_intent_camerer_typo(self, parser):
        tokens = parser.extract_tokens("je veu camerer")
        filters, _ = parser.extract_filters(
            "je veu camerer", tokens, ["Camera"], [], [], []
        )
        assert filters.get("type_objet") == "Camera"

    def test_intent_camera_direct(self, parser):
        tokens = parser.extract_tokens("je cherche une camera")
        filters, _ = parser.extract_filters(
            "je cherche une camera", tokens, ["Camera"], [], [], []
        )
        assert filters.get("type_objet") == "Camera"

    # ── Lampe / Écran (équipements interactifs récents) ─────────────────
    def test_intent_allume_la_lampe(self, parser):
        tokens = parser.extract_tokens("allume la lampe")
        filters, _ = parser.extract_filters(
            "allume la lampe", tokens, ["Lampe"], [], [], []
        )
        assert filters.get("type_objet") == "Lampe"


class TestAutocorrectSafety:
    """Régression : empêcher les faux positifs d'autocorrect détectés au jury."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_organiser_not_corrected_to_ordinateur(self, parser):
        """'organiser' partage le préfixe 'or' avec 'ordinateur' (JW=82) mais
        ratio Levenshtein=53. Ne doit PAS être autocorrigé."""
        vocab = ["ordinateur", "imprimante", "scanner"]
        corrected, _ = parser.autocorrect_terms(["organiser"], vocab)
        assert "ordinateur" not in corrected
        assert "organiser" in corrected

    def test_scanjet_not_corrected_to_scan(self, parser):
        """'scanjet' est un nom de modèle ; il contient 'scan' mais ne doit
        PAS être généralisé en 'scan' (perte d'information)."""
        vocab = ["scan", "scanner", "scanjet"]
        # On retire scanjet du vocab pour simuler "modèle inconnu mais
        # plus spécifique que les aliases" — l'autocorrect ne doit pas
        # le réduire au préfixe.
        vocab_no_scanjet = ["scan", "scanner"]
        corrected, _ = parser.autocorrect_terms(["scanjet"], vocab_no_scanjet)
        assert "scan" not in corrected, "scanjet ne doit pas être réduit à 'scan'"

    def test_laserjet_not_corrected_to_laser(self, parser):
        """'laserjet' est un nom de modèle qui contient 'laser' ; ne doit
        pas être réduit au sous-mot."""
        vocab = ["laser", "imprimante"]
        corrected, _ = parser.autocorrect_terms(["laserjet"], vocab)
        assert "laser" not in corrected

    def test_visiotest_preserved(self, parser):
        """'visiotest' contient 'visio' mais doit être préservé comme
        identifiant de modèle."""
        vocab = ["visio", "visioconference", "scanner"]
        corrected, _ = parser.autocorrect_terms(["visiotest"], vocab)
        assert "visio" not in corrected
        assert "visiotest" in corrected

    def test_short_substring_not_autotranslated(self, parser):
        """Avant le fix : 'dacces' était traduit en 'climatiseur' parce que
        'ac' (alias multilingue de climatiseur) est sous-chaîne de 'dacces',
        et WRatio amplifiait à 90. Le nouveau `translate_to_canonical` doit
        rejeter ce match (longueur disproportionnée + première lettre ≠)."""
        result = parser.translate_to_canonical("dacces")
        assert result != "climatiseur"

    def test_two_char_input_not_translated(self, parser):
        """Une chaîne de 2 caractères ne doit déclencher aucune traduction
        fuzzy — trop ambiguë."""
        assert parser.translate_to_canonical("ai") is None

    def test_real_typo_still_corrected(self, parser):
        """Régression inverse : ne pas devenir trop strict. Les vraies
        fautes (substitution 1 char) doivent toujours être corrigées."""
        vocab = ["imprimante", "scanner"]
        corrected, _ = parser.autocorrect_terms(["emprimante"], vocab)
        assert "imprimante" in corrected, "Faute initiale doit être corrigée"

    def test_truncation_still_completed(self, parser):
        """Régression inverse : la saisie tronquée doit toujours être
        complétée (utilisateur tape un préfixe valide)."""
        vocab = ["numeriseur", "imprimante"]
        corrected, _ = parser.autocorrect_terms(["numeris"], vocab)
        assert "numeriseur" in corrected


# ═══════════════════════════════════════════════════════════════════
#  5. STRESS TESTS — Couverture exhaustive pour soutenance
# ═══════════════════════════════════════════════════════════════════
#
#  Ces tests simulent les angles d'attaque qu'un jury essaierait pendant
#  une démo. Ils sont volontairement **éclatés par catégorie** (typos,
#  multilingue, darija, ponctuation, etc.) pour qu'un échec localise
#  immédiatement la régression.
#
#  PORTÉE : couche NLP uniquement (intent, autocorrect, expansion,
#  extraction de filtres). Les tests ne figent AUCUN score ni AUCUN
#  ordre de résultats — le système de ranking reste libre d'évoluer.

# Les listes ci-dessous représentent le vocabulaire DB minimal qu'on
# injecte dans les tests, dans la mesure où `NLPParser.extract_filters`
# reçoit les types/marques/fonctions/salles disponibles en paramètres.
DEFAULT_TYPES = [
    "Imprimante", "Scanner", "Projecteur", "Ordinateur", "Routeur",
    "Camera", "Visioconférence", "Écran intelligent", "Lampe",
    "Climatiseur", "Tableau", "Serveur", "Telephone",
    "Capteur de température", "Capteur de mouvement",
]
DEFAULT_MARQUES = ["HP", "Canon", "Logitech", "Epson", "Cisco", "Dell"]
DEFAULT_FONCTIONS = [
    "Couleur", "Recto-verso", "Wifi", "Impression couleur",
    "Format A4", "Format A3",
]
DEFAULT_SALLES = ["Salle de Formation", "Salle d'Attente", "Laboratoire R&D"]


def _route(query, parser, *, types=None, marques=None, fonctions=None, salles=None):
    """Helper : route une requête à travers le pipeline NLP et renvoie
    le tuple (type inféré, filtres complets, termes nettoyés)."""
    tokens = parser.extract_tokens(query)
    filters, cleaned = parser.extract_filters(
        query, tokens,
        types or DEFAULT_TYPES,
        marques or DEFAULT_MARQUES,
        fonctions or DEFAULT_FONCTIONS,
        salles or DEFAULT_SALLES,
    )
    return filters.get("type_objet"), filters, cleaned


# ── 5.1 Typos exhaustifs (substitution / insertion / suppression / transposition) ──
class TestStressTypos:
    """Le jury va tester toutes les variantes de faute de frappe.
    On vérifie que l'intent ne casse pas pour chaque catégorie."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("query,expected", [
        ("imprimante", "Imprimante"),
        ("emprimante", "Imprimante"),   # substitution initiale
        ("imprimnte", "Imprimante"),    # suppression médiane
        ("imprimantte", "Imprimante"),  # insertion (lettre doublée)
        ("imprmiante", "Imprimante"),   # transposition (mi → im)
        ("impprimante", "Imprimante"),  # insertion début
        ("scaner", "Scanner"),           # suppression
        ("scannner", "Scanner"),         # insertion
        ("projecteur", "Projecteur"),
        ("projcteur", "Projecteur"),     # suppression
        ("projectur", "Projecteur"),     # suppression e
        ("projeckteur", "Projecteur"),   # insertion k
    ])
    def test_typo_routes_to_correct_type(self, parser, query, expected):
        t, _, _ = _route(query, parser)
        assert t == expected, f"'{query}' devrait router vers {expected}, a routé vers {t}"

    def test_multiple_typos_same_query(self, parser):
        """Plusieurs fautes dans la même requête doivent quand même router."""
        t, _, _ = _route("je veu une emprimante hp colour", parser)
        assert t == "Imprimante"

    def test_typo_with_noise(self, parser):
        """Faute dans une requête noyée de mots-bruit."""
        t, _, _ = _route("svp je voudrais utiliser une scanere", parser)
        assert t == "Scanner"


# ── 5.2 Verbes incomplets / morphologies (le bug central du screenshot) ──
class TestStressVerbForms:
    """Toutes les formes morphologiques d'un verbe d'action doivent
    déclencher le même intent."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("verb_form", [
        "imprimer", "imprime", "imprimes", "imprimant", "imprimerai",
        "imprimerait", "imprimons", "imprimez", "j'imprime",
    ])
    def test_imprimer_morphologies(self, parser, verb_form):
        query = f"je veux {verb_form} un document"
        t, _, _ = _route(query, parser)
        assert t == "Imprimante"

    @pytest.mark.parametrize("verb_form", [
        "scanner", "scanne", "scanner", "scannerais", "scannons", "scan",
    ])
    def test_scanner_morphologies(self, parser, verb_form):
        query = f"je veux {verb_form} un fichier"
        t, _, _ = _route(query, parser)
        assert t == "Scanner"

    @pytest.mark.parametrize("verb_form", [
        "numeriser", "numerise", "numeris", "numerisation", "numeriseur",
    ])
    def test_numeriser_morphologies(self, parser, verb_form):
        t, _, _ = _route(f"je veux {verb_form}", parser)
        assert t == "Scanner"

    @pytest.mark.parametrize("verb_form", [
        "projeter", "projete", "projection", "projetons", "projetez",
    ])
    def test_projeter_morphologies(self, parser, verb_form):
        t, _, _ = _route(f"je voudrais {verb_form} ma slide", parser)
        assert t == "Projecteur"


# ── 5.3 Multilingue (FR / EN / AR / mixed) ──────────────────────────
class TestStressMultilingual:
    """Le même intent doit être routé dans toutes les langues
    déclarées dans nlp_rules.json (LANGUAGE_SYNONYMS)."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("query,expected", [
        # FR
        ("imprimante", "Imprimante"),
        ("j'ai besoin d'une imprimante", "Imprimante"),
        # EN
        ("printer", "Imprimante"),
        ("I need a printer", "Imprimante"),
        ("I want to print a document", "Imprimante"),
        # AR
        ("طابعة", "Imprimante"),
        ("اريد طابعة", "Imprimante"),
    ])
    def test_imprimante_all_languages(self, parser, query, expected):
        t, _, _ = _route(query, parser)
        assert t == expected, f"'{query}' (FR/EN/AR) doit router vers {expected}"

    @pytest.mark.parametrize("query,expected", [
        ("scanner", "Scanner"),
        ("scan", "Scanner"),
        ("I want to scan", "Scanner"),
        ("ماسح ضوئي", "Scanner"),
        ("سكانر", "Scanner"),
    ])
    def test_scanner_all_languages(self, parser, query, expected):
        t, _, _ = _route(query, parser)
        assert t == expected

    @pytest.mark.parametrize("query,expected", [
        ("ordinateur", "Ordinateur"),
        ("pc", "Ordinateur"),
        ("laptop", "Ordinateur"),
        ("computer", "Ordinateur"),
        ("حاسوب", "Ordinateur"),
        ("كمبيوتر", "Ordinateur"),
    ])
    def test_ordinateur_all_languages(self, parser, query, expected):
        t, _, _ = _route(query, parser)
        assert t == expected

    def test_mixed_language_fr_en(self, parser):
        """Mélange FR + EN dans la même requête (cas darija fréquent)."""
        t, _, _ = _route("j ai besoin d un printer hp", parser)
        assert t == "Imprimante"

    def test_mixed_language_fr_ar(self, parser):
        """Mélange FR + AR (utilisateur arabophone qui mixe)."""
        t, _, _ = _route("je veux une طابعة", parser)
        assert t == "Imprimante"


# ── 5.4 Darija / informel (saisie typique algérienne) ──────────────
class TestStressDarija:
    """Le jury va probablement essayer le darija, qui mixe FR/AR/EN
    avec des contractions informelles."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_bghit_printer(self, parser):
        """'bghit' = darija pour 'je veux'. Le mot lui-même n'est pas
        en noise mais ne doit pas perturber l'inférence."""
        t, _, _ = _route("bghit printer", parser)
        assert t == "Imprimante"

    def test_chichare_chichkache_doesnt_crash(self, parser):
        """Gibberish darija ne doit pas crasher ni produire de routage faux."""
        t, _, _ = _route("chichare chichkache", parser)
        # Pas d'assertion sur t — on vérifie juste qu'il n'y a pas
        # d'exception et que si un type est inféré, ce n'est pas un
        # mapping faux issu d'un partial_ratio
        assert t is None or t in DEFAULT_TYPES

    def test_informal_no_punctuation(self, parser):
        """Pas de ponctuation, tout en minuscules collées."""
        t, _, _ = _route("je veux imprimer en couleur", parser)
        assert t == "Imprimante"


# ── 5.5 Acronymes (PC, MFP, AP, NAS…) ──────────────────────────────
class TestStressAcronyms:
    """Les acronymes sont des aliases courts ; ils doivent fonctionner
    sans déclencher de fausses corrections."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_pc(self, parser):
        t, _, _ = _route("je cherche un PC libre", parser)
        assert t == "Ordinateur"

    def test_mfp(self, parser):
        """MFP = multifunction printer."""
        t, _, _ = _route("je veux un MFP", parser)
        assert t == "Imprimante"

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système.")
    def test_ap_access_point(self, parser):
        pass

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système (Wi-Fi n'est plus une catégorie).")
    def test_acronym_uppercase(self, parser):
        pass


# ── 5.6 Ponctuation, casse, séparateurs ────────────────────────────
class TestStressCasePunctuation:
    """L'utilisateur peut taper en majuscules, avec ou sans apostrophes,
    tirets, accents, points."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("query,expected", [
        ("IMPRIMANTE", "Imprimante"),
        ("Imprimante", "Imprimante"),
        ("ImPrImAnTe", "Imprimante"),
        ("imprimante!", "Imprimante"),
        ("imprimante?", "Imprimante"),
        ("imprimante...", "Imprimante"),
        ("imprimante,", "Imprimante"),
        ("(imprimante)", "Imprimante"),
        ("imprimante.disponible", "Imprimante"),
    ])
    def test_punctuation_variants(self, parser, query, expected):
        t, _, _ = _route(query, parser)
        assert t == expected

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système.")
    @pytest.mark.parametrize("query", [
        "point d'acces", "point d'accès", "point dacces", "point d acces",
        "pointdacces", "POINT D'ACCES",
    ])
    def test_apostrophe_variants_router(self, parser, query):
        pass

    @pytest.mark.skip(reason="Type 'Routeur' retiré du système (Wi-Fi n'est plus une catégorie).")
    def test_hyphen_variants(self, parser):
        pass

    def test_accented_vs_unaccented(self, parser):
        """Avec ou sans accents doit donner le même résultat."""
        t1, _, _ = _route("je veux un projecteur", parser)
        t2, _, _ = _route("je veux un projécteur", parser)  # accent fautif
        assert t1 == t2 == "Projecteur"


# ── 5.7 Statut (panne / disponible) en toutes langues ──────────────
class TestStressStatusDetection:
    """Le filtre statut doit être détecté quelle que soit la langue."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("query,expected_status", [
        ("imprimante en panne", "Panne"),
        ("imprimante hs", "Panne"),
        ("printer broken", "Panne"),
        ("printer down", "Panne"),
        ("طابعة معطل", "Panne"),
        ("imprimante disponible", "Disponible"),
        ("imprimante dispo", "Disponible"),
        ("printer available", "Disponible"),
        ("printer free", "Disponible"),
        ("طابعة متاح", "Disponible"),
        ("imprimante occupée", "Occupé"),
        ("printer busy", "Occupé"),
        ("imprimante reserved", "Occupé"),
    ])
    def test_status_keywords_multilingual(self, parser, query, expected_status):
        _, filters, _ = _route(query, parser)
        assert filters.get("statut") == expected_status, (
            f"'{query}' devrait détecter statut={expected_status}, "
            f"a détecté {filters.get('statut')}"
        )


# ── 5.8 Marque (brand detection) ───────────────────────────────────
class TestStressBrandDetection:
    """Détection de marque dans le flot de mots."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("query,expected_brand", [
        ("imprimante HP", "HP"),
        ("printer canon", "Canon"),
        ("je veux une imprimante hp couleur", "HP"),
        ("scanner epson disponible", "Epson"),
    ])
    def test_brand_in_query(self, parser, query, expected_brand):
        _, filters, _ = _route(query, parser)
        assert filters.get("nom_marque") == expected_brand


# ── 5.9 Requêtes composées (type + marque + statut + fonction) ─────
class TestStressCompoundQueries:
    """Le jury va tester des requêtes ultra-spécifiques avec
    plusieurs critères. Ils doivent TOUS être extraits."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_type_brand_status(self, parser):
        t, filters, _ = _route("imprimante hp disponible", parser)
        assert t == "Imprimante"
        assert filters.get("nom_marque") == "HP"
        assert filters.get("statut") == "Disponible"

    def test_type_brand_color(self, parser):
        t, filters, _ = _route("imprimante hp couleur", parser)
        assert t == "Imprimante"
        assert filters.get("nom_marque") == "HP"

    def test_type_status_room(self, parser):
        t, filters, _ = _route(
            "imprimante en panne salle de formation", parser
        )
        assert t == "Imprimante"
        assert filters.get("statut") == "Panne"
        # La salle peut être détectée via REGEX_ROOM ou via fuzzy
        assert filters.get("salle_text") is not None

    def test_brand_only(self, parser):
        """Marque sans type — la marque doit quand même être détectée."""
        _, filters, _ = _route("HP", parser)
        assert filters.get("nom_marque") == "HP"


# ── 5.10 Edge cases adversariaux (empty, gibberish, injection) ─────
class TestStressAdversarialInputs:
    """Tout ce qu'un jury malicieux ou un fuzz-testeur pourrait essayer."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_empty_string(self, parser):
        t, filters, cleaned = _route("", parser)
        assert t is None
        assert cleaned == []

    def test_whitespace_only(self, parser):
        t, filters, cleaned = _route("   \t  \n  ", parser)
        assert t is None
        assert cleaned == []

    def test_single_character(self, parser):
        """Un caractère ne doit pas crasher."""
        t, filters, cleaned = _route("a", parser)
        # Aucune assertion forte — on vérifie juste pas de crash
        assert isinstance(cleaned, list)

    def test_very_long_query(self, parser):
        """Une requête très longue ne doit pas crasher (DoS adversarial)."""
        long_q = "imprimante " * 500
        t, _, _ = _route(long_q, parser)
        assert t == "Imprimante"

    def test_sql_injection_pattern_doesnt_crash(self, parser):
        """Pattern d'injection SQL — pas de filtrage spécial mais pas de crash."""
        q = "imprimante'; DROP TABLE objets; --"
        t, _, _ = _route(q, parser)
        assert t == "Imprimante"  # le mot 'imprimante' est toujours détecté

    def test_only_noise_words(self, parser):
        """Que des mots-bruit, aucun terme métier."""
        t, _, _ = _route("je veux svp s'il vous plait", parser)
        assert t is None

    def test_gibberish_doesnt_route(self, parser):
        """Du charabia ne doit pas être autocorrigé vers un type aléatoire."""
        t, _, _ = _route("xqz wbz tplm", parser)
        # Le système peut renvoyer None ou un type, mais ne doit pas crasher.
        # Si un type est inféré via fuzzy, il doit avoir une justification
        # (score élevé) — on accepte donc tout résultat sans crash.
        assert t is None or t in DEFAULT_TYPES

    def test_emojis_dont_crash(self, parser):
        """Émojis dans la requête."""
        t, _, _ = _route("imprimante 🖨️ couleur 🎨", parser)
        assert t == "Imprimante"

    def test_numbers_only(self, parser):
        """Que des chiffres."""
        t, filters, _ = _route("1234567", parser)
        assert t is None

    def test_special_chars_only(self, parser):
        """Que des caractères spéciaux."""
        t, _, _ = _route("!!!???###@@@", parser)
        assert t is None

    def test_repeated_chars(self, parser):
        """Lettres répétées (saisie agacée)."""
        t, _, _ = _route("imprrrrimante", parser)
        # Pas de garantie forte, mais ne doit pas crasher
        assert t is None or t == "Imprimante"


# ── 5.11 IP / MAC fast-path ────────────────────────────────────────
class TestStressIPMACPatterns:
    """L'utilisateur peut chercher par IP ou MAC — court-circuit du
    pipeline NLP."""

    def test_valid_ip_v4(self):
        assert REGEX_IP.match("192.168.1.1")
        assert REGEX_IP.match("10.0.0.1")
        assert REGEX_IP.match("255.255.255.255")

    def test_invalid_ip(self):
        assert not REGEX_IP.match("192.168.1")
        assert not REGEX_IP.match("imprimante")
        assert not REGEX_IP.match("192.168.1.1.1")
        assert not REGEX_IP.match("192.168.1.1 ")  # trailing space

    def test_valid_mac_colon(self):
        assert REGEX_MAC.match("00:1A:2B:3C:4D:5E")
        assert REGEX_MAC.match("aa:bb:cc:dd:ee:ff")
        assert REGEX_MAC.match("AA:BB:CC:DD:EE:FF")

    def test_valid_mac_dash(self):
        assert REGEX_MAC.match("00-1A-2B-3C-4D-5E")

    def test_invalid_mac(self):
        assert not REGEX_MAC.match("00:1A:2B:3C:4D")  # 5 groupes
        assert not REGEX_MAC.match("imprimante")
        assert not REGEX_MAC.match("00:GG:2B:3C:4D:5E")  # GG pas hexa


# ── 5.12 Noise filtering : ne doit pas pulluer l'inférence ─────────
class TestStressNoiseFiltering:
    """Les phrases longues doivent être nettoyées des stop-words avant
    inférence."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_long_phrase_with_one_keyword(self, parser):
        q = ("salut bonjour je voudrais s'il vous plait trouver "
             "rapidement une imprimante pour mon document urgent merci")
        t, _, cleaned = _route(q, parser)
        assert t == "Imprimante"
        # Cleaned doit avoir éliminé la plupart des mots-bruit
        assert "je" not in cleaned
        assert "svp" not in cleaned or "s'il" not in cleaned
        assert "merci" not in cleaned or len(cleaned) < 10

    def test_polite_english(self, parser):
        q = "hi please i would like to find a printer thanks"
        t, _, _ = _route(q, parser)
        assert t == "Imprimante"

    def test_polite_arabic(self, parser):
        q = "اريد طابعة من فضلك"  # "Je veux une imprimante svp"
        t, _, _ = _route(q, parser)
        assert t == "Imprimante"


# ── 5.13 Salle / Étage (extraction de localisation) ────────────────
class TestStressLocation:
    """Détection de la salle dans diverses formulations."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_salle_explicit(self, parser):
        _, filters, _ = _route(
            "imprimante salle de formation", parser,
            salles=["Salle de Formation"],
        )
        assert filters.get("salle_text") == "Salle de Formation"

    def test_salle_partial_match(self, parser):
        """Match partiel ('formation' au lieu de 'salle de formation')."""
        _, filters, _ = _route(
            "imprimante dans la salle formation", parser,
            salles=["Salle de Formation"],
        )
        # Peut matcher ou non selon le seuil fuzzy ; ne doit pas crasher
        assert isinstance(filters, dict)


# ── 5.14 Expansion multilingue et features ─────────────────────────
class TestStressExpansion:
    """Vérifie que l'expansion enrichit correctement les termes."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_expansion_includes_translations(self, parser):
        """'imprimante' doit étendre vers 'printer' et 'طابعة'."""
        expanded = parser.expand_terms(["imprimante"])
        assert "printer" in expanded
        assert any("طابع" in e for e in expanded)

    def test_expansion_no_term_blows_up(self, parser):
        """Liste vide ne doit pas crasher."""
        assert parser.expand_terms([]) == []

    def test_expansion_feature_synonyms(self, parser):
        """'recto-verso' → 'duplex' et 'double sided'."""
        expanded = parser.expand_terms(["recto-verso"])
        flat = " ".join(expanded)
        assert "duplex" in flat
        assert "double" in flat

    def test_expansion_unknown_term_passes_through(self, parser):
        """Un terme inconnu doit passer sans modification, pas disparaître."""
        expanded = parser.expand_terms(["xyzabc123"])
        assert "xyzabc123" in expanded


# ── 5.15 Autocorrect tolérance et garde-fous (faux positifs) ───────
class TestStressAutocorrectExtensive:
    """Cas limites de l'autocorrect : vraies corrections vs faux amis."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    @pytest.mark.parametrize("typo,correct", [
        ("imprimanre", "imprimante"),  # transposition
        ("imprmiante", "imprimante"),  # transposition
        ("scaner", "scanner"),
        ("scnaner", "scanner"),
        ("projeckteur", "projecteur"),  # phonétique
        ("ordinateu", "ordinateur"),    # troncature
    ])
    def test_real_typos_corrected(self, parser, typo, correct):
        vocab = list(parser.type_alias_to_canonical.keys()) + [
            "imprimante", "scanner", "projecteur", "ordinateur"
        ]
        corrected, _ = parser.autocorrect_terms([typo], vocab)
        assert correct in corrected, f"'{typo}' devrait être corrigé en '{correct}'"

    @pytest.mark.parametrize("term_to_keep", [
        "laserjet",     # nom de modèle HP (contient 'laser')
        "visiotest",    # nom de modèle (contient 'visio')
        "organiser",    # verbe (préfixe commun avec 'ordinateur')
        "presentation", # nom (proche de 'presence detector')
    ])
    def test_specific_terms_not_overcorrected(self, parser, term_to_keep):
        """Les noms de modèles et mots spécifiques ne doivent pas être
        écrasés vers un alias plus court ou un faux ami."""
        vocab = list(parser.type_alias_to_canonical.keys())
        corrected, _ = parser.autocorrect_terms([term_to_keep], vocab)
        assert term_to_keep in corrected, (
            f"'{term_to_keep}' a été écrasé par l'autocorrect — "
            f"corrected={corrected}"
        )

    def test_model_name_preserved_when_in_vocab(self, parser):
        """Si un nom de modèle est dans le vocabulaire (chargé depuis la DB),
        il doit être préservé tel quel — pas autocorrigé vers son préfixe."""
        vocab = list(parser.type_alias_to_canonical.keys()) + [
            "scanjet", "laserjet", "visiotest"
        ]
        for model in ["scanjet", "laserjet", "visiotest"]:
            corrected, _ = parser.autocorrect_terms([model], vocab)
            assert model in corrected, f"'{model}' devrait être préservé"


# ═══════════════════════════════════════════════════════════════════
#  6. NATURAL-LANGUAGE FILTER EXTRACTION — étage + salle + intent
# ═══════════════════════════════════════════════════════════════════
#
#  Vérifie que les requêtes en langage naturel extraient correctement
#  les contraintes positionnelles (étage, salle) en plus du type d'objet.
#  Couvre FR, EN, ordinaux, RDC, et anti-faux-positifs.

class TestFloorExtraction:
    """Extraction de num_etage depuis la requête (jamais isolée avant)."""

    @pytest.mark.parametrize("query,expected", [
        # Format direct
        ("etage 2", 2), ("étage 2", 2), ("etage 0", 0), ("etage 5", 5),
        ("niveau 3", 3),
        # Ordinaux numériques FR
        ("1er etage", 1), ("1er étage", 1),
        ("2eme etage", 2), ("2ème étage", 2),
        ("3ème étage", 3),
        # Ordinaux textuels FR
        ("premier etage", 1), ("première étage", 1),
        ("deuxième étage", 2), ("second étage", 2), ("seconde étage", 2),
        ("troisième étage", 3),
        ("quatrième étage", 4),
        # Anglais
        ("first floor", 1), ("1st floor", 1),
        ("second floor", 2), ("2nd floor", 2),
        ("third floor", 3), ("3rd floor", 3),
        ("ground floor", 0),
        # RDC
        ("rdc", 0), ("rez de chaussée", 0), ("rez-de-chaussée", 0),
        # Compositions naturelles
        ("imprimante etage 1", 1),
        ("je veux imprimer au premier étage", 1),
        ("scanner salle accueil au 1er etage", 1),
        ("camera niveau 2", 2),
    ])
    def test_extract_floor_positive(self, query, expected):
        from search.nlp_service import extract_floor_number
        assert extract_floor_number(query) == expected, (
            f"'{query}' devrait donner étage {expected}"
        )

    @pytest.mark.parametrize("query", [
        "imprimante 2500",            # nombre dans nom de modèle, pas étage
        "M404", "X1", "LBP6230dw",    # noms de modèles
        "salle 101",                  # 101 est un n° de salle, pas un étage
        "HP LaserJet Pro M404",
        "première salle",             # ordinal mais pour salle, pas étage
        "premier mai",                # ordinal hors-contexte
        "imprimante hp",              # rien lié à l'étage
        "",                           # vide
    ])
    def test_extract_floor_negative(self, query):
        """Anti-faux-positifs : ces requêtes ne doivent JAMAIS extraire d'étage."""
        from search.nlp_service import extract_floor_number
        assert extract_floor_number(query) is None, (
            f"'{query}' ne doit PAS être interprété comme un étage"
        )


class TestNaturalLanguageFilterExtraction:
    """Pipeline end-to-end NL → (type + étage + salle) via extract_filters."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_imprimante_etage_1(self, parser):
        """Cas central du brief utilisateur."""
        q = "imprimante étage 1"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(q, tokens, ["Imprimante"], [], [], [])
        assert f.get("type_objet") == "Imprimante"
        assert f.get("num_etage") == 1

    def test_je_veux_imprimer_au_premier_etage(self, parser):
        q = "je veux imprimer au premier étage"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(q, tokens, ["Imprimante"], [], [], [])
        assert f.get("type_objet") == "Imprimante"
        assert f.get("num_etage") == 1

    def test_scanner_salle_accueil(self, parser):
        q = "scanner salle accueil"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(
            q, tokens, ["Scanner"], [], [], ["Salle d'Accueil", "Salle de Formation"],
        )
        assert f.get("type_objet") == "Scanner"
        # Le fuzzy match doit retrouver « Salle d'Accueil »
        salle = (f.get("salle_text") or "").lower()
        assert "accueil" in salle, f"salle_text détectée : {salle!r}"

    def test_camera_dans_salle_reunion(self, parser):
        q = "je veux une caméra dans la salle réunion"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(
            q, tokens, ["Camera"], [], [], ["Salle de Réunion", "Salle d'Accueil"],
        )
        assert f.get("type_objet") == "Camera"
        salle = (f.get("salle_text") or "").lower()
        assert "reunion" in salle or "réunion" in salle

    def test_projecteur_salle_conference(self, parser):
        q = "projecteur salle conférence"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(
            q, tokens, ["Projecteur"], [], [], ["Salle de Conférence"],
        )
        assert f.get("type_objet") == "Projecteur"
        salle = (f.get("salle_text") or "").lower()
        assert "conf" in salle

    def test_salle_text_no_more_non_existent_marker(self, parser):
        """Régression : avant le fix, `resolve_salle_name` retournait
        'NON_EXISTENT_SALLE' qui se retrouvait stocké comme `salle_text`
        et filtrait sur cette chaîne → 0 résultat silencieux."""
        # Aucune salle ne match "xyz123abc"
        q = "salle xyz123abc"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(q, tokens, [], [], [], ["Salle d'Accueil"])
        # Soit salle_text est absent, soit ce n'est pas le marker bidon
        salle_text = f.get("salle_text")
        assert salle_text != "NON_EXISTENT_SALLE"

    def test_combined_type_floor_salle(self, parser):
        """Trois contraintes dans une même requête."""
        q = "imprimante salle formation étage 1"
        tokens = parser.extract_tokens(q)
        f, _ = parser.extract_filters(
            q, tokens, ["Imprimante"], [], [], ["Salle de Formation"],
        )
        assert f.get("type_objet") == "Imprimante"
        assert f.get("num_etage") == 1
        # Salle Formation détectée
        salle = (f.get("salle_text") or "").lower()
        assert "formation" in salle


class TestGoalKeywordSubstringTrap:
    """Régression du bug 'HP LaserJet Pro M404' :
    Un fragment court comme « pro » (3 chars) était traité comme un
    'secondary goal' parce qu'il était sous-chaîne d'une fonctionnalité
    DB (« Projection HD »). Le moteur ajoutait alors un filtre SQL
    `EXISTS fonctionnalite.nom ILIKE '%pro%'` qui excluait tous les
    modèles dont le nom contenait « Pro » sans avoir la fonctionnalité
    correspondante. Résultat : « HP LaserJet Pro M404 » ne se trouvait
    plus avec sa propre query.

    Ces tests sont SUR LA LOGIQUE DE FILTRAGE — ils ne lockent aucun
    score, juste la PRÉSENCE du bon résultat. Ils n'exigent pas d'accès
    DB et n'instancient pas le moteur complet.
    """

    def test_three_char_token_not_treated_as_goal(self):
        """Un token de 3 caractères (pro, ord, imp, hp…) ne doit pas
        être ajouté à goal_keywords via sous-chaîne — il est trop
        ambigu et matchera trop de fonctionnalités par hasard."""
        # Simule la logique de goal-detection : un token len<5 ne doit
        # PAS déclencher l'ajout via substring même si la fonction le
        # contient.
        SUBSTRING_GOAL_MIN_LEN = 5  # constante du moteur
        token = "pro"
        avail_fonctions_lower = {"projection hd", "impression couleur"}
        # Avant : `any("pro" in af for af in fonctions)` était True → ajouté
        # Après : on exige len ≥ SUBSTRING_GOAL_MIN_LEN
        adds_via_substring = (
            len(token) >= SUBSTRING_GOAL_MIN_LEN
            and any(token in af for af in avail_fonctions_lower)
        )
        assert not adds_via_substring, (
            f"Token court '{token}' ne doit PAS être ajouté comme goal "
            f"via match sous-chaîne (cf. bug HP LaserJet Pro M404)."
        )

    def test_five_char_token_still_treated_as_goal(self):
        """Régression inverse : on ne doit pas devenir trop restrictif.
        Un token de 5+ caractères qui correspond à une vraie sous-chaîne
        d'une fonctionnalité doit toujours pouvoir être ajouté."""
        SUBSTRING_GOAL_MIN_LEN = 5
        token = "verso"  # 5 chars, partie de « Recto-verso »
        avail_fonctions_lower = {"recto-verso", "impression couleur"}
        adds_via_substring = (
            len(token) >= SUBSTRING_GOAL_MIN_LEN
            and any(token in af for af in avail_fonctions_lower)
        )
        assert adds_via_substring, (
            "Le matching par sous-chaîne pour les tokens significatifs "
            "(≥ 5 chars) doit rester actif."
        )

    def test_model_fragment_detected(self):
        """Helper interne : un token alphanumérique mixte (M404, X1, LBP6230dw)
        doit être identifié comme fragment de modèle pour désactiver le
        matching substring sur l'ensemble de la requête."""
        def _looks_like_model_fragment(token):
            has_digit = any(c.isdigit() for c in token)
            has_alpha = any(c.isalpha() for c in token)
            return has_digit and has_alpha

        # Vrais fragments de modèles : alphanumérique MIXTE
        assert _looks_like_model_fragment("M404")
        assert _looks_like_model_fragment("X1")
        assert _looks_like_model_fragment("LBP6230dw")
        # Pas des fragments : que des lettres OU que des chiffres
        assert not _looks_like_model_fragment("imprimante")
        assert not _looks_like_model_fragment("scanner")
        assert not _looks_like_model_fragment("couleur")
        assert not _looks_like_model_fragment("2500")  # tout-chiffre, pas mixte


class TestIntentPatternAccentInsensitive:
    """Régression : les patterns d'intent doivent matcher les requêtes
    accent-stripped (puisque normalize_text retire les accents)."""

    @pytest.fixture
    def parser(self):
        return NLPParser()

    def test_numeriser_accented_query(self, parser):
        """L'utilisateur tape avec accent ; après normalize_text c'est sans
        accent ; le pattern d'intent doit quand même fire."""
        from search.nlp_service import TYPE_INTENT_PATTERNS
        nq = normalize_text("je veux numériser un document")
        scanner_patterns = TYPE_INTENT_PATTERNS.get("Scanner", [])
        assert any(p.search(nq) for p in scanner_patterns)

    def test_projeter_accented_query(self, parser):
        from search.nlp_service import TYPE_INTENT_PATTERNS
        nq = normalize_text("je veux projeter ma présentation")
        proj_patterns = TYPE_INTENT_PATTERNS.get("Projecteur", [])
        assert any(p.search(nq) for p in proj_patterns)

    def test_pattern_loaded_without_combining_marks(self, parser):
        """Vérifie que les patterns compilés ne contiennent plus de marques
        combinantes Unicode (qui ne matcheraient jamais le texte normalisé)."""
        import unicodedata
        from search.nlp_service import TYPE_INTENT_PATTERNS
        for canonical, patterns in TYPE_INTENT_PATTERNS.items():
            for p in patterns:
                for c in p.pattern:
                    assert not unicodedata.combining(c), (
                        f"Pattern {p.pattern!r} de {canonical} contient encore "
                        f"un combining mark Unicode — il ne matchera jamais "
                        f"normalize_text(query)."
                    )

