"""Validation chronologique hors-échantillon des facteurs AZ et Premium.

Lecture seule : aucune écriture PostgreSQL et aucune activation directe.
Normalise les formats historiques connus sans inventer de résultat.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any


def _json_value(value, default=None):
    if isinstance(value, str):
        texte = value.strip()
        if not texte:
            return default
        try:
            return json.loads(texte)
        except (TypeError, ValueError):
            return value
    return value


def _num(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("numero", value.get("numPmu", value.get("number", value.get("num"))))
    if value is None:
        return None
    texte = str(value).strip()
    return texte or None


def _liste_arrivee(value):
    value = _json_value(value, [])
    if isinstance(value, dict):
        for key in ("arrivee", "ordre_arrivee", "ordre", "classement", "numeros"):
            if isinstance(value.get(key), (list, tuple)):
                value = value[key]
                break
    if isinstance(value, str):
        value = value.replace(";", "-").replace(",", "-").split("-")
    if not isinstance(value, (list, tuple)):
        return []
    sortie = []
    for item in value:
        numero = _num(item)
        if numero is not None and numero not in sortie:
            sortie.append(numero)
    return sortie[:5]


def _liste_numeros(value):
    value = _json_value(value, [])
    if isinstance(value, dict):
        for key in ("selection", "numeros", "chevaux", "partants"):
            if isinstance(value.get(key), (list, tuple)):
                value = value[key]
                break
    if isinstance(value, str):
        value = value.replace(";", "-").replace(",", "-").split("-")
    if not isinstance(value, (list, tuple)):
        return []
    sortie = []
    for item in value:
        numero = _num(item)
        if numero is not None and numero not in sortie:
            sortie.append(numero)
    return sortie


def _liste_non_partants(value):
    """Normalise la liste des non-partants stockée séparément dans l'archive."""
    valeurs = _json_value(value, [])
    if isinstance(valeurs, dict):
        for cle in ("non_partants", "numeros", "chevaux", "partants"):
            if isinstance(valeurs.get(cle), (list, tuple)):
                valeurs = valeurs[cle]
                break
    if isinstance(valeurs, str):
        valeurs = valeurs.replace(";", "-").replace(",", "-").split("-")
    if isinstance(valeurs, (str, int, float)):
        valeurs = [valeurs]
    if not isinstance(valeurs, (list, tuple, set)):
        return set()
    sortie = set()
    for valeur in valeurs:
        numero = _num(valeur)
        if numero is not None:
            sortie.add(numero)
    return sortie


def _est_non_partant(cheval, numeros_non_partants):
    statut = str(cheval.get("statut") or "").strip().upper().replace("-", "_").replace(" ", "_")
    return (
        cheval.get("non_partant") is True
        or cheval.get("est_non_partant") is True
        or statut in {"NP", "NON_PARTANT"}
        or cheval.get("numero") in numeros_non_partants
    )


def _liste_chevaux(value):
    value = _json_value(value, [])
    if isinstance(value, dict):
        for key in ("chevaux", "partants", "runners"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
    if not isinstance(value, (list, tuple)):
        return []
    sortie = []
    vus = set()
    for cheval in value:
        cheval = _json_value(cheval, cheval)
        if not isinstance(cheval, dict):
            continue
        numero = _num(cheval)
        if numero is None or numero in vus:
            continue
        copie = dict(cheval)
        copie["numero"] = numero
        sortie.append(copie)
        vus.add(numero)
    return sortie


def _course_dict(value):
    value = _json_value(value, {})
    return value if isinstance(value, dict) else {}


def _date_iso(value):
    if value is None:
        return None
    texte = str(value).strip()
    if not texte:
        return None
    candidats = [texte[:10], texte]
    formats = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y%m%d", "%d%m%Y")
    for candidat in candidats:
        for fmt in formats:
            try:
                return datetime.strptime(candidat, fmt).date().isoformat()
            except (TypeError, ValueError):
                pass
    return None


def _discipline(course: dict) -> str:
    try:
        from scoring import classifier_discipline
    except ImportError:
        from .scoring import classifier_discipline
    return classifier_discipline(
        course.get("specialite") or course.get("discipline")
        or course.get("type_course") or course.get("type") or ""
    )


def _float(value, default=0.0):
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else default
    except (TypeError, ValueError):
        return default


def _score_az(cheval: dict, discipline: str, facteurs: dict) -> float:
    try:
        from scoring import calculer_score_az
    except ImportError:
        from .scoring import calculer_score_az
    return float(calculer_score_az(cheval, discipline, calibration=facteurs))


def _score_premium(cheval: dict, course: dict, discipline: str, facteurs: dict, score_az: float) -> float:
    try:
        from engine import calculer_indice_premium
    except ImportError:
        from .engine import calculer_indice_premium
    copie = dict(cheval)
    copie["indice_az"] = score_az
    return float(calculer_indice_premium(copie, info_course=course, discipline=discipline, calibration=facteurs))


def _cle_dedoublonnage(row, course):
    def reunion_norm(value):
        texte = str(value or "").strip().upper().replace(" ", "")
        match = re.search(r"(?:R)?0*(\d+)$", texte)
        return f"R{int(match.group(1))}" if match else texte

    def course_norm(value):
        texte = str(value or "").strip().upper().replace(" ", "")
        match = re.search(r"(?:C)?0*(\d+)$", texte)
        return f"C{int(match.group(1))}" if match else texte

    key = str(row.get("course_key") or "").strip()
    date = _date_iso(row.get("date_course") or course.get("date") or course.get("date_course"))
    reunion = reunion_norm(row.get("reunion") or course.get("reunion"))
    numero = course_norm(row.get("course_numero") or course.get("course_numero") or course.get("numero_course"))
    if date and reunion and numero:
        return f"{date}|{reunion}|{numero}"
    return key or None


def _normaliser_lignes(lignes):
    valides, rejets = [], {"arrivee_absente_ou_invalide": 0, "chevaux_absents_ou_invalides": 0,
                          "date_absente_ou_invalide": 0, "aucun_numero_commun": 0, "doublons": 0}
    for original in lignes or []:
        if not isinstance(original, dict):
            rejets["chevaux_absents_ou_invalides"] += 1
            continue
        row = dict(original)
        course = _course_dict(row.get("course_json"))
        chevaux = _liste_chevaux(row.get("chevaux_json"))
        non_partants = _liste_non_partants(row.get("non_partants_json"))
        # Les non-partants restent dans l'archive historique, mais ne doivent
        # jamais être traités comme des chevaux battus pendant l'apprentissage
        # ou la validation hors-échantillon.
        chevaux = [h for h in chevaux if not _est_non_partant(h, non_partants)]
        arrivee = _liste_arrivee(row.get("arrivee_json"))
        date = _date_iso(row.get("date_course_normalisee") or row.get("date_course") or course.get("date") or course.get("date_course"))
        if not arrivee:
            rejets["arrivee_absente_ou_invalide"] += 1
            continue
        if not chevaux:
            rejets["chevaux_absents_ou_invalides"] += 1
            continue
        if not date:
            # Les tests/outils historiques peuvent fournir une liste déjà
            # ordonnée sans date. On la conserve dans son ordre d'entrée,
            # mais on signale l'absence de date dans le diagnostic.
            rejets["date_absente_ou_invalide"] += 1
        numeros = {h["numero"] for h in chevaux}
        if not numeros.intersection(arrivee):
            rejets["aucun_numero_commun"] += 1
            continue
        row["course_json"] = course
        row["chevaux_json"] = chevaux
        row["arrivee_json"] = arrivee
        row["selection_az_normalisee"] = _liste_numeros(row.get("selection_az_json"))
        row["selection_premium_normalisee"] = _liste_numeros(row.get("selection_premium_json"))
        row["date_course_normalisee"] = date
        valides.append(row)

    # Si au moins une date existe, les lignes sans date sont exclues du
    # découpage chronologique : les placer arbitrairement créerait une fuite.
    if any(r.get("date_course_normalisee") for r in valides):
        avant = len(valides)
        valides = [r for r in valides if r.get("date_course_normalisee")]
        rejets["date_absente_ou_invalide"] += avant - len(valides)

    # Une même course peut avoir plusieurs archives techniques. Ne compter
    # qu'une occurrence, en privilégiant celle qui possède le plus de données.
    uniques = {}
    sans_cle = []
    for row in valides:
        cle = _cle_dedoublonnage(row, row["course_json"])
        if not cle:
            sans_cle.append(row)
            continue
        precedente = uniques.get(cle)
        score = (len(row["chevaux_json"]), len(row["arrivee_json"]), str(row.get("updated_at") or row.get("created_at") or ""))
        ancien_score = ((len(precedente["chevaux_json"]), len(precedente["arrivee_json"]), str(precedente.get("updated_at") or precedente.get("created_at") or "")) if precedente else None)
        if precedente is not None:
            rejets["doublons"] += 1
        if precedente is None or score > ancien_score:
            uniques[cle] = row
    valides = list(uniques.values()) + sans_cle
    if valides and all(r.get("date_course_normalisee") for r in valides):
        valides.sort(key=lambda r: (r["date_course_normalisee"], str(r.get("created_at") or ""), int(r.get("id") or 0)))
    elif valides and any(r.get("date_course_normalisee") for r in valides):
        # Les dates connues sont ordonnées chronologiquement; les lignes sans
        # date restent à la fin plutôt que d'être silencieusement perdues.
        valides.sort(key=lambda r: (r.get("date_course_normalisee") or "9999-12-31", str(r.get("created_at") or ""), int(r.get("id") or 0)))
    return valides, rejets


def _mesures(acc, total):
    if not total:
        return {"taux_gagnant_dans_selection": 0.0, "couverture_arrivee_top5": 0.0, "taux_top5_complet": 0.0}
    return {
        "taux_gagnant_dans_selection": round(100 * acc["gagnant"] / total, 2),
        "couverture_arrivee_top5": round(100 * acc["couverture"] / total, 2),
        "taux_top5_complet": round(100 * acc["complet"] / total, 2),
    }


def evaluer_calibration_hors_echantillon(lignes: list[dict], part_apprentissage: float = 0.70,
                                         seuil_courses_apprentissage: int = 30) -> dict:
    if not 0.5 <= float(part_apprentissage) <= 0.85:
        raise ValueError("part_apprentissage doit être comprise entre 0.50 et 0.85")
    valides, rejets = _normaliser_lignes(lignes)
    split = int(len(valides) * float(part_apprentissage))
    apprentissage, test = valides[:split], valides[split:]
    diagnostic = {"courses_brutes": len(lignes or []), "courses_valides": len(valides),
                  "courses_rejetees": max(0, len(lignes or []) - len(valides)),
                  "doublons_ignores": rejets["doublons"], "motifs_rejet": rejets}
    if len(apprentissage) < seuil_courses_apprentissage or not test:
        return {"status": "donnees_insuffisantes", **diagnostic,
                "courses_apprentissage": len(apprentissage), "courses_test": len(test),
                "seuil_apprentissage": seuil_courses_apprentissage,
                "message": "Échantillon insuffisant après normalisation et dédoublonnage : aucun facteur candidat ne doit être activé."}

    try:
        from modules.learning_turf import calculer_calibrations_par_discipline
    except ImportError:
        from .modules.learning_turf import calculer_calibrations_par_discipline
    apprentissage_calibre = calculer_calibrations_par_discipline(apprentissage, seuil_min=seuil_courses_apprentissage)
    facteurs = {"facteurs_par_discipline": apprentissage_calibre.get("facteurs_par_discipline", {})}
    if not any(bool(v) for v in factores_valeurs(facteurs)):
        return {"status": "calibration_indisponible", **diagnostic,
                "courses_apprentissage": len(apprentissage), "courses_test": len(test),
                "details": apprentissage_calibre, "message": "Aucune discipline ne dispose d'un échantillon suffisant. Les facteurs actuels restent inchangés."}

    accum = {k: {"gagnant": 0, "couverture": 0.0, "complet": 0} for k in
             ("az_reference", "az_candidate", "premium_reference", "premium_candidate")}
    evalues = 0
    for row in test:
        chevaux = row["chevaux_json"]
        arrivee = row["arrivee_json"]
        course = row["course_json"]
        discipline = _discipline(course)
        actual = set(arrivee)
        az_ref_nums = row.get("selection_az_normalisee") or []
        premium_ref_nums = row.get("selection_premium_normalisee") or []
        chevaux_par_numero = {h["numero"]: h for h in chevaux}
        az_ref = ([chevaux_par_numero[n] for n in az_ref_nums if n in chevaux_par_numero]
                  if az_ref_nums else sorted(chevaux, key=lambda h: _float(h.get("indice_az", h.get("score_az")), _score_az(h, discipline, {})), reverse=True)[:5])
        premium_ref = ([chevaux_par_numero[n] for n in premium_ref_nums if n in chevaux_par_numero]
                       if premium_ref_nums else sorted(chevaux, key=lambda h: _float(h.get("indice_premium"), _float(h.get("indice_az"), 0.0)), reverse=True)[:6])
        az_cand_scores = {h["numero"]: _score_az(h, discipline, facteurs) for h in chevaux}
        az_cand = sorted(chevaux, key=lambda h: az_cand_scores[h["numero"]], reverse=True)[:max(1, len(az_ref))]
        premium_cand = sorted(chevaux, key=lambda h: _score_premium(h, course, discipline, facteurs, az_cand_scores[h["numero"]]), reverse=True)[:max(1, len(premium_ref))]
        for key, selection in (("az_reference", az_ref), ("az_candidate", az_cand),
                               ("premium_reference", premium_ref), ("premium_candidate", premium_cand)):
            nums = {_num(h) for h in selection}
            nums.discard(None)
            accum[key]["gagnant"] += int(arrivee[0] in nums)
            hits = len(nums.intersection(actual))
            accum[key]["couverture"] += hits / len(actual)
            accum[key]["complet"] += int(actual.issubset(nums))
        evalues += 1

    if not evalues:
        return {"status": "aucune_course_testable", **diagnostic,
                "courses_apprentissage": len(apprentissage), "courses_test": len(test)}
    mesures = {key: _mesures(value, evalues) for key, value in accum.items()}
    ecarts = {bloc: {k: round(mesures[f"{bloc}_candidate"][k] - mesures[f"{bloc}_reference"][k], 2)
                     for k in mesures[f"{bloc}_reference"]} for bloc in ("az", "premium")}
    ref_az, cand_az = dict(mesures["az_reference"]), dict(mesures["az_candidate"])
    ref_az.update({"taux_gagnant_dans_top5": ref_az["taux_gagnant_dans_selection"], "couverture_moyenne_top5": ref_az["couverture_arrivee_top5"]})
    cand_az.update({"taux_gagnant_dans_top5": cand_az["taux_gagnant_dans_selection"], "couverture_moyenne_top5": cand_az["couverture_arrivee_top5"]})
    chevaux_apprentissage = sum(len(row["chevaux_json"]) for row in apprentissage)
    return {"status": "success", "mode": "shadow_read_only", **diagnostic,
            "courses_apprentissage": len(apprentissage), "chevaux_apprentissage": chevaux_apprentissage,
            "courses_test_evaluees": evalues,
            "facteurs_candidats": facteurs,
            "details_calibration": apprentissage_calibre.get("details_par_discipline", {}),
            "reference": ref_az, "candidate": cand_az,
            "reference_detail": {"az": mesures["az_reference"], "premium": mesures["premium_reference"]},
            "candidate_detail": {"az": mesures["az_candidate"], "premium": mesures["premium_candidate"]},
            "ecart_points": ecarts, "activation_automatique": False,
            "message": "Résultat de test uniquement. Les facteurs candidats ne sont pas enregistrés ni appliqués."}


def factores_valide(facteurs):
    return any(bool(v) for v in factores_valeurs(facteurs))


def factores_valeurs(facteurs):
    return (facteurs.get("facteurs_par_discipline") or {}).values() if isinstance(facteurs, dict) else ()
