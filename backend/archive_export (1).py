"""Export d'audit des archives AZ Turf Pro — LECTURE SEULE.

Ce module est utilisé uniquement par GET /api/archive/courses (réservée aux
administrateurs). Il ne fait AUCUNE écriture :

* aucune création de table (pas d'appel à archive_store._init) ;
* session PostgreSQL ouverte en lecture seule quand le serveur le permet ;
* aucune suppression, aucune fusion, aucune modification de course_key.

Les doublons sont seulement DÉTECTÉS et RAPPORTÉS. Typiquement, la clé
d'archive (archive_store._cle_course) vaut "course:<date>|<REUNION>|<COURSE>"
sans normalisation : "R1" et "1", "C1" et "1", ou "19092026" et "2026-09-19"
produisent des clés différentes pour la même course réelle. La clé
normalisée calculée ici ("2026-09-19|R1|C1") sert uniquement à les repérer.
"""
from __future__ import annotations

import re
from datetime import datetime

LIMITE_MAX = 1000
LIMITE_DEFAUT = 100
LIMITE_DOUBLONS = 20000  # garde-fou pour la lecture légère des doublons

FORMATS = ("complet", "audit")

# Colonnes du format "complet" : identiques à archive_store.lire_archive().
_COLONNES_COMPLET = (
    "id, course_key, pmu_id, date_course, reunion, course_numero, hippodrome, "
    "course_json, chevaux_json, classement_json, tickets_json, "
    "selection_az_json, selection_premium_json, favori_json, "
    "non_partants_json, arrivee_json, created_at, updated_at"
)

# Format "audit" : tickets_json (volumineux, contenu Premium détaillé) est
# volontairement omis ; la sélection Premium reste fournie via
# selection_premium_json.
_COLONNES_AUDIT = (
    "id, course_key, pmu_id, date_course, reunion, course_numero, hippodrome, "
    "course_json, chevaux_json, classement_json, "
    "selection_az_json, selection_premium_json, favori_json, "
    "non_partants_json, arrivee_json, created_at, updated_at"
)


# ---------------------------------------------------------------------------
# Normalisation (pure, sans accès base)
# ---------------------------------------------------------------------------
def normaliser_date_iso(valeur) -> str | None:
    """'19092026', '2026-09-19', '19/09/2026', '2026-09-19T10:00:00' -> '2026-09-19'."""
    if valeur is None:
        return None
    texte = str(valeur).strip()
    if not texte:
        return None

    if re.fullmatch(r"\d{8}", texte):
        # DDMMYYYY : les caractères 4-5 sont le début de l'année (19xx/20xx).
        # YYYYMMDD : ils forment le mois (01-12), jamais 19 ou 20.
        fmt = "%d%m%Y" if texte[4:6] in ("19", "20") else "%Y%m%d"
        try:
            return datetime.strptime(texte, fmt).date().isoformat()
        except ValueError:
            return None

    for candidat in (texte[:10], texte):
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(candidat, fmt).date().isoformat()
            except ValueError:
                continue
    return None


def _entier_prefixe(valeur, prefixe: str) -> int | None:
    if valeur is None:
        return None
    texte = str(valeur).strip().upper()
    m = re.fullmatch(rf"{prefixe}?\s*0*(\d+)", texte)
    if not m:
        return None
    n = int(m.group(1))
    return n if n > 0 else None


def normaliser_reunion(valeur) -> str | None:
    """'R1', 'r01', '1', ' R 1 ' -> 'R1'."""
    n = _entier_prefixe(valeur, "R")
    return f"R{n}" if n is not None else None


def normaliser_course(valeur) -> str | None:
    """'C1', 'c01', '1' -> 'C1'."""
    n = _entier_prefixe(valeur, "C")
    return f"C{n}" if n is not None else None


def cle_normalisee(date, reunion, course) -> str | None:
    d = normaliser_date_iso(date)
    r = normaliser_reunion(reunion)
    c = normaliser_course(course)
    if d and r and c:
        return f"{d}|{r}|{c}"
    return None


# ---------------------------------------------------------------------------
# Utilitaires de projection
# ---------------------------------------------------------------------------
def _numeros(valeurs) -> list[str]:
    """Liste de numéros (str) depuis une liste de numéros ou de dicts."""
    sortie: list[str] = []
    if not isinstance(valeurs, list):
        return sortie
    for v in valeurs:
        if isinstance(v, dict):
            v = v.get("numero")
        if v is None:
            continue
        t = str(v).strip()
        if t:
            sortie.append(t)
    return sortie


def _iso(valeur):
    if valeur is None:
        return None
    return valeur.isoformat() if hasattr(valeur, "isoformat") else str(valeur)


def _dict(valeur) -> dict:
    return valeur if isinstance(valeur, dict) else {}


_CHAMPS_PARTANT = (
    "numero", "nom", "rang", "indice_az", "indice_premium",
    "cote_brute", "jockey", "driver", "entraineur", "statut",
)


def _partant(cheval) -> dict:
    cheval = _dict(cheval)
    return {k: cheval[k] for k in _CHAMPS_PARTANT if cheval.get(k) is not None}


def projeter_audit(ligne: dict, infos_doublon: dict | None = None) -> dict:
    """Ligne PostgreSQL complète -> enregistrement compact pour l'audit."""
    course = _dict(ligne.get("course_json"))
    chevaux = ligne.get("chevaux_json")
    chevaux = chevaux if isinstance(chevaux, list) else []

    date_brute = ligne.get("date_course") or course.get("date") or course.get("date_course")
    reunion_brute = ligne.get("reunion") or course.get("reunion")
    numero_brut = (
        ligne.get("course_numero") or course.get("course_numero") or course.get("numero_course")
    )

    cle = cle_normalisee(date_brute, reunion_brute, numero_brut)
    arrivee = _numeros(ligne.get("arrivee_json"))
    selection_az = _numeros(ligne.get("selection_az_json"))
    selection_premium = _numeros(ligne.get("selection_premium_json"))
    favori = _dict(ligne.get("favori_json"))
    numero_favori = str(favori["numero"]).strip() if favori.get("numero") is not None else None
    gagnant = arrivee[0] if arrivee else None
    top5 = arrivee[:5]

    def _dans(selection):
        if gagnant is None or not selection:
            return None
        return gagnant in selection

    enreg = {
        "id": ligne.get("id"),
        "course_key": ligne.get("course_key"),
        "cle_normalisee": cle,
        "date": date_brute,
        "date_iso": normaliser_date_iso(date_brute),
        "reunion": reunion_brute,
        "reunion_normalisee": normaliser_reunion(reunion_brute),
        "course_numero": numero_brut,
        "course_normalisee": normaliser_course(numero_brut),
        "hippodrome": ligne.get("hippodrome") or course.get("hippodrome"),
        "nom_course": course.get("course") or course.get("nom") or course.get("libelle"),
        "nb_partants": len(chevaux),
        "partants": [_partant(c) for c in chevaux],
        "non_partants": ligne.get("non_partants_json") if isinstance(ligne.get("non_partants_json"), list) else [],
        "classement_az": _numeros(ligne.get("classement_json")),
        "selection_az": selection_az,
        "selection_premium": selection_premium,
        "favori": {k: favori[k] for k in ("numero", "nom") if favori.get(k) is not None},
        "arrivee_officielle": arrivee,
        "arrivee_presente": bool(arrivee),
        "gagnant": gagnant,
        # Constats objectifs dérivés des données ci-dessus (aucune valeur inventée) :
        "favori_gagnant": (numero_favori == gagnant) if (gagnant is not None and numero_favori) else None,
        "gagnant_dans_selection_az": _dans(selection_az),
        "gagnant_dans_selection_premium": _dans(selection_premium),
        "top5_couverts_par_selection_az": (
            sum(1 for n in top5 if n in selection_az) if (top5 and selection_az) else None
        ),
        "created_at": _iso(ligne.get("created_at")),
        "updated_at": _iso(ligne.get("updated_at")),
    }
    info = (infos_doublon or {}).get(ligne.get("id"))
    enreg["doublon"] = bool(info)
    enreg["groupe_doublon_ids"] = info["ids"] if info else []
    return enreg


# ---------------------------------------------------------------------------
# Détection des doublons (pure : travaille sur des lignes légères)
# ---------------------------------------------------------------------------
def analyser_doublons(lignes_legeres: list[dict], total_en_base: int | None = None) -> dict:
    """lignes_legeres : id, course_key, date_course, reunion, course_numero,
    hippodrome, arrivee_presente, created_at, updated_at.

    Aucune écriture. 'ligne_reference_id' est une SUGGESTION D'AUDIT
    (préfère la ligne ayant une arrivée, puis la plus ancienne) : rien n'est
    supprimé ni fusionné.
    """
    groupes: dict[str, list[dict]] = {}
    sans_cle: list[dict] = []
    for l in lignes_legeres:
        cle = cle_normalisee(l.get("date_course"), l.get("reunion"), l.get("course_numero"))
        if cle is None:
            sans_cle.append(l)
        else:
            groupes.setdefault(cle, []).append(l)

    doublons = []
    infos: dict = {}
    for cle, membres in sorted(groupes.items()):
        if len(membres) < 2:
            continue
        membres_tries = sorted(
            membres,
            key=lambda m: (0 if m.get("arrivee_presente") else 1, m.get("id") or 0),
        )
        ids = [m.get("id") for m in membres_tries]
        doublons.append({
            "cle_normalisee": cle,
            "nb_lignes": len(membres),
            "formats_reunion": sorted({str(m.get("reunion")) for m in membres}),
            "formats_course": sorted({str(m.get("course_numero")) for m in membres}),
            "formats_date": sorted({str(m.get("date_course")) for m in membres}),
            "ligne_reference_id": ids[0],
            "lignes": [
                {
                    "id": m.get("id"),
                    "course_key": m.get("course_key"),
                    "date_course": m.get("date_course"),
                    "reunion": m.get("reunion"),
                    "course_numero": m.get("course_numero"),
                    "hippodrome": m.get("hippodrome"),
                    "arrivee_presente": bool(m.get("arrivee_presente")),
                    "created_at": _iso(m.get("created_at")),
                    "updated_at": _iso(m.get("updated_at")),
                }
                for m in membres_tries
            ],
        })
        for m in membres:
            infos[m.get("id")] = {"ids": ids}

    lignes_total = len(lignes_legeres)
    # Troncature : la lecture légère est plafonnée à LIMITE_DOUBLONS lignes
    # (les plus anciennes d'abord). Si la base en contient davantage, le
    # rapport est PARTIEL. Sans total fourni, on reste prudent : un plafond
    # atteint exactement est considéré comme tronqué.
    if total_en_base is None:
        detection_tronquee = lignes_total >= LIMITE_DOUBLONS
    else:
        detection_tronquee = int(total_en_base) > lignes_total
    courses_uniques = len(groupes) + len(sans_cle)
    avec_arrivee = sum(1 for l in lignes_legeres if l.get("arrivee_presente"))
    uniques_arrivee = sum(
        1 for membres in groupes.values() if any(m.get("arrivee_presente") for m in membres)
    ) + sum(1 for l in sans_cle if l.get("arrivee_presente"))

    return {
        "resume": {
            "detection_complete": not detection_tronquee,
            "detection_tronquee": detection_tronquee,
            "lignes_analysees": lignes_total,
            "lignes_en_base": int(total_en_base) if total_en_base is not None else None,
            "limite_detection": LIMITE_DOUBLONS,
            "avertissement": (
                f"RAPPORT PARTIEL : seules les {lignes_total} lignes les plus anciennes ont été "
                "analysées ; des doublons impliquant les lignes plus récentes ne sont pas "
                "détectés. Ne pas interpréter ces comptes comme complets."
            ) if detection_tronquee else None,
            "lignes_total": lignes_total,
            "courses_uniques": courses_uniques,
            "lignes_en_surplus": lignes_total - courses_uniques,
            "groupes_en_doublon": len(doublons),
            "lignes_avec_arrivee": avec_arrivee,
            "courses_uniques_avec_arrivee": uniques_arrivee,
            "lignes_sans_cle_normalisable": len(sans_cle),
            "ids_sans_cle_normalisable": [l.get("id") for l in sans_cle],
            "note": (
                "Lecture seule : aucune archive supprimée, fusionnée ou modifiée. "
                "/api/archive/performance compte les LIGNES avec arrivée "
                "('lignes_avec_arrivee'), doublons inclus."
            ),
        },
        "doublons": doublons,
        "_infos": infos,
    }


# ---------------------------------------------------------------------------
# Accès base (lecture seule)
# ---------------------------------------------------------------------------
def _ouvrir_lecture_seule():
    from archive_store import _connexion  # import tardif : même connexion que l'existant

    conn = _connexion()
    try:
        conn.set_session(readonly=True)
    except Exception:
        # Non bloquant : l'export ne contient de toute façon que des SELECT.
        pass
    return conn


def _table_absente(erreur: Exception) -> bool:
    return getattr(erreur, "pgcode", None) == "42P01"


def borner(limit, offset) -> tuple[int, int]:
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = LIMITE_DEFAUT
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        offset = 0
    return max(1, min(limit, LIMITE_MAX)), max(0, offset)


def lire_page(limit: int, offset: int, format_export: str = "complet") -> tuple[list[dict], int]:
    """Retourne (lignes, total_en_base). Ordre stable : created_at DESC, id DESC."""
    colonnes = _COLONNES_AUDIT if format_export == "audit" else _COLONNES_COMPLET
    conn = _ouvrir_lecture_seule()
    try:
        with conn.cursor() as cur:
            try:
                cur.execute("SELECT COUNT(*) FROM az_course_archive")
                total = int(cur.fetchone()[0])
                cur.execute(
                    f"SELECT {colonnes} FROM az_course_archive "
                    "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
                    (limit, offset),
                )
            except Exception as erreur:
                if _table_absente(erreur):
                    return [], 0
                raise
            cols = [d.name for d in cur.description]
            lignes = [dict(zip(cols, row)) for row in cur.fetchall()]
        return lignes, total
    finally:
        conn.close()


def lire_lignes_legeres() -> list[dict]:
    """Toutes les lignes, colonnes d'identification seulement (pour les doublons)."""
    conn = _ouvrir_lecture_seule()
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT id, course_key,
                           COALESCE(NULLIF(date_course,''), NULLIF(course_json->>'date',''),
                                    NULLIF(course_json->>'date_course','')) AS date_course,
                           COALESCE(NULLIF(reunion,''), NULLIF(course_json->>'reunion','')) AS reunion,
                           COALESCE(NULLIF(course_numero,''), NULLIF(course_json->>'course_numero',''),
                                    NULLIF(course_json->>'numero_course','')) AS course_numero,
                           hippodrome,
                           (arrivee_json IS NOT NULL AND arrivee_json <> '[]'::jsonb) AS arrivee_presente,
                           created_at, updated_at
                    FROM az_course_archive
                    ORDER BY created_at ASC, id ASC
                    LIMIT %s
                    """,
                    (LIMITE_DOUBLONS,),
                )
            except Exception as erreur:
                if _table_absente(erreur):
                    return []
                raise
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Point d'entrée utilisé par la route
# ---------------------------------------------------------------------------
def exporter_archive(limit=LIMITE_DEFAUT, offset=0, format_export: str = "complet") -> dict:
    if format_export not in FORMATS:
        raise ValueError(f"format invalide : {format_export!r} (attendu : {', '.join(FORMATS)})")

    limit, offset = borner(limit, offset)
    lignes, total_archive = lire_page(limit, offset, format_export)

    reponse = {
        "status": "success",
        "total": len(lignes),            # inchangé : nombre de lignes renvoyées
        "total_archive": total_archive,  # nombre de lignes en base
        "limit": limit,
        "offset": offset,
        "tronque": (offset + len(lignes)) < total_archive,
    }

    if format_export == "audit":
        analyse = analyser_doublons(lire_lignes_legeres(), total_en_base=total_archive)
        reponse["format"] = "audit"
        reponse["resume_doublons"] = analyse["resume"]
        reponse["doublons"] = analyse["doublons"]
        reponse["courses"] = [projeter_audit(l, analyse["_infos"]) for l in lignes]
    else:
        reponse["courses"] = lignes
    return reponse
