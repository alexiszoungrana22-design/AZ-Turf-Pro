"""
AZ TURF PRO - CLASSEMENT CANONIQUE (V42)
Le classement AZ et la sélection gratuite utilisent exactement la même
règle de score. Les valeurs non finies et les non-partants sont exclus.
"""
import math


def _score_az(cheval):
    """Indice AZ fini et déterministe, avec compatibilité score_az."""
    if not isinstance(cheval, dict):
        return float("-inf")
    valeur = cheval.get("indice_az")
    if valeur in (None, ""):
        valeur = cheval.get("score_az", 0)
    try:
        score = float(valeur)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return score if math.isfinite(score) else 0.0


def _est_non_partant(cheval):
    statut = str(cheval.get("statut", "") or "").strip().upper().replace("-", "_")
    return (
        statut in {"NP", "NON_PARTANT"}
        or cheval.get("est_non_partant") is True
    )


def ajouter_raison_az(cheval, position):
    indice = _score_az(cheval)
    if position == 1:
        return "⭐ Favori AZ : meilleur indice et profil prioritaire"
    if position <= 3:
        return "🔥 Base solide : régularité et forte chance de podium"
    if position <= 5:
        return "🎯 Chance AZ : potentiel pour intégrer l'arrivée"
    if indice >= 180.0:
        return "💎 Outsider intéressant : peut surprendre"
    return "⚠️ Coup spéculatif"


def classer_chevaux(chevaux):
    """Trie les partants par indice AZ décroissant, de façon stable."""
    if not isinstance(chevaux, list):
        return []
    partants = [
        c for c in chevaux
        if isinstance(c, dict)
        and c.get("numero") is not None
        and not _est_non_partant(c)
    ]
    classement = sorted(partants, key=_score_az, reverse=True)
    meilleur_indice = _score_az(classement[0]) if classement else 0.0

    for index, cheval in enumerate(classement, start=1):
        score = _score_az(cheval)
        cheval["rang"] = index
        cheval["raison"] = ajouter_raison_az(cheval, index)
        confiance = round((score / meilleur_indice) * 100) if meilleur_indice > 0 else 0
        cheval["confiance"] = max(0, min(confiance, 99 if index > 1 else 100))
        cheval["confiance_type"] = "proximite_indice_au_leader"
        cheval["confiance_interpretation"] = (
            "Proximité de l'indice AZ du leader, pas une probabilité de victoire."
        )
        cheval["proximite_au_leader"] = cheval["confiance"]
        confiance_donnees = cheval.get("confiance_donnees")
        if confiance_donnees is not None:
            try:
                valeur = float(confiance_donnees)
                if math.isfinite(valeur):
                    cheval["score_robustesse"] = round(
                        (cheval["proximite_au_leader"] + max(0, min(100, valeur))) / 2
                    )
            except (TypeError, ValueError, OverflowError):
                pass
    return classement
