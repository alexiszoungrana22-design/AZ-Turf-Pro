"""Tests ciblés V41 : qualité des données et cohérence des scores AZ.

Exécution depuis backend : python -m unittest test_engine_audit_v41 -v
Ces tests n'appellent ni Render, ni PMU en réseau, ni PostgreSQL.
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from pmu_source import calculer_scores_gains, transformer_participant
from scoring import calculer_score_az, _facteur_calibration


def _stub_module(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


# Dépendances externes minimales pour charger engine.py sans initialiser
# l'application complète ni toucher à la base de données.
_stub_module("ranking", classer_chevaux=lambda chevaux: sorted(
    chevaux, key=lambda c: float(c.get("indice_az", 0)), reverse=True
))
_stub_module("quinte", generer_tickets_az=lambda classement: {"gratuit": {}, "premium": {}})
_stub_module("learning", enregistrer_course=lambda data: None, lire_historique=lambda: [])
_stub_module("race_analyzer", analyser_course_premium=lambda course, chevaux: {"profil_course": {}, "signaux": {}, "chevaux": {}}, bonus_premium_cheval=lambda analyse, cheval: 0.0)
modules_pkg = types.ModuleType("modules")
modules_pkg.__path__ = []
sys.modules["modules"] = modules_pkg
_stub_module("modules.engine_complementary", construire_analyse_complementaire=lambda *a, **k: {})
intelligence_pkg = types.ModuleType("intelligence")
intelligence_pkg.__path__ = []
sys.modules["intelligence"] = intelligence_pkg
_stub_module("intelligence.history_manager", enregistrer_pronostic=lambda data: None)

spec = importlib.util.spec_from_file_location("engine_v41_test", BASE / "engine.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class TestPMUDataQuality(unittest.TestCase):
    def test_missing_gains_are_not_treated_as_zero_or_real(self):
        participants = [
            {"numPmu": 1, "gainsParticipant": {"gainsCarriere": 12000}},
            {"numPmu": 2},
        ]
        scores = calculer_scores_gains(participants)
        self.assertIn(1, scores)
        self.assertNotIn(2, scores)
        cheval = transformer_participant(participants[1], {}, {}, scores)
        self.assertEqual(cheval["gains"], 5.0)
        self.assertFalse(cheval["gains_reels"])
        self.assertEqual(cheval["gains_carriere_brute"], 0.0)  # compatibilité historique
        self.assertIsNone(cheval["gains_carriere_valeur_reelle"])
        self.assertIn("gains", cheval["criteres_donnees_manquantes"])

    def test_explicit_zero_experience_is_different_from_missing(self):
        missing = transformer_participant({"numPmu": 1}, {}, {}, {})
        novice = transformer_participant({"numPmu": 2, "nombreCourses": 0}, {}, {}, {})
        self.assertEqual(missing["experience"], 5.0)
        self.assertFalse(missing["experience_reelle"])
        self.assertEqual(novice["experience"], 0.0)
        self.assertTrue(novice["experience_reelle"])

    def test_real_jockey_rate_of_50_percent_is_not_discarded(self):
        cheval = transformer_participant(
            {"numPmu": 7, "reussiteJockey": 50}, {}, {}, {}
        )
        self.assertTrue(cheval["jockey_score_reel"])
        self.assertEqual(cheval["jockey_score"], 5.0)
        self.assertEqual(cheval["reussite_jockey"], 50.0)


class TestScoringSafety(unittest.TestCase):
    def test_calibration_is_clamped_to_documented_twenty_percent(self):
        self.assertEqual(_facteur_calibration({"forme": 9}, "forme"), 1.2)
        self.assertEqual(_facteur_calibration({"forme": -4}, "forme"), 0.8)
        self.assertEqual(_facteur_calibration({"forme": "bad"}, "forme"), 1.0)

    def test_invalid_corde_zero_does_not_receive_bonus(self):
        base = {"forme": 5, "regularite": 5, "gains": 5, "jockey_score": 5, "cote": 5, "experience": 5}
        score_zero = calculer_score_az({**base, "corde": 0}, "PLAT")
        score_one = calculer_score_az({**base, "corde": 1}, "PLAT")
        self.assertEqual(score_one - score_zero, 12.0)


class TestPremiumAndRadar(unittest.TestCase):
    def test_top_three_performance_is_not_added_twice_to_premium(self):
        cheval = {"indice_az": 100.0, "performances": [1, 2, 3], "forme": 5, "regularite": 5, "cote": 5, "cote_brute": 3}
        self.assertEqual(engine.calculer_indice_premium(cheval), 100.0)

    def test_unknown_radar_pillars_are_neutral_not_falsely_perfect(self):
        _, radar = engine.generer_badges_et_radar({"forme": 5, "gains": 5, "gains_reels": False})
        self.assertEqual(radar["distance"], 50.0)
        self.assertEqual(radar["jockey"], 50.0)
        self.assertEqual(radar["classe"], 50.0)
        self.assertEqual(radar["fraicheur"], 50.0)

    def test_radar_jockey_uses_percentage_not_double_percentage(self):
        _, radar = engine.generer_badges_et_radar({"reussite_jockey": 40, "gains_reels": False})
        self.assertEqual(radar["jockey"], 40.0)

    def test_rachats_badge_reads_actual_pmu_music_and_raw_odds(self):
        badges, _ = engine.generer_badges_et_radar({"musique_brute": "Da 2a 1a", "cote_brute": 4.5})
        self.assertIn("RACHAT", [b["code"] for b in badges])


if __name__ == "__main__":
    unittest.main()
