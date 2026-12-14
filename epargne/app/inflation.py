"""
Inflation : indice des prix à la consommation publié par l'INSEE.

L'INSEE publie chaque mois un indice des prix (100 = moyenne de l'année de
base). Le rapport entre deux indices donne la hausse des prix entre deux
dates : 1 000 € de mars 2019 valent 1 000 × indice(aujourd'hui) / indice(mars 2019)
en euros d'aujourd'hui.

Les indices sont récupérés sur le service public de l'INSEE (aucun compte ni
clé n'est nécessaire), en même temps que les cours de bourse, et conservés
dans la table « indices_prix ». La série utilisée est réglée dans reglages.py.

L'indice d'un mois est publié vers le milieu du mois suivant : pour les
dates les plus récentes, on utilise le dernier indice connu.
"""

import gzip
import logging
import urllib.error
import urllib.request
import xml.etree.ElementTree as ElementTree
from bisect import bisect_right
from datetime import date

from app.reglages import SERIE_INSEE_PRIX

journal = logging.getLogger(__name__)

URL_INSEE = "https://bdm.insee.fr/series/sdmx/data/SERIES_BDM/{serie}"
DELAI_MAX_SECONDES = 30


class ErreurInsee(Exception):
    """Erreur lors de la récupération des indices (message destiné à l'utilisateur)."""


# ----------------------------------------------------------------------------
# Lecture de la réponse (sans accès réseau : facile à tester)
# ----------------------------------------------------------------------------

def analyser_reponse(contenu: bytes) -> list[tuple[str, float]]:
    """Extrait les couples (mois AAAA-MM, indice) de la réponse XML de l'INSEE."""
    try:
        racine = ElementTree.fromstring(contenu)
    except ElementTree.ParseError as erreur:
        raise ErreurInsee(f"Réponse de l'INSEE illisible ({erreur}).") from None
    indices = {}
    for element in racine.iter():
        # Les balises sont préfixées par un espace de noms : on regarde la fin du nom
        if not element.tag.endswith("Obs"):
            continue
        mois, valeur = element.get("TIME_PERIOD"), element.get("OBS_VALUE")
        if not mois or len(mois) != 7 or not valeur:
            continue
        try:
            indices[mois] = float(valeur)
        except ValueError:
            continue
    if not indices:
        raise ErreurInsee("Réponse de l'INSEE sans aucun indice (la série a-t-elle changé ?).")
    return sorted(indices.items())


# ----------------------------------------------------------------------------
# Accès réseau et base de données
# ----------------------------------------------------------------------------

def telecharger_indices(serie: str = SERIE_INSEE_PRIX) -> list[tuple[str, float]]:
    requete = urllib.request.Request(URL_INSEE.format(serie=serie),
                                     headers={"Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(requete, timeout=DELAI_MAX_SECONDES) as reponse:
            contenu = reponse.read()
            if reponse.headers.get("Content-Encoding", "").lower() == "gzip":
                contenu = gzip.decompress(contenu)
    except urllib.error.HTTPError as erreur:
        raise ErreurInsee(f"L'INSEE a répondu par une erreur (code {erreur.code}).") from None
    except (urllib.error.URLError, OSError, EOFError) as erreur:
        raise ErreurInsee(f"Impossible de joindre l'INSEE ({erreur}).") from None
    return analyser_reponse(contenu)


def enregistrer_indices(connexion, indices: list[tuple[str, float]]) -> None:
    """Remplace tous les indices (une nouvelle base de l'INSEE change toutes les valeurs)."""
    connexion.execute("DELETE FROM indices_prix")
    connexion.executemany("INSERT INTO indices_prix (mois, indice) VALUES (?, ?)", indices)
    connexion.commit()


def actualiser_indices(connexion) -> str | None:
    """Récupère et enregistre les indices. Renvoie un message d'erreur, ou None si tout va bien."""
    try:
        enregistrer_indices(connexion, telecharger_indices())
    except ErreurInsee as erreur:
        journal.warning("Indices des prix : %s", erreur)
        return str(erreur)
    return None


def lire_indices(connexion) -> "IndicesPrix":
    return IndicesPrix(
        [(l["mois"], l["indice"]) for l in connexion.execute("SELECT mois, indice FROM indices_prix ORDER BY mois")]
    )


# ----------------------------------------------------------------------------
# Utilisation des indices
# ----------------------------------------------------------------------------

class IndicesPrix:
    """Indices mensuels, avec le calcul de la hausse des prix entre deux dates."""

    def __init__(self, indices: list[tuple[str, float]]):
        self._mois = [mois for mois, _ in indices]
        self._valeurs = [valeur for _, valeur in indices]

    def __bool__(self) -> bool:
        return bool(self._mois)

    def indice(self, jour: date | str) -> float | None:
        """
        Indice du mois de `jour`. Après le dernier mois publié : le dernier
        indice connu. Avant le premier : None (inflation inconnue).
        """
        mois = str(jour)[:7]
        index = bisect_right(self._mois, mois) - 1
        return self._valeurs[index] if index >= 0 else None

    def coefficient(self, depuis: date | str, jusqu_au: date | str) -> float | None:
        """Hausse des prix entre deux dates (1.05 = +5 %), None si inconnue."""
        debut, fin = self.indice(depuis), self.indice(jusqu_au)
        if not debut or fin is None:
            return None
        return fin / debut
