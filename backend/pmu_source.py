# =====================================
# AZ TURF PRO
# SOURCE PMU
# Connexion aux donnees PMU reelles
# =====================================
# VERSION V38 - traçabilité des données réelles et des valeurs par défaut
# Compatible avec api.py : charger_course_pmu(date, reunion=None, course_numero=None)

import math
import re
import requests
from datetime import datetime


# =====================================
# CONFIGURATION
# =====================================

# Le PMU ne documente pas officiellement cette API et a changé de
# sous-domaine plusieurs fois au fil des années (offline.turfinfo.api.pmu.fr,
# online.turfinfo.api.pmu.fr, turfinfo.api.prd.pmutech.fr...). Plutôt que de
# parier sur un seul domaine qui peut cesser de répondre du jour au
# lendemain, plusieurs candidats connus sont essayés dans l'ordre —
# le premier qui répond correctement est utilisé pour cette requête.
PMU_DOMAINES_CANDIDATS = [
    "https://online.turfinfo.api.pmu.fr/rest/client/61/programme",
    "https://turfinfo.api.prd.pmutech.fr/rest/client/61/programme",
    "https://offline.turfinfo.api.pmu.fr/rest/client/61/programme",
]

# Conservé pour compatibilité avec tout code qui référencerait encore
# PMU_BASE_URL directement — pointe vers le premier candidat.
PMU_BASE_URL = PMU_DOMAINES_CANDIDATS[0]

TIMEOUT = 8
PARTANTS_MINIMUM_QUINTE = 10


# =====================================
# OUTILS ET NORMALISATION
# =====================================

def normaliser_date(date_val):
    """
    Normalise n'importe quel format de date (YYYY-MM-DD, DD/MM/YYYY, datetime, etc.)
    vers le format DDMMYYYY attendu par l'API PMU.

    IMPORTANT : cette fonction doit être idempotente (rappelable plusieurs
    fois sans effet de bord) car elle est appelée en cascade par plusieurs
    fonctions du fichier (trouver_quinte_du_jour -> recuperer_programme,
    par exemple). L'ancienne version convertissait aveuglément toute chaîne
    de 8 chiffres commençant par "19" ou "20" en supposant du YYYYMMDD —
    ce qui corrompait une date DÉJÀ en DDMMYYYY dès que le JOUR valait 19
    ou 20 (ex: "19092026" devenait "26201909"). Un second appel sur une
    date déjà correcte la détruisait silencieusement.
    """
    if not date_val:
        return datetime.now().strftime("%d%m%Y")

    if hasattr(date_val, "strftime"):
        return date_val.strftime("%d%m%Y")

    texte = str(date_val).replace("-", "").replace("/", "").replace(" ", "").strip()

    # Si format YYYYMMDD (ex: 20260813) -> Convertir en DDMMYYYY (13082026).
    # On ne convertit que si l'interprétation YYYYMMDD donne un mois/jour
    # plausibles ET que l'interprétation DDMMYYYY, elle, ne l'est PAS —
    # ce qui rend la fonction sûre à rappeler plusieurs fois de suite.
    if len(texte) == 8 and (texte.startswith("20") or texte.startswith("19")):
        mois_si_yyyymmdd, jour_si_yyyymmdd = texte[4:6], texte[6:8]
        yyyymmdd_plausible = (
            mois_si_yyyymmdd.isdigit() and 1 <= int(mois_si_yyyymmdd) <= 12
            and jour_si_yyyymmdd.isdigit() and 1 <= int(jour_si_yyyymmdd) <= 31
        )
        if yyyymmdd_plausible:
            jour_si_ddmmyyyy, mois_si_ddmmyyyy = texte[0:2], texte[2:4]
            ddmmyyyy_plausible = (
                mois_si_ddmmyyyy.isdigit() and 1 <= int(mois_si_ddmmyyyy) <= 12
                and jour_si_ddmmyyyy.isdigit() and 1 <= int(jour_si_ddmmyyyy) <= 31
            )
            if not ddmmyyyy_plausible:
                return f"{texte[6:8]}{texte[4:6]}{texte[0:4]}"

    return texte


def limiter_score(valeur):
    try:
        valeur = float(valeur)
    except (TypeError, ValueError):
        return 5.0
    return max(0.0, min(10.0, valeur))


# =====================================
# TRAÇABILITÉ DES DONNÉES - V38
# =====================================

VERSION_SOURCE_PMU = "V41"


def _nombre_reel(valeur):
    """Convertit une valeur numérique sans confondre absence et zéro."""
    if valeur is None or isinstance(valeur, bool):
        return None
    if isinstance(valeur, str):
        valeur = valeur.strip().replace(" ", "").replace(",", ".")
        if not valeur:
            return None
    try:
        nombre = float(valeur)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(nombre):
        return None
    return nombre


def _premiere_valeur_reelle(donnees, cles, minimum=None):
    """Retourne (valeur, champ_source) sans fabriquer de valeur."""
    if not isinstance(donnees, dict):
        return None, None
    for cle in cles:
        valeur = _nombre_reel(donnees.get(cle))
        if valeur is None:
            continue
        if minimum is not None and valeur < minimum:
            continue
        return valeur, cle
    return None, None


def extraire_positions(musique):
    """Extrait la musique PMU en conservant aussi les issues défavorables.

    Les codes 0a, Da, Aa, Ta et Ra étaient auparavant ignorés, ce qui
    pouvait surestimer la forme récente. Ils sont représentés par 10,
    valeur proxy correspondant à un résultat hors du Top 9.
    """
    if not musique:
        return []

    texte = str(musique).upper()
    tokens = re.findall(r"(\d{1,2}|D|A|T|R)(?:[A-Z])?", texte)
    positions = []
    for token in tokens:
        if token in {"D", "A", "T", "R"}:
            positions.append(10)
            continue
        try:
            valeur = int(token)
        except (TypeError, ValueError):
            continue
        if valeur == 0:
            positions.append(10)
        elif valeur > 0:
            positions.append(valeur)
    return positions


# =====================================
# FORME
# =====================================

def calculer_forme(positions):
    if not positions:
        return 5.0

    recentes = positions[:5]
    moyenne = sum(recentes) / len(recentes)
    return limiter_score(10.0 - moyenne)


# =====================================
# REGULARITE
# =====================================

def calculer_regularite(positions):
    """
    CORRECTION (cahier des charges, section 4) : "distinguer bonne
    régularité et régularité médiocre". L'ancienne formule ne mesurait
    que l'écart-type des positions — un cheval qui finit constamment
    8e-9e-8e-9e-8e (très régulier, mais médiocre) obtenait exactement le
    même score qu'un cheval qui finit constamment 1er-2e-1er-2e-1er
    (très régulier ET bon). La régularité combine désormais deux
    composantes à parts égales : la constance (écart-type, formule
    d'origine inchangée) ET la qualité de la moyenne obtenue (finir
    régulièrement devant vaut mieux que finir régulièrement derrière).
    """
    if len(positions) < 2:
        return 5.0

    recentes = positions[:8]
    moyenne = sum(recentes) / len(recentes)

    variance = sum(
        (position - moyenne) ** 2
        for position in recentes
    ) / len(recentes)

    ecart_type = math.sqrt(variance)
    constance = limiter_score(10.0 - ecart_type)

    # Qualité de la moyenne : 1re place moyenne -> 10, 10e place moyenne -> 1.
    qualite_moyenne = limiter_score(10.0 - (moyenne - 1.0))

    return round((constance + qualite_moyenne) / 2.0, 2)


# =====================================
# EXPERIENCE
# =====================================

def calculer_experience(nombre_courses):
    try:
        nombre_courses = float(nombre_courses or 0)
    except (TypeError, ValueError):
        nombre_courses = 0

    return limiter_score(nombre_courses / 10.0)


# =====================================
# NORMALISATION
# =====================================

def normaliser(valeur, minimum, maximum):
    try:
        valeur = float(valeur)
        minimum = float(minimum)
        maximum = float(maximum)
    except (TypeError, ValueError):
        return 5.0

    if maximum == minimum:
        return 5.0

    score = ((valeur - minimum) / (maximum - minimum)) * 10.0
    return limiter_score(score)


# =====================================
# EXTRACTION COTE
# =====================================

def _extraire_nom_personne(valeur):
    if isinstance(valeur, str):
        return valeur.strip()

    if isinstance(valeur, dict):
        for cle in (
            "nom",
            "nomComplet",
            "libelle",
            "identite",
            "nomPrenom",
        ):
            valeur_nom = valeur.get(cle)
            if valeur_nom:
                return str(valeur_nom).strip()

        prenom = valeur.get("prenom") or ""
        nom = valeur.get("nom") or ""
        resultat = f"{prenom} {nom}".strip()
        if resultat:
            return resultat

    return ""


def _extraire_valeur_numerique(valeur):
    if isinstance(valeur, (int, float)):
        return float(valeur)

    if isinstance(valeur, dict):
        for cle in (
            "rapport",
            "rapportDirect",
            "rapportProbable",
            "cote",
            "valeur",
        ):
            resultat = _extraire_valeur_numerique(valeur.get(cle))
            if resultat is not None:
                return resultat

    if isinstance(valeur, str):
        texte = valeur.replace(",", ".").strip()
        try:
            return float(texte)
        except (TypeError, ValueError):
            return None

    return None


def obtenir_cote_avec_source(participant):
    """Retourne la cote PMU brute et le champ exact qui l'a fournie."""
    for cle in (
        "dernierRapportDirect",
        "rapportDirect",
        "dernierRapport",
        "coteProbable",
        "cote",
        "rapport",
    ):
        valeur = _extraire_valeur_numerique(participant.get(cle))
        if valeur is not None and math.isfinite(valeur) and valeur > 0:
            return valeur, cle
    return None, None


def obtenir_cote(participant):
    # Fonction historique conservée pour tous les modules existants.
    return obtenir_cote_avec_source(participant)[0]


# =====================================
# SCORES COTES
# =====================================

def calculer_scores_cotes(participants):
    cotes = []

    for participant in participants:
        cote = obtenir_cote(participant)
        if cote is not None:
            cotes.append(cote)

    if not cotes:
        return {}

    minimum = min(cotes)
    maximum = max(cotes)
    resultats = {}

    for participant in participants:
        numero = participant.get("numPmu")
        cote = obtenir_cote(participant)

        if cote is None:
            resultats[numero] = {
                "score": 5.0,
                "cote": None,
                "cote_reelle": False,
                "source_cote": None,
            }
            continue

        if maximum == minimum:
            score = 5.0
        else:
            score = ((maximum - cote) / (maximum - minimum)) * 10.0

        _, source_cote = obtenir_cote_avec_source(participant)
        resultats[numero] = {
            "score": limiter_score(score),
            "cote": cote,
            "cote_reelle": True,
            "source_cote": source_cote,
        }

    return resultats


# =====================================
# SCORES GAINS
# =====================================

def obtenir_gains_avec_source(participant):
    """Retourne les gains de carrière réels, ou None si le champ manque.

    Un zéro explicitement transmis est conservé comme donnée réelle ; une
    absence ne doit jamais être transformée en zéro ni pénaliser le cheval.
    """
    if not isinstance(participant, dict):
        return None
    gains_data = participant.get("gainsParticipant")
    if not isinstance(gains_data, dict):
        return None
    valeur = _nombre_reel(gains_data.get("gainsCarriere"))
    return valeur if valeur is not None and valeur >= 0 else None


def obtenir_gains(participant):
    """Compatibilité historique : renvoie 0 si les gains sont absents."""
    valeur = obtenir_gains_avec_source(participant)
    return float(valeur) if valeur is not None else 0.0


def calculer_scores_gains(participants):
    """Normalise uniquement les gains réellement fournis par PMU.

    Les chevaux sans cette statistique sont absents du dictionnaire : le
    transformateur leur attribue ensuite une valeur neutre 5/10 et conserve
    l'information manquante dans les métadonnées.
    """
    valeurs_connues = [
        valeur for p in participants
        if (valeur := obtenir_gains_avec_source(p)) is not None
    ]
    if not valeurs_connues:
        return {}

    minimum = min(valeurs_connues)
    maximum = max(valeurs_connues)
    resultats = {}
    for participant in participants:
        numero = participant.get("numPmu")
        gains = obtenir_gains_avec_source(participant)
        if numero is None or gains is None:
            continue
        resultats[numero] = normaliser(gains, minimum, maximum)
    return resultats


# =====================================
# TERRAIN
# =====================================

def obtenir_terrain(course):
    penetrometre = course.get("penetrometre", {})

    if isinstance(penetrometre, dict):
        return penetrometre.get("intitule", "Non disponible")

    return "Non disponible"


# =====================================
# EXTRACTION NOMBRE DE COURSES
# =====================================

def obtenir_nombre_courses_avec_source(participant):
    """Retourne (nombre, donnée_réelle, champ_source).

    Un zéro explicitement transmis par PMU est une vraie information.
    Une clé absente, vide ou illisible est une donnée manquante.
    """
    cles = ("nombreCourses", "nombreCoursesCarriere", "nbCourses")
    valeur, source = _premiere_valeur_reelle(participant, cles, minimum=0)
    if valeur is None:
        return 0, False, None
    if valeur.is_integer():
        valeur = int(valeur)
    return valeur, True, source


def obtenir_nombre_courses(participant):
    # Fonction historique conservée : 0 reste renvoyé si le champ est absent.
    return obtenir_nombre_courses_avec_source(participant)[0]


# =====================================
# TRANSFORMATION PARTICIPANT
# =====================================

def transformer_participant(
    participant,
    course,
    scores_cotes,
    scores_gains,
):
    numero = participant.get("numPmu")
    nom = participant.get("nom", "")
    age = participant.get("age", 0)
    sexe = participant.get("sexe", "")

    if str(sexe).upper() == "HONGRES":
        sexe = "M"

    jockey = _extraire_nom_personne(
        participant.get("driver")
        or participant.get("jockey")
        or participant.get("pilote")
        or participant.get("conducteur")
    )

    entraineur = _extraire_nom_personne(
        participant.get("entraineur")
        or participant.get("trainer")
        or participant.get("entraineurNom")
    )

    musique = participant.get("musique", "")
    performances = extraire_positions(musique)
    forme = calculer_forme(performances)
    regularite = calculer_regularite(performances)
    forme_reelle = bool(performances)
    regularite_reelle = len(performances) >= 2

    gains_reel = numero in scores_gains
    gains = scores_gains.get(numero, 5.0)
    gains_carriere_brute = obtenir_gains_avec_source(participant)

    cote_data = scores_cotes.get(numero, {})
    cote = cote_data.get("score", 5.0)
    cote_brute = cote_data.get("cote")
    cote_reelle = bool(cote_data.get("cote_reelle", cote_brute is not None))
    source_cote = cote_data.get("source_cote") if cote_reelle else None

    nombre_courses, experience_reelle, source_experience = (
        obtenir_nombre_courses_avec_source(participant)
    )
    # Une absence de statistique n'est pas synonyme de zéro course.
    # Le zéro explicite reste une information réelle et conserve son score 0.
    experience = calculer_experience(nombre_courses) if experience_reelle else 5.0

    # Distance et terrain individuels restent volontairement absents :
    # les anciennes valeurs fictives à 5.0 ne sont pas réintroduites.
    jockey_score = 5.0
    jockey_score_reel = False
    taux_jockey_brut = None
    source_jockey = None
    for cle in (
        "reussiteJockey", "reussiteDriver", "tauxReussiteJockey",
        "tauxReussiteDriver", "pourcentageReussiteJockey", "pourcentageReussiteDriver"
    ):
        valeur_brute = participant.get(cle)
        valeur = _nombre_reel(valeur_brute)
        if valeur is not None and valeur >= 0:
            taux_jockey_brut = valeur
            source_jockey = cle
            jockey_score = limiter_score(valeur / 10.0 if valeur > 10 else valeur)
            jockey_score_reel = True
            break

    terrain_info = obtenir_terrain(course)

    corde = participant.get("placeCorde")
    try:
        corde = int(corde) if corde not in (None, "") else None
    except (TypeError, ValueError):
        corde = None

    deferre = normaliser_deferrage(participant.get("deferre"))

    gains_reels = gains_carriere_brute is not None

    criteres_manquants = []
    if not forme_reelle:
        criteres_manquants.append("forme")
    if not cote_reelle:
        criteres_manquants.append("cote")
    if not experience_reelle:
        criteres_manquants.append("experience")
    if not jockey_score_reel:
        criteres_manquants.append("jockey_score")
    if not gains_reel:
        criteres_manquants.append("gains")

    # La confiance historique reste inchangée pour ne pas modifier son sens
    # dans les interfaces et classements déjà en production.
    confiance_donnees = round(
        (int(forme_reelle) + int(jockey_score_reel) + int(cote_reelle) + int(gains_reel)) / 4 * 100
    )

    confiance_donnees_criteres = round(
        (int(forme_reelle) + int(cote_reelle) + int(experience_reelle) + int(jockey_score_reel)) / 4 * 100
    )

    tracabilite = {
        "version": VERSION_SOURCE_PMU,
        "source_course": "pmu_live",
        "forme": {
            "reelle": forme_reelle,
            "source": "musique" if forme_reelle else None,
            "musique_brute": musique if forme_reelle else None,
            "nombre_performances": len(performances),
        },
        "regularite": {
            "reelle": regularite_reelle,
            "source": "musique" if regularite_reelle else None,
        },
        "cote": {
            "reelle": cote_reelle,
            "source": source_cote,
            "valeur_brute": cote_brute,
        },
        "experience": {
            "reelle": experience_reelle,
            "source": source_experience,
            "nombre_courses_brut": nombre_courses if experience_reelle else None,
        },
        "jockey": {
            "score_reel": jockey_score_reel,
            "source": source_jockey,
            "taux_reussite_brut": taux_jockey_brut,
        },
    }

    return {
        "numero": numero,
        "nom": nom,
        "age": age,
        "sexe": sexe,
        "jockey": jockey,
        "entraineur": entraineur,
        "performances": performances,
        "forme": forme,
        "regularite": regularite,
        "gains": gains,
        "jockey_score": jockey_score,
        "cote": cote,
        "cote_brute": cote_brute,
        # Champ historique conservé au format numérique attendu par les
        # anciens écrans ; le nouveau champ ci-dessous distingue l'absence.
        "gains_carriere_brute": obtenir_gains(participant),
        "gains_carriere_valeur_reelle": gains_carriere_brute,
        "cote_score": cote,
        "jockey_score_source": jockey_score,
        # Un taux réel de 50 % donne un score 5/10 : il ne doit pas être
        # confondu avec la valeur neutre utilisée quand la statistique manque.
        "reussite_jockey": (jockey_score * 10.0 if jockey_score_reel else None),
        "terrain_info": terrain_info,
        "experience": experience,
        "musique_brute": musique,
        "corde": corde,
        "deferre": deferre,
        "confiance_donnees": confiance_donnees,

        # Métadonnées V38 additives : les champs opérationnels historiques
        # ci-dessus restent disponibles avec leur nom et leur comportement.
        "forme_reelle": forme_reelle,
        "regularite_reelle": regularite_reelle,
        "nombre_performances": len(performances),
        "source_forme": "musique" if forme_reelle else None,
        "cote_reelle": cote_reelle,
        "source_cote": source_cote,
        "experience_reelle": experience_reelle,
        "nombre_courses_carriere_brute": nombre_courses if experience_reelle else None,
        "source_experience": source_experience,
        "jockey_score_reel": jockey_score_reel,
        "taux_reussite_jockey_brut": taux_jockey_brut,
        "source_jockey": source_jockey,
        "gains_reels": gains_reels,
        "confiance_donnees_criteres": confiance_donnees_criteres,
        "criteres_donnees_manquantes": criteres_manquants,
        "tracabilite_donnees": tracabilite,
    }


def normaliser_deferrage(valeur):
    """Normalise la donnée brute de déferrage PMU vers un code court stable :
    "D4" (déferré des 4 pieds), "DA" (antérieurs), "DP" (postérieurs),
    ou "" si non déferré / donnée absente. N'invente jamais un déferrage :
    en l'absence de donnée exploitable, retourne "" (aucun bonus)."""
    if valeur in (None, "", False):
        return ""
    if valeur is True:
        return "D4"  # booléen simple selon les versions de l'API : déferrage générique
    texte = str(valeur).strip().upper()
    if not texte or texte in ("NON_DEFERRE", "FERRE", "FERRE_PARTOUT", "NON", "AUCUN"):
        return ""
    a_antérieurs = "ANTERIEUR" in texte or texte in ("DA", "D_ANT")
    a_posterieurs = "POSTERIEUR" in texte or texte in ("DP", "D_POST")
    if (a_antérieurs and a_posterieurs) or "4" in texte or "TOUT" in texte:
        return "D4"
    if a_antérieurs:
        return "DA"
    if a_posterieurs:
        return "DP"
    return ""


# =====================================
# EXTRACTION INFOS COURSE
# =====================================

def obtenir_hippodrome(course):
    for cle in (
        "hippodrome",
        "hippodromeLibelle",
        "hippodromeNom",
        "lieu",
        "site",
    ):
        valeur = course.get(cle, "")

        if isinstance(valeur, dict):
            valeur = (
                valeur.get("libelleLong")
                or valeur.get("libelleCourt")
                or valeur.get("libelle")
                or valeur.get("nom")
                or valeur.get("label")
                or ""
            )

        if valeur:
            return str(valeur).strip()

    return "Non disponible"


def obtenir_discipline(course):
    discipline = course.get("discipline", "")

    if isinstance(discipline, dict):
        discipline = (
            discipline.get("libelle")
            or discipline.get("nom")
            or ""
        )

    # PMU distingue "discipline" (ex: "TROT") de "specialite" (ex: "ATTELE"
    # ou "MONTE") — deux champs séparés. Sans specialite, "TROT" seul ne
    # permet pas de distinguer Attelé de Monté. Combinés, la classification
    # par discipline (scoring.py) peut différencier les deux réellement.
    specialite = course.get("specialite", "")
    if isinstance(specialite, dict):
        specialite = specialite.get("libelle") or specialite.get("nom") or ""

    if specialite and str(specialite).strip():
        return f"{discipline}_{specialite}".strip("_")

    return discipline


# =====================================
# TRANSFORMATION COURSE
# =====================================

def extraire_non_partants(course, participants):
    non_partants = set()

    for participant in participants:
        if not isinstance(participant, dict):
            continue

        statut = str(
            participant.get("statut")
            or participant.get("statutParticipant")
            or participant.get("status")
            or participant.get("statutPmu")
            or ""
        ).upper().replace("-", "_").replace(" ", "_")

        indicateur_np = (
            participant.get("nonPartant") is True
            or participant.get("non_partant") is True
            or participant.get("nonPartant") == 1
            or participant.get("non_partant") == 1
        )

        if indicateur_np or "NON_PARTANT" in statut or statut in {"NP", "N_P", "NONPARTANT"}:
            numero = participant.get("numPmu") or participant.get("numero")
            if numero is not None:
                non_partants.add(numero)

    for incident in course.get("incidents", []) or []:
        if (
            isinstance(incident, dict)
            and str(incident.get("type", "")).upper().replace("-", "_") in {"NON_PARTANT", "NONPARTANT", "NP"}
        ):
            for numero in incident.get("numeroParticipants", []) or []:
                non_partants.add(numero)

    return sorted(non_partants)


def transformer_course(course, participants):
    if not participants:
        return None

    scores_cotes = calculer_scores_cotes(participants)
    scores_gains = calculer_scores_gains(participants)

    non_partants = extraire_non_partants(course, participants)

    chevaux = []

    for participant in participants:
        cheval = transformer_participant(
            participant,
            course,
            scores_cotes,
            scores_gains,
        )

        if cheval.get("numero") is not None:
            chevaux.append(cheval)

    if not chevaux:
        return None

    date_course = (
        course.get("date")
        or course.get("dateCourse")
        or ""
    )

    reunion = (
        course.get("numReunion")
        or course.get("reunion")
        or ""
    )

    course_numero = (
        course.get("numOrdre")
        or course.get("numCourse")
        or course.get("numero")
        or ""
    )

    heure_depart = (
        course.get("heureDepart")
        or course.get("heureDepartCourse")
        or course.get("heure")
        or course.get("heureDepartPrevue")
        or ""
    )

    return {
        "course": course.get(
            "libelle",
            course.get("nom", "Course"),
        ),
        "pmu_id": (
            course.get("id")
            or course.get("courseId")
            or course.get("idCourse")
            or course.get("identifiant")
            or course.get("numCourseId")
        ),
        "identifiant_pmu": (
            course.get("id")
            or course.get("courseId")
            or course.get("idCourse")
            or course.get("identifiant")
            or course.get("numCourseId")
        ),
        "date": date_course,
        "reunion": reunion,
        "course_numero": course_numero,
        "heure_depart": heure_depart,
        "horaires": {"depart": heure_depart, "arret_des_jeux": ""},
        "hippodrome": obtenir_hippodrome(course),
        "discipline": obtenir_discipline(course),
        "distance_course": (
            course.get("distance")
            or course.get("distanceCourse")
            or course.get("distanceMetres")
            or ""
        ),
        "allocation": course.get(
            "montantPrix",
            course.get("allocation", ""),
        ),
        "chevaux": chevaux,
        "non_partants": non_partants,
        "plus_joues": [],
        "source_plus_joues": "non disponible via API PMU",
        "source": "pmu_live",
        "version_source": VERSION_SOURCE_PMU,
        "tracabilite_active": True,
        "qualite_donnees": {
            "cotes": "reelles" if any(c.get("cote_brute") is not None for c in chevaux) else "indisponibles",
            "forme": "extraite_de_la_musique",
            "jockey_driver_stats": "fournies_si_presentes_par_source",
            "terrain_individuel": "non_documente_si_absent",
            "distance_individuelle": "non_documentee_si_absente",
            "experience": "champ_pmu_verifie_ou_absent_explicitement",
            "valeurs_defaut": "identifiees_par_cheval_dans_tracabilite_donnees",
        },
    }


# =====================================
# RECUPERATION PROGRAMME
# =====================================

_domaine_pmu_actif = None  # mémorise le domaine qui a fonctionné la dernière fois


def recuperer_programme(date, reunion=None):
    global _domaine_pmu_actif
    date = normaliser_date(date)

    def _construire_url(base):
        if reunion is None:
            return base + f"/{date}"
        reunion_numero = str(reunion).upper().replace("R", "").strip()
        if not reunion_numero.isdigit():
            return None
        return base + f"/{date}/R{reunion_numero}"

    # On essaie d'abord le domaine qui a fonctionné la dernière fois (le cas
    # normal, rapide), puis les autres candidats seulement si besoin.
    candidats = PMU_DOMAINES_CANDIDATS
    if _domaine_pmu_actif and _domaine_pmu_actif in candidats:
        candidats = [_domaine_pmu_actif] + [d for d in candidats if d != _domaine_pmu_actif]

    reunion_numero_txt = str(reunion).upper().replace("R", "").strip() if reunion is not None else None
    if reunion is not None and not (reunion_numero_txt and reunion_numero_txt.isdigit()):
        return None

    derniere_erreur = None
    for base in candidats:
        url = _construire_url(base)
        if not url:
            return None
        try:
            response = requests.get(
                url,
                params={"specialisation": "INTERNET"},
                timeout=TIMEOUT,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                },
            )
            response.raise_for_status()
            donnees = response.json()

            if not isinstance(donnees, dict):
                derniere_erreur = "réponse JSON inattendue"
                continue

            _domaine_pmu_actif = base  # ce domaine fonctionne, on le privilégiera la prochaine fois
            return donnees

        except Exception as erreur:
            derniere_erreur = erreur
            continue

    if reunion is not None:
        print(f"Erreur programme PMU R{reunion_numero_txt} (tous domaines) :", derniere_erreur)
    else:
        print(f"Erreur programme PMU {date} (tous domaines) :", derniere_erreur)
    return None


# =====================================
# RECHERCHE REUNION ET COURSE
# =====================================

def trouver_reunion(programme, reunion):
    if not programme or not isinstance(programme, dict):
        return None

    code_reunion = str(reunion or "").upper().strip()

    if not code_reunion:
        return None

    if not code_reunion.startswith("R"):
        code_reunion = f"R{code_reunion}"

    numero_recherche = code_reunion[1:]

    numero = str(
        programme.get("numOfficiel")
        or programme.get("numReunion")
        or programme.get("numero")
        or ""
    ).strip()

    if numero and numero == numero_recherche:
        return programme

    reunions = programme.get("reunions") or programme.get("programme", {}).get("reunions", [])
    if isinstance(reunions, list):
        for r_item in reunions:
            if isinstance(r_item, dict):
                r_num = str(r_item.get("numOfficiel") or r_item.get("numReunion") or r_item.get("numero") or "").strip()
                if r_num == numero_recherche:
                    return r_item

    if isinstance(programme.get("courses"), list):
        return programme

    return None


def trouver_course(reunion_data, course_numero):
    if not reunion_data:
        return None

    courses = reunion_data.get("courses", [])

    if not isinstance(courses, list):
        return None

    numero_recherche = str(course_numero or "").upper().strip()

    if numero_recherche.startswith("C"):
        numero_recherche = numero_recherche[1:]

    for course in courses:
        if not isinstance(course, dict):
            continue

        numero = (
            course.get("numOrdre")
            or course.get("numCourse")
            or course.get("numero")
        )

        if str(numero).strip() == numero_recherche:
            return course

    return None


# =====================================
# RECUPERATION PARTICIPANTS
# =====================================

def recuperer_participants(date, reunion, course_numero):
    if reunion is None or course_numero is None:
        return []

    date = normaliser_date(date)

    reunion_numero = (
        str(reunion)
        .upper()
        .replace("R", "")
        .strip()
    )

    course_numero = (
        str(course_numero)
        .upper()
        .replace("C", "")
        .strip()
    )

    if not reunion_numero.isdigit() or not course_numero.isdigit():
        return []

    global _domaine_pmu_actif
    candidats = PMU_DOMAINES_CANDIDATS
    if _domaine_pmu_actif and _domaine_pmu_actif in candidats:
        candidats = [_domaine_pmu_actif] + [d for d in candidats if d != _domaine_pmu_actif]

    for base in candidats:
        url = (
            f"{base}/"
            f"{date}/"
            f"R{reunion_numero}/"
            f"C{course_numero}/"
            f"participants"
        )

        try:
            response = requests.get(
                url,
                params={"specialisation": "INTERNET"},
                timeout=TIMEOUT,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                },
            )

            response.raise_for_status()
            donnees = response.json()

            resultat = None
            if isinstance(donnees, dict):
                participants = donnees.get("participants", [])
                if isinstance(participants, list):
                    resultat = participants
            elif isinstance(donnees, list):
                resultat = donnees

            if resultat is not None:
                _domaine_pmu_actif = base
                return resultat

        except Exception as erreur:
            print(f"Erreur participants PMU ({base}) :", erreur)
            continue

    return []


# =====================================
# DETECTION QUINTE+ FIABILISEE
# =====================================

def _nombre_partants(course):
    if not isinstance(course, dict):
        return 0

    for cle in (
        "nombreDeclaresPartants",
        "nombrePartants",
        "nbPartants",
    ):
        valeur = course.get(cle)
        try:
            if valeur not in (None, ""):
                return int(valeur)
        except (TypeError, ValueError):
            pass

    participants = course.get("participants")
    if isinstance(participants, list):
        return len(participants)

    return 0


def _texte_contient_quinte(valeur):
    if valeur is None:
        return False

    if isinstance(valeur, dict):
        for cle, contenu in valeur.items():
            cle_texte = str(cle).upper()
            if "QUINTE" in cle_texte or "Q5" in cle_texte or "5PLUS" in cle_texte:
                return True
            if isinstance(contenu, (str, list, dict)):
                if _texte_contient_quinte(contenu):
                    return True
        return False

    if isinstance(valeur, list):
        return any(_texte_contient_quinte(item) for item in valeur)

    texte = str(valeur).upper()
    return "QUINTE" in texte or "Q5" in texte or "5PLUS" in texte or "E_QUINTE" in texte


def _extraire_types_paris(course):
    if not isinstance(course, dict):
        return []

    for cle in (
        "paris",
        "parisPMU",
        "typesParis",
        "listePari",
    ):
        valeur = course.get(cle)
        if isinstance(valeur, list):
            return valeur

    return []


def _contient_quinte(course):
    """
    Detection securisee du Quinte+ :
    1. Booleens et drapeaux explicites (quintePlus, evenement, grandPrix)
    2. Types de paris
    3. Nom et libelle de la course
    Ne renvoie pas False prematurement.
    """
    if not isinstance(course, dict):
        return False

    # 1. Champs booleens directs
    for flag in ("quintePlus", "quinte", "evenement", "grandPrix", "isQuinte"):
        if course.get(flag) is True:
            return True

    # 2. Recherche dans les types de paris
    types_paris = _extraire_types_paris(course)
    if types_paris:
        for pari in types_paris:
            if _texte_contient_quinte(pari):
                return True

    # 3. Nombre de partants minimum
    nombre_partants = _nombre_partants(course)
    if nombre_partants > 0 and nombre_partants < PARTANTS_MINIMUM_QUINTE:
        return False

    # 4. Libelles de la course
    champs_identification = (
        "libelle",
        "nom",
        "libelleCourt",
        "libelleLong",
        "typeCourse",
        "conditionModifiee",
        "statutEvenement",
    )

    for cle in champs_identification:
        valeur = course.get(cle)
        if isinstance(valeur, str) and _texte_contient_quinte(valeur):
            return True

    return False


# =====================================
# RECHERCHE QUINTE+ DU JOUR
# =====================================

def trouver_quinte_du_jour(date):
    """
    Parcourt les reunions et retourne (programme, reunion, course) pour la
    course réellement étiquetée Quinté+ par PMU ce jour-là.

    CORRECTION : ne contient plus de repli silencieux vers une course
    quelconque (ex. R1C1) présentée à tort comme le Quinté+. Si aucune
    course n'est réellement étiquetée Quinté+, retourne (None, None, None) —
    voir plus bas pour ce que cela déclenche en aval.
    """
    date = normaliser_date(date)

    # 1. Essai via le programme global du jour
    prog_global = recuperer_programme(date)
    if prog_global:
        reunions = prog_global.get("reunions") or prog_global.get("programme", {}).get("reunions", [])
        if isinstance(reunions, list):
            for reunion_obj in reunions:
                if not isinstance(reunion_obj, dict):
                    continue
                num_r = reunion_obj.get("numOfficiel") or reunion_obj.get("numReunion") or reunion_obj.get("numero")
                code_r = f"R{num_r}" if num_r else None
                courses = reunion_obj.get("courses", [])
                if isinstance(courses, list):
                    for course in courses:
                        if isinstance(course, dict) and _contient_quinte(course):
                            return prog_global, code_r or "R1", course

    # 2. Parcours individuel R1 Ã  R12
    premiere_course_fallback = None

    for numero_reunion in range(1, 13):
        reunion = f"R{numero_reunion}"
        programme = recuperer_programme(date, reunion)

        if not programme:
            continue

        reunion_data = trouver_reunion(programme, reunion)
        if not reunion_data:
            continue

        courses = reunion_data.get("courses", [])
        if not isinstance(courses, list):
            continue

        for course in courses:
            if not isinstance(course, dict):
                continue

            # On garde une reference sur la premiere course valide pour le secours
            if premiere_course_fallback is None:
                premiere_course_fallback = (programme, reunion, course)

            if _contient_quinte(course):
                return programme, reunion, course

    # CORRECTION : l'ancien comportement substituait silencieusement la
    # première course trouvée (souvent R1C1) à la place d'un vrai Quinté+
    # absent, et la présentait à l'utilisateur comme si c'en était un —
    # sans aucun signal distinctif. Interdit explicitement par le cahier
    # des charges : "ne jamais fabriquer un faux Quinté+". Quand aucune
    # course n'est réellement étiquetée Quinté+ ce jour-là, on retourne
    # honnêtement (None, None, None) ; charger_course_pmu() en aval
    # renvoie alors None, ce qui déclenche le mécanisme déjà existant de
    # repli vers les données de démonstration — avec son bandeau
    # d'avertissement explicite côté frontend — au lieu d'un mensonge
    # silencieux.
    if premiere_course_fallback:
        print(
            f"Aucune course explicitement étiquetée Quinté+ trouvée pour {date} "
            f"(une course existe bien, réunion {premiere_course_fallback[1]}, "
            f"mais n'est pas marquée Quinté+ — non utilisée)."
        )

    return None, None, None


# =====================================
# CHARGEMENT COURSE PMU
# =====================================

def charger_course_pmu(
    date=None,
    reunion=None,
    course_numero=None,
):
    try:
        date = normaliser_date(date)

        # MODE AUTOMATIQUE QUINTE+
        if reunion is None and course_numero is None:
            programme, reunion_trouvee, course = trouver_quinte_du_jour(date)

            if not course:
                print("Aucun Quinte+ PMU trouve pour", date)
                return None

            reunion = reunion_trouvee
            course_numero = (
                course.get("numOrdre")
                or course.get("numCourse")
                or course.get("numero")
            )

        # MODE COURSE PRECISE
        else:
            if reunion is None or course_numero is None:
                return None

            programme = recuperer_programme(date, reunion)
            if not programme:
                return None

            reunion_data = trouver_reunion(programme, reunion)
            if not reunion_data:
                print("Reunion PMU introuvable :", reunion)
                return None

            course = trouver_course(reunion_data, course_numero)
            if not course:
                print("Course PMU introuvable :", course_numero)
                return None

        # RECUPERATION PARTICIPANTS
        participants = recuperer_participants(date, reunion, course_numero)

        if not participants:
            print("Aucun participant PMU trouve pour", reunion, course_numero)
            return None

        # TRANSFORMATION
        resultat = transformer_course(course, participants)

        if not resultat:
            return None

        resultat["reunion"] = reunion
        resultat["course_numero"] = course_numero

        if not resultat.get("date"):
            resultat["date"] = date
        if not resultat.get("cle_pmu") and date and reunion and course_numero:
            resultat["cle_pmu"] = f"{date}|{reunion}|{course_numero}"

        return resultat

    except Exception as erreur:
        print("Erreur chargement course PMU :", erreur)
        return None


# =====================================
# ARRIVEE REELLE D'UNE COURSE PASSEE
# =====================================

def recuperer_arrivee_pmu(date, reunion, course_numero):
    date = normaliser_date(date)
    programme = recuperer_programme(date, reunion)

    if not programme:
        return None

    reunion_data = trouver_reunion(programme, reunion)
    if not reunion_data:
        return None

    course = trouver_course(reunion_data, course_numero)
    if not course:
        return None

    ordre_brut = course.get("ordreArrivee")
    if not ordre_brut:
        return None

    arrivee = []
    for groupe in ordre_brut:
        if isinstance(groupe, list):
            arrivee.extend(groupe)
        else:
            arrivee.append(groupe)

    return arrivee


# =====================================
# TEST
# =====================================

if __name__ == "__main__":
    print("AZ Turf Pro - Source PMU (CorrigÃ©)")
    print("Module chargÃ© correctement.")

    date_test = datetime.now().strftime("%d%m%Y")
    resultat = charger_course_pmu(date_test)

    if resultat:
        print("âœ… Connexion PMU disponible !")
        print("Course trouvÃ©e :", resultat.get("course"))
        print("RÃ©union/Course :", resultat.get("reunion"), "C" + str(resultat.get("course_numero")))
        print("Partants :", len(resultat.get("chevaux", [])))
    else:
        print("âŒ PMU indisponible ou aucune course trouvÃ©e.")
