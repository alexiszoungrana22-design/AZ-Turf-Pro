"""Tests de l'export d'audit des archives (lecture seule).

Aucune base réelle, aucun réseau : la connexion PostgreSQL est simulée.
Lancer : python -m unittest backend/tests/test_archive_export.py
         (ou, depuis backend/ : python -m unittest tests.test_archive_export)
"""
import ast
import sys
import unittest
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import archive_export as ax  # noqa: E402


class _Col:
    def __init__(self, name):
        self.name = name


class FauxCurseur:
    def __init__(self, conn):
        self.conn = conn
        self.description = []
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        self.conn.requetes.append(s)
        if s.upper().startswith("SELECT COUNT"):
            self._rows = [(len(self.conn.complet),)]
            self.description = [_Col("count")]
        elif "course_json->>'date'" in s:  # lecture légère (doublons)
            self._rows = [tuple(r[c] for c in self.conn.cols_legeres) for r in self.conn.legeres]
            self.description = [_Col(c) for c in self.conn.cols_legeres]
        else:
            limit, offset = params
            page = self.conn.complet[offset:offset + limit]
            cols = list(page[0].keys()) if page else ["id"]
            self._rows = [tuple(r[c] for c in cols) for r in page]
            self.description = [_Col(c) for c in cols]
            self.conn.params_page = (limit, offset)

    def fetchone(self):
        return self._rows[0]

    def fetchall(self):
        return self._rows


class FausseConnexion:
    cols_legeres = ["id", "course_key", "date_course", "reunion", "course_numero",
                    "hippodrome", "arrivee_presente", "created_at", "updated_at"]

    def __init__(self, complet, legeres):
        self.complet, self.legeres = complet, legeres
        self.requetes, self.readonly, self.commits, self.closed = [], False, 0, False
        self.params_page = None

    def set_session(self, readonly=False, **kw):
        self.readonly = readonly

    def cursor(self):
        return FauxCurseur(self)

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


def _ligne(i, date, reunion, numero, arrivee=None, key=None):
    t = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=i)
    return {
        "id": i,
        "course_key": key or f"course:{date}|{reunion}|{numero}",
        "pmu_id": None,
        "date_course": date,
        "reunion": reunion,
        "course_numero": numero,
        "hippodrome": "VINCENNES",
        "course_json": {"course": "PRIX TEST", "date": date, "reunion": reunion},
        "chevaux_json": [
            {"numero": 1, "nom": "A", "indice_az": 80.5, "cote_brute": 3.2, "extra": "x"},
            {"numero": 2, "nom": "B", "indice_az": 70.0},
        ],
        "classement_json": [{"numero": 1}, {"numero": 2}],
        "tickets_json": {"premium": {"secret": "detail"}},
        "selection_az_json": [1, 2, 3, 4, 5, 6, 7],
        "selection_premium_json": [2, 1, 3, 4, 5, 6, 7, 8],
        "favori_json": {"numero": 1, "nom": "A", "score": 99},
        "non_partants_json": [9],
        "arrivee_json": arrivee,
        "created_at": t,
        "updated_at": t,
    }


def _legere(l):
    return {
        "id": l["id"], "course_key": l["course_key"], "date_course": l["date_course"],
        "reunion": l["reunion"], "course_numero": l["course_numero"],
        "hippodrome": l["hippodrome"], "arrivee_presente": bool(l["arrivee_json"]),
        "created_at": l["created_at"], "updated_at": l["updated_at"],
    }


class TestNormalisation(unittest.TestCase):
    def test_reunion_formats_equivalents(self):
        for v in ("R1", "r1", "1", " R 1 ", "R01", 1):
            self.assertEqual(ax.normaliser_reunion(v), "R1", v)
        self.assertEqual(ax.normaliser_reunion("R12"), "R12")
        for v in (None, "", "R", "R0", "X1", "R1C1"):
            self.assertIsNone(ax.normaliser_reunion(v), v)

    def test_course_formats_equivalents(self):
        for v in ("C1", "c01", "1", 1):
            self.assertEqual(ax.normaliser_course(v), "C1", v)
        self.assertIsNone(ax.normaliser_course("R1"))

    def test_dates(self):
        for v in ("19092026", "2026-09-19", "19/09/2026", "19-09-2026",
                  "20260919", "2026-09-19T10:00:00", "2026-09-19 10:00:00"):
            self.assertEqual(ax.normaliser_date_iso(v), "2026-09-19", v)
        # Jours 19 et 20 : cas qui piégeait l'ancien normaliser_date de pmu_source
        self.assertEqual(ax.normaliser_date_iso("20092026"), "2026-09-20")
        self.assertEqual(ax.normaliser_date_iso("01012026"), "2026-01-01")
        self.assertEqual(ax.normaliser_date_iso("20260101"), "2026-01-01")
        for v in (None, "", "n/a", "32132026"):
            self.assertIsNone(ax.normaliser_date_iso(v), v)

    def test_cle_normalisee(self):
        self.assertEqual(ax.cle_normalisee("19092026", "1", "1"), "2026-09-19|R1|C1")
        self.assertEqual(ax.cle_normalisee("2026-09-19", "R1", "C1"), "2026-09-19|R1|C1")
        self.assertIsNone(ax.cle_normalisee("2026-09-19", None, "C1"))


class TestDoublons(unittest.TestCase):
    def setUp(self):
        self.lignes = [
            _ligne(1, "19092026", "R1", "C1", arrivee=None),
            _ligne(2, "2026-09-19", "1", "1", arrivee=[3, 1, 2, 4, 5]),  # même course
            _ligne(3, "19092026", "R1", "C2", arrivee=[1, 2, 3, 4, 5]),
            _ligne(4, "19092026", "R2", "C1", arrivee=None),
            _ligne(5, "", "", "", arrivee=[1]),  # non normalisable
        ]

    def test_detection_r1_vs_1(self):
        a = ax.analyser_doublons([_legere(l) for l in self.lignes])
        r = a["resume"]
        self.assertEqual(r["lignes_total"], 5)
        self.assertEqual(r["courses_uniques"], 4)
        self.assertEqual(r["lignes_en_surplus"], 1)
        self.assertEqual(r["groupes_en_doublon"], 1)
        self.assertEqual(r["lignes_sans_cle_normalisable"], 1)
        self.assertEqual(r["lignes_avec_arrivee"], 3)
        self.assertEqual(r["courses_uniques_avec_arrivee"], 3)
        g = a["doublons"][0]
        self.assertEqual(g["cle_normalisee"], "2026-09-19|R1|C1")
        self.assertEqual(sorted(g["formats_reunion"]), ["1", "R1"])
        self.assertEqual(g["ligne_reference_id"], 2)  # celle qui a l'arrivée
        self.assertEqual({l["id"] for l in g["lignes"]}, {1, 2})

    def test_pas_de_faux_doublon(self):
        a = ax.analyser_doublons([_legere(l) for l in self.lignes[2:4]])
        self.assertEqual(a["doublons"], [])
        self.assertEqual(a["resume"]["lignes_en_surplus"], 0)


class TestTroncatureDoublons(unittest.TestCase):
    def setUp(self):
        self.legeres = [_legere(_ligne(i, "19092026", "R1", f"C{i}")) for i in range(1, 6)]

    def test_complet_quand_tout_est_analyse(self):
        r = ax.analyser_doublons(self.legeres, total_en_base=5)["resume"]
        self.assertTrue(r["detection_complete"])
        self.assertFalse(r["detection_tronquee"])
        self.assertIsNone(r["avertissement"])
        self.assertEqual((r["lignes_analysees"], r["lignes_en_base"]), (5, 5))

    def test_tronque_quand_la_base_depasse_les_lignes_analysees(self):
        r = ax.analyser_doublons(self.legeres, total_en_base=8)["resume"]
        self.assertTrue(r["detection_tronquee"])
        self.assertFalse(r["detection_complete"])
        self.assertIn("PARTIEL", r["avertissement"])
        self.assertEqual((r["lignes_analysees"], r["lignes_en_base"]), (5, 8))

    def test_sans_total_plafond_atteint_est_considere_tronque(self):
        ancien = ax.LIMITE_DOUBLONS
        ax.LIMITE_DOUBLONS = 5
        try:
            self.assertTrue(ax.analyser_doublons(self.legeres)["resume"]["detection_tronquee"])
            self.assertFalse(ax.analyser_doublons(self.legeres[:4])["resume"]["detection_tronquee"])
        finally:
            ax.LIMITE_DOUBLONS = ancien

    def test_export_de_bout_en_bout_avec_plafond_reduit(self):
        lignes = [_ligne(i, "19092026", "R1", f"C{i}", arrivee=[1]) for i in range(1, 8)]
        conn = FausseConnexion(lignes, [_legere(l) for l in lignes])
        import archive_store
        orig = archive_store._connexion
        archive_store._connexion = lambda: conn
        ancien = ax.LIMITE_DOUBLONS
        ax.LIMITE_DOUBLONS = 4
        # le faux curseur ignore le LIMIT SQL : on simule le plafond côté données
        conn.legeres = conn.legeres[:4]
        try:
            r = ax.exporter_archive(limit=100, format_export="audit")
        finally:
            ax.LIMITE_DOUBLONS = ancien
            archive_store._connexion = orig
        res = r["resume_doublons"]
        self.assertTrue(res["detection_tronquee"])
        self.assertEqual((res["lignes_analysees"], res["lignes_en_base"]), (4, 7))
        self.assertEqual(r["total_archive"], 7)


class TestProjectionAudit(unittest.TestCase):
    def test_champs_requis_pour_audit(self):
        e = ax.projeter_audit(_ligne(7, "19092026", "R1", "C3", arrivee=[1, 5, 2, 8, 3]))
        for champ in ("date", "reunion", "course_numero", "hippodrome", "partants",
                      "selection_az", "selection_premium", "favori", "arrivee_officielle"):
            self.assertIn(champ, e)
        self.assertEqual(e["nb_partants"], 2)
        self.assertEqual(e["partants"][0], {"numero": 1, "nom": "A", "indice_az": 80.5, "cote_brute": 3.2})
        self.assertNotIn("extra", e["partants"][0])
        self.assertEqual(e["favori"], {"numero": 1, "nom": "A"})
        self.assertEqual(e["gagnant"], "1")
        self.assertTrue(e["favori_gagnant"])
        self.assertTrue(e["gagnant_dans_selection_az"])
        self.assertEqual(e["top5_couverts_par_selection_az"], 4)  # 1,5,2,3 dans 1..7 ; 8 non
        self.assertEqual(e["cle_normalisee"], "2026-09-19|R1|C3")
        self.assertEqual(e["created_at"], "2026-09-01T10:07:00+00:00")
        self.assertNotIn("tickets_json", e)

    def test_sans_arrivee_pas_de_constat_invente(self):
        e = ax.projeter_audit(_ligne(8, "19092026", "R1", "C3", arrivee=None))
        self.assertFalse(e["arrivee_presente"])
        self.assertIsNone(e["gagnant"])
        self.assertIsNone(e["favori_gagnant"])
        self.assertIsNone(e["gagnant_dans_selection_az"])
        self.assertIsNone(e["top5_couverts_par_selection_az"])

    def test_gagnant_manque(self):
        e = ax.projeter_audit(_ligne(9, "19092026", "R1", "C3", arrivee=[12, 1, 2]))
        self.assertFalse(e["gagnant_dans_selection_az"])
        self.assertFalse(e["favori_gagnant"])


class TestExportLectureSeule(unittest.TestCase):
    def _brancher(self, lignes):
        conn = FausseConnexion(lignes, [_legere(l) for l in lignes])
        import archive_store
        self._orig = archive_store._connexion
        archive_store._connexion = lambda: conn
        self.addCleanup(lambda: setattr(archive_store, "_connexion", self._orig))
        return conn

    def _jeu(self, n):
        return [_ligne(i, "19092026", "R1", f"C{i}", arrivee=[1, 2, 3, 4, 5]) for i in range(1, n + 1)]

    def test_aucune_ecriture(self):
        conn = self._brancher(self._jeu(5))
        ax.exporter_archive(limit=100, format_export="audit")
        self.assertTrue(conn.readonly)
        self.assertEqual(conn.commits, 0)
        self.assertTrue(conn.closed)
        self.assertTrue(conn.requetes)
        for sql in conn.requetes:
            self.assertTrue(sql.upper().startswith("SELECT"), sql)
            self.assertIsNone(
                re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|TRUNCATE)\b", sql, re.I), sql
            )

    def test_limite_100_et_plus(self):
        self._brancher(self._jeu(120))
        r = ax.exporter_archive(limit=100)
        self.assertEqual((r["total"], r["total_archive"], r["tronque"]), (100, 120, True))
        r = ax.exporter_archive(limit=1000)
        self.assertEqual((r["total"], r["total_archive"], r["tronque"]), (120, 120, False))
        r = ax.exporter_archive(limit=100, offset=100)
        self.assertEqual((r["total"], r["tronque"]), (20, False))

    def test_bornes(self):
        self.assertEqual(ax.borner(5000, 0), (1000, 0))
        self.assertEqual(ax.borner(0, -3), (1, 0))
        self.assertEqual(ax.borner("abc", "x"), (100, 0))

    def test_format_complet_inchange(self):
        self._brancher(self._jeu(3))
        r = ax.exporter_archive(limit=100)
        self.assertEqual(set(["status", "total", "courses"]) - set(r), set())
        self.assertIn("tickets_json", r["courses"][0])  # même colonnes que lire_archive
        self.assertNotIn("doublons", r)

    def test_format_audit_sans_tickets_json_et_avec_doublons(self):
        lignes = self._jeu(2) + [_ligne(3, "2026-09-19", "1", "1", arrivee=[1, 2])]
        self._brancher(lignes)
        r = ax.exporter_archive(limit=100, format_export="audit")
        self.assertEqual(r["format"], "audit")
        self.assertEqual(r["resume_doublons"]["groupes_en_doublon"], 1)
        flags = {c["id"]: c["doublon"] for c in r["courses"]}
        self.assertEqual(flags, {1: True, 2: False, 3: True})

    def test_format_invalide(self):
        with self.assertRaises(ValueError):
            ax.exporter_archive(format_export="xml")

    def test_table_absente_renvoie_vide(self):
        class Erreur(Exception):
            pgcode = "42P01"

        class Cur(FauxCurseur):
            def execute(self, sql, params=None):
                raise Erreur("relation absente")

        conn = FausseConnexion([], [])
        conn.cursor = lambda: Cur(conn)
        import archive_store
        orig = archive_store._connexion
        archive_store._connexion = lambda: conn
        self.addCleanup(lambda: setattr(archive_store, "_connexion", orig))
        r = ax.exporter_archive()
        self.assertEqual((r["total"], r["total_archive"], r["courses"]), (0, 0, []))


class TestRouteAuthentification(unittest.TestCase):
    """La route doit contrôler l'admin AVANT toute autre instruction."""

    def test_require_admin_premiere_instruction(self):
        src = (ROOT / "backend" / "api.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "archive_courses")
        corps = [n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant))]
        premier = corps[0]
        self.assertIsInstance(premier, ast.Expr)
        self.assertEqual(ast.unparse(premier.value), "_require_admin(x_admin_key)")
        # Le paramètre d'en-tête X-Admin-Key est toujours exposé.
        self.assertIn("X-Admin-Key", ast.unparse(fn.args))
        # La route n'importe plus rien avant le contrôle (aucune lecture base avant).
        idx_import = next(i for i, n in enumerate(fn.body) if "archive_export" in ast.unparse(n))
        idx_auth = next(i for i, n in enumerate(fn.body) if "_require_admin" in ast.unparse(n))
        self.assertLess(idx_auth, idx_import)


if __name__ == "__main__":
    unittest.main()
