# Sauvegarde et répétition de restauration du CRM

Le script autonome `scripts/crm_snapshot.py` travaille sur un répertoire de données à l'arrêt ou un instantané monté en lecture seule. Il ne lance ni Flask ni les traitements de fond. Il n'effectue aucun transfert réseau et ne modifie aucun fichier source. **Toute restauration exige un nouveau répertoire**. Le script ne remet jamais une version en ligne.

## Préparer la copie

1. Confirmer le chemin effectif du fichier principal et du répertoire des pièces jointes. Vérifier si le cache WEDOF ou un autre fichier métier est situé hors du répertoire. Sauvegarder ces éléments séparément si nécessaire. Vérifier les emplacements auprès de l'exploitant. Ne pas importer l'application active pour les découvrir.
2. Choisir un volume chiffré protégé, indépendant du disque du CRM. Réserver un répertoire temporaire privé et chiffré hors source et hors copie pour les contrôles SQLite. Le script ne chiffre pas les fichiers. Le manifeste contient les noms de fichiers et doit rester confidentiel.
3. Utiliser une image cohérente déjà figée ou prévoir une fenêtre autorisée pour suspendre toutes les écritures, y compris les tâches de fond. La détection des changements pendant la copie ne garantit pas la cohérence entre plusieurs fichiers sur un service actif.
4. Employer Python 3.11 ou plus récent sur un système de fichiers de confiance. Les dossiers parents des destinations doivent exister et être privés. Les répertoires de sauvegarde et de restauration doivent être absents. Prévoir la place pour les copies et le plus gros fichier SQLite avec son journal. Ne pas utiliser un dépôt Git comme destination.

## Commandes sur l’environnement isolé

Les variables désignent des chemins absolus distincts. `SOURCE_FIGEE` contient le fichier principal, les éventuels comptes, les journaux SQLite et les fichiers envoyés. Si le nom du fichier principal diffère de `data.json`, préciser `--primary` avec son nom seul lors de la création.

```bash
umask 077
export TMPDIR="${TEMP_PRIVE:?}"
python scripts/crm_snapshot.py create "${SOURCE_FIGEE:?}" "${ARCHIVE_PRIVEE:?}"
```

Conserver la valeur `sha256` du résultat dans un registre indépendant, avec l’heure de capture, la version de l’application et les totaux de référence. Récupérer cette valeur depuis ce registre pour la suite. Un manifeste conservé avec sa propre empreinte ne suffit pas à authentifier une copie.

```bash
python scripts/crm_snapshot.py verify "${ARCHIVE_PRIVEE:?}" --sha256 "${EMPREINTE:?}"
python scripts/crm_snapshot.py restore "${ARCHIVE_PRIVEE:?}" "${ESSAI_NEUF:?}" --sha256 "${EMPREINTE:?}"
```

Un code de sortie non nul invalide l'opération. Ne jamais utiliser un dossier issu d'une copie interrompue. En cas d'échec, préserver la source et la dernière sauvegarde validée. Diagnostiquer hors ligne et recommencer vers un autre répertoire.

## Décider si la sauvegarde est exploitable

- Comparer les totaux retournés avec ceux de la source. Vérifier le nombre de fiches, de pièces jointes des modèles et de bases réellement attendues. Un fichier absent de la source avant la capture peut être absent de son manifeste. En particulier, zéro base détectée ne prouve pas qu'aucune base n'est utilisée.
- Examiner tout identifiant répété. Le contrôle `duplicate_ids` compte les répétitions d'identifiants de contacts renseignés. Il ne fusionne aucune fiche et ne détecte pas deux identifiants distincts associés à la même personne.
- Le contrôle porte sur l'empreinte SHA-256 de chaque fichier, le format principal, les fichiers de comptes présents, les pièces jointes des modèles actifs et les bases portant les extensions `.sqlite`, `.sqlite3` ou `.db`. Les contrôles SQLite d'intégrité et de clés étrangères s'exécutent sur une copie temporaire incluant les journaux. Les autres fichiers, dont la version précédente du JSON, sont conservés à l'identique. Vérifier séparément leur pertinence métier.
- Utiliser des données fictives pour la recette applicative. Isoler les accès réseau, les comptes et les secrets. Vérifier la connexion, la liste et une fiche, deux écritures simultanées, une relance, l'accès à une pièce jointe et la prévention du deuxième envoi. Redémarrer puis relire les données.
- Tester le retour à l'ancienne version sur une seconde copie des données de l'essai **après** les modifications. Préférer un retour au code précédent compatible avec les données courantes. Une restauration ancienne peut effacer les nouveaux dossiers et les preuves d'envoi. Avant toute intervention réelle, conserver l'état le plus récent, rapprocher les événements reçus et obtenir une validation explicite.

## Tests automatisés

```bash
python -m pytest -q tests/test_crm_snapshot.py
```

Les tests incluent une transaction validée encore présente dans le journal WAL, les modifications pendant la copie, les fichiers manquants, altérés ou ajoutés, les liens symboliques, le refus d'écrasement et la conservation des anciens formats.
