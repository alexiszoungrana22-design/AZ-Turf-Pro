# =====================================
# AZ TURF PRO
# API
# Analyse + Premium
# =====================================
#
# CORRECTIONS APPORTEES A CETTE VERSION (rien d'autre n'a change) :
# V36 : /api/archive/courses est désormais réservé aux administrateurs.
# V37 : export d'audit en lecture seule (offset, format=audit, rapport de doublons).
#
# 1. charger_course() ne fige plus reunion="R1"/course_numero="C1"
#    en dur : ces valeurs sont desormais laissees a
#    charger_course_pmu(), qui lit le vrai programme du jour et
#    choisit la premiere reunion/course reellement disponible
#    (cf. pmu_source.py corrige). Avant, meme si R1/C1 n'existait
#    pas ce jour-la, on ne le savait jamais - PMU echouait toujours
#    silencieusement et on retombait sur courses.json.
#
# 2. Quand la source reelle echoue et qu'on retombe sur
#    courses.json, la reponse de /api/analyse indique desormais
#    clairement qu'il s'agit de donnees de demonstration (source
#    "demo" + message explicite + date_demo separee de la date du
#    jour), pour ne jamais laisser croire que c'est la course
#    actuelle. Toutes les autres routes (abonnement, activation,
#    premium, admin) sont strictement inchangees.


from fastapi import APIRouter, HTTPException, Header
from fastapi.responses import StreamingResponse
import secrets
import asyncio
import re

from engine import lancer_analyse

from database import (
    creer_abonnement,
    activer_abonnement,
    valider_reference_paiement,
    verifier_premium,
    trouver_abonnement,
    lister_abonnements,
    statistiques_abonnements
)

from models import (
    AbonnementRequest,
    ActivationRequest
)

from pmu_source import charger_course_pmu, recuperer_programme, normaliser_date

from lonab_source import recuperer_journal_lonab, diagnostiquer_journal_lonab

from learning import lire_historique, mettre_a_jour_arrivee
from security import create_premium_token, verify_premium_token
from modules.chatbot_turf import repondre_assistant_turf

import json
import os
from datetime import datetime, timedelta, timezone

from modules.cotes_history import analyser_tendances_cotes
from modules.pronos_presse import analyser_consensus_presse
from modules.meteo_piste import analyser_impact_terrain
from modules.actualites_hippiques import recuperer_actualites

router = APIRouter(
    prefix="/api",
    tags=["AZ Turf"]
)


def _declencher_calibration_automatique_sans_bloquer():
    """Déclencheur additif : une erreur d'apprentissage ne bloque jamais l'API."""
    try:
        from auto_calibration import executer_calibration_automatique
        resultat = executer_calibration_automatique()
        if resultat.get("status") == "erreur":
            print("[AZ calibration automatique]", resultat.get("message", "erreur inconnue"))
        return resultat
    except Exception as erreur:
        print("[AZ calibration automatique]", str(erreur))
        return {"status": "erreur", "message": str(erreur)}


# =====================================
# CHARGEMENT COURSE LOCALE
# =====================================

def charger_course_locale():

    chemin = os.path.join(
        os.path.dirname(__file__),
        "data",
        "courses.json"
    )

    with open(
        chemin,
        "r",
        encoding="utf-8"
    ) as fichier:

        return json.load(fichier)


# =====================================
# CHARGEMENT COURSE
# PMU PRIORITAIRE + FALLBACK LOCAL
# =====================================

def charger_course():

    aujourd_hui = datetime.now()

    # Format attendu par l'API PMU
    date_pmu = aujourd_hui.strftime(
        "%d%m%Y"
    )

    # =================================
    # 1. TENTATIVE PMU
    # reunion/course_numero ne sont plus
    # fixes en dur : charger_course_pmu()
    # determine elle-meme la premiere
    # reunion/course reellement
    # disponible dans le programme du
    # jour si on ne lui impose rien.
    # =================================

    try:

        course = charger_course_pmu(
            date_pmu
        )

        if (
            course
            and isinstance(course, dict)
            and course.get("chevaux")
        ):

            print(
                "Source utilisÃ©e : PMU rÃ©el"
            )

            return course, "pmu_live"

    except Exception as erreur:

        print(
            "PMU indisponible :",
            erreur
        )

    # =================================
    # 2. FALLBACK LOCAL
    # Marque explicitement comme donnee
    # de demonstration : ne doit jamais
    # etre presentee comme la course du
    # jour.
    # =================================

    try:

        course = charger_course_locale()

        if (
            course
            and isinstance(course, dict)
            and course.get("chevaux")
        ):

            print(
                "Source utilisÃ©e : donnÃ©es locales (dÃ©mo)"
            )

            course["donnees_demo"] = True

            return course, "demo"

    except Exception as erreur:

        print(
            "Erreur chargement local :",
            erreur
        )

    return None, "none"


# =====================================
# PARTANTS — ROUTE ADDITIVE
# =====================================
def _programme_texte(value):
    """Extrait un libellé lisible des objets imbriqués renvoyés par le PMU."""
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    if isinstance(value, dict):
        for key in ("libelle", "nom", "nomHippodrome", "libelleLong", "libelleCourt", "label", "name", "valeur", "value", "code"):
            candidate = value.get(key)
            if isinstance(candidate, (str, int, float)) and str(candidate).strip():
                return str(candidate).strip()
        return ""
    return ""


def _programme_arrivee(course):
    """Extrait l'ordre d'arrivée publié par le PMU, sans créer de résultat."""
    if not isinstance(course, dict):
        return []
    brut = (
        course.get("ordreArrivee")
        or course.get("ordreArriveeOfficiel")
        or course.get("arriveeOfficielle")
        or course.get("arrivee")
        or course.get("resultat")
    )
    if not brut:
        return []
    if isinstance(brut, dict):
        brut = brut.get("ordre") or brut.get("chevaux") or brut.get("arrivee") or []
    if not isinstance(brut, list):
        brut = [brut]

    arrivee = []
    for element in brut:
        groupe = element if isinstance(element, list) else [element]
        for cheval in groupe:
            if isinstance(cheval, dict):
                numero = (cheval.get("numero") or cheval.get("numPmu")
                          or cheval.get("numeroCheval") or cheval.get("numéro"))
            else:
                numero = cheval
            if numero not in (None, ""):
                arrivee.append(str(numero).strip())
    # La page Programme ne présente que les cinq premières places.
    return arrivee[:5]


def _programme_heure(value):
    """Convertit les horodatages PMU en heure lisible, sans afficher les millisecondes."""
    if isinstance(value, dict):
        for key in ("dateHeure", "dateHeureDepart", "heureDepart", "heure", "timestamp", "value"):
            if value.get(key) not in (None, ""):
                value = value[key]
                break
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        try:
            stamp = float(value)
            if stamp > 100000000000:
                return datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%H:%M")
            if stamp > 1000000000:
                return datetime.fromtimestamp(stamp, timezone.utc).strftime("%H:%M")
        except (ValueError, OverflowError, OSError):
            return ""
    if isinstance(value, str):
        texte = value.strip()
        # Les heures déjà formatées (ex. 12h55 ou 12:55) restent inchangées.
        if texte:
            return texte
    return ""


@router.get("/programme")
def programme(date: str = None, reunion: str = None):
    """Retourne le programme officiel PMU d'une date, sans lancer le moteur AZ.

    Route additive : elle ne modifie ni /api/analyse ni le stockage PostgreSQL.
    Les champs absents de la source restent vides plutôt que d'être inventés.
    Date acceptée : YYYY-MM-DD ou DD/MM/YYYY.
    """
    date_demandee = date or datetime.now().strftime("%Y-%m-%d")
    try:
        date_pmu = normaliser_date(date_demandee)
        donnees = recuperer_programme(date_pmu, reunion=reunion)
        if not isinstance(donnees, dict):
            raise HTTPException(status_code=503, detail="Programme PMU indisponible pour cette date.")

        racine = donnees.get("programme") if isinstance(donnees.get("programme"), dict) else donnees
        reunions_source = racine.get("reunions") or donnees.get("reunions") or []
        if not isinstance(reunions_source, list):
            reunions_source = []

        reunions = []
        for r in reunions_source:
            if not isinstance(r, dict):
                continue
            numero_r = r.get("numOfficiel") or r.get("numReunion") or r.get("numero")
            code_r = (f"R{numero_r}" if numero_r not in (None, "") else "")
            courses_source = r.get("courses") if isinstance(r.get("courses"), list) else []
            courses = []
            for c in courses_source:
                if not isinstance(c, dict):
                    continue
                numero_c = c.get("numOrdre") or c.get("numCourse") or c.get("numero")
                courses.append({
                    "numero": numero_c,
                    "code": f"C{numero_c}" if numero_c not in (None, "") else "",
                    "nom": c.get("libelle") or c.get("nom") or "",
                    "heure_depart": _programme_heure(c.get("heureDepart") or c.get("heureDepartCourse") or c.get("heure") or c.get("heureDepartPrevue") or c.get("dateHeureDepart")),
                    "hippodrome": _programme_texte(c.get("hippodrome") or c.get("nomHippodrome") or r.get("hippodrome") or r.get("nomHippodrome")),
                    "discipline": c.get("discipline") or c.get("typeCourse") or "",
                    "distance": c.get("distance") or c.get("distanceCourse") or c.get("distanceMetres") or "",
                    "allocation": c.get("montantPrix") or c.get("allocation") or "",
                    "nombre_partants": c.get("nombreDeclaresPartants") or c.get("nombrePartants") or c.get("nbPartants"),
                    "statut": c.get("statut") or c.get("etat") or "",
                    "quinte": _course_est_quinte(c),
                    "arrivee_officielle": _programme_arrivee(c),
                })
            reunions.append({
                "numero": numero_r,
                "code": code_r,
                "hippodrome": _programme_texte(r.get("hippodrome") or r.get("nomHippodrome") or r.get("libelle")),
                "courses": courses,
            })

        return {
            "date": date_demandee,
            "date_pmu": date_pmu,
            "source": "pmu_live",
            "reunions": reunions,
            "nombre_reunions": len(reunions),
            "nombre_courses": sum(len(r["courses"]) for r in reunions),
        }
    except HTTPException:
        raise
    except Exception as erreur:
        print("Erreur programme PMU :", erreur)
        raise HTTPException(status_code=502, detail="Impossible de lire le programme PMU actuellement.")


@router.get("/programme/partants")
def programme_partants(date: str = None, reunion: str = None, course: str = None):
    """Retourne les chevaux réels d'une course précise du programme PMU.

    Route additive et indépendante de /api/partants : elle ne lance pas le
    moteur de pronostic, ne lit pas les données de démonstration et ne modifie
    ni les routes existantes ni le stockage.
    """
    date_demandee = date or datetime.now().strftime("%Y-%m-%d")
    if not reunion or not course:
        raise HTTPException(status_code=400, detail="Les paramètres reunion et course sont obligatoires.")

    reunion_numero = str(reunion).upper().strip()
    course_numero = str(course).upper().strip()
    if reunion_numero.startswith("R"):
        reunion_numero = reunion_numero[1:]
    if course_numero.startswith("C"):
        course_numero = course_numero[1:]
    if not reunion_numero.isdigit() or not course_numero.isdigit():
        raise HTTPException(status_code=400, detail="Réunion ou numéro de course invalide.")

    try:
        date_pmu = normaliser_date(date_demandee)
        donnees = charger_course_pmu(date_pmu, reunion_numero, course_numero)
        if not isinstance(donnees, dict) or not donnees.get("chevaux"):
            raise HTTPException(status_code=404, detail="Les partants de cette course ne sont pas disponibles auprès du PMU.")

        non_partants = [str(n) for n in (donnees.get("non_partants") or [])]
        chevaux = []
        for cheval in donnees.get("chevaux", []):
            if not isinstance(cheval, dict):
                continue
            numero = cheval.get("numero")
            chevaux.append({
                "numero": numero,
                "nom": cheval.get("nom") or "Nom non renseigné",
                "age": cheval.get("age"),
                "sexe": cheval.get("sexe") or "",
                "jockey": cheval.get("jockey") or "",
                "entraineur": cheval.get("entraineur") or "",
                "musique": cheval.get("musique_brute") or "",
                "cote": cheval.get("cote_brute"),
                "statut": "Non-partant" if str(numero) in non_partants else "Partant",
            })

        return {
            "source": "pmu_live",
            "date": date_demandee,
            "reunion": f"R{reunion_numero}",
            "course": f"C{course_numero}",
            "nom_course": donnees.get("course") or "",
            "hippodrome": donnees.get("hippodrome") or "",
            "heure_depart": donnees.get("heure_depart") or "",
            "nombre_partants": len(chevaux),
            "non_partants": non_partants,
            "chevaux": chevaux,
        }
    except HTTPException:
        raise
    except Exception as erreur:
        print("Erreur récupération partants du programme PMU :", erreur)
        raise HTTPException(status_code=502, detail="Impossible de récupérer les partants PMU actuellement.")


def _course_est_quinte(course):
    """Détection locale prudente du libellé Quinté+ pour l'affichage du programme."""
    try:
        from pmu_source import _contient_quinte
        return bool(_contient_quinte(course))
    except Exception:
        texte = " ".join(str(course.get(k) or "") for k in ("libelle", "nom", "typePari")).upper()
        return "QUINTE" in texte or "QUINTÉ" in texte


@router.get("/partants")
def partants():
    """Retourne les partants analysés sans modifier /api/analyse."""
    course, source = charger_course()
    if not course:
        raise HTTPException(status_code=503, detail="Données PMU indisponibles actuellement.")
    chevaux = course.get("chevaux", [])
    if not chevaux:
        raise HTTPException(status_code=503, detail="Aucun partant disponible.")
    try:
        resultat = lancer_analyse(
            chevaux,
            info_course={
                "date": course.get("date"),
                "reunion": course.get("reunion"),
                "course_numero": course.get("course_numero"),
                "course": course.get("course", ""),
                "hippodrome": course.get("hippodrome", ""),
                "discipline": course.get("discipline", ""),
                "distance": course.get("distance_course", ""),
                "allocation": course.get("allocation", ""),
                "heure_depart": course.get("heure_depart", ""),
                "non_partants": course.get("non_partants", []),
            },
        )
        classement = resultat.get("chevaux", []) if isinstance(resultat, dict) else []
        return [
            {
                "rang": c.get("rang"),
                "numero": c.get("numero"),
                "nom": c.get("nom"),
                "indice": c.get("indice_az"),
                "confiance": c.get("confiance"),
                "jockey": c.get("jockey", ""),
                "entraineur": c.get("entraineur", ""),
                "cote": c.get("cote_brute", c.get("rapport", "")),
                "statut": c.get("statut", ""),
                "source": source,
                "donnees_demo": source == "demo",
            }
            for c in classement
        ]
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur partants : {erreur}")


# =====================================
# ANALYSE AZ TURF
# =====================================

@router.get("/version")
def version():
    """Petit indicateur pour vérifier facilement, depuis un navigateur,
    quelle version du code est réellement déployée sur ce serveur."""
    return {
        "version": "v22-audit-fonctionnel",
        "chatbot": "modules/chatbot_turf.py — moteur AZ conservé + orchestration locale V22",
    }


@router.get("/assistant/diagnostic")
def assistant_diagnostic():
    """Confirme si les clés IA sont bien détectées par le serveur,
    SANS jamais révéler leur valeur — juste vrai/faux."""
    import os as _os
    return {
        "anthropic_key_detectee": bool(_os.getenv("ANTHROPIC_API_KEY", "").strip()),
        "openai_key_detectee": bool(_os.getenv("OPENAI_API_KEY", "").strip()),
        "provider_prioritaire": _os.getenv("AI_PROVIDER", "anthropic").strip().lower(),
    }


@router.get("/diagnostic/france-galop")
def diagnostic_france_galop():
    """Teste EN DIRECT le module France Galop (scraping best-effort,
    non garanti). Permet de vérifier depuis un navigateur si ça
    fonctionne réellement contre le site, sans risque pour le reste
    de l'application (échec silencieux garanti par le module)."""
    from france_galop_source import obtenir_complement_france_galop
    resultat = obtenir_complement_france_galop("Longchamp", "GALOP")
    return {
        "resultat": resultat,
        "succes": resultat is not None,
        "note": ("Rien n'a pu être récupéré — le module a échoué "
                 "silencieusement comme prévu, rien n'est cassé "
                 "ailleurs dans l'app." if resultat is None else
                 "Le scraping fonctionne."),
    }


@router.get("/assistant/diagnostic/test")
def assistant_diagnostic_test():
    """Tente un VRAI appel à chaque IA configurée et renvoie soit la
    réponse, soit le message d'erreur exact — pour diagnostiquer en un
    clic depuis un navigateur, sans accès aux logs serveur."""
    from modules.chatbot_turf import _appeler_claude, _appeler_openai, ANTHROPIC_API_KEY, OPENAI_API_KEY

    resultats = {}

    if ANTHROPIC_API_KEY:
        try:
            texte = _appeler_claude("Réponds juste 'OK' si tu me reçois.", [], "Test")
            resultats["anthropic"] = {"succes": True, "reponse": texte}
        except Exception as erreur:
            resultats["anthropic"] = {"succes": False, "erreur": str(erreur)}
    else:
        resultats["anthropic"] = {"succes": False, "erreur": "Clé non configurée."}

    if OPENAI_API_KEY:
        try:
            texte = _appeler_openai("Réponds juste 'OK' si tu me reçois.", [], "Test")
            resultats["openai"] = {"succes": True, "reponse": texte}
        except Exception as erreur:
            resultats["openai"] = {"succes": False, "erreur": str(erreur)}
    else:
        resultats["openai"] = {"succes": False, "erreur": "Clé non configurée."}

    return resultats


@router.get("/actualites")
def actualites(limit: int = 10):
    """Actualités hippiques live best-effort depuis des sources officielles.
    Aucun contenu n'est inventé si les sources sont indisponibles.
    """
    return recuperer_actualites(max(1, min(limit, 20)))


def _resume_qualite_donnees(classement, non_partants=None):
    """Résumé de qualité fondé uniquement sur les indicateurs de provenance réellement fournis."""
    non_partants = {str(x) for x in (non_partants or [])}
    valeurs = []
    for cheval in classement if isinstance(classement, list) else []:
        if not isinstance(cheval, dict):
            continue
        numero = str(cheval.get("numero", ""))
        statut = str(cheval.get("statut", "")).upper()
        if numero in non_partants or cheval.get("non_partant") is True or statut in {"NP", "NON_PARTANT", "NON PARTANT"}:
            continue
        valeur = cheval.get("confiance_donnees")
        try:
            if valeur is not None:
                nombre = float(valeur)
                if 0 <= nombre <= 100:
                    valeurs.append(nombre)
        except (TypeError, ValueError):
            continue
    return {
        "pourcentage": round(sum(valeurs) / len(valeurs)) if valeurs else None,
        "effectif_evalue": len(valeurs),
        "definition": "Moyenne des indicateurs confiance_donnees disponibles sur les partants. Ce n'est ni une probabilité de victoire ni une garantie de résultat."
    }


def _premium_ou_admin(authorization: str | None, admin_key: str | None) -> bool:
    """Autorise un administrateur ou un abonné ACTIF vérifié en base."""
    if _admin_key_valide(admin_key):
        return True
    if not authorization or not authorization.lower().startswith("bearer "):
        return False
    token = authorization[7:].strip()
    try:
        payload = verify_premium_token(token)
        telephone = str(payload.get("telephone", "")).strip()
        if not telephone:
            return False
        compte = verifier_premium(telephone)
        return compte.get("statut") == "ACTIF" and bool(compte.get("date_fin"))
    except HTTPException:
        return False
    except Exception:
        return False


def _retirer_donnees_premium(obj):
    """Filtre récursivement les branches Premium pour les réponses publiques."""
    cles_sensibles = {
        "premium", "vip", "selection_premium", "ticket_premium",
        "tickets_premium", "analyse_premium", "explication_premium",
        "champ_reduit_premium", "quinte_premium", "quarte_premium",
    }
    if isinstance(obj, dict):
        resultat = {}
        for cle, valeur in obj.items():
            nom = str(cle).lower()
            if nom in cles_sensibles or ("premium" in nom and nom not in {"acces_premium"}):
                continue
            resultat[cle] = _retirer_donnees_premium(valeur)
        return resultat
    if isinstance(obj, list):
        return [_retirer_donnees_premium(x) for x in obj]
    return obj


@router.get("/analyse")
def analyse(authorization: str | None = Header(default=None, alias="Authorization"),
           x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")):

    try:

        # =================================
        # 1. CHARGEMENT DES DONNÃ‰ES
        # =================================

        course, source = charger_course()

        if not course:

            raise HTTPException(
                status_code=503,
                detail=(
                    "Aucune donnÃ©e de course "
                    "disponible actuellement."
                )
            )

        # =================================
        # 2. CHEVAUX
        # =================================

        chevaux = course.get(
            "chevaux",
            []
        )

        if not chevaux:

            raise HTTPException(
                status_code=503,
                detail=(
                    "Aucun cheval trouvÃ© "
                    "dans la course."
                )
            )

        # =================================
        # 3. MOTEUR AZ
        # =================================

        resultat = lancer_analyse(
            chevaux,
            info_course={
                "date": course.get("date"),
                "reunion": course.get("reunion"),
                "course_numero": course.get("course_numero"),
                "course": course.get("course", ""),
                "hippodrome": course.get("hippodrome"),
                "discipline": course.get("discipline", ""),
                "distance": course.get("distance_course", ""),
                "allocation": course.get("allocation", ""),
                "heure_depart": course.get("heure_depart", ""),
                "horaires": course.get("horaires", {}),
                "non_partants": course.get("non_partants", []),
                "plus_joues": course.get("plus_joues", []),
            }
        )

        if not isinstance(
            resultat,
            dict
        ):
            raise Exception(
                "RÃ©ponse invalide du moteur AZ"
            )

        classement = resultat.get(
            "chevaux",
            []
        )

        if not classement:

            raise Exception(
                "Le moteur AZ n'a retournÃ© "
                "aucun classement."
            )

        # =================================
        # 4. INFORMATIONS COURSE
        # =================================

        aujourd_hui = datetime.now()

        est_demo = (source == "demo")

        date_course = (
            course.get("date")
            or aujourd_hui.strftime(
                "%Y-%m-%d"
            )
        )

        reunion = (
            course.get("reunion")
            or "R1"
        )

        course_numero = (
            course.get("course_numero")
            or "C1"
        )

        # =================================
        # 5. RÃ‰PONSE API
        # =================================

        reponse = {

            "message": (
                "Analyse AZ Turf terminÃ©e"
                if not est_demo else
                "Analyse AZ Turf terminÃ©e "
                "(donnÃ©es de dÃ©monstration, "
                "aucune course rÃ©elle "
                "disponible actuellement)"
            ),

            "source":
                source,

            # Indique explicitement au frontend
            # qu'il ne s'agit pas d'une course
            # reelle du jour, pour eviter toute
            # confusion.
            "donnees_demo":
                est_demo,

            "course":
                course.get(
                    "course",
                    "Course"
                ),

            # Le frontend (accueil.js) affiche "course" dans le titre et
            # "nom_prix" dans le sous-titre ; sans ce champ, le sous-titre
            # retombait sur "course" via son propre repli JS et affichait
            # donc deux fois le même nom de course. Référence R/C, distincte
            # du nom du prix déjà affiché juste au-dessus.
            "nom_prix":
                (f"R{reunion}/C{course_numero}" if reunion and course_numero else ""),

            "date":
                date_course,

            "reunion":
                reunion,

            "course_numero":
                course_numero,

            "heure_depart":
                course.get("heure_depart", ""),

            "horaires":
                course.get("horaires", {"depart": course.get("heure_depart", ""), "arret_des_jeux": ""}),

            "hippodrome":
                course.get(
                    "hippodrome",
                    ""
                ),

            "discipline":
                course.get(
                    "discipline",
                    ""
                ),

            "distance":
                course.get(
                    "distance_course",
                    ""
                ),

            "terrain": course.get("terrain") or course.get("etat_piste") or "",
            "meteo": course.get("meteo") or {},

            "allocation":
                course.get(
                    "allocation",
                    ""
                ),

            "non_partants":
                course.get(
                    "non_partants",
                    []
                ),

            "plus_joues":
                course.get(
                    "plus_joues",
                    []
                ),

            "source_plus_joues":
                course.get(
                    "source_plus_joues",
                    "Non disponible"
                ),

            "partants":
                len(chevaux),

            "chevaux":
                classement,

            "classement":
                classement,

            "favori": (
                classement[0]
                if classement
                else {}
            ),

            "tickets":
                resultat.get(
                    "tickets",
                    {}
                ),
            "qualite_donnees": resultat.get("qualite_donnees", {}),
            "qualite_donnees_pourcentage": _resume_qualite_donnees(
                classement, course.get("non_partants", [])
            )["pourcentage"],
            "qualite_donnees_effectif": _resume_qualite_donnees(
                classement, course.get("non_partants", [])
            )["effectif_evalue"],

        }

        if est_demo:

            reponse["avertissement"] = (
                "Ces donnÃ©es sont des donnÃ©es de "
                "dÃ©monstration figÃ©es et ne "
                "correspondent pas Ã   une course "
                "rÃ©elle du jour."
            )

        if not _premium_ou_admin(authorization, x_admin_key):
            reponse = _retirer_donnees_premium(reponse)
        return reponse

    except HTTPException:
        raise

    except Exception as erreur:

        print(
            "Erreur analyse AZ :",
            erreur
        )

        raise HTTPException(

            status_code=500,

            detail=(
                "Erreur AZ : "
                f"{str(erreur)}"
            )

        )


# =====================================
# ANALYSE D'UNE COURSE CHOISIE — ROUTE ADDITIVE
# =====================================
@router.get("/analyse/course")
def analyse_course(
    date: str = None,
    reunion: str = None,
    course: str = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    """Analyse une course précise du programme PMU avec le moteur AZ existant.

    Cette route additive ne change pas /api/analyse : elle charge uniquement
    la réunion/course demandée et transmet les chevaux au même moteur.
    Aucune donnée locale de démonstration n'est utilisée en secours.
    """
    if not reunion or not course:
        raise HTTPException(status_code=400, detail="Les paramètres reunion et course sont obligatoires.")

    reunion_numero = str(reunion).upper().strip().removeprefix("R")
    course_numero = str(course).upper().strip().removeprefix("C")
    if not reunion_numero.isdigit() or not course_numero.isdigit():
        raise HTTPException(status_code=400, detail="Réunion ou numéro de course invalide.")

    date_demandee = date or datetime.now().strftime("%Y-%m-%d")
    try:
        date_pmu = normaliser_date(date_demandee)
        course_data = charger_course_pmu(date_pmu, reunion_numero, course_numero)
        if not isinstance(course_data, dict) or not course_data.get("chevaux"):
            raise HTTPException(status_code=404, detail="Les chevaux de cette course ne sont pas disponibles auprès du PMU.")

        chevaux = course_data["chevaux"]
        info_course = {
            "date": course_data.get("date") or date_pmu,
            "reunion": course_data.get("reunion") or reunion_numero,
            "course_numero": course_data.get("course_numero") or course_numero,
            "course": course_data.get("course", ""),
            "hippodrome": course_data.get("hippodrome", ""),
            "discipline": course_data.get("discipline", ""),
            "distance": course_data.get("distance_course", ""),
            "allocation": course_data.get("allocation", ""),
            "heure_depart": course_data.get("heure_depart", ""),
            "horaires": course_data.get("horaires", {}),
            "non_partants": course_data.get("non_partants", []),
            "plus_joues": course_data.get("plus_joues", []),
        }
        resultat = lancer_analyse(chevaux, info_course=info_course)
        if not isinstance(resultat, dict) or not resultat.get("chevaux"):
            raise HTTPException(status_code=502, detail="Le moteur AZ n'a pas pu établir le classement de cette course.")

        classement = resultat["chevaux"]
        reunion_finale = course_data.get("reunion") or reunion_numero
        course_finale = course_data.get("course_numero") or course_numero
        reponse = {
            "message": "Analyse AZ Turf terminée",
            "source": "pmu_live",
            "donnees_demo": False,
            "course": course_data.get("course", "Course"),
            "nom_prix": f"R{reunion_finale}/C{course_finale}",
            "date": course_data.get("date") or date_pmu,
            "reunion": reunion_finale,
            "course_numero": course_finale,
            "heure_depart": course_data.get("heure_depart", ""),
            "horaires": course_data.get("horaires", {}),
            "hippodrome": course_data.get("hippodrome", ""),
            "discipline": course_data.get("discipline", ""),
            "distance": course_data.get("distance_course", ""),
            "allocation": course_data.get("allocation", ""),
            "non_partants": course_data.get("non_partants", []),
            "plus_joues": course_data.get("plus_joues", []),
            "source_plus_joues": course_data.get("source_plus_joues", "Non disponible"),
            "partants": len(chevaux),
            "chevaux": classement,
            "classement": classement,
            "favori": classement[0],
            "tickets": resultat.get("tickets", {}),
            "qualite_donnees": resultat.get("qualite_donnees", {}),
            "qualite_donnees_pourcentage": _resume_qualite_donnees(
                classement, course_data.get("non_partants", [])
            )["pourcentage"],
            "qualite_donnees_effectif": _resume_qualite_donnees(
                classement, course_data.get("non_partants", [])
            )["effectif_evalue"],
        }

        # V34 : les analyses gratuites restent publiques, mais les branches
        # Premium sont filtrées côté serveur pour tout visiteur non autorisé.
        # Le contrôle réutilise exactement la validation V33 : token signé,
        # abonnement ACTIF vérifié en base, ou clé administrateur valide.
        if not _premium_ou_admin(authorization, x_admin_key):
            reponse = _retirer_donnees_premium(reponse)

        return reponse
    except HTTPException:
        raise
    except Exception as erreur:
        print("Erreur analyse course choisie :", erreur)
        raise HTTPException(status_code=500, detail="Erreur pendant l'analyse de la course sélectionnée.")


# =====================================
# CREATION ABONNEMENT PREMIUM
# =====================================

@router.post("/abonnement")
def abonnement(
    data: AbonnementRequest
):

    try:
        # Les tarifs officiels sont définis côté serveur : les valeurs
        # envoyées par le navigateur ne peuvent pas modifier le prix.
        offres_autorisees = {
            "Semaine": {"prix": 25000, "duree": 7},
            "1 Mois": {"prix": 75000, "duree": 30},
            "3 Mois": {"prix": 150000, "duree": 90},
        }
        paiements_autorises = {"Orange Money", "Moov Money", "Wave"}
        offre = offres_autorisees.get((data.offre or "").strip())
        if offre is None:
            raise HTTPException(status_code=400, detail="Forfait inconnu. Veuillez choisir une formule disponible.")
        paiement = (data.paiement or "").strip()
        if paiement not in paiements_autorises:
            raise HTTPException(status_code=400, detail="Moyen de paiement non reconnu.")
        telephone = re.sub(r"\s+", "", (data.telephone or ""))
        if not re.fullmatch(r"(?:\+?226)?[0-9]{8}", telephone):
            raise HTTPException(status_code=400, detail="Numéro de téléphone invalide.")

        donnees_abonnement = data.model_dump()
        donnees_abonnement.update({
            "telephone": telephone,
            "prix": offre["prix"],
            "duree": offre["duree"],
            "paiement": paiement,
        })
        resultat = creer_abonnement(donnees_abonnement)

        return {

            "message":
                "Abonnement enregistrÃ©",

            "abonnement":
                resultat

        }

    except HTTPException:
        raise
    except Exception as erreur:

        raise HTTPException(

            status_code=500,

            detail=str(erreur)

        )


# =====================================
# ACTIVATION PREMIUM ADMIN
# =====================================

@router.post("/activation")
def activation_premium(
    activation: ActivationRequest
):
    # Auto-service : la vraie protection est déjà dans activer_abonnement,
    # qui n'active que si un admin a préalablement validé cette référence
    # exacte via /admin/valider-paiement. Aucune clé admin requise ici.

    abonnement = activer_abonnement(

        activation.telephone,

        activation.reference

    )

    if abonnement is None:

        raise HTTPException(

            status_code=404,

            detail=
                "Aucun abonnement trouvÃ©"

        )

    abonnement["date_fin"] = (

        datetime.now()

        +

        timedelta(

            days=int(

                abonnement.get(
                    "duree",
                    30
                )

            )

        )

    ).isoformat()

    token = create_premium_token(
        activation.telephone,
        abonnement["date_fin"]
    )

    return {
        "message": "Premium activÃ©",
        "statut": "ACTIF",
        "date_fin": abonnement["date_fin"],
        "access_token": token,
        "token_type": "bearer"
    }


# =====================================
# VERIFICATION PREMIUM
# =====================================

@router.get("/premium/{telephone}")
def premium(
    telephone: str,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    # Le statut d'un compte n'est communiqué qu'à son détenteur (jeton lié
    # au même numéro) ou à l'administrateur authentifié.
    if _admin_key_valide(x_admin_key):
        return verifier_premium(telephone)
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentification requise.")
    payload = verify_premium_token(authorization[7:].strip())
    numero_token = re.sub(r"\s+", "", str(payload.get("telephone", "")))
    numero_demande = re.sub(r"\s+", "", telephone or "")
    if not numero_token or not secrets.compare_digest(numero_token, numero_demande):
        raise HTTPException(status_code=403, detail="Ce jeton ne correspond pas à ce compte.")
    statut = verifier_premium(telephone)
    if statut.get("statut") != "ACTIF":
        raise HTTPException(status_code=403, detail="Abonnement inactif, expiré ou suspendu.")
    return statut


# =====================================
# ADMIN - ABONNEMENTS
# =====================================

@router.get("/admin/abonnements")
def admin_abonnements(
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")
):
    _require_admin(x_admin_key)
    return {
        "abonnements": lister_abonnements()
    }


# =====================================
# ADMIN - STATISTIQUES
# =====================================

@router.get("/admin/statistiques")
def admin_statistiques(
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")
):
    _require_admin(x_admin_key)
    return statistiques_abonnements()


# =====================================
# JOURNAL HIPPIQUE (LONAB)
# =====================================
#
# Route additive : n'affecte aucune route existante ci-dessus.

@router.get("/journal")
def journal():

    try:

        aujourd_hui = datetime.now()

        resultat = recuperer_journal_lonab(
            aujourd_hui
        )

        if not resultat:

            raise HTTPException(
                status_code=503,
                detail=(
                    "Journal hippique LONAB indisponible "
                    "actuellement."
                )
            )

        return resultat

    except HTTPException:
        raise

    except Exception as erreur:

        print(
            "Erreur journal LONAB :",
            erreur
        )

        raise HTTPException(

            status_code=500,

            detail=(
                "Erreur journal : "
                f"{str(erreur)}"
            )

        )


# =====================================
# DEBUG TEMPORAIRE - JSON BRUT PMU
# =====================================
#
# Route temporaire, a retirer une fois le probleme d'hippodrome
# resolu. Retourne le dict "course" brut tel que recu de l'API PMU,
# AVANT toute transformation, pour identifier le vrai nom du champ
# hippodrome dans le schema reel de l'API client/61.

@router.get("/debug-pmu")
def debug_pmu():
    from pmu_source import trouver_quinte_du_jour, LAST_PMU_DIAGNOSTIC
    date_pmu = datetime.now().strftime("%d%m%Y")
    try:
        programme, reunion, course = trouver_quinte_du_jour(date_pmu)
        from pmu_source import LAST_PMU_DIAGNOSTIC as diagnostic
        return {
            "date_demandee": date_pmu,
            "reunion": reunion,
            "programme_brut": programme,
            "course_brute": course,
            "pmu_diagnostic": diagnostic,
        }
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur debug PMU : {erreur}")


# =====================================
# DEBUG TEMPORAIRE - JOURNAL LONAB
# =====================================
#
# Route temporaire, a retirer une fois le journal fonctionnel.
# Montre precisement a quelle etape la recuperation LONAB echoue.

@router.get("/debug-journal")
def debug_journal():

    aujourd_hui = datetime.now()

    try:

        diagnostic = diagnostiquer_journal_lonab(
            aujourd_hui
        )

        return diagnostic

    except Exception as erreur:

        raise HTTPException(
            status_code=500,
            detail=f"Erreur debug journal : {erreur}"
        )


# =====================================
# HISTORIQUE (SELECTION + RESULTATS)
# =====================================
#
# Route additive : n'affecte aucune route existante. Lit
# data/historique_az.json (rempli automatiquement par
# engine.lancer_analyse a chaque appel de /api/analyse) et tente
# de completer le vrai resultat (arrivee) des entrees passees dont
# la course est desormais terminee.
#
# LIMITE CONNUE : si l'hebergement Render ne dispose pas d'un
# disque persistant, ce fichier peut etre remis a zero a chaque
# redeploiement - l'historique ne survit alors pas dans le temps.

@router.get("/historique")
def historique(
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    # Cette ancienne route peut déclencher le rattrapage PMU et des écritures.
    # Le contrôle d'accès doit donc précéder toute lecture ou synchronisation.
    if not _premium_ou_admin(authorization, x_admin_key):
        raise HTTPException(
            status_code=403,
            detail="Accès réservé aux abonnés Premium actifs et aux administrateurs.",
        )

    try:

        entrees = lire_historique()

        for index, entree in enumerate(entrees):

            if entree.get("arrivee"):
                # Rattrapage additif : cette arrivée était déjà connue dans le
                # JSON local (avant même le branchement de archiver_arrivee()
                # ci-dessous), donc jamais poussée vers l'archive PostgreSQL —
                # d'où des courses affichées "En attente" côté archive alors
                # que le résultat était déjà là. Idempotent (simple UPDATE),
                # sans risque à répéter à chaque appel.
                try:
                    from archive_store import archiver_arrivee, _cle_course
                    info_course_connue = entree.get("course") or {}
                    if info_course_connue:
                        # Seuls les 5 premiers comptent pour le Quinté — pas
                        # tout le peloton.
                        archiver_arrivee(_cle_course(info_course_connue), entree["arrivee"][:5])
                except Exception:
                    pass
                continue

            info_course = entree.get("course") or {}

            date = info_course.get("date")
            reunion = info_course.get("reunion")
            course_numero = info_course.get("course_numero")

            if not (date and reunion and course_numero):
                continue

            try:

                from pmu_source import recuperer_arrivee_pmu

                arrivee = recuperer_arrivee_pmu(
                    date, reunion, course_numero
                )

                if arrivee:
                    mettre_a_jour_arrivee(index, arrivee)
                    entree["arrivee"] = arrivee

                    # Branchement additif : le même résultat, déjà récupéré
                    # ci-dessus via la même API PMU publique déjà utilisée
                    # ailleurs dans le projet, est aussi répercuté sur
                    # l'archive PostgreSQL (colonne arrivee_json), qui
                    # disposait déjà de archiver_arrivee() mais dont
                    # personne ne l'appelait. N'affecte pas la mise à jour
                    # JSON ci-dessus, qui reste inchangée.
                    try:
                        from archive_store import archiver_arrivee, _cle_course
                        # Seuls les 5 premiers comptent pour le Quinté — pas
                        # tout le peloton. La donnée JSON locale ci-dessus
                        # (entree["arrivee"]) garde tout, seule l'archive
                        # affichée dans "Courses archivées" est limitée.
                        enregistree = archiver_arrivee(_cle_course(info_course), arrivee[:5])
                        if enregistree:
                            _declencher_calibration_automatique_sans_bloquer()
                    except Exception:
                        pass

            except Exception:
                pass

        return {
            "historique": list(reversed(entrees))
        }

    except Exception as erreur:

        raise HTTPException(
            status_code=500,
            detail=f"Erreur historique : {erreur}"
)
            
# Dans api.py (à la fin du fichier)
from modules.cotes_history import analyser_tendances_cotes
from modules.export_pdf import generer_pdf_ticket

@router.post("/analyse/cotes")
def api_analyse_cotes(data: dict):
    return analyser_tendances_cotes(data)

@router.post("/export/pdf")
def api_export_pdf(data: dict):
    return generer_pdf_ticket(data)

# =========================================================
# ENDPOINT TOUT-EN-UN (ANALYSE GLOBALE AZ TURF PRO)
# =========================================================

@router.post("/analyse/complete")
def api_analyse_complete(payload: dict,
                         authorization: str | None = Header(default=None, alias="Authorization"),
                         x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")):
    """
    Combine le moteur principal, le suivi des cotes, la presse et la météo 
    en une seule réponse structurée pour l'application.
    """
    chevaux = payload.get("chevaux", [])
    info_course = payload.get("info_course", {})

    # 1. Moteur d'analyse principal (Scores AZ, Premium, Badges et Radar)
    res_moteur = lancer_analyse(chevaux, info_course)

    # 2. Suivi des cotes & Smart Money (Sécurisé avec try/except)
    res_cotes = {}
    try:
        res_cotes = analyser_tendances_cotes({"chevaux": chevaux})
    except Exception as e:
        print("Erreur analyse cotes :", e)

    # 3. Consensus Presse (Sécurisé avec try/except)
    res_presse = {}
    try:
        res_presse = analyser_consensus_presse({"info_course": info_course})
    except Exception as e:
        print("Erreur analyse presse :", e)

    # 4. Météo et état de la piste (Sécurisé avec try/except)
    res_meteo = {}
    try:
        res_meteo = analyser_impact_terrain({"info_course": info_course})
    except Exception as e:
        print("Erreur analyse météo :", e)

    # 5. Actualités hippiques (déjà importées en haut du fichier pour /api/actualites,
    # mais jamais utilisées ici — branchement additif, sans rien changer d'existant).
    res_actualites = []
    try:
        res_actualites = recuperer_actualites(8)
    except Exception as e:
        print("Erreur actualités :", e)

    # 6. Modules complémentaires jusqu'ici non branchés sur cette route :
    # expert_turf, pronostiqueur_engine, tactique_course_engine et
    # autonomous_reasoning (via orchestrateur_turf.enrichir_modules_accompagnement,
    # déjà utilisé pour l'assistant conversationnel). Purement additif, sous une
    # clé dédiée : aucune clé existante de la réponse n'est modifiée.
    modules_complementaires = {}
    try:
        from modules.orchestrateur_turf import enrichir_modules_accompagnement
        classement_pour_ctx = res_moteur.get("chevaux", []) if isinstance(res_moteur, dict) else []
        ctx_complementaire = enrichir_modules_accompagnement(
            {"moteur": {"classement": classement_pour_ctx}, "course": info_course},
            "",
            [],
        )
        for cle in (
            "expert_accompagnement", "expert_marche", "expert_performance",
            "expert_conditions", "expert_valeur", "profils_chevaux",
            "synthese_pronostiqueur", "tactique", "rythme_course",
            "raisonnement_autonome", "tickets_autonomes", "comparaison_autonome_az",
        ):
            if ctx_complementaire.get(cle):
                modules_complementaires[cle] = ctx_complementaire[cle]
    except Exception as e:
        print("Erreur modules complémentaires :", e)

    # Assemblage de la réponse globale
    acces_protege = _premium_ou_admin(authorization, x_admin_key)
    if not acces_protege:
        res_moteur = _retirer_donnees_premium(res_moteur)
        modules_complementaires = _retirer_donnees_premium(modules_complementaires)

    return {
        "status": "success",
        "message": "Analyse complète AZ Turf Pro effectuée",
        "analyse_moteur": res_moteur,
        "tendances_cotes": res_cotes.get("resultats", []),
        "consensus_presse": res_presse.get("consensus", []),
        "impact_meteo": res_meteo.get("impact", "NEUTRE"),
        "actualites": res_actualites,
        "modules_complementaires": modules_complementaires,
    }


# =========================================================
# AUTHENTIFICATION ADMIN + ASSISTANT
# =========================================================

def _admin_configured_keys() -> list[str]:
    """Retourne la clé admin configurée sur le serveur (une seule source de vérité)."""
    value = os.getenv("AZ_ADMIN_API_KEY", "").strip()
    return [value] if value else []


def _admin_expected_key() -> str:
    """Compatibilité historique : renvoie la première clé configurée."""
    keys = _admin_configured_keys()
    return keys[0] if keys else ""


def _admin_key_valide(admin_key: str | None) -> bool:
    supplied = (admin_key or "").strip()
    if not supplied:
        return False
    # IMPORTANT : ne pas bloquer une clé correcte simplement parce qu'une
    # ancienne variable Render contient encore une ancienne clé.
    return any(secrets.compare_digest(supplied, expected) for expected in _admin_configured_keys())


def _require_admin(admin_key: str | None) -> None:
    if not _admin_expected_key():
        raise HTTPException(
            status_code=503,
            detail="Aucune clé administrateur n'est configurée sur le serveur Render."
        )
    if not _admin_key_valide(admin_key):
        raise HTTPException(
            status_code=401,
            detail="Clé administrateur invalide ou différente de celle configurée sur le serveur."
        )


def _auth_assistant(admin_key: str | None, authorization: str | None) -> str:
    if _admin_key_valide(admin_key):
        return "admin"

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            # Signature + expiration + statut réel de l'abonnement en base.
            if _premium_ou_admin(authorization, None):
                return "premium"

    raise HTTPException(
        status_code=401,
        detail="Accès refusé : Premium ou administrateur requis."
    )


@router.get("/admin/verification")
def admin_verification(x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")):
    _require_admin(x_admin_key)
    return {"authorized": True, "role": "admin"}


@router.post("/admin/valider-paiement")
def admin_valider_paiement(
    telephone: str,
    reference: str,
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")
):
    """L'admin confirme avoir reçu ce paiement (Orange/Moov/Wave, vérifié
    manuellement pour l'instant). Le client peut ensuite activer lui-même
    via /activation en resaisissant la même référence exacte."""
    _require_admin(x_admin_key)

    abonnement = valider_reference_paiement(telephone, reference)
    if abonnement is None:
        raise HTTPException(
            status_code=404,
            detail="Aucun abonnement en attente trouvé pour ce numéro."
        )

    return {"message": "Référence validée. Le client peut maintenant activer.", "abonnement": abonnement}


def _contexte_assistant():
    course, source = charger_course()
    if not course:
        raise HTTPException(status_code=503, detail="Aucune course disponible.")

    chevaux = course.get("chevaux", [])
    if not chevaux:
        raise HTTPException(status_code=503, detail="Aucun partant disponible.")

    resultat = lancer_analyse(
        chevaux,
        info_course={
            "date": course.get("date"),
            "reunion": course.get("reunion"),
            "course_numero": course.get("course_numero"),
            "course": course.get("course", ""),
            "hippodrome": course.get("hippodrome", ""),
            "discipline": course.get("discipline", ""),
            "distance": course.get("distance_course", ""),
            "allocation": course.get("allocation", ""),
            "heure_depart": course.get("heure_depart", ""),
            "horaires": course.get("horaires", {}),
            "non_partants": course.get("non_partants", []),
            "plus_joues": course.get("plus_joues", []),
        }
    )

    # Enrichissement optionnel France Galop (courses de galop
    # uniquement). Best-effort, jamais bloquant : si indisponible,
    # le contexte reste identique à avant, rien n'est cassé.
    complement_galop = None
    try:
        from france_galop_source import obtenir_complement_france_galop
        complement_galop = obtenir_complement_france_galop(
            course.get("hippodrome", ""), course.get("discipline", "")
        )
    except Exception:
        complement_galop = None

    return {
        "moteur": {
            "classement": resultat.get("chevaux", []),
            "tickets": resultat.get("tickets", {}),
        },
        "course": course,
        "source": source,
        "complement_france_galop": complement_galop,
    }


@router.post("/stats/backtest")
def stats_backtest(payload: dict):
    """Exécute le backtest sans changer la route existante.

    Accepte l'historique navigateur AZ_TURF_HISTORIQUE_COURSES_V1 aussi bien
    que l'historique serveur produit par learning.py.
    """
    from modules.stats_backtest import simuler_backtest_filtre
    historique = payload.get("historique") or []
    filtres = payload.get("filtres") or {}
    normalise=[]
    for e in historique:
        if not isinstance(e, dict):
            continue
        course=e.get("course") if isinstance(e.get("course"),dict) else {}
        arrivee=e.get("arrivee_officielle") or e.get("arrivee") or []
        selection=e.get("selection_az") or []
        if isinstance(selection, list) and selection and isinstance(selection[0], str):
            selection=[{"numero":x} for x in selection]
        chevaux=e.get("chevaux") or e.get("classement") or []
        normalise.append({**e,"arrivee_officielle":arrivee,"selection_az":selection,"chevaux":chevaux,"course":course})
    try:
        return simuler_backtest_filtre(normalise, filtres)
    except Exception as erreur:
        raise HTTPException(status_code=400, detail=f"Backtest invalide : {erreur}")


# =========================================================
# COMPATIBILITÃ‰ FRONTEND — routes additives, sans modifier les routes existantes
# =========================================================
@router.get("/historique/diagnostic")
def diagnostic_historique():
    """Diagnostic de l'historique existant.

    Route additive : elle ne modifie aucune donnée et conserve la compatibilité
    avec les anciennes versions du frontend.
    """
    try:
        historique = lire_historique()
        if not isinstance(historique, list):
            historique = []

        synchronisables = 0
        sans_identifiant = 0
        terminees = 0
        attente = 0

        for entree in historique:
            if not isinstance(entree, dict):
                continue

            arrivee = entree.get("arrivee_officielle") or entree.get("arrivee")
            est_terminee = bool(arrivee)
            if est_terminee:
                terminees += 1
            else:
                attente += 1

            course = entree.get("course")
            course = course if isinstance(course, dict) else {}

            pmu_id = (
                entree.get("pmu_id")
                or entree.get("identifiant_pmu")
                or entree.get("id_pmu")
                or course.get("pmu_id")
                or course.get("identifiant_pmu")
                or course.get("id_pmu")
            )
            date = entree.get("date") or entree.get("date_course") or course.get("date") or course.get("date_course")
            reunion = entree.get("reunion") or course.get("reunion")
            numero = (
                entree.get("course_numero")
                or entree.get("numero_course")
                or course.get("course_numero")
                or course.get("numero_course")
            )

            if pmu_id or (date and reunion and numero):
                synchronisables += 1
            else:
                sans_identifiant += 1

        return {
            "status": "success",
            "pronostics_enregistres": len(historique),
            "courses_terminees": terminees,
            "courses_en_attente": attente,
            "entrees_synchronisables": synchronisables,
            "entrees_sans_identifiant_pmu": sans_identifiant,
        }
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur diagnostic historique : {erreur}")


@router.post("/historique/synchroniser")
def synchroniser_historique(payload: dict):
    from learning import fusionner_historique
    entrees = payload.get("historique") or []
    if not isinstance(entrees, list):
        raise HTTPException(status_code=400, detail="historique doit être une liste")
    try:
        modifie = fusionner_historique(entrees)
        return {"status":"success","synchronise":bool(modifie),"nombre_recu":len(entrees),"nombre_serveur":len(lire_historique())}
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur synchronisation historique : {erreur}")


def _charger_course_pour_date(date_obj):
    try:
        date_pmu=date_obj.strftime("%d%m%Y")
        course=charger_course_pmu(date_pmu)
        if course and isinstance(course,dict) and course.get("chevaux"):
            return course, "pmu_live"
    except Exception:
        pass
    return None, "none"


@router.get("/quintes-periodes")
def quintes_periodes():
    """Retourne le programme disponible pour hier, aujourd'hui et demain.
    Route additive destinée à l'accueil ; aucune route existante n'est modifiée.
    """
    from datetime import datetime, timedelta, timezone
    result={}
    for key,delta in (("hier",-1),("aujourdhui",0),("demain",1)):
        course,source=_charger_course_pour_date(datetime.now()+timedelta(days=delta))
        if course:
            result[key]={
                "disponible":True,"source":source,"date":course.get("date"),
                "hippodrome":course.get("hippodrome",""),"reunion":course.get("reunion",""),
                "course_numero":course.get("course_numero",""),"heure_depart":course.get("heure_depart",""),
                "partants":len(course.get("chevaux",[]) or []),
            }
        else:
            result[key]={"disponible":False,"source":"indisponible"}
    return {"status":"success","periodes":result}


@router.post("/assistant/chat")
def assistant_chat(
    payload: dict,
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    authorization: str | None = Header(default=None),
):
    _auth_assistant(x_admin_key, authorization)
    question = str(payload.get("question", "")).strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question obligatoire.")

    historique = payload.get("historique") or []
    contexte = _contexte_assistant()
    return repondre_assistant_turf(question, contexte, historique)


@router.post("/chatbot/stream")
async def assistant_chat_stream(
    payload: dict,
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    authorization: str | None = Header(default=None),
):
    _auth_assistant(x_admin_key, authorization)
    question = str(payload.get("question", "")).strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question obligatoire.")

    historique = payload.get("historique") or []

    async def generate():
        try:
            contexte = _contexte_assistant()
            # Le moteur (IA ou repli) produit une réponse complète ; on la
            # transmet progressivement pour conserver l'interface SSE.
            resultat = repondre_assistant_turf(question, contexte, historique)
            texte = str(resultat.get("reponse", ""))
            if not texte:
                texte = "Je n'ai pas de réponse disponible actuellement."

            for morceau in re.split(r"(\s+)", texte):
                if morceau:
                    import json as _json
                    yield "data: " + _json.dumps(
                        {"type": "token", "text": morceau},
                        ensure_ascii=False
                    ) + "\n\n"
                    await asyncio.sleep(0)

            import json as _json
            yield "data: " + _json.dumps(
                {"type": "done"},
                ensure_ascii=False
            ) + "\n\n"

        except HTTPException as exc:
            import json as _json
            yield "data: " + _json.dumps(
                {"type": "error", "message": exc.detail},
                ensure_ascii=False
            ) + "\n\n"
        except Exception as exc:
            import json as _json
            yield "data: " + _json.dumps(
                {"type": "error", "message": f"Erreur assistant : {exc}"},
                ensure_ascii=False
            ) + "\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# =========================================================
# ARCHIVE PERSISTANTE DES COURSES — additive, sans remplacer l'historique existant
# =========================================================
@router.get("/archive/courses")
def archive_courses(
    limit: int = 100,
    offset: int = 0,
    format: str = "complet",
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    # V36 : l'archive complète contient des données internes AZ et Premium.
    # Réserver sa consultation aux administrateurs. Le contrôle intervient
    # AVANT toute validation de paramètre et toute lecture de la base.
    _require_admin(x_admin_key)

    # V37 (export d'audit, LECTURE SEULE) :
    #  - limit : 1..1000 (défaut 100), offset : pagination stable ;
    #  - format=complet (défaut) : mêmes lignes qu'avant ;
    #  - format=audit : enregistrements compacts + rapport de doublons R1/1.
    # Réponse enrichie de total_archive / limit / offset / tronque.
    if format not in ("complet", "audit"):
        raise HTTPException(
            status_code=400,
            detail="Paramètre format invalide : utiliser 'complet' ou 'audit'.",
        )

    try:
        from archive_export import exporter_archive
        return exporter_archive(limit=limit, offset=offset, format_export=format)
    except HTTPException:
        raise
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur archive : {erreur}")

@router.get("/archive/historique")
def archive_historique(
    limit: int = 100,
    offset: int = 0,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    """Consultation de l'historique en lecture seule pour Premium actif/admin.

    Le format audit exclut tickets_json et conserve les champs nécessaires
    à l'affichage de l'historique.
    """
    if not _premium_ou_admin(authorization, x_admin_key):
        raise HTTPException(
            status_code=403,
            detail="Accès réservé aux abonnés Premium actifs et aux administrateurs.",
        )
    try:
        from archive_export import exporter_archive
        return exporter_archive(limit=limit, offset=offset, format_export="audit")
    except HTTPException:
        raise
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur historique archive : {erreur}")


@router.get("/archive/diagnostic")
def archive_diagnostic():
    import os as _os
    return {
        "status": "success",
        "database_url_configuree": bool((_os.getenv("DATABASE_URL") or _os.getenv("POSTGRES_URL") or "").strip()),
        "stockage": "PostgreSQL persistant",
        "table": "az_course_archive",
    }


# =========================================================
# SYNCHRONISATION DIRECTE DE L'ARCHIVE — corrige le fait que la
# synchronisation via /historique dépend du fichier JSON local, dont les
# entrées peuvent manquer de date/reunion/course_numero (constaté : 0
# entrée synchronisable sur 4 lors du diagnostic). Cette route lit
# directement l'archive PostgreSQL, qui a ces champs à coup sûr (ils
# viennent du même info_course que celui utilisé pour archiver la course).
# Additive : ne remplace ni /historique, ni son propre rattrapage déjà en
# place. Aucune arrivée inventée : silencieusement ignoré si PMU ne
# renvoie rien pour une course.
# =========================================================
@router.get("/archive/synchroniser")
def archive_synchroniser(limit: int = 100):
    try:
        from archive_store import lire_archive_performance, archiver_arrivee
        from pmu_source import recuperer_arrivee_pmu

        lignes = lire_archive_performance(limit)
        traitees = 0
        mises_a_jour = 0
        deja_a_jour = 0
        corrigees = 0
        ignorees_sans_identifiant = 0
        erreurs = []

        for ligne in lignes:
            arrivee_existante = ligne.get("arrivee_json")
            if arrivee_existante:
                # Rattrapage : les arrivées déjà enregistrées avant cette
                # correction contenaient tout le peloton au lieu des 5
                # premiers seulement (Quinté). On les recadre ici, sans
                # rappeler PMU puisque la donnée est déjà connue.
                if isinstance(arrivee_existante, list) and len(arrivee_existante) > 5:
                    try:
                        archiver_arrivee(ligne["course_key"], arrivee_existante[:5])
                        corrigees += 1
                    except Exception as erreur:
                        erreurs.append(f"{ligne.get('course_key')}: {erreur}")
                else:
                    deja_a_jour += 1
                continue

            date = ligne.get("date_course")
            reunion = ligne.get("reunion")
            course_numero = ligne.get("course_numero")

            if not (date and reunion and course_numero):
                ignorees_sans_identifiant += 1
                continue

            traitees += 1
            try:
                arrivee = recuperer_arrivee_pmu(date, reunion, course_numero)
                if arrivee:
                    # Seuls les 5 premiers comptent pour le Quinté.
                    enregistree = archiver_arrivee(ligne["course_key"], arrivee[:5])
                    mises_a_jour += 1
                    if enregistree:
                        _declencher_calibration_automatique_sans_bloquer()
            except Exception as erreur:
                erreurs.append(f"{ligne.get('course_key')}: {erreur}")

        return {
            "status": "success",
            "courses_lues": len(lignes),
            "deja_a_jour": deja_a_jour,
            "corrigees": corrigees,
            "traitees": traitees,
            "mises_a_jour": mises_a_jour,
            "ignorees_sans_identifiant": ignorees_sans_identifiant,
            "erreurs": erreurs,
        }
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur synchronisation archive : {erreur}")


# =========================================================
# CALIBRATION DU MOTEUR À PARTIR DE L'HISTORIQUE RÉEL
# =========================================================
# Recalcule les multiplicateurs de scoring.py à partir des courses
# réellement archivées (chevaux_json + arrivee_json). En dessous de 30
# courses avec résultat, aucun ajustement n'est appliqué (le moteur garde
# ses coefficients de base). Une fois calculée, la calibration s'applique
# AUTOMATIQUEMENT à toutes les analyses suivantes (engine.py la relit à
# chaque appel) — inutile de la redéclencher à chaque fois, seulement
# quand on veut la rafraîchir avec les courses les plus récentes.
@router.get("/archive/calibrer")
def archive_calibrer():
    """Lance le cycle de calibration sécurisé (validation AZ + Premium).

    Le chemin historique est conservé, mais aucun facteur candidat n'est
    appliqué sans validation chronologique hors-échantillon favorable.
    """
    try:
        from auto_calibration import executer_calibration_automatique
        return executer_calibration_automatique()
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur calibration : {erreur}")


@router.get("/archive/validation-apprentissage")
def archive_validation_apprentissage(
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key")
):
    """Évalue les facteurs candidats sur des courses chronologiquement
    postérieures à l'échantillon d'apprentissage. Endpoint admin, lecture seule.
    N'enregistre et n'active jamais les facteurs candidats.
    """
    _require_admin(x_admin_key)
    try:
        from archive_store import lire_archive_pour_validation
        from learning_validation import evaluer_calibration_hors_echantillon

        lignes = lire_archive_pour_validation(5000)
        return evaluer_calibration_hors_echantillon(lignes)
    except HTTPException:
        raise
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur validation apprentissage : {erreur}")


@router.get("/archive/calibration")
def archive_calibration_etat():
    try:
        from archive_store import lire_calibration
        etat = lire_calibration()
        if not etat:
            return {
                "status": "jamais_calculee",
                "message": "Aucune calibration n'a encore été calculée. Le moteur utilise ses coefficients de base. Visitez /api/archive/calibrer pour la calculer.",
                "facteurs": {},
            }
        return {"status": "success", **etat}
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur lecture calibration : {erreur}")


# =========================================================
# PERFORMANCE AZ — panneau "Performances AZ" de historique.html
# (historique-performance.js appelle GET /api/archive/performance,
# route absente jusqu'ici -> 404 constaté en production). Additive :
# s'appuie sur archive_store.lire_archive_performance(), déjà écrite
# mais jamais appelée par personne. Aucune donnée inventée : les
# courses sans arrivée officielle enregistrée sont simplement exclues
# du calcul plutôt que comptées comme un échec ou une réussite.
#
# Définitions retenues (à ajuster si une autre définition est voulue) :
#   - taux_favori_gagnant      : le favori AZ (classement[0]) est le
#                                 vainqueur réel (arrivee[0])
#   - taux_selection_az        : les 5 premiers de l'arrivée réelle
#                                 sont TOUS contenus dans la sélection AZ.
#                                 Indicateur strict de couverture complète du Top 5.
#   - selection_taux_gagnant ("Gagnant dans la sélection AZ") :
#                                 le VAINQUEUR réel (arrivee[0]) figure
#                                 dans la sélection AZ
#   - selection_taux_touchee : proportion moyenne des 5 premiers officiels
#                                 présents dans la sélection AZ. Ce n'est PAS
#                                 un taux de courses "touchées".
# =========================================================
@router.get("/archive/performance")
def archive_performance(
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    if not _premium_ou_admin(authorization, x_admin_key):
        raise HTTPException(
            status_code=403,
            detail="Accès réservé aux abonnés Premium actifs et aux administrateurs.",
        )
    try:
        from archive_store import lire_archive_performance

        lignes = lire_archive_performance(1000)

        courses_evaluees = 0
        favoris_gagnants = 0
        selections_reussies = 0
        gagnants_dans_selection = 0
        somme_couverture = 0.0

        for ligne in lignes:
            arrivee = ligne.get("arrivee_json")
            if not arrivee or not isinstance(arrivee, list):
                continue  # course sans résultat officiel : exclue, jamais inventée
            arrivee_num = [str(n) for n in arrivee]
            top5 = set(arrivee_num[:5])
            if not top5:
                continue

            courses_evaluees += 1

            favori = ligne.get("favori_json") or {}
            favori_numero = str(favori.get("numero")) if isinstance(favori, dict) and favori.get("numero") is not None else None
            if favori_numero and arrivee_num and favori_numero == arrivee_num[0]:
                favoris_gagnants += 1

            selection = ligne.get("selection_az_json") or []
            selection_num = {str(n) for n in selection} if isinstance(selection, list) else set()
            if selection_num:
                if top5.issubset(selection_num):
                    selections_reussies += 1
                gagnant = arrivee_num[0] if arrivee_num else None
                if gagnant and gagnant in selection_num:
                    gagnants_dans_selection += 1
                somme_couverture += len(top5 & selection_num) / len(top5) * 100

        def _taux(n):
            return round((n / courses_evaluees) * 100, 1) if courses_evaluees else None

        taux_couverture = round(somme_couverture / courses_evaluees, 1) if courses_evaluees else None

        return {
            "status": "success",
            "courses_evaluees": courses_evaluees,
            "taux_favori_gagnant": _taux(favoris_gagnants),
            "taux_selection_az": _taux(selections_reussies),
            "taux_selection_az_touche": taux_couverture,
            "taux_couverture_moyenne_top5": taux_couverture,
            "taux_top5_complet": _taux(selections_reussies),
            # Alias additifs : historique.js (le seul script réellement chargé
            # par historique.html — historique-performance.js ne l'est pas)
            # attend ces noms de champs précis. Conservés en plus des
            # précédents pour ne rien casser côté historique-performance.js
            # si un jour cette page l'inclut.
            "courses_analysees": courses_evaluees,
            "courses_terminees": courses_evaluees,
            "favori_taux": _taux(favoris_gagnants),
            "selection_taux_gagnant": _taux(gagnants_dans_selection),
            "selection_taux_touchee": taux_couverture,
        }
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur Performance AZ : {erreur}")


# =========================================================
# PERFORMANCE AZ — TOP 10 CHEVAUX
# =========================================================
@router.get("/archive/classement-chevaux")
def classement_chevaux(limit: int = 10):
    """Classement Performance AZ depuis les archives disponibles."""
    try:
        from archive_store import lire_archive

        archives = lire_archive(500)
        chevaux = {}

        for course in archives:
            if not isinstance(course, dict):
                continue
            if not course.get("arrivee") and not course.get("resultat"):
                continue

            arrivee = course.get("arrivee") or course.get("resultat") or []
            if isinstance(arrivee, str):
                continue

            for position, cheval in enumerate(arrivee, start=1):
                nom = cheval if isinstance(cheval, str) else cheval.get("nom")
                if not nom:
                    continue
                data = chevaux.setdefault(nom, {"courses": 0, "reussites": 0})
                data["courses"] += 1
                if position <= 3:
                    data["reussites"] += 1

        classement = []
        for nom, data in chevaux.items():
            if data["courses"] < 10:
                continue
            taux = round((data["reussites"] / data["courses"]) * 100, 2)
            confiance = min(100, round(taux * 0.7 + min(data["courses"], 30) * 1.0, 0))
            classement.append({
                "cheval": nom,
                "courses_analysees": data["courses"],
                "reussites": data["reussites"],
                "taux_reussite": taux,
                "confiance": int(confiance)
            })

        classement.sort(key=lambda x: x["taux_reussite"], reverse=True)

        for index, item in enumerate(classement[:limit], start=1):
            item["rang"] = index

        return {
            "status": "success",
            "total": len(classement[:limit]),
            "classement": classement[:limit]
        }

    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur Performance AZ : {erreur}")


# =========================================================
# PIPELINE EXPERT V8/V9/V12/V13 — branchement des modules complémentaires
# jusqu'ici non reliés : engine_expert, analyse_cheval_engine, decision_engine,
# simulation_course_engine, gestionnaire_ticket_engine, learning_turf,
# score_expert_v2. Route entièrement nouvelle et additive : elle ne modifie
# ni ne remplace /analyse, /analyse/complete, ni le moteur AZ (engine.py).
# Chaque étape reste indépendante des scores AZ officiels.
# =========================================================
@router.get("/analyse/pipeline-expert")
def analyse_pipeline_expert(
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
):
    # V35 : réserver le pipeline expert aux abonnés Premium actifs
    # et aux administrateurs. Le contrôle est exécuté AVANT tout calcul
    # ou enregistrement afin qu'un visiteur gratuit ne déclenche aucun traitement.
    if not _premium_ou_admin(authorization, x_admin_key):
        raise HTTPException(
            status_code=401,
            detail="Accès réservé aux abonnés Premium actifs et aux administrateurs."
        )

    try:
        from modules.engine_expert import analyser_course_expert, generer_avis_expert
        from modules.analyse_cheval_engine import comparer_chevaux
        from modules.decision_engine import analyser_chevaux, generer_ticket, synthese_pronostiqueur
        from modules.simulation_course_engine import simuler_scenario, evaluer_robustesse_ticket
        from modules.gestionnaire_ticket_engine import evaluer_couverture
        from modules.learning_turf import enregistrer_pronostic
        from modules.score_expert_v2 import score_expert as calculer_score_expert_v2

        course, source = charger_course()
        if not course:
            raise HTTPException(status_code=503, detail="Aucune donnée de course disponible actuellement.")

        chevaux = course.get("chevaux", [])
        if not chevaux:
            raise HTTPException(status_code=503, detail="Aucun cheval trouvé dans la course.")

        info_course = {
            "date": course.get("date"), "reunion": course.get("reunion"),
            "course_numero": course.get("course_numero"), "hippodrome": course.get("hippodrome"),
            "discipline": course.get("discipline", ""),
        }

        # 1. Moteur AZ (inchangé) — fournit indice_az/cote/forme à la chaîne experte.
        res_moteur = lancer_analyse(chevaux, info_course)
        classement_az = res_moteur.get("chevaux", []) if isinstance(res_moteur, dict) else []

        # 2. engine_expert — score expert indépendant (V2)
        expert = analyser_course_expert({"chevaux": classement_az})
        classement_expert = expert.get("classement_expert", [])
        avis_expert = [generer_avis_expert(c) for c in classement_expert[:3]]

        # 3. analyse_cheval_engine — profils (V9), à partir du score_expert ci-dessus
        profils = comparer_chevaux(classement_expert)

        # 4. decision_engine — synthèse finale (V8)
        decision = analyser_chevaux(profils)
        ticket_expert = generer_ticket(decision)
        synthese = synthese_pronostiqueur(decision)

        # 5. simulation_course_engine — scénarios et robustesse (V13)
        favori_expert = ticket_expert["bases"][0] if ticket_expert.get("bases") else None
        simulation = simuler_scenario(favori_expert, ticket_expert.get("outsiders"))
        robustesse = evaluer_robustesse_ticket(ticket_expert, simulation.get("scenarios", []))

        # 6. gestionnaire_ticket_engine — couverture (V12)
        selection_ticket = {"selection": (ticket_expert.get("bases") or []) + (ticket_expert.get("outsiders") or [])}
        couverture = evaluer_couverture(selection_ticket)

        # 7. learning_turf — enregistrement du pronostic (V4), purement descriptif,
        # non persisté (le module lui-même ne persiste rien).
        pronostic = enregistrer_pronostic(ticket_expert.get("bases") or [], contexte=info_course)

        # 8. score_expert_v2 — calcul complémentaire pondéré, à titre indicatif.
        # Seuls indice_az et forme sont disponibles de façon fiable dans les
        # données actuelles ; terrain/jockey/presse ne sont pas encore
        # structurés en valeurs numériques ailleurs dans le projet et restent
        # à 0 par défaut (signalé explicitement, sans rien inventer).
        scores_v2 = [
            {
                "numero": c.get("numero"),
                "nom": c.get("nom"),
                "score_expert_v2": calculer_score_expert_v2(az=c.get("indice_az", 0), forme=c.get("forme", 0)),
                "note": "Calcul partiel : terrain/jockey/presse non disponibles en valeurs numériques.",
            }
            for c in classement_az
        ]

        return {
            "status": "success",
            "source": source,
            "classement_expert": classement_expert,
            "avis_expert": avis_expert,
            "profils": profils,
            "decision": decision,
            "ticket_expert": ticket_expert,
            "synthese": synthese,
            "simulation": simulation,
            "robustesse_ticket": robustesse,
            "couverture_ticket": couverture,
            "pronostic_enregistre": pronostic,
            "scores_expert_v2": scores_v2,
        }

    except HTTPException:
        raise
    except Exception as erreur:
        raise HTTPException(status_code=500, detail=f"Erreur pipeline expert : {erreur}")
