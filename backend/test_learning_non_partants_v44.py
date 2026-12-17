"""Régression V44 : les non-partants ne contaminent jamais l'apprentissage."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from learning_validation import _normaliser_lignes
from modules.learning_turf import calculer_calibration


class TestLearningNonPartantsV44(unittest.TestCase):
    def test_validation_excludes_non_partants_from_runner_set(self):
        row = {
            "date_course": "2026-12-01",
            "course_json": {"discipline": "TROT_ATTELE"},
            "chevaux_json": [
                {"numero": "1", "forme": 9},
                {"numero": "2", "forme": 8, "statut": "NON-PARTANT"},
                {"numero": "3", "forme": 4},
            ],
            "non_partants_json": ["3"],
            "arrivee_json": ["1", "3"],
        }
        valides, _ = _normaliser_lignes([row])
        self.assertEqual([h["numero"] for h in valides[0]["chevaux_json"]], ["1"])

    def test_learning_sample_does_not_count_non_partants(self):
        rows = []
        for race in range(30):
            horses = [
                {"numero": str(n), "forme": 8.0 if n <= 5 else 3.0,
                 "regularite": 5.0, "jockey_score": 5.0,
                 "cote": float(n), "experience": 5.0}
                for n in range(1, 8)
            ]
            horses[-1]["statut"] = "NP"
            rows.append({
                "chevaux_json": json.dumps(horses),
                "non_partants_json": json.dumps(["6"]),
                "arrivee_json": json.dumps(["1", "2", "3", "4", "5"]),
            })
        result = calculer_calibration(rows, seuil_min=30)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["echantillon_chevaux"], 150)

    def test_non_partant_flag_and_explicit_list_are_both_supported(self):
        row = {
            "date_course": "2026-12-02",
            "course_json": {"discipline": "PLAT"},
            "chevaux_json": [
                {"numero": "1", "forme": 8},
                {"numero": "2", "forme": 1, "est_non_partant": True},
                {"numero": "3", "forme": 2},
            ],
            "non_partants_json": "3",
            "arrivee_json": ["1", "3"],
        }
        valides, _ = _normaliser_lignes([row])
        self.assertEqual([h["numero"] for h in valides[0]["chevaux_json"]], ["1"])


if __name__ == "__main__":
    unittest.main()
