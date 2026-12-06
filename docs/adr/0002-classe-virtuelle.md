# ADR 0002 — Classe virtuelle : synchronisation par interrogation et WebRTC pair à pair

Statut : adoptée (2026-12-06).

## Contexte

Les cours individuels ou en groupe comptent 5 élèves au plus. Le déploiement visé est simple : pas de serveur
WebSocket dédié, conteneurs en lecture seule, et connexions mobiles parfois instables.

## Décision

- **Tableau, chat, pages, permissions et participants** : synchronisés par interrogation de `/classe/<id>/etat`
  toutes les 1 à 1,5 s, avec des curseurs (`op`, `msg`, `sig`) pour ne récupérer que les nouveautés. Les
  opérations de dessin sont validées sur liste blanche (outil, couleur, coordonnées bornées) et limitées en
  débit, puis rejouées à l'identique chez tous.
- **Audio, vidéo et partage d'écran** : WebRTC en maillage. Le serveur ne relaie que la signalisation
  (offer, answer, ice, bye), avec des champs filtrés et des messages éphémères purgés. Le participant dont
  l'identifiant est le plus petit appelle l'autre.
- **NAT** : STUN et TURN coturn (profil `turn`), avec des identifiants éphémères signés (`TURN_SECRET`, 1 h).
- **Enregistrement** : aucun. Seuls le tableau et le chat restent consultables après la séance, en lecture
  seule.

## Conséquences

- Fonctionne derrière n'importe quel proxy HTTP et passe à l'échelle avec gunicorn.
- Le maillage devient coûteux au-delà d'environ 6 participants. Pour de grandes classes, il faudrait un SFU
  (LiveKit, mediasoup), ce qui demanderait une nouvelle décision.
