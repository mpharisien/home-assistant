# Historique des versions

## 2.2.0

- PEA : **opérations sur titres**, trois nouveaux types de mouvement :
  - « Attribution d'actions gratuites » : plus de titres pour le même prix de revient (le PRU baisse) ;
  - « Division / regroupement » : le nombre de titres est multiplié par la parité saisie
    (ex. 1 ancienne → 2 nouvelles) ;
  - « Dividende payé en actions » : compté dans les dividendes reçus et réinvesti en titres ;
  - « Fusion / échange de titres » : les titres remis sont remplacés par ceux d'une autre action,
    qui reprennent leur prix de revient ;
  - « Scission » : des titres d'une autre société sont reçus, avec la part du prix de revient
    publiée par la société.
  Les trois premiers sont reconnus aussi par l'import CSV (colonne « Parité » pour les divisions).
- Portefeuille : **performance globale**. Gain total (valeur − versements nets) et sa
  décomposition (plus-values latentes et réalisées, dividendes, frais), performance annualisée
  (taux de rendement interne, qui tient compte de la date des versements), avant et **après
  inflation** (indice des prix de l'INSEE, récupéré avec les cours).
- Portefeuille : graphiques du **gain total** et de la **valeur du PEA** comparée aux versements,
  jour par jour, avec choix de la période (1 mois, 1 an, 5 ans, tout) et le gain réalisé sur la
  période, et les versements corrigés de l'inflation ; tableau des **frais par année** (courtage, frais et taxes, remboursements).
- Portefeuille : colonnes « Rdt / PRU » (rendement sur prix de revient) et « +/- réalisée »
  (ventes partielles) ; carte « Revenu annuel estimé ».
- Nouvelle page **Mes actions** : les actions détenues avec PRU, cours, plus-value latente,
  rendement des exercices N et N-1 sur le PRU, place du cours entre le plus bas et le plus haut
  de l'année, poids dans le portefeuille.
- Dividendes : tableau des **revenus attendus** avec les titres détenus (exercices N-1, N, N+1).
- Fiche d'une action : boutons pour reporter les dividendes trouvés sur Yahoo dans un exercice.
- Cours : **actualisation automatique chaque jour à 4 h** (heure de Paris), rattrapée au démarrage
  si Home Assistant était arrêté ; le bouton « Actualiser les cours » reste disponible. Les actions
  présentes dans l'historique sont aussi actualisées (même vendues), et l'historique des cours
  quotidiens est conservé pour les graphiques : 10 ans, ou depuis le premier mouvement de l'action
  s'il est plus ancien (réponses de Yahoo compressées : environ 70 Ko par action pour 10 ans).
- Base de données : migration 3 (colonnes des opérations sur titres dans les mouvements, tables de
  l'historique des cours et des indices des prix), appliquée automatiquement au démarrage,
  données conservées.

## 2.1.0

- PEA : nouveau type de mouvement « Remboursement » (frais ou taxe remboursés, capital rendu
  par une société). Il augmente les liquidités sans compter comme un versement ; s'il concerne
  une action, il diminue son prix de revient. Reconnu aussi par l'import CSV.
- Actions à rendement : la colonne « Symbole » est retirée (visible au survol du nom) ; une ligne
  au-dessus des titres indique l'origine des colonnes (Yahoo Finance, tes données, calculs).
- Base de données : la table des mouvements du PEA est recréée automatiquement au démarrage
  (données conservées) pour accepter le nouveau type.

## 2.0.0

Nouvelle version écrite de zéro (l'ancienne version 1.x et ses données ne sont pas reprises).

- Tableau de bord : total, valeur par poche, répartition par poche et du PEA.
- PEA : portefeuille (PRU, plus-values, liquidités), historique, dividendes par année,
  tableau des actions à rendement avec données Yahoo Finance, import CSV depuis Google Sheets.
- Epsor et Enerfip : historique des mouvements et valorisations.
