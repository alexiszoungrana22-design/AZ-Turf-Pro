# =====================================
# AZ TURF PRO - GENERATION DES TICKETS (V42)
# =====================================
import math


def _est_non_partant(c):
    statut = str(c.get("statut", "") or "").strip().upper().replace("-", "_")
    return statut in {"NP", "NON_PARTANT"} or c.get("est_non_partant") is True


def _valides(classement):
    if not isinstance(classement, list):
        return []
    return [
        c for c in classement
        if isinstance(c, dict)
        and c.get("numero") is not None
        and not _est_non_partant(c)
    ]


def _numero(c):
    return str(c.get("numero"))


def _score(c, cle):
    valeur = c.get(cle)
    if valeur in (None, "") and cle == "indice_az":
        valeur = c.get("score_az", 0)
    try:
        score = float(valeur or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return score if math.isfinite(score) else 0.0


def _uniques(seq):
    resultat = []
    vus = set()
    for x in seq:
        sx = str(x)
        if sx not in vus:
            vus.add(sx)
            resultat.append(sx)
    return resultat


def generer_champ_reduit(classement):
    numeros = [_numero(c) for c in _valides(classement)]
    if len(numeros) < 3:
        return {"format": "", "bases": [], "complements": [], "disponible": False}
    bases = [numeros[0], numeros[1], "X", numeros[2], "X"]
    complements = numeros[3:7]
    fmt = "-".join(bases)
    if complements:
        fmt += " / " + "-".join(complements)
    return {"format": fmt, "bases": bases, "complements": complements, "disponible": True}


def _score_derniere_minute(c):
    return (
        _score(c, "cote") * 2.0
        + _score(c, "forme") * 1.2
        + _score(c, "regularite") * 0.8
    )


def generer_ticket_derniere_minute(classement):
    valides = _valides(classement)
    ordre = sorted(valides, key=_score_derniere_minute, reverse=True)
    selection = [_numero(c) for c in ordre[:6]]
    joker = _numero(ordre[6]) if len(ordre) > 6 else None
    return {"selection": selection, "joker": joker, "format": "-".join(selection)}


def generer_tickets_az(classement):
    valides = _valides(classement)
    if not valides:
        return {"gratuit": {}, "premium": {}}

    # Ordre AZ unique et stable : même règle que ranking.classer_chevaux.
    ordre_az = sorted(valides, key=lambda c: _score(c, "indice_az"), reverse=True)
    az = [_numero(c) for c in ordre_az]

    ordre_premium = sorted(valides, key=lambda c: _score(c, "indice_premium"), reverse=True)
    premium = [_numero(c) for c in ordre_premium]

    selection = []
    positions = (0, 1, 3, 5, 2, 4, 6, 7)
    for pos in positions:
        if pos < len(premium) and premium[pos] not in selection:
            selection.append(premium[pos])
    for n in premium:
        if n not in selection:
            selection.append(n)
    selection = selection[:8]

    quinte_premium = selection[:6]
    if len(az) >= 6 and quinte_premium == az[:6]:
        remplacement = next((n for n in premium[6:] if n not in quinte_premium), None)
        if remplacement:
            quinte_premium[-1] = remplacement
    quinte_premium = _uniques(quinte_premium)[:6]

    quarte = quinte_premium[:5]
    trio = quinte_premium[:3]
    couples = []
    if len(quinte_premium) >= 3:
        a, b, c = quinte_premium[:3]
        couples = [[a, b], [a, c], [b, c]]

    champ = generer_champ_reduit(ordre_premium)
    derniere = generer_ticket_derniere_minute(valides)
    if derniere["selection"] == quinte_premium and len(valides) > 6:
        candidats = [_numero(c) for c in sorted(valides, key=_score_derniere_minute, reverse=True)]
        alt = next((n for n in candidats if n not in quinte_premium), None)
        if alt:
            derniere["selection"][-1] = alt
            derniere["format"] = "-".join(derniere["selection"])

    gratuit = {
        "quinte": az[:7],
        "deux_sur_quatre": az[:4],
        "couple_place": az[:2],
    }
    premium_data = {
        "selection_quinte": selection,
        "quinte": quinte_premium,
        "quarte": quarte,
        "trio": trio,
        "couple_gagnant_place": couples,
        "champ_reduit": champ,
        "ticket_derniere_minute": derniere,
        "methode": "Indice Premium AZ Pro : valeur + forme + régularité + expérience, avec diversification des tickets.",
        "message_fin": "🍀 Bonne chance ! Les tickets Premium sont générés séparément du ticket gratuit et la dernière minute est calculée indépendamment.",
    }
    return {"gratuit": gratuit, "premium": premium_data}
