"""Schéma de bootstrap propre à daaradji (reconstruction).

⚠️  Hypothèse : noms de collections, arêtes et topics déduits du domaine.
À confirmer avec les sources réelles.
"""
from __future__ import annotations

from .schema import ArangoSchema, EdgeDefinition, GraphDefinition

# Laisser None tant qu'un alembic.ini réel n'est pas présent.
ALEMBIC_INI: str | None = None

ARANGO_SCHEMA = ArangoSchema(
    collections=('entites', 'documents',),
    edge_collections=('relation',),
    graphs=(
        GraphDefinition(
            name='daaradji',
            edges=(
                EdgeDefinition('relation', ('entites',), ('entites',))
            ),
        ),
    ),
)

BUCKETS = ('daaradji-media',)
TOPICS = ()
