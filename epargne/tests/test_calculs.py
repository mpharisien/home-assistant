"""
Tests des calculs (outils de saisie, PEA, indicateurs).

Lancer tous les tests depuis le dossier "epargne" :
    python -m unittest discover -s tests -t .
"""

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta

from app import inflation, outils
from app.bourse_yahoo import debut_historique
from app.base_de_donnees import initialiser_base, ouvrir_connexion
from app.pea import donnees
from app.pea.actualisation import actions_a_actualiser, prochaine_execution, rattrapage_necessaire
from app.pea.calculs import (
    ajouter_mois,
    annees_affichees,
    annees_moyenne,
    calculer_evolution,
    calculer_frais_par_annee,
    calculer_mes_actions,
    calculer_moyenne,
    calculer_portefeuille,
    calculer_revenus_attendus,
    calculer_taux_decision,
    calculer_tendance,
    calculer_tri,
    calculer_tri_reel,
    decouper_en_periodes,
    dividende_de_reference,
    PointEvolution,
    reculer_de_mois,
    rejouer_mouvements,
)
from app.reglages import FUSEAU_HORAIRE


def mouvement(date, type_mouvement, montant, action_id=None, nom=None, quantite=None,
              parite=None, frais=0.0, action_recue_id=None, nom_action_recue=None,
              quantite_recue=None, part_cout=None):
    """Fabrique un mouvement au format attendu par rejouer_mouvements."""
    return {"date": date, "type": type_mouvement, "montant": montant,
            "action_id": action_id, "nom_action": nom, "quantite": quantite,
            "parite": parite, "frais": frais, "action_recue_id": action_recue_id,
            "nom_action_recue": nom_action_recue, "quantite_recue": quantite_recue,
            "part_cout": part_cout}


class TestOutils(unittest.TestCase):

    def test_lire_nombre_formats_francais(self):
        self.assertEqual(outils.lire_nombre("12,37"), 12.37)
        self.assertEqual(outils.lire_nombre("1 234,56"), 1234.56)
        self.assertEqual(outils.lire_nombre("1 234,56 €"), 1234.56)
        self.assertEqual(outils.lire_nombre("1.234,56"), 1234.56)
        self.assertEqual(outils.lire_nombre("12.5"), 12.5)
        self.assertIsNone(outils.lire_nombre(""))
        self.assertIsNone(outils.lire_nombre("   "))
        with self.assertRaises(ValueError):
            outils.lire_nombre("abc")
        with self.assertRaises(ValueError):
            outils.lire_nombre("nan")

    def test_lire_nombre_souple_ignore_valeurs_de_tableur(self):
        self.assertIsNone(outils.lire_nombre_souple("x"))
        self.assertIsNone(outils.lire_nombre_souple("#DIV/0!"))
        self.assertEqual(outils.lire_nombre_souple("2,05"), 2.05)

    def test_lire_date(self):
        self.assertEqual(outils.lire_date("05/01/2026"), "2026-01-05")
        self.assertEqual(outils.lire_date("05/01/26"), "2026-01-05")
        self.assertEqual(outils.lire_date("2026-01-05"), "2026-01-05")
        with self.assertRaises(ValueError):
            outils.lire_date("31/02/2026")

    def test_lire_parite(self):
        self.assertEqual(outils.lire_parite("1:2"), 2)
        self.assertEqual(outils.lire_parite("10 pour 1"), 0.1)
        self.assertEqual(outils.lire_parite("2 → 3"), 1.5)
        self.assertEqual(outils.lire_parite("2"), 2)
        self.assertIsNone(outils.lire_parite(""))
        for invalide in ("0:2", "abc", "1:"):
            with self.subTest(invalide), self.assertRaises(ValueError):
                outils.lire_parite(invalide)

    def test_format_parite(self):
        self.assertEqual(outils.format_parite(2), "1 → 2")
        self.assertEqual(outils.format_parite(0.1), "10 → 1")
        self.assertEqual(outils.format_parite(1.5), "2 → 3")
        self.assertEqual(outils.format_parite(None), "—")

    def test_mise_en_forme(self):
        self.assertEqual(outils.format_euros(1234.5), "1 234,50 €")
        self.assertEqual(outils.format_nombre(-0.001), "0,00")
        self.assertEqual(outils.format_pourcent(0.1109), "11,09 %")
        self.assertEqual(outils.format_quantite(20.0), "20")
        self.assertEqual(outils.format_quantite(1.5), "1,5")
        self.assertEqual(outils.format_champ(12.37), "12,37")
        self.assertEqual(outils.format_champ(20.0), "20")
        self.assertEqual(outils.format_date("2026-01-05"), "05/01/2026")
        self.assertEqual(outils.format_euros(None), "—")


class TestRejeuPea(unittest.TestCase):

    def test_prix_de_revient_et_liquidites(self):
        # Exemple du Google Sheet : 25 Carrefour à 12,37 + 2,79 de frais = 312,04
        mouvements = [
            mouvement("2025-01-01", "apport", 1000),
            mouvement("2025-09-03", "achat", 312.04, 1, "CARREFOUR", 25),
            mouvement("2026-05-28", "dividende", 24.25, 1, "CARREFOUR", 25),
        ]
        etat = rejouer_mouvements(mouvements)
        position = etat.positions[1]
        self.assertEqual(position.quantite, 25)
        self.assertAlmostEqual(position.cout_total, 312.04)
        self.assertAlmostEqual(position.pru, 12.4816)
        self.assertAlmostEqual(position.dividendes, 24.25)
        self.assertAlmostEqual(etat.liquidites, 1000 - 312.04 + 24.25)
        self.assertAlmostEqual(etat.apports_nets, 1000)

    def test_vente_partielle_garde_le_pru(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 1000, 1, "A", 100),   # PRU = 10
            mouvement("2025-06-01", "vente", 600, 1, "A", 40),     # vendu 15 / titre
        ]
        etat = rejouer_mouvements(mouvements)
        position = etat.positions[1]
        self.assertEqual(position.quantite, 60)
        self.assertAlmostEqual(position.pru, 10)
        self.assertAlmostEqual(position.cout_total, 600)
        self.assertAlmostEqual(position.plus_value_realisee, 600 - 400)
        self.assertEqual(etat.anomalies, [])

    def test_vente_totale_solde_la_position(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 400, 1, "Nexity", 50),
            mouvement("2026-01-07", "vente", 438.01, 1, "Nexity", 50),
        ]
        position = rejouer_mouvements(mouvements).positions[1]
        self.assertFalse(position.detenue)
        self.assertEqual(position.cout_total, 0)
        self.assertAlmostEqual(position.plus_value_realisee, 38.01)

    def test_vente_superieure_au_detenu_signalee(self):
        mouvements = [mouvement("2025-01-01", "vente", 100, 1, "A", 10)]
        etat = rejouer_mouvements(mouvements)
        self.assertEqual(len(etat.anomalies), 1)
        self.assertFalse(etat.positions[1].detenue)

    def test_jusqu_au_ignore_les_mouvements_posterieurs(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 100, 1, "A", 10),
            mouvement("2026-01-01", "achat", 100, 1, "A", 10),
        ]
        self.assertEqual(rejouer_mouvements(mouvements, jusqu_au="2025-12-31").positions[1].quantite, 10)

    def test_remboursement_sans_action(self):
        # Frais remboursés : augmente les liquidités, mais pas les versements
        mouvements = [
            mouvement("2025-01-01", "apport", 1000),
            mouvement("2025-02-01", "remboursement", 25),
        ]
        etat = rejouer_mouvements(mouvements)
        self.assertAlmostEqual(etat.liquidites, 1025)
        self.assertAlmostEqual(etat.apports_nets, 1000)
        self.assertEqual(etat.positions, {})

    def test_remboursement_lie_a_une_action_baisse_le_pru(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 1000, 1, "A", 100),       # PRU = 10
            mouvement("2025-06-01", "remboursement", 50, 1, "A"),      # capital rendu
        ]
        etat = rejouer_mouvements(mouvements)
        position = etat.positions[1]
        self.assertEqual(position.quantite, 100)
        self.assertAlmostEqual(position.pru, 9.5)
        self.assertAlmostEqual(position.plus_value_realisee, 0)
        self.assertAlmostEqual(etat.liquidites, -1000 + 50)

    def test_remboursement_action_vendue_compte_comme_gain(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 100, 1, "A", 10),
            mouvement("2025-02-01", "vente", 100, 1, "A", 10),
            mouvement("2025-03-01", "remboursement", 5, 1, "A"),
        ]
        position = rejouer_mouvements(mouvements).positions[1]
        self.assertEqual(position.cout_total, 0)
        self.assertAlmostEqual(position.plus_value_realisee, 5)

    def test_valeur_au_cours_actuel(self):
        position = rejouer_mouvements([mouvement("2025-01-01", "achat", 1000, 1, "A", 100)]).positions[1]
        self.assertIsNone(position.valeur)
        self.assertEqual(position.valeur_retenue, 1000)
        position.cours_actuel = 12
        self.assertAlmostEqual(position.valeur, 1200)
        self.assertAlmostEqual(position.plus_value_latente, 200)
        self.assertAlmostEqual(position.plus_value_latente_ratio, 0.2)


class TestOperationsSurTitres(unittest.TestCase):

    def test_attribution_gratuite_baisse_le_pru(self):
        # 1 action gratuite pour 10 détenues (type Air Liquide)
        mouvements = [
            mouvement("2025-01-01", "achat", 1000, 1, "A", 10),
            mouvement("2025-06-01", "attribution", 0, 1, "A", 1),
        ]
        etat = rejouer_mouvements(mouvements)
        position = etat.positions[1]
        self.assertEqual(position.quantite, 11)
        self.assertAlmostEqual(position.cout_total, 1000)
        self.assertAlmostEqual(position.pru, 1000 / 11)
        self.assertAlmostEqual(etat.liquidites, -1000)

    def test_division_et_regroupement(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 1000, 1, "A", 10),
            mouvement("2025-06-01", "division", 0, 1, "A", parite=2),     # 1 -> 2
            mouvement("2025-09-01", "division", 0, 1, "A", parite=0.1),   # 10 -> 1
        ]
        etat = rejouer_mouvements(mouvements)
        self.assertAlmostEqual(etat.positions[1].quantite, 2)
        self.assertAlmostEqual(etat.positions[1].cout_total, 1000)
        self.assertEqual(etat.anomalies, [])

    def test_division_sans_titre_signalee(self):
        etat = rejouer_mouvements([mouvement("2025-06-01", "division", 0, 1, "A", parite=2)])
        self.assertEqual(len(etat.anomalies), 1)

    def test_dividende_paye_en_actions(self):
        mouvements = [
            mouvement("2025-01-01", "apport", 1000),
            mouvement("2025-01-02", "achat", 1000, 1, "A", 100),
            mouvement("2025-06-01", "dividende_actions", 50, 1, "A", 5),   # 5 titres à 10 €
        ]
        etat = rejouer_mouvements(mouvements)
        position = etat.positions[1]
        self.assertEqual(position.quantite, 105)
        self.assertAlmostEqual(position.cout_total, 1050)
        self.assertAlmostEqual(position.dividendes, 50)
        self.assertAlmostEqual(etat.liquidites, 0)   # dividende réinvesti : pas de liquidités


class TestPerformance(unittest.TestCase):

    def test_tri_simple(self):
        # 1 000 € placés un an, valeur 1 100 € -> 10 % par an
        flux = [(date(2025, 1, 1), -1000), (date(2026, 1, 1), 1100)]
        self.assertAlmostEqual(calculer_tri(flux), 0.1, places=3)

    def test_tri_tient_compte_des_dates(self):
        # 1 000 € il y a 2 ans + 1 000 € il y a 1 an, valeur 2 310 € : 10 % par an
        flux = [(date(2024, 1, 1), -1000), (date(2025, 1, 1), -1000), (date(2026, 1, 1), 2310)]
        self.assertAlmostEqual(calculer_tri(flux), 0.1, places=2)

    def test_tri_impossible(self):
        self.assertIsNone(calculer_tri([(date(2026, 1, 1), 100)]))
        self.assertIsNone(calculer_tri([(date(2026, 1, 1), -100), (date(2026, 1, 1), 100)]))

    def test_frais_par_annee(self):
        mouvements = [
            mouvement("2025-01-01", "achat", 1002, 1, "A", 100, frais=2),
            mouvement("2025-03-01", "frais", 30),
            mouvement("2025-04-01", "remboursement", 10),
            mouvement("2025-05-01", "remboursement", 50, 1, "A"),       # capital rendu : pas un frais
            mouvement("2026-01-01", "vente", 500, 1, "A", 50, frais=1.5),
        ]
        frais_2026, frais_2025 = calculer_frais_par_annee(mouvements)
        self.assertEqual((frais_2025.annee, frais_2025.courtage, frais_2025.frais_et_taxes,
                          frais_2025.remboursements), (2025, 2, 30, 10))
        self.assertAlmostEqual(frais_2025.net, 22)
        self.assertEqual((frais_2026.annee, frais_2026.courtage), (2026, 1.5))

    def test_dividende_de_reference(self):
        self.assertEqual(dividende_de_reference({2025: 1.2, 2026: 1.3}, 2026), (2026, 1.3))
        self.assertEqual(dividende_de_reference({2025: 1.2, 2027: 1.5}, 2026), (2025, 1.2))
        self.assertIsNone(dividende_de_reference({2023: 1.0}, 2026))

    def test_evolution_avec_division(self):
        # 10 titres achetés 100 € ; division par 2 le 15/01 (le cours passe de 110 à 60).
        # L'historique contient les cours réels de l'époque.
        mouvements = [
            mouvement("2026-01-01", "apport", 1000),
            mouvement("2026-01-01", "achat", 1000, 1, "A", 10),
            mouvement("2026-01-15", "division", 0, 1, "A", parite=2),
        ]
        historique = {1: [("2026-01-01", 100.0), ("2026-01-08", 110.0), ("2026-01-15", 60.0)]}
        points = calculer_evolution(mouvements, historique, {1: 62.0}, date(2026, 1, 20))
        valeurs = {p.date: p.valeur for p in points}
        self.assertNotIn("2026-01-03", valeurs)       # samedi : pas de point
        self.assertEqual(valeurs["2026-01-01"], 1000)
        self.assertEqual(valeurs["2026-01-09"], 1100)  # dernier cours connu : celui du 08/01
        self.assertEqual(valeurs["2026-01-15"], 1200)
        self.assertEqual(valeurs["2026-01-20"], 1240)  # dernier point : cours actuel
        self.assertEqual({p.versements_nets for p in points}, {1000})
        self.assertEqual(points[-1].gain, 240)

    def test_evolution_sans_cours_au_prix_de_revient(self):
        mouvements = [mouvement("2026-01-01", "achat", 500, 1, "A", 10)]
        points = calculer_evolution(mouvements, {}, {}, date(2026, 1, 10))
        # Du jeudi 01/01 au samedi 10/01 : 7 jours de semaine + le dernier jour
        self.assertEqual(len(points), 8)
        self.assertEqual({p.valeur for p in points}, {0})   # -500 liquidités + 500 de titres

    def test_reculer_de_mois(self):
        self.assertEqual(reculer_de_mois(date(2026, 12, 13), 1), date(2026, 11, 13))
        self.assertEqual(reculer_de_mois(date(2026, 3, 31), 1), date(2026, 2, 28))
        self.assertEqual(reculer_de_mois(date(2026, 1, 15), 12), date(2025, 1, 15))
        self.assertEqual(reculer_de_mois(date(2028, 2, 29), 60), date(2023, 2, 28))

    def test_decouper_en_periodes(self):
        aujourd_hui = date(2026, 12, 13)
        # Un point par jour depuis 3 ans, gain qui augmente de 1 € par jour
        points = []
        jour = date(2023, 12, 1)
        while jour <= aujourd_hui:
            numero = len(points)
            points.append(PointEvolution(jour.isoformat(), 1000 + numero, 1000))
            jour += timedelta(days=1)
        periodes = {p.code: p for p in decouper_en_periodes(points, aujourd_hui)}
        self.assertEqual(list(periodes), ["1m", "1a", "tout"])   # pas de « 5 ans » : historique de 3 ans
        self.assertEqual(periodes["1m"].points[0].date, "2026-11-13")
        self.assertEqual(periodes["1m"].variation_gain, 30)
        self.assertEqual(periodes["1a"].points[0].date, "2025-12-13")
        self.assertEqual(periodes["1a"].variation_gain, 365)
        # « Tout » : plus de 400 points -> espacés, le dernier point est conservé
        self.assertLessEqual(len(periodes["tout"].points), 401)
        self.assertEqual(periodes["tout"].points[-1].date, "2026-12-13")
        self.assertEqual(periodes["tout"].variation_gain, len(points) - 1)
        self.assertEqual(decouper_en_periodes([], aujourd_hui), [])


class TestCalculsAvecBase(unittest.TestCase):
    """Calculs qui lisent la base de données (portefeuille, revenus attendus)."""

    def setUp(self):
        self.chemin = os.path.join(tempfile.mkdtemp(), "test.db")
        initialiser_base(self.chemin)
        self.connexion = ouvrir_connexion(self.chemin)
        self.annee = outils.aujourdhui().year
        a = donnees.creer_action(self.connexion, "A", ticker="A.PA", suivie=False)
        b = donnees.creer_action(self.connexion, "B", suivie=False)
        self.ids = (a, b)
        for valeurs in [
            ("2020-01-01", "apport", None, None, 3000),
            ("2020-01-02", "achat", a, 100, 1005),        # dont 5 € de courtage
            ("2020-01-02", "achat", b, 50, 1000),
            ("2021-06-01", "dividende", a, 100, 40),
            ("2021-07-01", "vente", b, 20, 500),          # coût vendu 400 -> +100 réalisé
            ("2022-01-01", "frais", None, None, 12),
            ("2022-02-01", "remboursement", None, None, 2),
            ("2022-03-01", "attribution", a, 10, 0),
            ("2022-04-01", "dividende_actions", b, 2, 30),
            ("2023-01-01", "retrait", None, None, 200),
        ]:
            date_mvt, type_mvt, action_id, quantite, montant = valeurs
            donnees.inserer_mouvement(self.connexion, {
                "date": date_mvt, "type": type_mvt, "action_id": action_id, "quantite": quantite,
                "cours": None, "frais": 5 if type_mvt == "achat" and action_id == a else 0,
                "montant": montant, "parite": None, "commentaire": None,
            })
        self.connexion.execute("INSERT INTO cours_bourse (action_id, cours_actuel) VALUES (?, 12)", (a,))
        donnees.enregistrer_dividende_exercice(self.connexion, a, self.annee - 1, 0.5)
        self.connexion.commit()

    def tearDown(self):
        self.connexion.close()

    def test_decomposition_du_gain_total(self):
        p = calculer_portefeuille(self.connexion)
        self.assertAlmostEqual(p.apports_nets, 2800)
        # A : 110 titres x 12 = 1 320 pour 1 005 de prix de revient ; B : pas de cours (prix de revient 630)
        self.assertAlmostEqual(p.plus_value_latente, 315)
        self.assertAlmostEqual(p.plus_value_realisee, 100)
        self.assertAlmostEqual(p.dividendes_total, 70)
        self.assertAlmostEqual(p.frais_et_taxes, 12)
        self.assertAlmostEqual(p.remboursements_generaux, 2)
        self.assertAlmostEqual(p.gain_total, p.valeur_totale - 2800)
        self.assertAlmostEqual(
            p.gain_total,
            p.plus_value_latente + p.plus_value_realisee + p.dividendes_total
            + p.remboursements_generaux - p.frais_et_taxes,
        )
        self.assertIsNotNone(p.tri)
        self.assertEqual(p.date_premier_versement, "2020-01-01")
        # Revenu estimé : A a un dividende N-1 (0,50 x 110), B n'en a pas
        self.assertAlmostEqual(p.revenu_estime, 55)
        self.assertEqual(p.sans_dividende_reference, ["B"])

    def test_revenus_attendus(self):
        revenus = calculer_revenus_attendus(self.connexion, self.annee)
        self.assertEqual(revenus.annees, [self.annee - 1, self.annee, self.annee + 1])
        self.assertEqual([l.position.nom for l in revenus.lignes], ["A", "B"])
        self.assertAlmostEqual(revenus.totaux[self.annee - 1], 55)
        self.assertEqual(revenus.manquants, {self.annee - 1: 1, self.annee: 2, self.annee + 1: 2})

    def test_mes_actions(self):
        a, b = self.ids
        self.connexion.execute("UPDATE cours_bourse SET min_1an = 8, max_1an = 13 WHERE action_id = ?", (a,))
        donnees.enregistrer_dividende_exercice(self.connexion, a, self.annee, 0.6)
        self.connexion.commit()
        m = calculer_mes_actions(self.connexion, self.annee)
        self.assertEqual(m.annees, [self.annee, self.annee - 1])
        ligne_a, ligne_b = m.lignes                       # A vaut 1 320, B 630 (au prix de revient)
        self.assertEqual((ligne_a.position.nom, ligne_a.ticker), ("A", "A.PA"))
        pru_a = 1005 / 110
        self.assertAlmostEqual(ligne_a.rendement(self.annee), 0.6 / pru_a)
        self.assertAlmostEqual(ligne_a.rendement(self.annee - 1), 0.5 / pru_a)
        self.assertAlmostEqual(ligne_a.rendement_au_cours(self.annee), 0.05)
        self.assertAlmostEqual(ligne_a.place_dans_fourchette(12), 0.8)
        self.assertEqual(ligne_a.place_dans_fourchette(20), 1.0)   # ramené au bord
        self.assertAlmostEqual(ligne_a.poids, 1320 / 1950)
        self.assertIsNone(ligne_b.rendement(self.annee))          # dividende non saisi
        self.assertIsNone(ligne_b.place_dans_fourchette(10))      # pas de cours
        # Rendement global : 110 x 0,60 / (1 005 + 630)
        self.assertAlmostEqual(m.rendement(self.annee), 66 / 1635)

    def test_actions_a_actualiser(self):
        # A et B sont dans l'historique (même non suivies), C est suivie, D n'est ni l'un ni l'autre
        donnees.creer_action(self.connexion, "C", suivie=True)
        donnees.creer_action(self.connexion, "D", suivie=False)
        noms = [a["nom"] for a in actions_a_actualiser(self.connexion)]
        self.assertEqual(noms, ["A", "B", "C"])


class TestFusionsEtScissions(unittest.TestCase):

    def debut(self):
        return [
            mouvement("2020-01-01", "apport", 2000),
            mouvement("2020-01-02", "achat", 1000, action_id=1, nom="A", quantite=100),
        ]

    def test_fusion_totale(self):
        etat = rejouer_mouvements(self.debut() + [
            mouvement("2022-05-02", "fusion", 0, action_id=1, nom="A", quantite=100,
                      action_recue_id=2, nom_action_recue="B", quantite_recue=50),
        ])
        a, b = etat.positions[1], etat.positions[2]
        self.assertFalse(a.detenue)
        self.assertEqual((a.cout_total, a.plus_value_realisee), (0, 0))
        self.assertEqual((b.nom, b.quantite, b.cout_total, b.pru), ("B", 50, 1000, 20))
        self.assertEqual(etat.liquidites, 1000)       # rien n'est vendu
        self.assertEqual(etat.anomalies, [])

    def test_echange_partiel(self):
        etat = rejouer_mouvements(self.debut() + [
            mouvement("2022-05-02", "fusion", 0, action_id=1, nom="A", quantite=60,
                      action_recue_id=2, nom_action_recue="B", quantite_recue=30),
        ])
        self.assertEqual((etat.positions[1].quantite, etat.positions[1].cout_total), (40, 400))
        self.assertEqual(etat.positions[2].cout_total, 600)

    def test_scission(self):
        etat = rejouer_mouvements(self.debut() + [
            mouvement("2024-12-16", "scission", 0, action_id=1, nom="A",
                      action_recue_id=2, nom_action_recue="B", quantite_recue=100, part_cout=0.25),
        ])
        a, b = etat.positions[1], etat.positions[2]
        self.assertEqual((a.quantite, a.cout_total), (100, 750))
        self.assertEqual((b.quantite, b.cout_total), (100, 250))

    def test_anomalie_sans_titre(self):
        etat = rejouer_mouvements([
            mouvement("2024-12-16", "scission", 0, action_id=1, nom="A",
                      action_recue_id=2, nom_action_recue="B", quantite_recue=100, part_cout=0.25),
        ])
        self.assertEqual(len(etat.anomalies), 1)
        self.assertNotIn(2, etat.positions)


class TestInflation(unittest.TestCase):

    INDICES = inflation.IndicesPrix([("2020-01", 100.0), ("2020-02", 101.0), ("2021-01", 105.0)])

    def test_indice_et_coefficient(self):
        self.assertIsNone(self.INDICES.indice("2019-12-31"))          # avant le premier indice
        self.assertEqual(self.INDICES.indice(date(2020, 2, 15)), 101)
        self.assertEqual(self.INDICES.indice("2020-07-01"), 101)       # mois non publié : dernier connu
        self.assertEqual(self.INDICES.indice("2026-12-13"), 105)
        self.assertAlmostEqual(self.INDICES.coefficient("2020-01-10", "2021-01-10"), 1.05)
        self.assertIsNone(self.INDICES.coefficient("2019-06-01", "2021-01-10"))
        self.assertFalse(inflation.IndicesPrix([]))

    def test_tri_reel(self):
        flux = [(date(2020, 1, 15), -1000.0), (date(2021, 1, 14), 1100.0)]
        self.assertAlmostEqual(calculer_tri(flux), 0.10, places=2)
        # 1 000 € de janvier 2020 valent 1 050 € de janvier 2021 : +4,8 % de pouvoir d'achat
        self.assertAlmostEqual(calculer_tri_reel(flux, self.INDICES), 1100 / 1050 - 1, places=3)
        self.assertIsNone(calculer_tri_reel(flux, inflation.IndicesPrix([])))

    def test_versements_corriges_de_l_inflation(self):
        mouvements = [
            mouvement("2020-01-02", "apport", 1000),
            mouvement("2020-02-03", "apport", 1010),
            mouvement("2020-02-04", "retrait", 101),
        ]
        points = calculer_evolution(mouvements, {}, {}, date(2021, 1, 4), self.INDICES)
        self.assertEqual(points[0].versements_inflation, 1000)
        # Fin : 1 000 x 1,05 + 1 010 x 105/101 - 101 x 105/101 = 1 050 + 1 050 - 105
        self.assertAlmostEqual(points[-1].versements_inflation, 1995, places=2)
        self.assertEqual(points[-1].versements_nets, 1909)
        # Sans indices, ou versement plus ancien que les indices : pas de courbe
        self.assertIsNone(calculer_evolution(mouvements, {}, {}, date(2021, 1, 4))[-1].versements_inflation)
        anciens = [mouvement("2019-06-03", "apport", 500)] + mouvements
        self.assertTrue(all(p.versements_inflation is None
                            for p in calculer_evolution(anciens, {}, {}, date(2021, 1, 4), self.INDICES)))

    def test_lecture_reponse_insee(self):
        contenu = """<?xml version='1.0' encoding='UTF-8'?>
<message:StructureSpecificData xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message">
<message:DataSet><Series IDBANK="011814630">
<Obs TIME_PERIOD="2026-11" OBS_VALUE="102.72"/><Obs TIME_PERIOD="1996-01" OBS_VALUE="62.81"/>
<Obs TIME_PERIOD="2026-12" OBS_VALUE="NaN?"/>
</Series></message:DataSet></message:StructureSpecificData>""".encode("utf-8")
        self.assertEqual(inflation.analyser_reponse(contenu), [("1996-01", 62.81), ("2026-11", 102.72)])
        with self.assertRaises(inflation.ErreurInsee):
            inflation.analyser_reponse(b"<pas du xml")
        with self.assertRaises(inflation.ErreurInsee):
            inflation.analyser_reponse(b"<racine/>")


class TestDebutHistorique(unittest.TestCase):

    def test_au_moins_10_ans_ou_depuis_le_premier_mouvement(self):
        aujourd_hui = date(2026, 12, 13)
        self.assertEqual(debut_historique(None, aujourd_hui), date(2016, 12, 13))
        self.assertEqual(debut_historique("2020-03-01", aujourd_hui), date(2016, 12, 13))
        self.assertEqual(debut_historique("2011-03-15", aujourd_hui), date(2011, 2, 12))
        self.assertEqual(debut_historique(None, date(2028, 2, 29)), date(2018, 2, 28))


class TestAjouterMois(unittest.TestCase):

    def test_ajouter_mois(self):
        self.assertEqual(ajouter_mois(date(2024, 2, 29), 60), date(2029, 2, 28))
        self.assertEqual(ajouter_mois(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(ajouter_mois(date(2026, 12, 13), 1), date(2027, 1, 13))


class TestActualisationAutomatique(unittest.TestCase):

    def test_prochaine_execution(self):
        avant = datetime(2026, 12, 13, 3, 30, tzinfo=FUSEAU_HORAIRE)
        self.assertEqual(prochaine_execution(avant, 4), datetime(2026, 12, 13, 4, 0, tzinfo=FUSEAU_HORAIRE))
        apres = datetime(2026, 12, 13, 4, 0, tzinfo=FUSEAU_HORAIRE)
        self.assertEqual(prochaine_execution(apres, 4), datetime(2026, 12, 14, 4, 0, tzinfo=FUSEAU_HORAIRE))
        fin_de_mois = datetime(2026, 12, 31, 22, 0, tzinfo=FUSEAU_HORAIRE)
        self.assertEqual(prochaine_execution(fin_de_mois, 4), datetime(2027, 1, 1, 4, 0, tzinfo=FUSEAU_HORAIRE))

    def test_prochaine_execution_changement_d_heure(self):
        # Nuit du passage à l'heure d'été (29/03/2026) : 4 h reste 4 h, heure de Paris
        veille = datetime(2026, 3, 28, 12, 0, tzinfo=FUSEAU_HORAIRE)
        cible = prochaine_execution(veille, 4)
        self.assertEqual((cible.day, cible.hour), (29, 4))
        self.assertEqual(cible.utcoffset().total_seconds(), 2 * 3600)

    def test_rattrapage(self):
        matin = datetime(2026, 12, 13, 9, 0, tzinfo=FUSEAU_HORAIRE)
        nuit = datetime(2026, 12, 13, 2, 0, tzinfo=FUSEAU_HORAIRE)
        self.assertTrue(rattrapage_necessaire(matin, None, 4))
        self.assertTrue(rattrapage_necessaire(matin, "2026-12-12", 4))
        self.assertFalse(rattrapage_necessaire(matin, "2026-12-13", 4))
        self.assertFalse(rattrapage_necessaire(nuit, "2026-12-12", 4))


class TestIndicateursActions(unittest.TestCase):
    """Valeurs vérifiées par rapport au Google Sheet d'origine (année 2026)."""

    def test_annees(self):
        self.assertEqual(annees_affichees(2026), [2022, 2023, 2024, 2025, 2026, 2027])
        self.assertEqual(annees_moyenne(2026), [2024, 2025, 2026, 2027])

    def test_moyenne_comme_le_google_sheet(self):
        # M6 : 2024-2027 = 1,25 / 1,25 / 1,125 / 1,25 -> 1,22
        self.assertAlmostEqual(calculer_moyenne([1.25, 1.25, 1.125, 1.25]), 1.21875)
        # TF1 : 2027 non renseigné -> moyenne de 3 valeurs = 0,64
        self.assertAlmostEqual(calculer_moyenne([0.6, 0.63, 0.7]), 0.6433, places=4)
        self.assertIsNone(calculer_moyenne([]))

    def test_tendance_comme_le_google_sheet(self):
        # (dividendes 2022 à 2025, dividendes 2026-2027) -> flèche du Google Sheet
        cas = {
            "M6 →": ([1, 1.25, 1.25, 1.25], [1.125, 1.25], "stable"),
            "TF1 ↑": ([0.5, 0.55, 0.6, 0.63], [0.7], "hausse"),
            "Stellantis ↓": ([1.34, 1.55, 0.68, 0.17], [0.4, 0.6], "baisse"),
            "Carrefour ↑": ([0.56, 0.87, 1.15, 0.97], [1.01, 1.07], "hausse"),
            "Coface →": ([1.52, 1.3, 1.4, 1.3], [1.4, 1.4], "stable"),
            "Imerys →": ([1.45, 1.485], [1.45, 1.565], "stable"),       # +2,7 %
            "Rubis →": ([2.03, 2.05], [2.1, 2.15], "stable"),           # +4,2 %
            "Renault ↑": ([2.2, 2.2], [2.21, 2.426], "hausse"),         # +5,4 %
            "Sodexo ↓": ([2.65, 2.7], [2.359, 2.45], "baisse"),
            "BIC ↓": ([3.08, 2.412], [2.499, 2.588], "baisse"),
        }
        for nom, (passees, recentes, attendu) in cas.items():
            with self.subTest(nom):
                self.assertEqual(calculer_tendance(passees, recentes), attendu)
        # Verallia (2026 et 2027 vides) : #DIV/0! dans le Google Sheet -> pas de tendance
        self.assertIsNone(calculer_tendance([1.7, 1.7], []))

    def test_taux_de_decision_comme_le_google_sheet(self):
        # M6 : cours 10,92, min 1 an 9,76, max 1 an 13,04 -> 64,63 %
        self.assertAlmostEqual(calculer_taux_decision(10.92, 9.76, 13.04), 0.6463, places=4)
        # TF1 : 6,18 / 5,71 / 8,35 -> 82,20 %
        self.assertAlmostEqual(calculer_taux_decision(6.18, 5.71, 8.35), 0.8220, places=4)
        self.assertIsNone(calculer_taux_decision(None, 1, 2))
        self.assertIsNone(calculer_taux_decision(5, 5, 5))


if __name__ == "__main__":
    unittest.main()
