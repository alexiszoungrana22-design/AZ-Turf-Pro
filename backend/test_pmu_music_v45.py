import unittest

from pmu_source import extraire_positions, calculer_forme, calculer_regularite


class TestPmuMusicV45(unittest.TestCase):
    def test_disqualification_est_conservee(self):
        self.assertEqual(extraire_positions("Da 2a 1a"), [10, 2, 1])

    def test_codes_zero_arret_chute_et_retrait(self):
        self.assertEqual(extraire_positions("0a Aa Ta Ra"), [10, 10, 10, 10])

    def test_ordre_recent_est_conserve(self):
        self.assertEqual(extraire_positions("1a2aDa3a"), [1, 2, 10, 3])

    def test_musique_vide_reste_vide(self):
        self.assertEqual(extraire_positions(""), [])

    def test_resultat_defavorable_penalise_forme_et_regularite(self):
        propre = [1, 2, 1, 2, 1]
        defavorable = [10, 2, 1, 2, 1]
        self.assertLess(calculer_forme(defavorable), calculer_forme(propre))
        self.assertLess(calculer_regularite(defavorable), calculer_regularite(propre))


if __name__ == "__main__":
    unittest.main()
