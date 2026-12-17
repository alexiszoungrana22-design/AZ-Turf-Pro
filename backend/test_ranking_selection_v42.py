"""Tests V42 : classement AZ et ticket gratuit parfaitement cohérents."""
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from ranking import classer_chevaux
from quinte import generer_tickets_az


class TestRankingSelectionV42(unittest.TestCase):
    def test_ticket_gratuit_reprend_exactement_le_top7_du_classement(self):
        chevaux = [
            {"numero": str(i), "indice_az": score, "indice_premium": score + (i % 3)}
            for i, score in enumerate([100, 190, 140, 180, 130, 170, 120, 160, 110], 1)
        ]
        classement = classer_chevaux(chevaux)
        tickets = generer_tickets_az(classement)
        self.assertEqual(tickets["gratuit"]["quinte"], [c["numero"] for c in classement[:7]])
        self.assertEqual([c["rang"] for c in classement], list(range(1, len(classement) + 1)))

    def test_nan_inf_et_scores_mal_formes_ne_cassent_pas_le_classement(self):
        chevaux = [
            {"numero": "1", "indice_az": float("nan")},
            {"numero": "2", "indice_az": 120},
            {"numero": "3", "indice_az": float("inf")},
            {"numero": "4", "indice_az": "invalide"},
            {"numero": "5", "indice_az": 90},
        ]
        classement = classer_chevaux(chevaux)
        self.assertEqual([c["numero"] for c in classement], ["2", "5", "1", "3", "4"])
        ticket = generer_tickets_az(classement)["gratuit"]["quinte"]
        self.assertEqual(ticket, [c["numero"] for c in classement[:7]])

    def test_non_partants_exclus_meme_si_appeles_directement(self):
        chevaux = [
            {"numero": "1", "indice_az": 100},
            {"numero": "2", "indice_az": 999, "statut": "NP"},
            {"numero": "3", "indice_az": 90, "est_non_partant": True},
            {"numero": "4", "indice_az": 80},
        ]
        classement = classer_chevaux(chevaux)
        self.assertEqual([c["numero"] for c in classement], ["1", "4"])
        ticket = generer_tickets_az(chevaux)["gratuit"]["quinte"]
        self.assertEqual(ticket, ["1", "4"])

    def test_indice_az_absent_utilise_score_az_en_compatibilite(self):
        chevaux = [
            {"numero": "1", "score_az": 70},
            {"numero": "2", "score_az": 95},
            {"numero": "3", "score_az": 80},
        ]
        classement = classer_chevaux(chevaux)
        self.assertEqual([c["numero"] for c in classement], ["2", "3", "1"])


if __name__ == "__main__":
    unittest.main()
