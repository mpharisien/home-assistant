"""
Calculs du PEA, à partir de l'historique des mouvements.

Rien n'est stocké : tout (quantités détenues, prix de revient, liquidités...)
est recalculé à partir de l'historique à chaque affichage. Ainsi, corriger un
mouvement passé corrige automatiquement tous les résultats.

PRIX DE REVIENT (méthode du « prix moyen pondéré », utilisée en France) :
  - un achat ajoute son montant (frais inclus) au prix de revient total ;
  - une vente retire du prix de revient la part correspondant aux titres
    vendus ; le prix de revient unitaire (PRU) des titres restants ne change pas ;
  - un remboursement lié à une action diminue son prix de revient.

OPÉRATIONS SUR TITRES (décidées par la société, sans achat ni vente de ta part) :
  - attribution d'actions gratuites : le nombre de titres augmente, le prix de
    revient total ne change pas (le PRU baisse) ;
  - division / regroupement : le nombre de titres est multiplié par la parité
    (2 pour une division par 2, 0,1 pour un regroupement de 10 en 1), le prix
    de revient total ne change pas ;
  - dividende payé en actions : c'est un dividende aussitôt réinvesti. Il compte
    dans les dividendes reçus et augmente le prix de revient, sans toucher aux
    liquidités ;
  - fusion / échange de titres : les titres remis disparaissent, les titres
    reçus (d'une autre action) reprennent leur prix de revient. Pas de
    plus-value réalisée : rien n'est vendu ;
  - scission : les titres d'origine sont conservés, des titres d'une autre
    société sont reçus, et une part du prix de revient (publiée par la
    société) passe des premiers aux seconds.
"""

import calendar
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import mean

from app import inflation, outils
from app.pea import donnees
from app.reglages import (
    DIVIDENDES_ANNEES_APRES,
    DIVIDENDES_ANNEES_AVANT,
    MOYENNE_ANNEES_AVANT,
    SEUIL_TENDANCE,
    TYPES_DIVIDENDE,
)

# En dessous de ce seuil, une quantité est considérée comme nulle
# (les calculs avec des nombres à virgule ne sont jamais parfaitement exacts).
_EPSILON = 1e-9


# ----------------------------------------------------------------------------
# Rejeu de l'historique
# ----------------------------------------------------------------------------

@dataclass
class Position:
    """Situation d'une action dans le PEA."""
    action_id: int
    nom: str
    quantite: float = 0.0
    cout_total: float = 0.0           # prix de revient des titres détenus (frais inclus)
    dividendes: float = 0.0           # total des dividendes reçus depuis le début
    plus_value_realisee: float = 0.0  # gains / pertes des ventes passées
    cours_actuel: float | None = None
    # Dividende par action servant à estimer le revenu annuel : celui de
    # l'exercice en cours, à défaut celui de l'exercice précédent.
    dividende_reference: float | None = None
    annee_dividende_reference: int | None = None

    @property
    def detenue(self) -> bool:
        return self.quantite > _EPSILON

    @property
    def revenu_estime(self) -> float | None:
        """Dividendes annuels attendus avec le nombre de titres détenus aujourd'hui."""
        if not self.detenue or self.dividende_reference is None:
            return None
        return self.quantite * self.dividende_reference

    @property
    def rendement_sur_pru(self) -> float | None:
        """Dividende de référence ÷ PRU (« rendement sur prix de revient »)."""
        pru = self.pru
        if self.dividende_reference is None or not pru or pru <= 0:
            return None
        return self.dividende_reference / pru

    @property
    def pru(self) -> float | None:
        """Prix de revient unitaire."""
        return self.cout_total / self.quantite if self.detenue else None

    @property
    def valeur(self) -> float | None:
        """Valeur au cours actuel (None si le cours n'est pas connu)."""
        if not self.detenue or self.cours_actuel is None:
            return None
        return self.quantite * self.cours_actuel

    @property
    def valeur_retenue(self) -> float:
        """Valeur au cours actuel, ou à défaut le prix de revient."""
        valeur = self.valeur
        return valeur if valeur is not None else self.cout_total

    @property
    def plus_value_latente(self) -> float | None:
        valeur = self.valeur
        return None if valeur is None else valeur - self.cout_total

    @property
    def plus_value_latente_ratio(self) -> float | None:
        plus_value = self.plus_value_latente
        if plus_value is None or self.cout_total <= 0:
            return None
        return plus_value / self.cout_total


@dataclass
class EtatPea:
    """Résultat du rejeu de l'historique à une date donnée."""
    positions: dict[int, Position] = field(default_factory=dict)
    liquidites: float = 0.0
    apports_nets: float = 0.0  # ajouts - retraits de liquidités
    frais_et_taxes: float = 0.0           # mouvements « Frais / taxes »
    remboursements_generaux: float = 0.0  # remboursements sans action (frais remboursés...)
    anomalies: list[str] = field(default_factory=list)


def rejouer_mouvements(mouvements, jusqu_au: str | None = None) -> EtatPea:
    """
    Rejoue les mouvements dans l'ordre pour calculer la situation du PEA.

    `mouvements` : lignes triées par date (puis par ordre de saisie), avec les
    clés date, type, action_id, nom_action, quantite, montant, parite.
    `jusqu_au` : si renseigné (AAAA-MM-JJ), ignore les mouvements postérieurs.
    """
    etat = EtatPea()
    for mouvement in mouvements:
        if jusqu_au is not None and mouvement["date"] > jusqu_au:
            continue
        appliquer_mouvement(etat, mouvement)
    return etat


def appliquer_mouvement(etat: EtatPea, mouvement) -> None:
    """Met à jour `etat` avec un mouvement (voir les règles en haut du fichier)."""
    type_mouvement = mouvement["type"]
    montant = mouvement["montant"] or 0.0

    if type_mouvement == "apport":
        etat.liquidites += montant
        etat.apports_nets += montant
        return
    if type_mouvement == "retrait":
        etat.liquidites -= montant
        etat.apports_nets -= montant
        return
    if type_mouvement == "frais":
        etat.liquidites -= montant
        etat.frais_et_taxes += montant
        return
    if type_mouvement == "remboursement":
        etat.liquidites += montant
        if mouvement["action_id"] is None:
            # Remboursement général (frais, taxe...) : rien d'autre à faire
            etat.remboursements_generaux += montant
            return
        # Sinon, on continue ci-dessous pour mettre à jour l'action concernée

    # Mouvements liés à une action
    action_id = mouvement["action_id"]
    position = etat.positions.get(action_id)
    if position is None:
        position = Position(action_id=action_id, nom=mouvement["nom_action"] or "?")
        etat.positions[action_id] = position
    quantite = mouvement["quantite"] or 0.0

    if type_mouvement == "achat":
        position.quantite += quantite
        position.cout_total += montant
        etat.liquidites -= montant

    elif type_mouvement == "vente":
        etat.liquidites += montant
        if quantite > position.quantite + _EPSILON:
            etat.anomalies.append(
                f"{outils.format_date(mouvement['date'])} : vente de "
                f"{outils.format_quantite(quantite)} {position.nom} alors que seulement "
                f"{outils.format_quantite(position.quantite)} étaient détenues "
                "(un achat manque peut-être dans l'historique)."
            )
        part_vendue = min(quantite / position.quantite, 1.0) if position.detenue else 1.0
        cout_vendu = position.cout_total * part_vendue
        position.cout_total -= cout_vendu
        position.quantite -= quantite
        position.plus_value_realisee += montant - cout_vendu
        if position.quantite <= _EPSILON:
            position.quantite = 0.0
            position.cout_total = 0.0

    elif type_mouvement == "dividende":
        position.dividendes += montant
        etat.liquidites += montant

    elif type_mouvement == "remboursement":
        # Argent rendu au titre de cette action (capital rendu, taxe
        # remboursée...) : il diminue le prix de revient des titres détenus.
        # Ce qui dépasserait le prix de revient (ou si l'action n'est plus
        # détenue) est compté comme un gain réalisé.
        baisse_cout = min(montant, position.cout_total) if position.detenue else 0.0
        position.cout_total -= baisse_cout
        position.plus_value_realisee += montant - baisse_cout

    elif type_mouvement == "attribution":
        # Actions gratuites : plus de titres pour le même prix de revient
        position.quantite += quantite

    elif type_mouvement == "division":
        parite = mouvement["parite"]
        if not position.detenue:
            etat.anomalies.append(
                f"{outils.format_date(mouvement['date'])} : division / regroupement de "
                f"{position.nom} alors qu'aucun titre n'est détenu."
            )
        elif parite and parite > 0:
            position.quantite *= parite

    elif type_mouvement == "dividende_actions":
        # Dividende réinvesti en titres : compté comme dividende, et comme un
        # achat payé par ce dividende (les liquidités ne changent pas).
        position.quantite += quantite
        position.cout_total += montant
        position.dividendes += montant

    elif type_mouvement in ("fusion", "scission"):
        _appliquer_echange(etat, position, mouvement)


def _appliquer_echange(etat: EtatPea, position: Position, mouvement) -> None:
    """Fusion ou scission : une partie du prix de revient passe à l'action reçue."""
    type_mouvement = mouvement["type"]
    libelle = "fusion" if type_mouvement == "fusion" else "scission"
    if not position.detenue:
        etat.anomalies.append(
            f"{outils.format_date(mouvement['date'])} : {libelle} de {position.nom} "
            "alors qu'aucun titre n'est détenu."
        )
        return

    if type_mouvement == "fusion":
        quantite = mouvement["quantite"] or 0.0
        if quantite > position.quantite + _EPSILON:
            etat.anomalies.append(
                f"{outils.format_date(mouvement['date'])} : fusion de "
                f"{outils.format_quantite(quantite)} {position.nom} alors que seulement "
                f"{outils.format_quantite(position.quantite)} étaient détenues."
            )
        part = min(quantite / position.quantite, 1.0)
        cout_transfere = position.cout_total * part
        position.quantite -= quantite
        if position.quantite <= _EPSILON:
            position.quantite = 0.0
            cout_transfere = position.cout_total
    else:
        cout_transfere = position.cout_total * min(max(mouvement["part_cout"] or 0.0, 0.0), 1.0)
    position.cout_total -= cout_transfere

    action_recue_id = mouvement["action_recue_id"]
    recue = etat.positions.get(action_recue_id)
    if recue is None:
        recue = Position(action_id=action_recue_id, nom=mouvement["nom_action_recue"] or "?")
        etat.positions[action_recue_id] = recue
    recue.quantite += mouvement["quantite_recue"] or 0.0
    recue.cout_total += cout_transfere


# ----------------------------------------------------------------------------
# Portefeuille actuel
# ----------------------------------------------------------------------------

@dataclass
class Portefeuille:
    positions: list[Position]           # actions détenues
    positions_soldees: list[Position]   # actions entièrement vendues
    liquidites: float
    apports_nets: float
    valeur_titres: float
    cout_titres: float
    plus_value_latente: float           # sur les titres dont le cours est connu
    plus_value_latente_ratio: float | None
    valeur_totale: float                # titres + liquidités
    dividendes_annee: float
    dividendes_annee_precedente: float
    dividendes_total: float
    cours_manquants: list[str]
    anomalies: list[str]
    date_maj_cours: str | None
    # --- Performance globale (voir calculer_portefeuille) ---
    gain_total: float                   # valeur totale - versements nets
    gain_total_ratio: float | None      # gain total ÷ versements nets
    plus_value_realisee: float          # ventes et remboursements de capital, toutes actions
    frais_et_taxes: float               # mouvements « Frais / taxes »
    remboursements_generaux: float      # remboursements sans action
    tri: float | None                   # performance annualisée (taux de rendement interne)
    tri_reel: float | None              # la même, après inflation
    date_premier_versement: str | None
    # --- Revenus de dividendes attendus ---
    revenu_estime: float                # somme des revenus estimés des actions détenues
    sans_dividende_reference: list[str] # actions détenues sans dividende renseigné

    @property
    def tri_peu_significatif(self) -> bool:
        """Sur moins d'un an, un taux annualisé exagère les variations."""
        if self.date_premier_versement is None:
            return False
        return (outils.aujourdhui() - date.fromisoformat(self.date_premier_versement)).days < 365


def dividende_de_reference(dividendes_action: dict[int, float],
                           annee_courante: int) -> tuple[int, float] | None:
    """Dividende par action de l'exercice en cours, à défaut de l'exercice précédent."""
    for annee in (annee_courante, annee_courante - 1):
        if annee in dividendes_action:
            return annee, dividendes_action[annee]
    return None


def calculer_portefeuille(connexion) -> Portefeuille:
    """
    Situation actuelle du PEA.

    GAIN TOTAL = valeur totale (titres + liquidités) - versements nets.
    Il se décompose exactement en :
        plus-values latentes + plus-values réalisées + dividendes reçus
        + remboursements de frais - frais et taxes
    (les frais de courtage sont inclus dans les prix de revient, donc dans les plus-values).
    """
    mouvements = donnees.lister_mouvements(connexion)
    etat = rejouer_mouvements(mouvements)
    cours = donnees.lire_cours(connexion)
    dividendes_exercice = donnees.lire_dividendes_exercice(connexion)
    annee = outils.aujourdhui().year
    indices = inflation.lire_indices(connexion)

    for position in etat.positions.values():
        ligne_cours = cours.get(position.action_id)
        position.cours_actuel = ligne_cours["cours_actuel"] if ligne_cours else None
        reference = dividende_de_reference(dividendes_exercice.get(position.action_id, {}), annee)
        if reference is not None:
            position.annee_dividende_reference, position.dividende_reference = reference

    detenues = sorted(
        (p for p in etat.positions.values() if p.detenue),
        key=lambda p: p.valeur_retenue, reverse=True,
    )
    soldees = sorted(
        (p for p in etat.positions.values() if not p.detenue),
        key=lambda p: p.nom.lower(),
    )

    avec_cours = [p for p in detenues if p.valeur is not None]
    cout_avec_cours = sum(p.cout_total for p in avec_cours)
    plus_value_latente = sum(p.plus_value_latente for p in avec_cours)

    def dividendes_de(annee_recherchee: int) -> float:
        return sum(
            m["montant"] for m in mouvements
            if m["type"] in TYPES_DIVIDENDE and m["date"].startswith(f"{annee_recherchee}-")
        )

    dates_maj = [
        cours[p.action_id]["date_maj"] for p in detenues
        if p.action_id in cours and cours[p.action_id]["date_maj"]
    ]
    valeur_titres = sum(p.valeur_retenue for p in detenues)
    valeur_totale = valeur_titres + etat.liquidites
    gain_total = valeur_totale - etat.apports_nets
    versements = [m["date"] for m in mouvements if m["type"] == "apport"]

    return Portefeuille(
        positions=detenues,
        positions_soldees=soldees,
        liquidites=etat.liquidites,
        apports_nets=etat.apports_nets,
        valeur_titres=valeur_titres,
        cout_titres=sum(p.cout_total for p in detenues),
        plus_value_latente=plus_value_latente,
        plus_value_latente_ratio=plus_value_latente / cout_avec_cours if cout_avec_cours > 0 else None,
        valeur_totale=valeur_totale,
        dividendes_annee=dividendes_de(annee),
        dividendes_annee_precedente=dividendes_de(annee - 1),
        dividendes_total=sum(p.dividendes for p in etat.positions.values()),
        cours_manquants=[p.nom for p in detenues if p.valeur is None],
        anomalies=etat.anomalies,
        # Date de la plus ancienne mise à jour parmi les actions détenues :
        # c'est elle qui indique si les cours affichés sont à jour.
        date_maj_cours=min(dates_maj) if dates_maj else None,
        gain_total=gain_total,
        gain_total_ratio=gain_total / etat.apports_nets if etat.apports_nets > 0 else None,
        plus_value_realisee=sum(p.plus_value_realisee for p in etat.positions.values()),
        frais_et_taxes=etat.frais_et_taxes,
        remboursements_generaux=etat.remboursements_generaux,
        tri=calculer_tri(flux_de_tresorerie(mouvements, valeur_totale, outils.aujourdhui())),
        tri_reel=calculer_tri_reel(
            flux_de_tresorerie(mouvements, valeur_totale, outils.aujourdhui()), indices),
        date_premier_versement=min(versements) if versements else None,
        revenu_estime=sum(p.revenu_estime or 0.0 for p in detenues),
        sans_dividende_reference=[p.nom for p in detenues if p.dividende_reference is None],
    )


# ----------------------------------------------------------------------------
# Performance annualisée (taux de rendement interne, « TRI »)
# ----------------------------------------------------------------------------

def flux_de_tresorerie(mouvements, valeur_finale: float, date_finale: date) -> list[tuple[date, float]]:
    """
    Argent versé et retiré, vu de ton côté : un versement est négatif (il sort
    de ta poche), un retrait est positif. La valeur actuelle du PEA est comptée
    comme si tu retirais tout aujourd'hui.
    """
    flux = []
    for m in mouvements:
        if m["type"] == "apport":
            flux.append((date.fromisoformat(m["date"]), -m["montant"]))
        elif m["type"] == "retrait":
            flux.append((date.fromisoformat(m["date"]), m["montant"]))
    flux.append((date_finale, valeur_finale))
    return flux


def calculer_tri(flux: list[tuple[date, float]]) -> float | None:
    """
    Taux annuel qui rend la somme des flux actualisés égale à zéro (comme la
    fonction TRI.PAIEMENTS / XIRR d'un tableur). Il tient compte de la date de
    chaque versement : 1 000 € placés depuis 5 ans ne pèsent pas comme 1 000 €
    versés le mois dernier. Renvoie None s'il ne peut pas être calculé.
    """
    if not any(m < 0 for _, m in flux) or not any(m > 0 for _, m in flux):
        return None
    debut = min(d for d, _ in flux)
    if max(d for d, _ in flux) == debut:
        return None

    def valeur_actualisee(taux: float) -> float:
        return sum(m / (1 + taux) ** ((d - debut).days / 365.25) for d, m in flux)

    # Recherche par dichotomie entre -99 % et +1000 % par an
    bas, haut = -0.99, 10.0
    va_bas = valeur_actualisee(bas)
    if va_bas * valeur_actualisee(haut) > 0:
        return None
    for _ in range(200):
        milieu = (bas + haut) / 2
        va_milieu = valeur_actualisee(milieu)
        if (va_milieu > 0) == (va_bas > 0):
            bas, va_bas = milieu, va_milieu
        else:
            haut = milieu
        if haut - bas < 1e-10:
            break
    return (bas + haut) / 2


def calculer_tri_reel(flux: list[tuple[date, float]], indices) -> float | None:
    """
    Performance annualisée après inflation : chaque versement et retrait est
    converti en euros d'aujourd'hui (multiplié par la hausse des prix depuis
    sa date), puis le taux est calculé comme d'habitude. Il répond à la
    question : « mon pouvoir d'achat a-t-il augmenté, et de combien par an ? ».
    None si les indices des prix ne sont pas connus pour toutes les dates.
    """
    if not indices or not flux:
        return None
    date_finale = max(d for d, _ in flux)
    flux_reels = []
    for jour, montant in flux:
        coefficient = indices.coefficient(jour, date_finale)
        if coefficient is None:
            return None
        flux_reels.append((jour, montant * coefficient))
    return calculer_tri(flux_reels)


# ----------------------------------------------------------------------------
# Frais par année
# ----------------------------------------------------------------------------

@dataclass
class FraisAnnee:
    annee: int
    courtage: float = 0.0          # frais des achats et ventes (colonne Frais)
    frais_et_taxes: float = 0.0    # mouvements « Frais / taxes » (droits de garde, TTF...)
    remboursements: float = 0.0    # remboursements sans action (frais remboursés)

    @property
    def net(self) -> float:
        return self.courtage + self.frais_et_taxes - self.remboursements


def calculer_frais_par_annee(mouvements) -> list[FraisAnnee]:
    """Frais payés par année, de la plus récente à la plus ancienne."""
    par_annee: dict[int, FraisAnnee] = {}

    def ligne(m) -> FraisAnnee:
        annee = int(m["date"][:4])
        return par_annee.setdefault(annee, FraisAnnee(annee))

    for m in mouvements:
        if m["type"] in ("achat", "vente") and m["frais"]:
            ligne(m).courtage += m["frais"]
        elif m["type"] == "frais":
            ligne(m).frais_et_taxes += m["montant"]
        elif m["type"] == "remboursement" and m["action_id"] is None:
            ligne(m).remboursements += m["montant"]
    return sorted(par_annee.values(), key=lambda f: f.annee, reverse=True)


# ----------------------------------------------------------------------------
# Évolution de la valeur du PEA dans le temps
# ----------------------------------------------------------------------------

@dataclass
class PointEvolution:
    date: str
    valeur: float            # titres + liquidités
    versements_nets: float   # cumul des ajouts - retraits de liquidités
    # Les mêmes versements, chacun augmenté de l'inflation depuis sa date
    # (en euros de ce jour-là). None si les indices des prix manquent.
    versements_inflation: float | None = None

    @property
    def gain(self) -> float:
        """Gain total à cette date : valeur - versements nets."""
        return round(self.valeur - self.versements_nets, 2)


def calculer_evolution(mouvements, historique: dict[int, list[tuple[str, float]]],
                       cours_actuels: dict[int, float], jusqu_au: date,
                       indices=None) -> list[PointEvolution]:
    """
    Valeur du PEA jour par jour (jours de semaine, la bourse étant fermée le
    week-end), du premier mouvement à `jusqu_au`.

    À chaque date, les mouvements passés sont rejoués et chaque action détenue
    est valorisée au dernier cours de clôture connu (`historique`, venant de
    Yahoo). Le dernier point utilise les cours actuels. Sans cours connu à une
    date, l'action est comptée à son prix de revient. Les cours de l'historique
    sont ceux de l'époque (non ajustés des divisions survenues depuis), comme
    le nombre de titres détenus à cette date.

    `indices` (facultatif, inflation.IndicesPrix) : pour calculer aussi les
    versements corrigés de l'inflation.
    """
    if not mouvements:
        return []
    debut = date.fromisoformat(mouvements[0]["date"])
    if debut > jusqu_au:
        return []

    dates = []
    jour = debut
    while jour < jusqu_au:
        if jour == debut or jour.weekday() < 5:  # 5 = samedi, 6 = dimanche
            dates.append(jour)
        jour += timedelta(days=1)
    dates.append(jusqu_au)

    dates_historique = {aid: [d for d, _ in lignes] for aid, lignes in historique.items()}

    def cours_a_la_date(action_id: int, jour_iso: str, dernier_point: bool) -> float | None:
        if dernier_point and cours_actuels.get(action_id) is not None:
            return cours_actuels[action_id]
        lignes = historique.get(action_id)
        if not lignes:
            return None
        index = bisect_right(dates_historique[action_id], jour_iso) - 1
        if index < 0:
            return None
        return lignes[index][1]

    etat = EtatPea()
    index_mouvement = 0
    points = []
    # Versements corrigés de l'inflation à la date J = indice(J) × somme des
    # versements divisés chacun par l'indice de leur date.
    avec_inflation = bool(indices)
    versements_sur_indice = 0.0
    for numero, jour in enumerate(dates):
        jour_iso = jour.isoformat()
        while index_mouvement < len(mouvements) and mouvements[index_mouvement]["date"] <= jour_iso:
            mouvement = mouvements[index_mouvement]
            appliquer_mouvement(etat, mouvement)
            index_mouvement += 1
            if avec_inflation and mouvement["type"] in ("apport", "retrait"):
                indice = indices.indice(mouvement["date"])
                if not indice:
                    avec_inflation = False  # versement plus ancien que les indices connus
                else:
                    signe = 1 if mouvement["type"] == "apport" else -1
                    versements_sur_indice += signe * (mouvement["montant"] or 0.0) / indice
        valeur = etat.liquidites
        for position in etat.positions.values():
            if not position.detenue:
                continue
            cours = cours_a_la_date(position.action_id, jour_iso, numero == len(dates) - 1)
            valeur += position.quantite * cours if cours is not None else position.cout_total
        points.append(PointEvolution(jour_iso, round(valeur, 2), round(etat.apports_nets, 2)))
        indice_du_jour = indices.indice(jour) if avec_inflation else None
        if indice_du_jour is None:
            avec_inflation = False
        else:
            points[-1].versements_inflation = round(indice_du_jour * versements_sur_indice, 2)
    if not avec_inflation:
        for point in points:
            point.versements_inflation = None
    return points


# Périodes proposées pour les graphiques : (code, libellé, nombre de mois en arrière)
PERIODES_EVOLUTION = (("1m", "1 mois", 1), ("1a", "1 an", 12), ("5a", "5 ans", 60), ("tout", "Tout", None))
# Au-delà, les points sont espacés (sur 10 ans : environ un par semaine) pour
# garder un graphique lisible et une page légère.
NB_POINTS_MAX_GRAPHIQUE = 400


def ajouter_mois(jour: date, nb_mois: int) -> date:
    """31/01 + 1 mois = 28 ou 29/02 ; 29/02/2024 + 60 mois = 28/02/2029."""
    annee, mois = divmod(jour.year * 12 + jour.month - 1 + nb_mois, 12)
    mois += 1
    dernier_jour = calendar.monthrange(annee, mois)[1]  # le 31 n'existe pas tous les mois
    return date(annee, mois, min(jour.day, dernier_jour))


def reculer_de_mois(jour: date, nb_mois: int) -> date:
    """13/12/2026 - 1 mois = 13/11/2026 ; 31/03 - 1 mois = 28 ou 29/02."""
    return ajouter_mois(jour, -nb_mois)


@dataclass
class PeriodeEvolution:
    code: str
    libelle: str
    points: list[PointEvolution]

    @property
    def variation_gain(self) -> float | None:
        """Ce que le PEA a rapporté pendant la période (évolution du gain total)."""
        if len(self.points) < 2:
            return None
        return round(self.points[-1].gain - self.points[0].gain, 2)


def decouper_en_periodes(points: list[PointEvolution], aujourd_hui: date) -> list[PeriodeEvolution]:
    """
    Points de chaque période (1 mois, 1 an, 5 ans, tout). Une période plus
    longue que l'historique n'est pas proposée (elle serait identique à « Tout »).
    """
    if not points:
        return []
    periodes = []
    for code, libelle, nb_mois in PERIODES_EVOLUTION:
        if nb_mois is None:
            retenus = points
        else:
            debut = reculer_de_mois(aujourd_hui, nb_mois).isoformat()
            if points[0].date >= debut:
                continue
            retenus = [p for p in points if p.date >= debut]
        if len(retenus) > NB_POINTS_MAX_GRAPHIQUE:
            pas = -(-len(retenus) // NB_POINTS_MAX_GRAPHIQUE)  # division arrondie au-dessus
            espaces = retenus[::pas]
            if espaces[-1] is not retenus[-1]:
                espaces.append(retenus[-1])  # toujours garder le point du jour
            retenus = espaces
        periodes.append(PeriodeEvolution(code, libelle, retenus))
    return periodes


def calculer_evolution_pea(connexion) -> list[PointEvolution]:
    """Évolution de la valeur du PEA à partir des données de la base."""
    cours_actuels = {
        action_id: ligne["cours_actuel"]
        for action_id, ligne in donnees.lire_cours(connexion).items()
        if ligne["cours_actuel"] is not None
    }
    return calculer_evolution(
        donnees.lister_mouvements(connexion),
        donnees.lire_cours_historique(connexion),
        cours_actuels,
        outils.aujourdhui(),
        inflation.lire_indices(connexion),
    )


# ----------------------------------------------------------------------------
# Page « Mes actions » : les actions détenues, en un coup d'œil
# ----------------------------------------------------------------------------

@dataclass
class LigneMesActions:
    position: Position                  # avec cours_actuel renseigné
    ticker: str | None
    poids: float | None                 # part de la valeur des titres
    dividendes: dict[int, float]        # dividende par action, par exercice (saisi)
    min_1an: float | None
    max_1an: float | None

    def dividende(self, annee: int) -> float | None:
        return self.dividendes.get(annee)

    def rendement(self, annee: int) -> float | None:
        """Dividende par action de l'exercice ÷ PRU (ce que rapportent mes titres)."""
        dividende, pru = self.dividendes.get(annee), self.position.pru
        if dividende is None or not pru or pru <= 0:
            return None
        return dividende / pru

    def rendement_au_cours(self, annee: int) -> float | None:
        """Dividende par action de l'exercice ÷ cours actuel (rendement pour un nouvel achat)."""
        dividende, cours = self.dividendes.get(annee), self.position.cours_actuel
        if dividende is None or not cours or cours <= 0:
            return None
        return dividende / cours

    def place_dans_fourchette(self, valeur: float | None) -> float | None:
        """
        Place d'un prix dans la fourchette des cours sur 1 an : 0 = plus bas,
        1 = plus haut. Un PRU hors de la fourchette est ramené au bord.
        """
        if valeur is None or self.min_1an is None or self.max_1an is None \
                or self.max_1an <= self.min_1an:
            return None
        return min(max((valeur - self.min_1an) / (self.max_1an - self.min_1an), 0.0), 1.0)


@dataclass
class MesActions:
    annees: list[int]                   # [N, N-1]
    lignes: list[LigneMesActions]
    valeur_titres: float
    cout_titres: float
    plus_value_latente: float
    plus_value_latente_ratio: float | None
    date_maj_cours: str | None

    def rendement(self, annee: int) -> float | None:
        """Dividendes de l'exercice (titres détenus aujourd'hui) ÷ prix de revient total."""
        revenus = [l.position.quantite * l.dividendes[annee]
                   for l in self.lignes if annee in l.dividendes]
        if not revenus or self.cout_titres <= 0:
            return None
        return sum(revenus) / self.cout_titres


def calculer_mes_actions(connexion, annee_courante: int) -> MesActions:
    """Les actions détenues aujourd'hui, triées par valeur décroissante."""
    portefeuille = calculer_portefeuille(connexion)
    cours = donnees.lire_cours(connexion)
    dividendes = donnees.lire_dividendes_exercice(connexion)
    tickers = {a["id"]: a["ticker"] for a in donnees.lister_actions(connexion)}

    lignes = []
    for position in portefeuille.positions:
        ligne_cours = cours.get(position.action_id)
        lignes.append(LigneMesActions(
            position=position,
            ticker=tickers.get(position.action_id),
            poids=(position.valeur_retenue / portefeuille.valeur_titres
                   if portefeuille.valeur_titres > 0 else None),
            dividendes=dividendes.get(position.action_id, {}),
            min_1an=ligne_cours["min_1an"] if ligne_cours else None,
            max_1an=ligne_cours["max_1an"] if ligne_cours else None,
        ))
    return MesActions(
        annees=[annee_courante, annee_courante - 1],
        lignes=lignes,
        valeur_titres=portefeuille.valeur_titres,
        cout_titres=portefeuille.cout_titres,
        plus_value_latente=portefeuille.plus_value_latente,
        plus_value_latente_ratio=portefeuille.plus_value_latente_ratio,
        date_maj_cours=portefeuille.date_maj_cours,
    )


# ----------------------------------------------------------------------------
# Dividendes reçus, par année et par action
# ----------------------------------------------------------------------------

@dataclass
class LigneDividendes:
    nom: str
    dividendes: float
    prix_de_revient: float | None
    rendement: float | None


@dataclass
class AnneeDividendes:
    annee: int
    lignes: list[LigneDividendes]
    total_dividendes: float
    total_prix_de_revient: float
    rendement: float | None


def calculer_dividendes_par_annee(connexion) -> list[AnneeDividendes]:
    """
    Pour chaque année où des dividendes ont été reçus, liste par action :
      - la somme des dividendes reçus dans l'année ;
      - le prix de revient des titres détenus au 31/12 (ou, si l'action a été
        vendue depuis, à la date de son dernier dividende de l'année) ;
      - le rendement = dividendes / prix de revient.
    Les actions détenues au 31/12 sans dividende dans l'année apparaissent
    aussi (avec 0), car elles comptent dans le capital investi.
    Résultat trié de l'année la plus récente à la plus ancienne.
    """
    mouvements = donnees.lister_mouvements(connexion)
    dividendes = [m for m in mouvements if m["type"] in TYPES_DIVIDENDE]
    annees = sorted({int(m["date"][:4]) for m in dividendes}, reverse=True)

    resultat = []
    for annee in annees:
        etat_fin_annee = rejouer_mouvements(mouvements, jusqu_au=f"{annee}-12-31")

        recus: dict[int, float] = defaultdict(float)
        date_dernier_dividende: dict[int, str] = {}
        noms: dict[int, str] = {}
        for m in dividendes:
            if m["date"].startswith(f"{annee}-"):
                recus[m["action_id"]] += m["montant"]
                date_dernier_dividende[m["action_id"]] = max(
                    m["date"], date_dernier_dividende.get(m["action_id"], "")
                )
                noms[m["action_id"]] = m["nom_action"] or "?"

        detenues = {aid: p for aid, p in etat_fin_annee.positions.items() if p.detenue}
        lignes = []
        for action_id in set(recus) | set(detenues):
            if action_id in detenues:
                prix_de_revient = detenues[action_id].cout_total
                nom = detenues[action_id].nom
            else:
                etat_au_dividende = rejouer_mouvements(
                    mouvements, jusqu_au=date_dernier_dividende[action_id]
                )
                position = etat_au_dividende.positions.get(action_id)
                prix_de_revient = position.cout_total if position and position.detenue else None
                nom = noms[action_id]
            montant_recu = recus.get(action_id, 0.0)
            lignes.append(LigneDividendes(
                nom=nom,
                dividendes=montant_recu,
                prix_de_revient=prix_de_revient,
                rendement=montant_recu / prix_de_revient if prix_de_revient else None,
            ))

        lignes.sort(key=lambda ligne: (-ligne.dividendes, ligne.nom.lower()))
        total_dividendes = sum(ligne.dividendes for ligne in lignes)
        total_prix_de_revient = sum(ligne.prix_de_revient or 0.0 for ligne in lignes)
        resultat.append(AnneeDividendes(
            annee=annee,
            lignes=lignes,
            total_dividendes=total_dividendes,
            total_prix_de_revient=total_prix_de_revient,
            rendement=total_dividendes / total_prix_de_revient if total_prix_de_revient else None,
        ))
    return resultat


# ----------------------------------------------------------------------------
# Revenus de dividendes attendus (titres détenus aujourd'hui)
# ----------------------------------------------------------------------------

@dataclass
class LigneRevenu:
    position: Position
    dividendes: dict[int, float]       # dividende par action, par exercice
    revenus: dict[int, float | None]   # nombre de titres x dividende, par exercice


@dataclass
class RevenusAttendus:
    annees: list[int]                  # exercices N-1, N et N+1
    lignes: list[LigneRevenu]
    totaux: dict[int, float]
    manquants: dict[int, int]          # nombre d'actions sans dividende renseigné
    cout_titres: float

    def rendement(self, annee: int) -> float | None:
        """Revenu de l'exercice ÷ prix de revient des titres détenus."""
        return self.totaux[annee] / self.cout_titres if self.cout_titres > 0 else None


def calculer_revenus_attendus(connexion, annee_courante: int) -> RevenusAttendus:
    """
    Pour chaque action détenue aujourd'hui : nombre de titres x dividende par
    action saisi pour les exercices N-1, N et N+1 (fiche de l'action).
    """
    annees = [annee_courante - 1, annee_courante, annee_courante + 1]
    etat = rejouer_mouvements(donnees.lister_mouvements(connexion))
    dividendes = donnees.lire_dividendes_exercice(connexion)

    lignes = []
    for position in sorted((p for p in etat.positions.values() if p.detenue),
                           key=lambda p: p.nom.lower()):
        dividendes_action = dividendes.get(position.action_id, {})
        lignes.append(LigneRevenu(
            position=position,
            dividendes=dividendes_action,
            revenus={
                a: position.quantite * dividendes_action[a] if a in dividendes_action else None
                for a in annees
            },
        ))
    return RevenusAttendus(
        annees=annees,
        lignes=lignes,
        totaux={a: sum(l.revenus[a] or 0.0 for l in lignes) for a in annees},
        manquants={a: sum(1 for l in lignes if l.revenus[a] is None) for a in annees},
        cout_titres=sum(l.position.cout_total for l in lignes),
    )


# ----------------------------------------------------------------------------
# Tableau « Actions à rendement »
# ----------------------------------------------------------------------------

def annees_affichees(annee_courante: int) -> list[int]:
    """Années dont les dividendes sont affichés (en 2026 : 2022 à 2027)."""
    return list(range(annee_courante - DIVIDENDES_ANNEES_AVANT,
                      annee_courante + DIVIDENDES_ANNEES_APRES + 1))


def annees_moyenne(annee_courante: int) -> list[int]:
    """Années prises en compte pour la moyenne (en 2026 : 2024 à 2027)."""
    return list(range(annee_courante - MOYENNE_ANNEES_AVANT,
                      annee_courante + DIVIDENDES_ANNEES_APRES + 1))


def calculer_moyenne(valeurs: list[float]) -> float | None:
    return mean(valeurs) if valeurs else None


def calculer_tendance(valeurs_passees: list[float], valeurs_recentes: list[float]) -> str | None:
    """
    Compare la moyenne des dividendes récents (N et N+1) à celle des années
    passées (N-4 à N-1). Renvoie "hausse", "baisse", "stable", ou None si
    l'une des deux périodes n'a aucune valeur renseignée.
    """
    if not valeurs_passees or not valeurs_recentes:
        return None
    moyenne_passee = mean(valeurs_passees)
    moyenne_recente = mean(valeurs_recentes)
    if moyenne_passee == 0:
        return "hausse" if moyenne_recente > 0 else "stable"
    evolution = moyenne_recente / moyenne_passee - 1
    if evolution > SEUIL_TENDANCE:
        return "hausse"
    if evolution < -SEUIL_TENDANCE:
        return "baisse"
    return "stable"


def calculer_taux_decision(cours: float | None, minimum: float | None,
                           maximum: float | None) -> float | None:
    """
    Position du cours actuel dans la fourchette de l'année :
      1.0 (100 %) = au plus bas de l'année -> moment a priori favorable pour acheter
      0.0 (0 %)   = au plus haut de l'année
    Formule : (plus haut - cours) / (plus haut - plus bas)
    """
    if cours is None or minimum is None or maximum is None or maximum <= minimum:
        return None
    return (maximum - cours) / (maximum - minimum)


@dataclass
class LigneAction:
    action: object                      # ligne de la table "actions"
    cours: object | None                # ligne de la table "cours_bourse"
    dividendes: dict[int, float]        # {annee: dividende par action}
    moyenne_dividendes: float | None
    tendance: str | None
    rendement: float | None             # moyenne des dividendes / cours actuel
    rendement_12_mois: float | None     # dividendes détachés sur 12 mois / cours actuel
    taux_decision: float | None
    quantite_detenue: float

    @property
    def detenue(self) -> bool:
        return self.quantite_detenue > _EPSILON


def calculer_tableau_actions(connexion, annee_courante: int) -> list[LigneAction]:
    """
    Lignes du tableau « Actions à rendement » : les actions détenues, plus
    celles marquées comme suivies. Triées par rendement décroissant.
    """
    annees_pour_moyenne = annees_moyenne(annee_courante)
    # Périodes comparées pour la tendance (en 2026 : 2022-2025 contre 2026-2027)
    annees_passees = [a for a in annees_affichees(annee_courante) if a < annee_courante]
    annees_recentes = [a for a in annees_affichees(annee_courante) if a >= annee_courante]
    dividendes = donnees.lire_dividendes_exercice(connexion)
    cours = donnees.lire_cours(connexion)
    etat = rejouer_mouvements(donnees.lister_mouvements(connexion))

    lignes = []
    for action in donnees.lister_actions(connexion):
        position = etat.positions.get(action["id"])
        quantite = position.quantite if position else 0.0
        if not action["suivie"] and quantite <= _EPSILON:
            continue

        dividendes_action = dividendes.get(action["id"], {})
        valeurs_moyenne = [dividendes_action[a] for a in annees_pour_moyenne if a in dividendes_action]
        moyenne = calculer_moyenne(valeurs_moyenne)

        ligne_cours = cours.get(action["id"])
        cours_actuel = ligne_cours["cours_actuel"] if ligne_cours else None
        rendement = moyenne / cours_actuel if moyenne is not None and cours_actuel else None
        rendement_12_mois = (
            ligne_cours["dividendes_12_mois"] / cours_actuel
            if cours_actuel and ligne_cours["dividendes_12_mois"] is not None else None
        )

        lignes.append(LigneAction(
            action=action,
            cours=ligne_cours,
            dividendes=dividendes_action,
            moyenne_dividendes=moyenne,
            tendance=calculer_tendance(
                [dividendes_action[a] for a in annees_passees if a in dividendes_action],
                [dividendes_action[a] for a in annees_recentes if a in dividendes_action],
            ),
            rendement=rendement,
            rendement_12_mois=rendement_12_mois,
            taux_decision=calculer_taux_decision(
                cours_actuel,
                ligne_cours["min_1an"] if ligne_cours else None,
                ligne_cours["max_1an"] if ligne_cours else None,
            ),
            quantite_detenue=quantite,
        ))

    # Tri : meilleur rendement en premier, actions sans rendement à la fin
    lignes.sort(key=lambda l: (l.rendement is None, -(l.rendement or 0), l.action["nom"].lower()))
    return lignes
