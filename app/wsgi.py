"""Point d'entrée WSGI de l'application opérationnelle (gunicorn wsgi:app)."""
from daaradji import create_app

app = create_app()
