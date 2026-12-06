# ADR 0001 — Grille tarifaire et politique de transport

Statut : adoptée (2026-12-06), grille fournie par la direction.

## Décision

| Formule | Prix par séance | Part de l'enseignant | Commission plateforme | Durée | Rythme |
|---|---|---|---|---|---|
| Individuel en ligne (`online`) | 5 000 F | 2 000 F | 3 000 F | 90 min | 3 séances par semaine (12 par mois) |
| Individuel en personne (`inperson`) | 10 000 F | 5 000 F | 5 000 F | 90 min | 3 séances par semaine (12 par mois) |
| Groupe (`group`, 5 élèves au plus) | 2 500 F par élève | 1 500 F par élève | 1 000 F par élève | 120 min | 2 séances par semaine |

- La grille est une donnée administrable (`/admin/tarifs`) et versionnée. Chaque inscription fige les prix
  au moment de la demande (`unit_price`, `unit_tutor_earn`) : une modification de la grille ne touche jamais
  les inscriptions existantes.
- Les formules sont de 4, 8 ou 12 semaines. Le paiement couvre un nombre entier de semaines et le montant est
  toujours recalculé par le serveur.

## Suivi séparé en ligne / en personne

Chaque inscription, séance et écriture de revenu porte son code de formule. Les deux populations
d'apprenants sont donc suivies à part :
- statistiques de la plateforme : chiffre d'affaires et commission par formule (`stats.platform`) ;
- revenus de l'enseignant par formule (`stats.tutor_overview`) ;
- filtre par formule dans la recherche ;
- en comptabilité, la dimension `category` de chaque écriture de séance (et de sa contre-passation) porte
  le code de formule.

## Politique de transport (cours en personne)

1. Le tarif en personne inclut le déplacement de l'enseignant : aucun frais de transport n'est facturé en plus
   à la famille.
2. Un cours en personne ne peut être réservé que si la commune de l'apprenant est dans les zones de
   déplacement déclarées par l'enseignant. Une adresse précise est obligatoire ; elle n'est communiquée à
   l'enseignant qu'après le paiement.
3. Les frais de transport réels de l'enseignant sont à sa charge, couverts par sa part majorée (5 000 F au lieu
   de 2 000 F). Il peut les enregistrer en charge (« Transport (cours à domicile) ») dans sa comptabilité
   `/comptabilite`.
4. Si l'enseignant ne vient pas, la famille conteste la séance (dans le délai de contestation, avant que la
   rémunération ne soit disponible) : la séance est remplacée ou remboursée.
