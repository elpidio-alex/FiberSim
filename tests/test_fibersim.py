"""
Tests FiberSim — sans MySQL.
Lancement, depuis la racine du projet : python -m unittest discover tests
"""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from bom_calculator import BOMCalculator
from database import Database
from equipment_manager import EquipmentManager
from export_manager import ExportManager, _cellule, _nom_fichier
from generate_liste import equipements


def fiche(id_, type_="Antenne", nom="Antenne", prix=100, stock=1000):
    return dict(zip(EquipmentManager.COLONNES_ATTENDUES,
                    [id_, nom, type_, "X", prix, stock, ""]))


class AvecDossier(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dossier = Path(d.name)

    def charger(self, lignes):
        chemin = self.dossier / "liste.xlsx"
        pd.DataFrame(lignes).to_excel(chemin, index=False, sheet_name="Equipements")
        gestion = EquipmentManager()
        return gestion, *gestion.charger(str(chemin))


class TestDevis(AvecDossier):
    def devis(self, lignes, **options):
        gestion, succes, message = self.charger(lignes)
        self.assertTrue(succes, message)
        return BOMCalculator(gestion).generer_bom(2, 7500, 1, **options)

    def test_devis_complet(self):
        r = self.devis(equipements)
        self.assertEqual(len(r["lignes"]), 12)
        self.assertEqual(r["besoins_non_couverts"], [])
        self.assertAlmostEqual(r["cout_total_ttc"], r["cout_total_ht"] * 1.18, places=1)

    def test_un_seul_modele_par_besoin(self):
        r = self.devis([fiche("A", prix=100), fiche("B", prix=80), fiche("C", prix=10, stock=1)])
        self.assertEqual([(l["equipement_id"], l["quantite"]) for l in r["lignes"]], [("B", 6)])
        self.assertIn("Routeur", r["besoins_non_couverts"])

    def test_rupture_signalee(self):
        r = self.devis([fiche("A", stock=1), fiche("B", stock=3)])
        self.assertEqual(r["lignes"][0]["equipement_id"], "B")
        self.assertFalse(r["lignes"][0]["stock_suffisant"])

    def test_id_numerique_et_selection(self):
        r = self.devis([fiche(1), fiche(2)], equipements_selectionnes=["2"])
        self.assertEqual(r["lignes"][0]["equipement_id"], "2")


class TestInventaire(AvecDossier):
    def test_donnees_invalides_refusees(self):
        for lignes in ([fiche("A", prix=None)], [fiche("A", stock="abc")],
                       [fiche("A", prix=-1)], [fiche(None), fiche("B")],
                       [fiche("A"), fiche("A")]):
            self.assertFalse(self.charger(lignes)[1], lignes)

    def test_modifier_prix_decimal_et_garder_les_autres_feuilles(self):
        gestion, *_ = self.charger([fiche("A", prix=100)])
        chemin = self.dossier / "liste.xlsx"
        with pd.ExcelWriter(chemin, engine="openpyxl", mode="a") as classeur:
            pd.DataFrame({"x": [1]}).to_excel(classeur, sheet_name="Notes")
        self.assertTrue(gestion.modifier_equipement("A", {"Prix Unitaire (€)": 12.5})[0])
        self.assertTrue(gestion.ajouter_equipement(fiche("B"))[0])
        self.assertEqual(gestion.sauvegarder(), (True, f"Fichier sauvegardé : {chemin}"))
        feuilles = pd.read_excel(chemin, sheet_name=None)
        self.assertEqual(set(feuilles), {"Equipements", "Notes"})
        self.assertEqual(feuilles["Equipements"]["Prix Unitaire (€)"][0], 12.5)


class TestExport(AvecDossier):
    def test_noms_et_formules(self):
        self.assertRegex(_nom_fichier("A/B : <test> ../x", "pdf"), r"^devis_[\w.-]+\.pdf$")
        self.assertEqual(_cellule("=1+1"), "'=1+1")
        self.assertEqual(_cellule("Câble"), "Câble")

    def test_caracteres_speciaux(self):
        gestion, *_ = self.charger([fiche("A", nom="Antenne <b> & Cie")])
        r = BOMCalculator(gestion).generer_bom(2, 7500, 1)
        params = {"surface_km2": 2, "densite_habitants": 7500}
        ok, message = ExportManager().exporter_pdf("R&D <x", r, params, str(self.dossier / "d.pdf"))
        self.assertTrue(ok, message)
        self.assertTrue(ExportManager().exporter_csv("=x", r, str(self.dossier / "d.csv"))[0])


class TestComptes(unittest.TestCase):
    def test_sans_mysql_message_clair(self):
        db = Database()
        self.assertEqual(db.verifier_utilisateur("a", "b"), (False, db.NON_CONNECTE))
        self.assertEqual(db.creer_utilisateur("a", "a@x.fr", "secret1"), (False, db.NON_CONNECTE))
        self.assertEqual(db.lister_projets(1), [])
        self.assertFalse(db.supprimer_projet(1, 1))

    def test_mot_de_passe_court_refuse(self):
        self.assertIn("6 caractères", Database().creer_utilisateur("a", "a@x.fr", "abc")[1])

    def test_anciens_et_nouveaux_hash(self):
        sel = "00" * 16
        ancien = hashlib.pbkdf2_hmac("sha256", b"secret1", bytes.fromhex(sel), 100_000).hex()
        nouveau, sel2 = Database._hash_password("secret1")
        for h, s in ((ancien, sel), (nouveau, sel2)):
            user = {"mot_de_passe_hash": h, "sel": s}
            self.assertTrue(Database._mot_de_passe_correct("secret1", user))
            self.assertFalse(Database._mot_de_passe_correct("mauvais", user))


if __name__ == "__main__":
    unittest.main()
