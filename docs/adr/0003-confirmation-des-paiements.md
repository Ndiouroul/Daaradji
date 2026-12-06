# ADR 0003 — Un paiement n'est confirmé que par l'opérateur ou par la finance

Statut : adoptée (2026-12-06).

## Décision

- Le retour du navigateur ne confirme jamais un paiement : la page `/paiement/<ref>/retour` se contente
  d'attendre.
- Seules trois sources font passer un paiement à `succeeded` :
  - la notification signée et horodatée de l'opérateur : Wave (`Wave-Signature`) ou PayTech (IPN signée) ;
  - pour un virement, la confirmation manuelle d'un membre de la finance, avec la référence bancaire et le
    montant reçu ;
  - hors production, l'opérateur de démonstration, qui passe par le même chemin qu'un webhook (corps signé
    HMAC).
- Le montant est recalculé par le serveur à partir de l'inscription. Les clés d'idempotence empêchent tout
  doublon, et un verrou `FOR UPDATE` protège les traitements concurrents.
- Les remboursements et les retraits sont traités par une autre personne que le demandeur.
