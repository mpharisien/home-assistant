"""
Actualisation des données de bourse (et des indices des prix de l'INSEE) :
choix des actions concernées, et actualisation automatique chaque jour à 4 h
du matin (heure de Paris).

L'actualisation automatique tourne en tâche de fond dans l'application (un
« fil d'exécution » séparé, qui dort jusqu'à l'heure prévue). Elle fait la même
chose que le bouton « Actualiser les cours », qui reste disponible.
Si Home Assistant était arrêté à 4 h, l'actualisation est faite dès le
démarrage suivant (rattrapage), au plus une fois par jour.
"""

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from app import bourse_yahoo, inflation
from app.base_de_donnees import ecrire_parametre, lire_parametre, ouvrir_connexion
from app.outils import maintenant
from app.pea import donnees
from app.reglages import HEURE_ACTUALISATION_AUTOMATIQUE

journal = logging.getLogger(__name__)

# Clé de la table "parametres" où est notée la date de la dernière actualisation automatique
_CLE_DERNIERE_ACTUALISATION = "derniere_actualisation_automatique"
# Durée maximale d'un somme : on se réveille régulièrement pour vérifier
# l'heure (robuste aux changements d'heure et à la mise en veille).
_SOMME_MAX_SECONDES = 3600


def actions_a_actualiser(connexion) -> list:
    """
    Actions dont on récupère les données Yahoo : celles suivies dans « Actions
    à rendement », et toutes celles présentes dans l'historique (détenues
    aujourd'hui ou par le passé : leurs cours servent à retracer l'évolution
    de la valeur du PEA).
    """
    dans_historique = set()
    for m in donnees.lister_mouvements(connexion):
        dans_historique.update(i for i in (m["action_id"], m["action_recue_id"]) if i)
    return [a for a in donnees.lister_actions(connexion)
            if a["suivie"] or a["id"] in dans_historique]


def actualiser_tout(chemin_base: str) -> None:
    """Actualise les données de toutes les actions concernées (appelé en tâche de fond)."""
    connexion = ouvrir_connexion(chemin_base)
    try:
        avec_symbole = [a for a in actions_a_actualiser(connexion) if a["ticker"]]
        nb_reussites, erreurs = bourse_yahoo.actualiser_cours(connexion, avec_symbole)
        erreur_insee = inflation.actualiser_indices(connexion)
        if erreur_insee:
            erreurs.append(f"Indices des prix (INSEE) : {erreur_insee}")
        ecrire_parametre(connexion, _CLE_DERNIERE_ACTUALISATION, maintenant().date().isoformat())
        journal.info("Actualisation automatique des cours : %s action(s) sur %s mise(s) à jour.",
                     nb_reussites, len(avec_symbole))
        for erreur in erreurs:
            journal.warning("Actualisation automatique : %s", erreur)
    finally:
        connexion.close()


def prochaine_execution(instant: datetime, heure: int = HEURE_ACTUALISATION_AUTOMATIQUE) -> datetime:
    """Prochaine occurrence de `heure` h 00 (heure de Paris) strictement après `instant`."""
    cible = instant.replace(hour=heure, minute=0, second=0, microsecond=0)
    if cible <= instant:
        lendemain = (instant + timedelta(days=1)).date()
        cible = instant.replace(year=lendemain.year, month=lendemain.month, day=lendemain.day,
                                hour=heure, minute=0, second=0, microsecond=0)
    return cible


def rattrapage_necessaire(instant: datetime, derniere: str | None,
                          heure: int = HEURE_ACTUALISATION_AUTOMATIQUE) -> bool:
    """
    Vrai si l'actualisation du jour aurait déjà dû avoir lieu (il est plus de
    `heure` h) et n'a pas été faite (`derniere` = date AAAA-MM-JJ de la dernière).
    """
    return instant.hour >= heure and (derniere is None or derniere < instant.date().isoformat())


def _secondes_jusqu_a(cible: datetime) -> float:
    # Calcul en temps universel : correct même lors des changements d'heure
    return (cible.astimezone(timezone.utc) - maintenant().astimezone(timezone.utc)).total_seconds()


def _executer_sans_planter(chemin_base: str) -> None:
    """Une erreur imprévue ne doit pas arrêter l'actualisation des jours suivants."""
    try:
        actualiser_tout(chemin_base)
    except Exception:  # noqa: BLE001 - on note toute erreur dans le journal
        journal.exception("Échec de l'actualisation automatique des cours")


def _boucle(chemin_base: str) -> None:
    connexion = ouvrir_connexion(chemin_base)
    try:
        derniere = lire_parametre(connexion, _CLE_DERNIERE_ACTUALISATION)
    finally:
        connexion.close()
    if rattrapage_necessaire(maintenant(), derniere):
        journal.info("Actualisation des cours de ce matin non faite : lancement immédiat.")
        _executer_sans_planter(chemin_base)

    while True:
        cible = prochaine_execution(maintenant())
        journal.info("Prochaine actualisation automatique des cours : %s",
                     cible.strftime("%d/%m/%Y à %H:%M"))
        while (restant := _secondes_jusqu_a(cible)) > 0:
            time.sleep(min(restant, _SOMME_MAX_SECONDES))
        _executer_sans_planter(chemin_base)


def demarrer_actualisation_quotidienne(chemin_base: str) -> threading.Thread:
    """Lance la tâche de fond (daemon = elle s'arrête avec l'application)."""
    fil = threading.Thread(target=_boucle, args=(chemin_base,),
                           name="actualisation-cours", daemon=True)
    fil.start()
    return fil
