"""
Tests des pages web : chaque page doit s'afficher sans erreur, et les
formulaires principaux doivent enregistrer les données.
Utilise le « client de test » de Flask : aucun serveur à lancer, pas d'Internet.
"""

import io
import os
import tempfile
import unittest

from app.bourse_yahoo import DonneesBourse, enregistrer_donnees
from app.main import creer_application
from tests.test_import_et_yahoo import CSV_ACTIONS, CSV_MOUVEMENTS


class TestPages(unittest.TestCase):

    def setUp(self):
        self.chemin = os.path.join(tempfile.mkdtemp(), "test.db")
        self.application = creer_application(self.chemin)
        self.client = self.application.test_client()

    def verifier_page(self, adresse):
        reponse = self.client.get(adresse)
        self.assertEqual(reponse.status_code, 200, f"{adresse} -> {reponse.status_code}")
        return reponse.get_data(as_text=True)

    def toutes_les_pages(self):
        pages = ["/", "/pea/", "/pea/mes-actions", "/pea/historique", "/pea/dividendes", "/pea/actions",
                 "/pea/actions/nouvelle", "/pea/mouvements/nouveau", "/pea/import",
                 "/poche/epsor", "/poche/enerfip", "/poche/epsor/mouvements/nouveau"]
        for adresse in pages:
            self.verifier_page(adresse)

    def test_pages_vides(self):
        self.toutes_les_pages()

    def test_pages_avec_donnees(self):
        # Import des actions puis des mouvements
        reponse = self.client.post("/pea/import/actions",
                                   data={"fichier": (io.BytesIO(CSV_ACTIONS), "actions.csv")})
        self.assertEqual(reponse.status_code, 302)
        reponse = self.client.post("/pea/import/mouvements",
                                   data={"fichier": (io.BytesIO(CSV_MOUVEMENTS), "mvt.csv")})
        self.assertEqual(reponse.status_code, 302)

        # Cours fictif pour une action détenue (sans appeler Yahoo)
        from app.base_de_donnees import ouvrir_connexion
        connexion = ouvrir_connexion(self.chemin)
        carrefour = connexion.execute("SELECT id FROM actions WHERE nom = 'CARREFOUR'").fetchone()["id"]
        enregistrer_donnees(connexion, carrefour, DonneesBourse(
            cours_actuel=16.1, devise="EUR", min_1an=12.63, max_1an=17.54,
            dividendes_12_mois=1.15, dividendes=[("2026-05-28", 1.15)],
            historique_cours=[("2025-09-01", 12.5), ("2026-01-05", 14.2)],
        ))
        connexion.execute("UPDATE actions SET ticker = 'CA.PA' WHERE id = ?", (carrefour,))
        connexion.commit()
        connexion.close()

        # Poche Epsor : un mouvement et une valorisation
        self.client.post("/poche/epsor/mouvements/nouveau",
                         data={"date": "2026-03-01", "type": "interessement", "libelle": "Fonds A", "montant": "1500"})
        self.client.post("/poche/epsor/valorisations", data={"date": "2026-06-30", "valeur": "1 620,50"})

        self.toutes_les_pages()
        self.verifier_page(f"/pea/actions/{carrefour}")
        self.verifier_page(f"/pea/historique?annee=2026&action={carrefour}&type=achat")

        accueil = self.verifier_page("/")
        self.assertIn("1 620,50", accueil)        # valeur Epsor
        actions = self.verifier_page("/pea/actions")
        self.assertNotIn("<th>Symbole</th>", actions)    # colonne retirée en 2.1.0
        self.assertIn('title="MMT.PA"', actions)          # symbole visible au survol du nom
        self.assertIn("Tes données", actions)            # origine des colonnes indiquée
        self.assertIn("nom-detenue", actions)           # Carrefour est détenue
        dividendes = self.verifier_page("/pea/dividendes")
        self.assertIn("2025", dividendes)
        self.assertIn("Revenus attendus", dividendes)
        portefeuille = self.verifier_page("/pea/")
        for texte in ("Gain total", "Performance annualisée", "Revenu annuel estimé",
                      "Gain total et valeur du PEA", "Frais par année", "Rdt / PRU"):
            self.assertIn(texte, portefeuille)
        self.assertIn("data-evolution=", portefeuille)
        self.assertIn('data-periode="tout"', portefeuille)
        self.assertIn('data-periode="1a"', portefeuille)   # historique de plus d'un an
        mes_actions = self.verifier_page("/pea/mes-actions")
        self.assertIn("CARREFOUR", mes_actions)
        self.assertIn("CA.PA", mes_actions)
        self.assertIn('class="fourchette-cours"', mes_actions)   # Carrefour a un plus bas / plus haut 1 an
        # Fiche de l'action : bouton de report du dividende détaché en 2026
        fiche = self.verifier_page(f"/pea/actions/{carrefour}")
        self.assertIn('data-remplir-champ="dividende_2025"', fiche)
        self.assertIn('data-remplir-valeur="1,15"', fiche)

    def test_saisie_modification_suppression_mouvement(self):
        # Achat sans montant : calculé automatiquement (10 x 12,5 + 1,5 = 126,50)
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-02-01", "type": "achat", "action": "Nouvelle Action",
            "quantite": "10", "cours": "12,5", "frais": "1,5", "montant": "",
        })
        self.assertEqual(reponse.status_code, 302)
        historique = self.verifier_page("/pea/historique")
        self.assertIn("126,50", historique)
        self.assertIn("Nouvelle Action", historique)

        # Erreur de saisie : la page est réaffichée avec le message
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-02-01", "type": "vente", "action": "Nouvelle Action", "quantite": "abc",
        })
        self.assertEqual(reponse.status_code, 200)
        self.assertIn("pas un nombre valide", reponse.get_data(as_text=True))

        # Modification puis suppression
        self.verifier_page("/pea/mouvements/1/modifier")
        reponse = self.client.post("/pea/mouvements/1/modifier", data={
            "date": "2026-02-02", "type": "achat", "action": "Nouvelle Action",
            "quantite": "10", "cours": "12,5", "frais": "0", "montant": "",
        })
        self.assertEqual(reponse.status_code, 302)
        self.assertIn("125,00", self.verifier_page("/pea/historique"))
        self.client.post("/pea/mouvements/1/supprimer")
        self.assertIn("Aucun mouvement", self.verifier_page("/pea/historique"))

    def test_saisie_remboursement_sans_action(self):
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-02-01", "type": "remboursement", "action": "", "montant": "12,40",
        })
        self.assertEqual(reponse.status_code, 302)
        historique = self.verifier_page("/pea/historique")
        self.assertIn("etiquette-remboursement", historique)
        self.assertIn("12,40", historique)
        self.verifier_page("/pea/mouvements/1/modifier")
        self.verifier_page("/pea/")

    def test_saisie_operations_sur_titres(self):
        self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-01-05", "type": "achat", "action": "Air Liquide",
            "quantite": "10", "cours": "150", "montant": "",
        })
        # Attribution : pas de montant à saisir
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-06-01", "type": "attribution", "action": "Air Liquide",
            "quantite": "1", "montant": "999",
        })
        self.assertEqual(reponse.status_code, 302)
        # Division : parité obligatoire
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-07-01", "type": "division", "action": "Air Liquide",
        })
        self.assertIn("Indique la parité", reponse.get_data(as_text=True))
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-07-01", "type": "division", "action": "Air Liquide",
            "parite_anciennes": "1", "parite_nouvelles": "2",
        })
        self.assertEqual(reponse.status_code, 302)
        # Dividende en actions : montant = nombre x prix d'émission
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2026-08-01", "type": "dividende_actions", "action": "Air Liquide",
            "quantite": "2", "cours": "70", "montant": "",
        })
        self.assertEqual(reponse.status_code, 302)

        historique = self.verifier_page("/pea/historique")
        self.assertIn("1 → 2", historique)
        self.assertIn("140,00", historique)
        modification = self.verifier_page("/pea/mouvements/3/modifier")
        self.assertIn('name="parite_nouvelles"\n               value="2"', modification)

        # 10 + 1 gratuite = 11, x 2 = 22, + 2 = 24 titres pour 1 500 + 140 €
        from app.base_de_donnees import ouvrir_connexion
        from app.pea.calculs import calculer_portefeuille
        connexion = ouvrir_connexion(self.chemin)
        position = calculer_portefeuille(connexion).positions[0]
        connexion.close()
        self.assertEqual(position.quantite, 24)
        self.assertAlmostEqual(position.cout_total, 1640)
        self.assertAlmostEqual(position.dividendes, 140)
        self.verifier_page("/pea/")
        self.verifier_page("/pea/dividendes")

    def test_saisie_fusion_et_scission(self):
        self.client.post("/pea/mouvements/nouveau", data={
            "date": "2020-01-02", "type": "apport", "montant": "3000"})
        self.client.post("/pea/mouvements/nouveau", data={
            "date": "2020-01-06", "type": "achat", "action": "Vivendi",
            "quantite": "100", "cours": "20", "montant": ""})
        # Scission : action reçue et part du prix de revient obligatoires
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2024-12-16", "type": "scission", "action": "Vivendi", "action_recue": "vivendi"})
        texte = reponse.get_data(as_text=True)
        self.assertIn("doit être différente", texte)
        self.assertIn("titres reçus doit être supérieur", texte)
        self.assertIn("part du prix de revient", texte)
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2024-12-16", "type": "scission", "action": "Vivendi",
            "action_recue": "Canal+", "quantite_recue": "100", "part_cout": "37,5"})
        self.assertEqual(reponse.status_code, 302)
        # Fusion : les 100 Vivendi échangées contre 50 « Nouvelle Vivendi »
        reponse = self.client.post("/pea/mouvements/nouveau", data={
            "date": "2025-03-03", "type": "fusion", "action": "Vivendi",
            "quantite": "100", "action_recue": "Nouvelle Vivendi", "quantite_recue": "50", "montant": "5"})
        self.assertEqual(reponse.status_code, 302)

        historique = self.verifier_page("/pea/historique")
        self.assertIn("Vivendi → Canal+", historique)
        self.assertIn("+100 · 37,5\xa0%", historique)
        self.assertIn("100 → 50", historique)
        modification = self.verifier_page("/pea/mouvements/3/modifier")
        self.assertIn('value="37,5"', modification)
        self.assertIn('value="Canal+"', modification)
        # Le filtre par action retrouve la scission depuis l'action reçue
        from app.base_de_donnees import ouvrir_connexion
        from app.pea import donnees
        from app.pea.calculs import calculer_portefeuille
        connexion = ouvrir_connexion(self.chemin)
        canal = donnees.trouver_action_par_nom(connexion, "Canal+")["id"]
        self.assertEqual(donnees.compter_mouvements_action(connexion, canal), 1)
        positions = {p.nom: p for p in calculer_portefeuille(connexion).positions}
        connexion.close()
        self.assertIn("Vivendi → Canal+", self.verifier_page(f"/pea/historique?action={canal}"))
        self.assertEqual(set(positions), {"Canal+", "Nouvelle Vivendi"})
        self.assertAlmostEqual(positions["Canal+"].cout_total, 750)
        self.assertAlmostEqual(positions["Nouvelle Vivendi"].cout_total, 1250)
        self.assertEqual(positions["Nouvelle Vivendi"].quantite, 50)
        self.verifier_page("/pea/")
        self.verifier_page("/pea/mes-actions")

    def test_inflation_affichee(self):
        self.client.post("/pea/mouvements/nouveau", data={
            "date": "2020-01-02", "type": "apport", "montant": "1000"})
        portefeuille = self.verifier_page("/pea/")
        self.assertNotIn("après inflation", portefeuille)
        self.assertIn('"versements_inflation": null', portefeuille)
        from app import inflation
        from app.base_de_donnees import ouvrir_connexion
        connexion = ouvrir_connexion(self.chemin)
        inflation.enregistrer_indices(connexion, [("2019-12", 100.0), ("2025-06", 120.0)])
        connexion.close()
        portefeuille = self.verifier_page("/pea/")
        self.assertIn("après inflation", portefeuille)
        self.assertIn("Versements nets + inflation", portefeuille)
        self.assertIn("1200.0", portefeuille)     # 1 000 € de 2020 = 1 200 € d'aujourd'hui

    def test_fiche_action_et_dividendes(self):
        reponse = self.client.post("/pea/actions/nouvelle", data={
            "nom": "TF1", "ticker": "tfi.pa", "suivie": "on",
            "dividende_2025": "0,63", "dividende_2026": "0,7",
        })
        self.assertEqual(reponse.status_code, 302)
        page = self.verifier_page("/pea/actions")
        self.assertIn("TFI.PA", page)
        self.assertIn("0,630", page)
        # Doublon refusé
        reponse = self.client.post("/pea/actions/nouvelle", data={"nom": "tf1"})
        self.assertIn("existe déjà", reponse.get_data(as_text=True))

    def test_poche_inconnue(self):
        self.assertEqual(self.client.get("/poche/inconnue").status_code, 404)


if __name__ == "__main__":
    unittest.main()
