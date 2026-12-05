from routes.routes import route_blueprint


def init_routes(app):
    """
    Enregistre le blueprint et initialise les services tiers
    comme le limiter de débit (Rate Limiter).
    """
    # Si tu utilises Flask-Limiter, décommente les lignes suivantes :
    # from .routes import limiter
    # limiter.init_app(flask_app)

    app.register_blueprint(route_blueprint)

    # Daaradji API v1
    try:
        from routes.api_v1 import api_v1
        app.register_blueprint(api_v1)
        print("✅ Daaradji API v1 registered (/api/v1)")
    except Exception as e:
        print(f"⚠️ Could not register Daaradji API v1: {e}")

