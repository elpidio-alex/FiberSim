"""
Date : 01/08/2026
Auteur : Elpidio Alexis AMOUSSOU
Email : amoussouelpidioalexis@gmail.com

"""
# -*- coding: utf-8 -*-
"""
bom_calculator.py
Calcul du Bill of Materials (BOM) selon les parametres urbains du projet
(surface, densite d'habitants, nombre de cellules).

Regles de quantification (documentees dans le rapport technique) :
- Nombre de cellules = max(cellules demandees par l'utilisateur,
                           population totale / HABITANTS_PAR_CELLULE)
- Antennes gNodeB = 1 par cellule
- Cable FO (metres) = surface_km2 * CABLE_ML_PAR_KM2
- Fourreaux PEHD (metres) = cable_ml * RATIO_FOURREAU_CABLE
- Chambres de tirage = (cable_ml / 1000) * CHAMBRES_PAR_KM_CABLE
- BPE = cable_ml * BPE_PAR_ML_CABLE
- ONT = population_totale * TAUX_PENETRATION_FTTH
- OLT = ceil(nb_ONT / ONT_PAR_OLT)
- Switch agregation = 1 par OLT
- ODF (baie de brassage) = 1 par OLT
- Routeur coeur de reseau = 1 si nb_cellules < 20, sinon 2 (redondance)
- Serveur coeur de reseau = 1 si nb_cellules < 20, sinon 2 (redondance)
- Onduleur (UPS) = 1 par site actif (OLT + Routeur + Serveur confondus,
                    arrondi a l'entier superieur / 3 equipements par UPS)
"""

import math
from config import NetworkParams as NP


def _arrondi_sup(valeur):
    """
    Arrondi à l'entier supérieur, sans l'imprécision des décimaux :
    20000 * 0.35 vaut 7000.000000000001 et donnerait 7001.
    """
    return math.ceil(round(valeur, 6))


class BOMCalculator:
    """Calcule les quantites d'equipements necessaires pour un projet urbain."""

    # Association Type d'equipement -> fonction de calcul de quantite.
    # Cle = Type tel qu'il apparait dans Liste.xlsx.
    def __init__(self, equipment_manager):
        self.equipment_manager = equipment_manager

    def calculer_besoins(self, surface_km2, densite_habitants, nb_cellules_demande):
        """
        Calcule les besoins bruts (independamment du stock ou du choix
        utilisateur), sous forme de dict {Type: quantite}.
        """
        population_totale = round(surface_km2 * densite_habitants)

        nb_cellules_estime = max(
            nb_cellules_demande,
            _arrondi_sup(population_totale / NP.HABITANTS_PAR_CELLULE)
        )

        cable_ml = surface_km2 * NP.CABLE_ML_PAR_KM2
        fourreau_ml = cable_ml * NP.RATIO_FOURREAU_CABLE
        nb_chambres = _arrondi_sup((cable_ml / 1000) * NP.CHAMBRES_PAR_KM_CABLE)
        nb_bpe = _arrondi_sup(cable_ml * NP.BPE_PAR_ML_CABLE)

        nb_ont = _arrondi_sup(population_totale * NP.TAUX_PENETRATION_FTTH)
        nb_olt = max(1, _arrondi_sup(nb_ont / NP.ONT_PAR_OLT))

        nb_switch = nb_olt
        nb_odf = nb_olt

        redondance = 2 if nb_cellules_estime >= 20 else 1
        nb_routeur = redondance
        nb_serveur = redondance

        nb_sites_actifs = nb_olt + nb_routeur + nb_serveur
        nb_ups = max(1, _arrondi_sup(nb_sites_actifs / 3))

        return {
            "population_totale": population_totale,
            "nb_cellules_estime": nb_cellules_estime,
            "besoins_par_type": {
                "Antenne": nb_cellules_estime,
                "Câble FO": _arrondi_sup(cable_ml),
                "Génie Civil - Fourreau": _arrondi_sup(fourreau_ml),
                "Génie Civil - Chambre": nb_chambres,
                "Boîtier": nb_bpe,
                "Terminal Abonné": nb_ont,
                "Équipement Central": nb_olt,
                "Switch": nb_switch,
                "Baie de Brassage": nb_odf,
                "Routeur": nb_routeur,
                "Serveur": nb_serveur,
                "Alimentation": nb_ups,
            }
        }

    @staticmethod
    def _cle_besoin(equipement):
        """Associe un equipement de l'inventaire a une cle de besoins_par_type."""
        type_eq, nom = equipement["Type"], equipement["Nom Équipement"]
        if type_eq == "Génie Civil":
            for mot in ("Fourreau", "Chambre"):
                if mot.lower() in nom.lower():
                    return f"Génie Civil - {mot}"
        return type_eq

    @staticmethod
    def _choisir_modele(candidats, quantite):
        """
        Un besoin est couvert par un seul modele : le moins cher dont le
        stock suffit, a defaut celui dont le stock est le plus grand.
        """
        en_stock = [e for e in candidats if int(e["Disponibilité (stock)"]) >= quantite]
        if en_stock:
            return min(en_stock, key=lambda e: float(e["Prix Unitaire (€)"]))
        return max(candidats, key=lambda e: int(e["Disponibilité (stock)"]))

    def generer_bom(self, surface_km2, densite_habitants, nb_cellules_demande,
                     equipements_selectionnes=None):
        """
        Genere le BOM complet : pour chaque besoin calcule, retient un
        modele de l'inventaire (voir _choisir_modele), son prix unitaire,
        le prix total, et verifie le stock.

        equipements_selectionnes : liste d'ID d'equipements a inclure
            (si None, tous les equipements de Liste.xlsx sont consideres)

        Retourne un dict :
            {
                "population_totale": int,
                "nb_cellules_estime": int,
                "lignes": [ {equipement_id, nom_equipement, type,
                             quantite, prix_unitaire, prix_total,
                             stock_disponible, stock_suffisant}, ... ],
                "besoins_non_couverts": [str, ...],
                "cout_total_ht": float, "cout_tva": float,
                "cout_total_ttc": float
            }
        """
        besoins = self.calculer_besoins(
            surface_km2, densite_habitants, nb_cellules_demande
        )
        besoins_par_type = besoins["besoins_par_type"]

        tous_equipements = self.equipment_manager.obtenir_tous()
        lignes = []
        cout_total_ht = 0.0

        candidats = {}
        for eq in tous_equipements:
            if equipements_selectionnes is not None and eq["ID"] not in equipements_selectionnes:
                continue
            candidats.setdefault(self._cle_besoin(eq), []).append(eq)

        besoins_non_couverts = []
        for cle, quantite in besoins_par_type.items():
            if quantite <= 0:
                continue
            if cle not in candidats:
                besoins_non_couverts.append(cle)
                continue

            eq = self._choisir_modele(candidats[cle], quantite)
            prix_unitaire = float(eq["Prix Unitaire (€)"])
            prix_total = round(quantite * prix_unitaire, 2)
            stock_disponible = int(eq["Disponibilité (stock)"])
            stock_suffisant = quantite <= stock_disponible

            lignes.append({
                "equipement_id": eq["ID"],
                "nom_equipement": eq["Nom Équipement"],
                "type": eq["Type"],
                "quantite": quantite,
                "prix_unitaire": prix_unitaire,
                "prix_total": prix_total,
                "stock_disponible": stock_disponible,
                "stock_suffisant": stock_suffisant,
            })

            cout_total_ht += prix_total

        cout_total_ht = round(cout_total_ht, 2)
        cout_tva = round(cout_total_ht * NP.TAUX_TVA, 2)
        cout_total_ttc = round(cout_total_ht + cout_tva, 2)

        return {
            "population_totale": besoins["population_totale"],
            "nb_cellules_estime": besoins["nb_cellules_estime"],
            "lignes": lignes,
            "besoins_non_couverts": besoins_non_couverts,
            "cout_total_ht": cout_total_ht,
            "cout_tva": cout_tva,
            "cout_total_ttc": cout_total_ttc,
        }
