"""
Date : 01/08/2026
Auteur : Elpidio Alexis AMOUSSOU
Email : amoussouelpidioalexis@gmail.com

"""
# -*- coding: utf-8 -*-
"""
database.py
Connexion MySQL et gestion de l'historique des devis / projets FiberSim.
Necessite le package mysql-connector-python.
"""

import hashlib
import hmac
import os
import re

import mysql.connector
from mysql.connector import Error as MySQLError

from config import DBConfig


class Database:
    """Encapsule la connexion MySQL et les operations sur l'historique."""

    # Recommandation OWASP pour PBKDF2-HMAC-SHA256. Les hash plus anciens
    # (sans prefixe "iterations$") utilisent ITERATIONS_ANCIENNES.
    ITERATIONS = 600_000
    ITERATIONS_ANCIENNES = 100_000
    LONGUEUR_MIN_MDP = 6
    NON_CONNECTE = "Base de données indisponible. Vérifiez que MySQL est démarré."

    REGEX_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    def __init__(self):
        self.connection = None

    # --------------------------------------------------------
    # Connexion
    # --------------------------------------------------------
    def connect(self):
        """Etablit la connexion a MySQL et cree la base/tables si besoin."""
        try:
            self.connection = mysql.connector.connect(
                host=DBConfig.HOST,
                port=DBConfig.PORT,
                user=DBConfig.USER,
                password=DBConfig.PASSWORD,
            )
            cursor = self.connection.cursor()
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{DBConfig.DATABASE.replace('`', '')}` "
                f"CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            cursor.close()
            self.connection.database = DBConfig.DATABASE
            self._create_tables()
            return True
        except MySQLError as e:
            print(f"[ERREUR MySQL] Connexion impossible : {e}")
            self.connection = None
            return False

    def is_connected(self):
        """Vérifie la connexion, et la rétablit si MySQL l'a coupée."""
        if self.connection is None:
            return False
        try:
            self.connection.ping(reconnect=True, attempts=1)
            return True
        except MySQLError:
            return False

    def _lire(self, requete, valeurs=()):
        """Exécute un SELECT et retourne les lignes ([] si indisponible)."""
        if not self.is_connected():
            return []
        try:
            cursor = self.connection.cursor(dictionary=True)
            cursor.execute(requete, valeurs)
            lignes = cursor.fetchall()
            cursor.close()
            # Termine la lecture : sinon MySQL resservirait le même
            # instantané aux lectures suivantes
            self.connection.commit()
            return lignes
        except MySQLError as e:
            print(f"[ERREUR MySQL] Lecture impossible : {e}")
            return []

    def _annuler(self):
        """Annule la transaction, pour ne rien enregistrer à moitié."""
        try:
            self.connection.rollback()
        except MySQLError:
            pass

    @staticmethod
    def _message_erreur(e):
        if e.errno == 1062:
            if re.search(r"for key '[^']*email'", str(e)):
                return "Cette adresse email est déjà utilisée."
            return "Ce nom d'utilisateur existe déjà."
        return f"Erreur : {e}"

    def close(self):
        if self.is_connected():
            self.connection.close()

    # --------------------------------------------------------
    # Creation des tables
    # --------------------------------------------------------
    def _create_tables(self):
        cursor = self.connection.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS utilisateurs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                nom_utilisateur VARCHAR(100) UNIQUE NOT NULL,
                email VARCHAR(255) UNIQUE NOT NULL,
                mot_de_passe_hash VARCHAR(255) NOT NULL,
                sel VARCHAR(64) NOT NULL,
                date_creation DATETIME DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS projets (
                id INT AUTO_INCREMENT PRIMARY KEY,
                nom_projet VARCHAR(150) NOT NULL,
                surface_km2 DOUBLE NOT NULL,
                densite_habitants INT NOT NULL,
                nb_cellules_estime INT NOT NULL,
                cout_total_ht DECIMAL(15,2) NOT NULL,
                cout_total_ttc DECIMAL(15,2) NOT NULL,
                date_creation DATETIME DEFAULT CURRENT_TIMESTAMP,
                utilisateur_id INT,
                FOREIGN KEY (utilisateur_id) REFERENCES utilisateurs(id)
                    ON DELETE SET NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS devis_lignes (
                id INT AUTO_INCREMENT PRIMARY KEY,
                projet_id INT NOT NULL,
                equipement_id VARCHAR(20),
                nom_equipement VARCHAR(200),
                quantite INT NOT NULL,
                prix_unitaire DECIMAL(15,2) NOT NULL,
                prix_total DECIMAL(15,2) NOT NULL,
                stock_suffisant TINYINT(1) DEFAULT 1,
                FOREIGN KEY (projet_id) REFERENCES projets(id)
                    ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        self._convertir_montants(cursor)
        self.connection.commit()
        cursor.close()

    @staticmethod
    def _convertir_montants(cursor):
        """
        Bases créées avant août 2026 : les montants étaient en FLOAT, qui
        perd les centimes au-delà de quelques centaines de milliers d'euros.
        """
        cursor.execute("""
            SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND DATA_TYPE = 'float'
              AND TABLE_NAME IN ('projets', 'devis_lignes')
        """)
        for table, colonne in cursor.fetchall():
            type_sql = "DOUBLE" if colonne == "surface_km2" else "DECIMAL(15,2)"
            cursor.execute(f"ALTER TABLE {table} MODIFY {colonne} {type_sql} NOT NULL")

    # --------------------------------------------------------
    # Authentification (PBKDF2)
    # --------------------------------------------------------
    @classmethod
    def _hash_password(cls, password):
        """Retourne (hash au format "iterations$hex", sel)."""
        sel = os.urandom(16).hex()
        return cls._deriver(password, sel, cls.ITERATIONS), sel

    @staticmethod
    def _deriver(password, sel, iterations):
        cle = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(sel), iterations
        ).hex()
        return f"{iterations}${cle}"

    @classmethod
    def _mot_de_passe_correct(cls, password, user):
        stocke = user["mot_de_passe_hash"]
        if "$" not in stocke:
            stocke = f"{cls.ITERATIONS_ANCIENNES}${stocke}"
        iterations = int(stocke.split("$")[0])
        return hmac.compare_digest(cls._deriver(password, user["sel"], iterations), stocke)

    def creer_utilisateur(self, nom_utilisateur, email, password):
        if not self.REGEX_EMAIL.match(email):
            return False, "Adresse email invalide."
        if len(password) < self.LONGUEUR_MIN_MDP:
            return False, f"Le mot de passe doit contenir au moins {self.LONGUEUR_MIN_MDP} caractères."
        if not self.is_connected():
            return False, self.NON_CONNECTE

        try:
            hash_value, sel = self._hash_password(password)
            cursor = self.connection.cursor()
            cursor.execute(
                "INSERT INTO utilisateurs "
                "(nom_utilisateur, email, mot_de_passe_hash, sel) "
                "VALUES (%s, %s, %s, %s)",
                (nom_utilisateur, email, hash_value, sel),
            )
            self.connection.commit()
            cursor.close()
            return True, "Utilisateur créé avec succès."
        except MySQLError as e:
            self._annuler()
            return False, self._message_erreur(e)

    def verifier_utilisateur(self, nom_utilisateur, password):
        """Retourne (True, utilisateur) ou (False, message d'erreur)."""
        if not self.is_connected():
            return False, self.NON_CONNECTE
        lignes = self._lire(
            "SELECT * FROM utilisateurs WHERE nom_utilisateur = %s", (nom_utilisateur,)
        )
        if not lignes or not self._mot_de_passe_correct(password, lignes[0]):
            return False, "Nom d'utilisateur ou mot de passe incorrect."
        user = lignes[0]
        if not user["mot_de_passe_hash"].startswith(f"{self.ITERATIONS}$"):
            # Ancien hash : on le renforce, le mot de passe étant connu ici
            self.modifier_utilisateur(user["id"], nouveau_password=password)
        return True, user

    def verifier_mot_de_passe(self, user_id, password):
        user = self.obtenir_utilisateur_par_id(user_id)
        return user is not None and self._mot_de_passe_correct(password, user)

    def modifier_utilisateur(self, user_id, nom_utilisateur=None, email=None,
                             nouveau_password=None):
        """
        Met a jour les champs fournis pour l'utilisateur donne.
        Seuls les champs non None sont modifies.
        """
        champs_a_mettre_a_jour = []
        valeurs = []

        if nom_utilisateur:
            champs_a_mettre_a_jour.append("nom_utilisateur = %s")
            valeurs.append(nom_utilisateur)

        if email:
            if not self.REGEX_EMAIL.match(email):
                return False, "Adresse email invalide."
            champs_a_mettre_a_jour.append("email = %s")
            valeurs.append(email)

        if nouveau_password:
            hash_value, sel = self._hash_password(nouveau_password)
            champs_a_mettre_a_jour.append("mot_de_passe_hash = %s")
            champs_a_mettre_a_jour.append("sel = %s")
            valeurs.extend([hash_value, sel])

        if not champs_a_mettre_a_jour:
            return False, "Aucune modification fournie."
        if not self.is_connected():
            return False, self.NON_CONNECTE

        valeurs.append(user_id)

        try:
            cursor = self.connection.cursor()
            cursor.execute(
                f"UPDATE utilisateurs SET {', '.join(champs_a_mettre_a_jour)} "
                f"WHERE id = %s", tuple(valeurs)
            )
            self.connection.commit()
            cursor.close()
            return True, "Profil mis à jour avec succès."
        except MySQLError as e:
            self._annuler()
            return False, self._message_erreur(e)

    def obtenir_utilisateur_par_id(self, user_id):
        lignes = self._lire("SELECT * FROM utilisateurs WHERE id = %s", (user_id,))
        return lignes[0] if lignes else None

    # --------------------------------------------------------
    # Historique des projets / devis
    # --------------------------------------------------------
    def enregistrer_projet(self, nom_projet, surface_km2, densite_habitants,
                            nb_cellules_estime, cout_total_ht, cout_total_ttc,
                            lignes_bom, utilisateur_id=None):
        if not self.is_connected():
            return False, self.NON_CONNECTE
        try:
            cursor = self.connection.cursor()
            cursor.execute(
                """INSERT INTO projets
                   (nom_projet, surface_km2, densite_habitants,
                    nb_cellules_estime, cout_total_ht, cout_total_ttc,
                    utilisateur_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (nom_projet, surface_km2, densite_habitants,
                 nb_cellules_estime, cout_total_ht, cout_total_ttc,
                 utilisateur_id),
            )
            projet_id = cursor.lastrowid

            for ligne in lignes_bom:
                cursor.execute(
                    """INSERT INTO devis_lignes
                       (projet_id, equipement_id, nom_equipement, quantite,
                        prix_unitaire, prix_total, stock_suffisant)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (projet_id, ligne["equipement_id"], ligne["nom_equipement"],
                     ligne["quantite"], ligne["prix_unitaire"],
                     ligne["prix_total"], int(ligne["stock_suffisant"])),
                )

            self.connection.commit()
            cursor.close()
            return True, projet_id
        except MySQLError as e:
            # Sans annulation, le projet resterait enregistré sans ses
            # lignes au prochain commit
            self._annuler()
            return False, f"Erreur lors de l'enregistrement : {e}"

    def lister_projets(self, utilisateur_id):
        """Retourne les projets de cet utilisateur uniquement."""
        return self._lire(
            "SELECT * FROM projets WHERE utilisateur_id = %s "
            "ORDER BY date_creation DESC, id DESC", (utilisateur_id,)
        )

    def supprimer_projet(self, projet_id, utilisateur_id):
        """Supprime un projet, seulement s'il appartient à l'utilisateur."""
        if not self.is_connected():
            return False
        try:
            cursor = self.connection.cursor()
            cursor.execute(
                "DELETE FROM projets WHERE id = %s AND utilisateur_id = %s",
                (projet_id, utilisateur_id)
            )
            supprime = cursor.rowcount > 0
            self.connection.commit()
            cursor.close()
            return supprime
        except MySQLError as e:
            self._annuler()
            print(f"[ERREUR] Suppression impossible : {e}")
            return False
