"""Tests V43 : plafonnement du bonus de performances récentes."""
import unittest
from scoring import calculer_score_az


BASE = {
    "forme": 5, "regularite": 5, "gains": 5,
    "jockey_score": 5, "cote": 5, "experience": 5,
}


class TestBonusPerformancesRecentesV43(unittest.TestCase):
    def test_seuls_les_cinq_resultats_les_plus_recents_sont_comptes(self):
        cinq = calculer_score_az(
            {**BASE, "performances": [1, 2, 3, 1, 2]}, "ATTELE"
        )
        dix = calculer_score_az(
            {**BASE, "performances": [1, 2, 3, 1, 2, 1, 1, 1, 1, 1]}, "ATTELE"
        )
        self.assertEqual(cinq, dix)

    def test_un_resultat_ancien_ne_change_pas_le_bonus_recent(self):
        recent = calculer_score_az(
            {**BASE, "performances": [5, 6, 4, 7, 8]}, "ATTELE"
        )
        historique = calculer_score_az(
            {**BASE, "performances": [5, 6, 4, 7, 8, 1, 1, 1]}, "ATTELE"
        )
        self.assertEqual(recent, historique)

    def test_non_numeric_and_invalid_places_are_ignored(self):
        score = calculer_score_az(
            {**BASE, "performances": [1, "2", 0, -1, float("nan"), 1]}, "ATTELE"
        )
        reference = calculer_score_az(
            {**BASE, "performances": [1]}, "ATTELE"
        )
        self.assertEqual(score, reference)


if __name__ == "__main__":
    unittest.main()
