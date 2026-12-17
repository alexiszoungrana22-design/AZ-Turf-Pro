
"""
AZ TURF PRO EXPERT V4
Mémoire et apprentissage du pronostiqueur
"""

from datetime import datetime


def enregistrer_pronostic(selection, contexte=None):
    return {
        "date": datetime.now().isoformat(),
        "selection": selection,
        "contexte": contexte or {},
        "statut": "en_attente"
    }


def comparer_prediction_resultat(pronostic, arrivee):
    selection = [str(x) for x in pronostic.get("selection", [])]
    arrivee = [str(x) for x in arrivee]

    communs = list(set(selection).intersection(set(arrivee)))

    return {
        "selection": selection,
        "arrivee": arrivee,
        "chevaux_trouves": communs,
        "nombre_trouves": len(communs)
    }


def analyser_erreurs(pronostic, arrivee):
    comparaison = comparer_prediction_resultat(pronostic, arrivee)

    erreurs = []

    if comparaison["nombre_trouves"] < 3:
        erreurs.append("Analyse à renforcer")

    return {
        "erreurs": erreurs,
        "comparaison": comparaison
    }


def calculer_indice_confiance(resultats):
    if not resultats:
        return 0

    reussite = sum(resultats) / len(resultats)
    return round(reussite * 100, 1)


# =====================================
# CALIBRATION DES COEFFICIENTS DE SCORING
# =====================================
# Calcule, à partir des courses réellement archivées (chevaux_json +
# arrivee_json), si chaque critère utilisé par scoring.py (forme,
# régularité, jockey, cote, expérience) est effectivement associé aux
# chevaux qui finissent bien placés ou non. Produit des multiplicateurs
# BORNÉS (jamais plus de ±20% du coefficient de base) pour éviter qu'un
# échantillon encore limité ne déforme le moteur. En dessous du seuil
# minimum, aucun ajustement n'est proposé : le moteur garde ses
# coefficients de base, inchangés.

SEUIL_MIN_COURSES = 30
CRITERES_CALIBRABLES = ("forme", "regularite", "jockey_score", "cote", "experience")
BORNE_AJUSTEMENT = 0.20  # ±20% maximum autour de 1.0


def _numero_str(v):
    """Identifiant cheval compatible avec les formats PMU et historiques."""
    if isinstance(v, dict):
        v = v.get("numero", v.get("numPmu", v.get("number", v.get("num"))))
    if v is None:
        return None
    texte = str(v).strip()
    return texte or None


def _numeros_non_partants(value):
    """Retourne les numéros des non-partants déclarés dans l'archive."""
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = value.replace(";", "-").replace(",", "-").split("-")
    if isinstance(value, dict):
        for champ in ("non_partants", "numeros", "chevaux", "partants"):
            if isinstance(value.get(champ), list):
                value = value[champ]
                break
    if isinstance(value, (str, int, float)):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {n for n in (_numero_str(v) for v in value) if n is not None}


def _est_non_partant(cheval, numeros_non_partants):
    statut = str(cheval.get("statut") or "").strip().upper().replace("-", "_").replace(" ", "_")
    numero = _numero_str(cheval)
    return (cheval.get("non_partant") is True or cheval.get("est_non_partant") is True
            or statut in ("NP", "NON_PARTANT") or numero in numeros_non_partants)


def _normaliser_liste(value, champs_enveloppe=()):
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if isinstance(value, dict):
        for champ in champs_enveloppe:
            if isinstance(value.get(champ), list):
                value = value[champ]
                break
    return value if isinstance(value, (list, tuple)) else []


def calculer_calibration(lignes_archive, seuil_min=SEUIL_MIN_COURSES):
    """lignes_archive : liste de {"chevaux_json": [...], "arrivee_json": [...]}
    telle que retournée par archive_store.lire_archive_pour_calibration().

    Retourne un dict avec le statut, la taille de l'échantillon, et les
    facteurs calculés — jamais un facteur inventé sans donnée suffisante."""
    observations = {c: {"place": [], "non_place": []} for c in CRITERES_CALIBRABLES}
    # Signaux binaires Premium : on compare le taux de placement des
    # chevaux qui déclenchent le signal à ceux qui ne le déclenchent pas —
    # logique différente des critères continus ci-dessus (moyennes), mais
    # même philosophie : jamais d'ajustement sans échantillon suffisant,
    # toujours borné à ±20%.
    signaux_binaires = {
        "bonus_outsider_chaud": {"avec": 0, "sans": 0, "avec_place": 0, "sans_place": 0},
        "bonus_deferrage": {"avec": 0, "sans": 0, "avec_place": 0, "sans_place": 0},
    }
    courses_utilisables = 0

    for ligne in lignes_archive or []:
        chevaux = _normaliser_liste(ligne.get("chevaux_json"), ("chevaux", "partants", "runners"))
        non_partants = _numeros_non_partants(ligne.get("non_partants_json"))
        chevaux = [h for h in chevaux if isinstance(h, dict) and not _est_non_partant(h, non_partants)]
        arrivee = _normaliser_liste(ligne.get("arrivee_json"), ("arrivee", "ordre_arrivee", "ordre", "classement", "numeros"))
        chevaux_normalises = []
        for cheval in chevaux:
            if not isinstance(cheval, dict):
                continue
            numero = _numero_str(cheval)
            if numero is None:
                continue
            copie = dict(cheval)
            copie["numero"] = numero
            chevaux_normalises.append(copie)
        chevaux = chevaux_normalises
        if not chevaux or not arrivee:
            continue
        top5 = {n for n in (_numero_str(v) for v in arrivee[:5]) if n is not None}
        if not top5:
            continue

        courses_utilisables += 1
        for cheval in chevaux:
            if not isinstance(cheval, dict):
                continue
            numero = _numero_str(cheval)
            place = numero is not None and numero in top5
            for critere in CRITERES_CALIBRABLES:
                valeur = cheval.get(critere)
                if valeur is None:
                    continue
                try:
                    valeur = float(valeur)
                except (TypeError, ValueError):
                    continue
                cible = observations[critere]["place" if place else "non_place"]
                cible.append(valeur)

            # Mêmes conditions de déclenchement que dans le moteur réel
            # (voir engine.calculer_indice_premium et scoring.calculer_score_az).
            try:
                cote_brute = float(cheval.get("cote_brute", cheval.get("cote", 0)) or 0)
            except (TypeError, ValueError):
                cote_brute = 0.0
            try:
                forme_v = float(cheval.get("forme", 0) or 0)
            except (TypeError, ValueError):
                forme_v = 0.0
            try:
                regularite_v = float(cheval.get("regularite", 0) or 0)
            except (TypeError, ValueError):
                regularite_v = 0.0
            declenche_outsider = cote_brute >= 12.0 and forme_v >= 7.5 and regularite_v >= 7.0
            deferre_v = str(cheval.get("deferre", "") or "").strip().upper()
            declenche_deferrage = deferre_v in ("D4", "DA", "DP")

            for nom_signal, declenche in (
                ("bonus_outsider_chaud", declenche_outsider),
                ("bonus_deferrage", declenche_deferrage),
            ):
                bucket = signaux_binaires[nom_signal]
                cle = "avec" if declenche else "sans"
                bucket[cle] += 1
                if place:
                    bucket[cle + "_place"] += 1

    echantillon_chevaux = sum(
        len(o["place"]) + len(o["non_place"]) for o in observations.values()
    ) // max(1, len(CRITERES_CALIBRABLES))

    if courses_utilisables < seuil_min:
        return {
            "status": "donnees_insuffisantes",
            "echantillon_courses": courses_utilisables,
            "echantillon_chevaux": echantillon_chevaux,
            "seuil_requis": seuil_min,
            "facteurs": {},
            "message": (
                f"{courses_utilisables} course(s) avec résultat disponible(s), "
                f"{seuil_min} requises avant tout ajustement. Le moteur garde "
                f"ses coefficients de base, inchangés."
            ),
        }

    facteurs = {}
    details = {}
    for critere, obs in observations.items():
        places, non_places = obs["place"], obs["non_place"]
        if len(places) < 10 or len(non_places) < 10:
            # Pas assez d'observations pour CE critère précis, même si le
            # nombre de courses global suffit (ex: champ souvent absent).
            facteurs[critere] = 1.0
            details[critere] = {"statut": "donnees_insuffisantes_pour_ce_critere"}
            continue

        moyenne_place = sum(places) / len(places)
        moyenne_non_place = sum(non_places) / len(non_places)
        reference = moyenne_place + moyenne_non_place
        if reference == 0:
            facteurs[critere] = 1.0
            details[critere] = {"statut": "signal_nul"}
            continue

        # Écart relatif normalisé entre chevaux placés et non placés,
        # borné à ±BORNE_AJUSTEMENT pour rester un ajustement prudent.
        ecart_relatif = (moyenne_place - moyenne_non_place) / reference
        multiplicateur = 1.0 + max(-BORNE_AJUSTEMENT, min(BORNE_AJUSTEMENT, ecart_relatif))
        facteurs[critere] = round(multiplicateur, 4)
        details[critere] = {
            "statut": "calibre",
            "moyenne_chevaux_places": round(moyenne_place, 2),
            "moyenne_chevaux_non_places": round(moyenne_non_place, 2),
            "observations_places": len(places),
            "observations_non_places": len(non_places),
        }

    # Signaux binaires Premium (taux de placement avec/sans le signal,
    # au lieu d'une moyenne — la logique du signal est différente : soit
    # il se déclenche, soit non).
    taux_place_general = None
    total_chevaux_vus = sum(b["avec"] + b["sans"] for b in signaux_binaires.values())
    if total_chevaux_vus:
        # Référence générale : taux de placement moyen tous chevaux vus,
        # utilisée quand le bucket "sans" est trop petit pour être fiable.
        total_places = sum(b["avec_place"] + b["sans_place"] for b in signaux_binaires.values())
        taux_place_general = total_places / total_chevaux_vus

    for nom_signal, bucket in signaux_binaires.items():
        if bucket["avec"] < 10:
            facteurs[nom_signal] = 1.0
            details[nom_signal] = {"statut": "donnees_insuffisantes_pour_ce_signal", "observations_avec_signal": bucket["avec"]}
            continue

        taux_avec = bucket["avec_place"] / bucket["avec"]
        taux_sans = (bucket["sans_place"] / bucket["sans"]) if bucket["sans"] >= 10 else taux_place_general

        if not taux_sans:
            facteurs[nom_signal] = 1.0
            details[nom_signal] = {"statut": "signal_nul"}
            continue

        ecart_relatif = (taux_avec - taux_sans) / (taux_avec + taux_sans)
        multiplicateur = 1.0 + max(-BORNE_AJUSTEMENT, min(BORNE_AJUSTEMENT, ecart_relatif))
        facteurs[nom_signal] = round(multiplicateur, 4)
        details[nom_signal] = {
            "statut": "calibre",
            "taux_placement_avec_signal": round(taux_avec, 3),
            "taux_placement_sans_signal": round(taux_sans, 3),
            "observations_avec_signal": bucket["avec"],
            "observations_sans_signal": bucket["sans"],
        }

    return {
        "status": "success",
        "echantillon_courses": courses_utilisables,
        "echantillon_chevaux": echantillon_chevaux,
        "seuil_requis": seuil_min,
        "facteurs": facteurs,
        "details": details,
    }


def calculer_calibrations_par_discipline(lignes_archive, seuil_min=SEUIL_MIN_COURSES):
    """Calibre séparément chaque spécialité à partir des seules courses archivées.

    Les groupes trop petits ne produisent aucun facteur actif. Le retour garde
    aussi un facteur global de compatibilité pour les anciennes lectures.
    """
    from scoring import classifier_discipline

    groupes = {}
    for ligne in lignes_archive or []:
        course = ligne.get("course_json") or {}
        if isinstance(course, str):
            import json
            try:
                course = json.loads(course)
            except (TypeError, ValueError):
                course = {}
        if not isinstance(course, dict):
            course = {}
        discipline_brute = (course.get("specialite") or course.get("discipline")
                            or course.get("type_course") or course.get("type") or "")
        discipline = classifier_discipline(discipline_brute)
        groupes.setdefault(discipline, []).append(ligne)

    resultats = {}
    for discipline, lignes in groupes.items():
        resultat = calculer_calibration(lignes, seuil_min=seuil_min)
        if resultat.get("status") == "success":
            resultats[discipline] = resultat.get("facteurs") or {}

    return {
        "status": "success" if resultats else "donnees_insuffisantes",
        "facteurs_par_discipline": resultats,
        "details_par_discipline": {
            discipline: {
                "status": calculer_calibration(lignes, seuil_min=seuil_min).get("status"),
                "courses": len(lignes),
            }
            for discipline, lignes in groupes.items()
        },
        "disciplines_calibrees": sorted(resultats),
    }
