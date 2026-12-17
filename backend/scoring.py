"""
AZ TURF PRO - SCORING AVANCÉ (V41 - audit qualité des signaux)
Fichier complet à remplacer : scoring.py

Enrichi avec des critères propres à chacune des 4 spécialités reconnues par
le PMU : Plat, Trot attelé, Trot monté, Obstacle (haies/steeple/cross).
Auparavant, Attelé et Monté étaient confondus sous un seul bucket "TROT" ;
ils ont des dynamiques différentes (le jockey pèse davantage en monté qu'en
attelé) et sont désormais distingués. Le bonus corde (Plat) et le bonus
déferrage (Trot) existaient déjà mais ne recevaient jamais de valeur car
pmu_source.py n'extrayait pas ces champs — corrigé côté extraction, ce
fichier peut donc désormais réellement les exploiter.
"""


import math


def _num(valeur, defaut=0.0):
    """Conversion sûre vers float, y compris contre NaN et l'infini."""
    if valeur is None or valeur == "":
        return defaut
    try:
        nombre = float(valeur)
        return nombre if math.isfinite(nombre) else defaut
    except (TypeError, ValueError, OverflowError):
        return defaut


def _facteur_calibration(calibration, cle):
    """Accepte uniquement un multiplicateur numérique prudent (±20 %)."""
    if not isinstance(calibration, dict):
        return 1.0
    try:
        valeur = float(calibration.get(cle, 1.0))
    except (TypeError, ValueError, OverflowError):
        return 1.0
    if not math.isfinite(valeur):
        return 1.0
    return max(0.80, min(1.20, valeur))


def classifier_discipline(discipline):
    """Classe la discipline PMU brute en l'une des 4 spécialités reconnues :
    "PLAT", "ATTELE", "MONTE", "OBSTACLE". Ne suppose jamais un format PMU
    exact : classification par mots-clés (robuste aux variantes d'écriture),
    avec un repli neutre si la donnée est absente ou non reconnue."""
    disc = str(discipline or "").upper()
    if "PLAT" in disc:
        return "PLAT"
    if "MONTE" in disc:
        return "MONTE"
    if "TROT" in disc or "ATTELE" in disc:
        return "ATTELE"
    if disc:
        return "OBSTACLE"  # HAIES, STEEPLE-CHASE, CROSS, etc.
    return "ATTELE"  # discipline inconnue : repli neutre (la plus courante en France)


def calculer_score_az(cheval, discipline="TROT", calibration=None):
    """
    Calcule l'indice AZ avec pondération dynamique selon la spécialité.

    calibration : dict optionnel de multiplicateurs par critère (ex:
    {"forme": 1.08, "cote": 0.95, ...}), produit par
    modules.learning_turf.calculer_calibration() à partir de l'historique
    réel des courses archivées. Sans calibration (valeur par défaut),
    comportement strictement identique à avant — aucun changement pour les
    analyses tant qu'aucune calibration n'a été calculée.
    """
    score = 0
    specialite = classifier_discipline(discipline)
    calibration = calibration if isinstance(calibration, dict) else {}
    # Nouveau format : facteurs isolés par spécialité. Ancien format plat
    # conservé pour assurer la compatibilité avec les calibrations existantes.
    facteurs_discipline = calibration.get("facteurs_par_discipline") if isinstance(calibration, dict) else None
    if isinstance(facteurs_discipline, dict):
        calibration = facteurs_discipline.get(specialite, {})
    elif isinstance(calibration.get(specialite), dict):
        calibration = calibration.get(specialite) or {}
    if not isinstance(calibration, dict):
        calibration = {}

    def _cal(critere, coef):
        return coef * _facteur_calibration(calibration, critere)

    # --- 1. PONDÉRATION PAR SPÉCIALITÉ ---
    if specialite == "ATTELE":
        # Le driver influence directement l'allure (pas de monte), le
        # déferrage est un facteur technique déterminant.
        coef_forme = 4.5
        coef_regularite = 4.0
        coef_jockey = 3.5  # Driver
        coef_cote = 2.5
        coef_experience = 2.0
    elif specialite == "MONTE":
        # Champs plus techniques et souvent plus réduits qu'à l'attelé ;
        # le jockey (equilibre, tactique de course) pèse davantage, et les
        # chevaux de monté sont en moyenne plus expérimentés.
        coef_forme = 4.0
        coef_regularite = 4.0
        coef_jockey = 5.0  # Jockey (poids sur le dos, pilotage)
        coef_cote = 2.5
        coef_experience = 2.5
    elif specialite == "PLAT":
        coef_forme = 5.5
        coef_regularite = 3.0
        coef_jockey = 4.0  # Jockey & Corde
        coef_cote = 3.0
        coef_experience = 1.5
    else:  # OBSTACLE / HAIES / STEEPLE / CROSS
        # L'expérience du saut et la régularité priment sur la pure vitesse.
        coef_forme = 4.0
        coef_regularite = 5.0
        coef_jockey = 3.0
        coef_cote = 2.0
        coef_experience = 4.0

    # --- 2. CALCUL DE BASE ---
    # _num() protège contre une valeur explicitement None dans le dict (pas
    # seulement une clé absente) : cheval.get("forme", 0) renvoie None, pas
    # 0, si "forme" existe mais vaut None — ce qui faisait planter le calcul
    # avec de vraies données PMU incomplètes (cote/forme non documentées
    # pour certains partants).
    # _cal() applique un multiplicateur calibré sur l'historique réel s'il
    # en existe un (sinon 1.0, comportement inchangé) — uniquement sur les
    # 5 critères que learning_turf.calculer_calibration() sait évaluer.
    #
    # CORRECTION (cahier des charges, section 2 et 4) : "distance" et
    # "terrain" étaient des constantes figées à 5.0 pour CHAQUE cheval de
    # CHAQUE course, sans exception — jamais une vraie donnée calculée.
    # Ce n'était pas "une valeur neutre en l'absence de donnée", c'était
    # une fausse analyse déguisée en vraie (le cahier des charges interdit
    # explicitement ce cas précis). pmu_source.py ne les fournit plus du
    # tout ; leur poids (2.5 + 2.0 = 4.5 par cheval) est redistribué
    # proportionnellement sur les critères réellement calculés à partir de
    # vraies données, pour chaque spécialité, plutôt que supprimé en
    # silence (ce qui aurait fait chuter tous les scores d'une même
    # course de façon égale, sans rien changer au classement, mais aurait
    # rendu les chiffres moins lisibles d'une analyse à l'autre).
    poids_reel_total = coef_forme + coef_regularite + coef_jockey + coef_cote + coef_experience + 2.5
    facteur_redistribution = (poids_reel_total + 4.5) / poids_reel_total

    score += _num(cheval.get("forme")) * _cal("forme", coef_forme) * facteur_redistribution
    score += _num(cheval.get("regularite")) * _cal("regularite", coef_regularite) * facteur_redistribution
    score += _num(cheval.get("gains")) * 2.5 * facteur_redistribution
    score += _num(cheval.get("jockey_score")) * _cal("jockey_score", coef_jockey) * facteur_redistribution
    score += _num(cheval.get("cote")) * _cal("cote", coef_cote) * facteur_redistribution
    score += _num(cheval.get("experience")) * _cal("experience", coef_experience) * facteur_redistribution

    # --- 3. CRITÈRE OR AU TROT (ATTELÉ ET MONTÉ) : DÉFERRAGE (D4, DP, DA) ---
    # Utilise le code déjà normalisé par pmu_source.normaliser_deferrage() ;
    # reste tolérant aux anciennes valeurs textuelles si jamais fournies
    # directement (ex. tests, ou données saisies manuellement).
    if specialite in ("ATTELE", "MONTE"):
        deferrage = str(cheval.get("deferre", "") or "").strip().upper()
        facteur_deferrage = _facteur_calibration(calibration, "bonus_deferrage")
        if deferrage in ("D4", "DÉFERRÉ 4 PIEDS", "D4_4"):
            score += 18.0 * facteur_deferrage  # Gros bonus pour déferré des 4
        elif deferrage in ("DP", "DA", "DÉFERRÉ ANTÉRIEURS", "DÉFERRÉ POSTÉRIEURS"):
            score += 9.0 * facteur_deferrage   # Bonus modéré pour déferré 2 pieds

    # --- 4. CORDE / STALLE (PLAT UNIQUEMENT) ---
    if specialite == "PLAT":
        num_corde = cheval.get("corde")
        if isinstance(num_corde, (int, float)) and 1 <= num_corde <= 4:
            score += 12.0  # Corde favorable (1 à 4)

    # --- 5. BONUS PERFORMANCES RÉCENTES (TOP 3) ---
    performances = cheval.get("performances", [])
    if isinstance(performances, (list, tuple)):
        # Cohérence avec calculer_forme() : seuls les cinq résultats les
        # plus récents sont pris en compte. La musique PMU peut contenir
        # davantage d'historique ; compter toute la carrière ici accordait
        # un bonus cumulatif potentiellement dominant (+6 par ancien podium).
        performances_recentes = performances[:5]
        bonnes_places = sum(
            1 for place in performances_recentes
            if isinstance(place, (int, float)) and math.isfinite(float(place))
            and 1 <= float(place) <= 3
        )
        score += bonnes_places * 6.0

    return round(score, 2)
