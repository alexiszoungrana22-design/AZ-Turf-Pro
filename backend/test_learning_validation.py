import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from learning_validation import evaluer_calibration_hors_echantillon


class TestLearningValidation(unittest.TestCase):
    def test_rejects_insufficient_history_without_activation(self):
        rows = [{"chevaux_json": [{"numero": "1", "forme": 8}], "arrivee_json": ["1"]}] * 10
        result = evaluer_calibration_hors_echantillon(rows, seuil_courses_apprentissage=30)
        self.assertEqual(result["status"], "donnees_insuffisantes")
        self.assertNotIn("facteurs_candidats", result)

    def test_invalid_split_is_rejected(self):
        with self.assertRaises(ValueError):
            evaluer_calibration_hors_echantillon([], part_apprentissage=0.2)


    def test_accepts_legacy_number_aliases_and_json_strings(self):
        rows = []
        for race in range(45):
            horses = []
            arrival = []
            for n in range(1, 13):
                horses.append({"numPmu": n, "forme": 9.0 if n <= 5 else 3.0,
                               "regularite": 5.0, "jockey_score": 5.0,
                               "cote": float(n), "experience": 5.0})
                if n <= 5:
                    arrival.append({"number": n})
            rows.append({"course_json": '{"discipline":"TROT_ATTELE"}',
                         "chevaux_json": __import__("json").dumps(horses),
                         "arrivee_json": __import__("json").dumps(arrival)})
        result = evaluer_calibration_hors_echantillon(rows)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["courses_valides"], 45)
        self.assertEqual(result["courses_rejetees"], 0)

    def test_reports_rejected_rows_and_deduplicates_same_course(self):
        base = {"course_json": {"discipline": "TROT_ATTELE", "date": "2026-01-01",
                                "reunion": "R1", "course_numero": "C1"},
                "date_course": "2026-01-01", "reunion": "R1", "course_numero": "C1",
                "chevaux_json": [{"numero": str(n), "forme": 5, "regularite": 5,
                                  "jockey_score": 5, "cote": 5, "experience": 5}
                                 for n in range(1, 8)],
                "arrivee_json": ["1", "2", "3", "4", "5"]}
        rows = []
        for i in range(45):
            row = dict(base)
            row["course_key"] = f"key-{i}"
            row["date_course"] = f"2026-01-{(i % 28) + 1:02d}"
            row["course_json"] = dict(base["course_json"], date=row["date_course"], course_numero=f"C{i+1}")
            row["course_numero"] = f"C{i+1}"
            rows.append(row)
        duplicate = dict(rows[0], course_key="duplicate-key")
        rows.append(duplicate)
        rows.append({"chevaux_json": [], "arrivee_json": [], "date_course": "2026-01-01"})
        result = evaluer_calibration_hors_echantillon(rows)
        self.assertEqual(result["courses_valides"], 45)
        self.assertEqual(result["doublons_ignores"], 1)
        self.assertEqual(result["courses_rejetees"], 2)


    def test_reference_uses_the_real_archived_selections(self):
        rows = []
        for race in range(45):
            horses = [{"numero": str(n), "forme": 9.0 if n <= 5 else 3.0,
                       "regularite": 5.0, "jockey_score": 5.0,
                       "cote": float(n), "experience": 5.0,
                       "indice_az": float(20 - n), "indice_premium": float(20 - n)}
                      for n in range(1, 13)]
            rows.append({"course_json": {"discipline": "TROT_ATTELE"},
                         "chevaux_json": horses, "arrivee_json": ["1", "2", "3", "4", "5"],
                         "selection_az_json": ["6", "7", "8", "9", "10"],
                         "selection_premium_json": ["1", "2", "3", "4", "5", "6"]})
        result = evaluer_calibration_hors_echantillon(rows)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["reference_detail"]["az"]["taux_gagnant_dans_selection"], 0.0)
        self.assertEqual(result["reference_detail"]["premium"]["taux_gagnant_dans_selection"], 100.0)

    def test_success_is_shadow_only_and_has_comparison_metrics(self):
        rows = []
        # 45 courses, 12 runners each. The top five have systematically higher
        # form, allowing the training-only calibration to be measured on later races.
        for race in range(45):
            horses = []
            arrival = []
            for n in range(1, 13):
                placed = n <= 5
                horses.append({
                    "numero": str(n), "forme": 9.0 if placed else 3.0,
                    "regularite": 5.0, "jockey_score": 5.0,
                    "cote": float(n), "experience": 5.0, "gains": 5.0,
                })
                if placed:
                    arrival.append(str(n))
            rows.append({"course_json": {"discipline": "TROT_ATTELE"},
                         "chevaux_json": horses, "arrivee_json": arrival})
        result = evaluer_calibration_hors_echantillon(rows)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["mode"], "shadow_read_only")
        self.assertFalse(result["activation_automatique"])
        self.assertEqual(result["courses_apprentissage"], 31)
        self.assertEqual(result["courses_test_evaluees"], 14)
        self.assertIn("taux_gagnant_dans_top5", result["candidate"])
        self.assertIn("premium", result["candidate_detail"])
        self.assertIn("ATTELE", result["facteurs_candidats"]["facteurs_par_discipline"])


if __name__ == "__main__":
    unittest.main()
