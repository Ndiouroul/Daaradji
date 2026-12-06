"""Configuration technique de DARRAJII-XAMXAM (variables d'environnement).

Les règles commerciales et opérationnelles (délais, retrait minimal, rappels, conservation des documents…)
ne sont PAS ici : elles vivent dans une configuration versionnée en base (services/settings.py), et la grille
tarifaire, les matières et le programme scolaire dans des référentiels administrables (services/referentials.py,
services/curriculum.py).
"""
import os


def _bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _dsn(value):
    if value and value.startswith(("postgres://", "postgresql://", "postgresql+psycopg2://")):
        return "postgresql+psycopg://" + value.split("://", 1)[1]
    return value


class Config:
    def __init__(self, **overrides):
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.ENV = os.getenv("APP_ENV", "development")
        self.SECRET_KEY = os.getenv("SECRET_KEY") or "dev-only-change-me"
        self.STORAGE_PATH = os.getenv("STORAGE_PATH") or os.path.join(base_dir, "storage")
        dsn = _dsn(os.getenv("POSTGRES_DSN") or os.getenv("DATABASE_URL"))
        self.DATABASE_URL = dsn or "sqlite:///" + os.path.join(self.STORAGE_PATH, "daaradji.sqlite3")
        self.ACCOUNTING_DATABASE_URL = _dsn(os.getenv("ACCOUNTING_DATABASE_URL")) or self.DATABASE_URL
        self.ACCOUNTING_URL = (os.getenv("ACCOUNTING_URL") or "").rstrip("/")
        self.ACCOUNTING_API_TOKEN = os.getenv("ACCOUNTING_API_TOKEN", "")
        self.ACCOUNTING_SIGNING_KEY = os.getenv("ACCOUNTING_SIGNING_KEY", "")
        self.DB_ECHO = _bool("POSTGRES_ECHO")
        self.AUTO_MIGRATE = _bool("AUTO_MIGRATE", True)

        self.PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
        self.TIMEZONE = os.getenv("APP_TIMEZONE", "Africa/Dakar")
        self.REDIS_URL = os.getenv("REDIS_URL", "")
        # readme_cons §24 : versions minimales des clients ; §33 : langues proposées.
        self.MIN_CLIENT_VERSIONS = os.getenv("MIN_CLIENT_VERSIONS", "")
        self.LANGUAGES = os.getenv("LANGUAGES", "fr,en")

        self.MAIL_SERVER = os.getenv("MAIL_SERVER", "")
        self.MAIL_PORT = int(os.getenv("MAIL_PORT", "587") or 587)
        self.MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
        self.MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
        self.MAIL_DEFAULT_SENDER = os.getenv("MAIL_DEFAULT_SENDER", "") or self.MAIL_USERNAME
        self.MAIL_USE_TLS = _bool("MAIL_USE_TLS", True)
        self.MAIL_USE_SSL = _bool("MAIL_USE_SSL", False)
        self.SMS_GATEWAY_URL = os.getenv("SMS_GATEWAY_URL", "")
        self.SMS_GATEWAY_TOKEN = os.getenv("SMS_GATEWAY_TOKEN", "")

        # Paiements (§7.1) : Wave Checkout et PayTech (Orange Money, Free Money, carte bancaire). Les clés restent
        # côté serveur ; un paiement n'est confirmé QUE par la notification signée de l'opérateur (§7.4).
        self.WAVE_API_KEY = os.getenv("WAVE_API_KEY", "")
        self.WAVE_WEBHOOK_SECRET = os.getenv("WAVE_WEBHOOK_SECRET", "")
        self.WAVE_API_URL = (os.getenv("WAVE_API_URL") or "https://api.wave.com").rstrip("/")
        self.PAYTECH_API_KEY = os.getenv("PAYTECH_API_KEY", "")
        self.PAYTECH_API_SECRET = os.getenv("PAYTECH_API_SECRET", "")
        self.PAYTECH_ENV = os.getenv("PAYTECH_ENV", "test")
        self.PAYTECH_API_URL = (os.getenv("PAYTECH_API_URL") or "https://paytech.sn").rstrip("/")
        # Versements automatiques aux enseignants par Wave Payout (sinon : versement manuel tracé par la finance).
        self.WAVE_PAYOUT_ENABLED = _bool("WAVE_PAYOUT_ENABLED", False)
        # Bac à sable : opérateur simulé, signé comme un vrai webhook. Interdit en production.
        # Virement bancaire : coordonnées affichées au payeur, confirmation toujours manuelle par la finance.
        self.BANK_IBAN = os.getenv("BANK_IBAN", "")
        self.BANK_NAME = os.getenv("BANK_NAME", "")
        self.PAYMENTS_SANDBOX = _bool("PAYMENTS_SANDBOX", os.getenv("APP_ENV", "development") != "production")
        # Classe virtuelle (§4.6) : serveurs ICE (STUN / TURN). TURN : identifiants éphémères (secret partagé coturn).
        self.WEBRTC_STUN_URLS = os.getenv("WEBRTC_STUN_URLS", "")
        self.TURN_URLS = os.getenv("TURN_URLS", "")
        self.TURN_SECRET = os.getenv("TURN_SECRET", "")
        # Graphe pédagogique (§10.1, ArangoDB) : projection reconstruite depuis l'outbox ; facultatif.
        self.ARANGO_URL = (os.getenv("ARANGO_URL") or "").rstrip("/")
        self.ARANGO_DB = os.getenv("ARANGO_DB", "daaradji")
        self.ARANGO_USER = os.getenv("ARANGO_USER", "")
        self.ARANGO_PASSWORD = os.getenv("ARANGO_PASSWORD", "")

        # Jeton de service (métriques internes, intégrations serveur à serveur).
        self.SERVICE_TOKEN = os.getenv("DAARADJI_SERVICE_TOKEN", "")
        # Y-GPU / serveur d'inférence (§13.4) : assistants pédagogiques et validation. Aucune adresse codée en dur ;
        # l'IA reste facultative : sans elle, moteurs locaux et vérification humaine.
        self.YGPU_ENABLED = _bool("YGPU_ENABLED", False)
        self.YGPU_BASE_URL = (os.getenv("YGPU_BASE_URL") or "").rstrip("/")
        self.YGPU_API_KEY = os.getenv("YGPU_API_KEY", "")
        self.YGPU_VALIDATION_PATH = os.getenv("YGPU_VALIDATION_PATH", "/validation/requests")
        self.YGPU_CONVERSATION_PATH = os.getenv("YGPU_CONVERSATION_PATH", "/conversations")
        self.YGPU_VALIDATION_TIMEOUT = float(os.getenv("YGPU_VALIDATION_TIMEOUT", "30") or 30)
        self.YGPU_CONVERSATION_TIMEOUT = float(os.getenv("YGPU_CONVERSATION_TIMEOUT", "60") or 60)
        # Secret partagé pour les rappels asynchrones de Y-GPU (HMAC du corps).
        self.YGPU_CALLBACK_SECRET = os.getenv("YGPU_CALLBACK_SECRET", "")
        # Sessions (§6.6).
        self.SESSION_MAX_DAYS = int(os.getenv("SESSION_MAX_DAYS", "30") or 30)
        self.SESSION_IDLE_DAYS = int(os.getenv("SESSION_IDLE_DAYS", "7") or 7)
        # Cartographie (§17.3) : lien externe paramétrable ({lat}, {lng}, {q}) ; aucune clé côté navigateur.
        self.MAP_LINK_TEMPLATE = os.getenv("MAP_LINK_TEMPLATE",
                                           "https://www.openstreetmap.org/?mlat={lat}&mlon={lng}#map=16/{lat}/{lng}")
        self.MAP_SEARCH_TEMPLATE = os.getenv("MAP_SEARCH_TEMPLATE",
                                             "https://www.openstreetmap.org/search?query={q}")
        # Bus d'événements (Redpanda / Kafka) : relais facultatif de l'outbox.
        self.KAFKA_BROKERS = os.getenv("KAFKA_BROKERS", "")
        self.KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "daaradji.events")
        self.YGPU_ALLOW_HTTP = _bool("YGPU_ALLOW_HTTP", False)
        self.ACTIVATION_TTL_HOURS = int(os.getenv("ACTIVATION_TTL_HOURS", "72"))
        self.TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0") or 0)

        # Compte d'administration initial (DASH_* ou, pour compatibilité avec l'ancien .env, ADMIN_*).
        self.OWNER_EMAIL = os.getenv("DASH_EMAIL") or os.getenv("ADMIN_EMAIL", "")
        self.OWNER_PSEUDO = os.getenv("DASH_USER") or os.getenv("ADMIN_USERNAME", "")
        self.OWNER_PASSWORD = os.getenv("DASH_PWD") or os.getenv("ADMIN_PASSWORD", "")
        self.OWNER_NAME = os.getenv("DASH_NOM") or " ".join(
            x for x in (os.getenv("ADMIN_PRENOM", ""), os.getenv("ADMIN_NOM", "")) if x)
        self.OWNER_PHONE = os.getenv("DASH_PHONE") or os.getenv("ADMIN_PHONE", "")

        self.SEED_DEMO = _bool("SEED_DEMO", False)
        self.TESTING = False
        self.MAX_CONTENT_LENGTH = 12 * 1024 * 1024
        self.SESSION_COOKIE_HTTPONLY = True
        self.SESSION_COOKIE_SAMESITE = "Lax"
        self.SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", self.ENV == "production")
        self.WTF_CSRF_TIME_LIMIT = None

        for key, value in overrides.items():
            setattr(self, key, value)

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items() if k.isupper()}


def check_production(config):
    """Refuse de démarrer en production avec une configuration dangereuse."""
    if config.get("ENV") != "production":
        return
    problems = []
    key = config.get("SECRET_KEY") or ""
    if key == "dev-only-change-me" or len(key) < 32:
        problems.append("SECRET_KEY doit contenir au moins 32 caractères aléatoires")
    if config.get("SEED_DEMO"):
        problems.append("SEED_DEMO doit être désactivé")
    if config.get("OWNER_PASSWORD") and len(config["OWNER_PASSWORD"]) < 12:
        problems.append("DASH_PWD doit contenir au moins 12 caractères")
    if not config.get("ACCOUNTING_URL"):
        problems.append("ACCOUNTING_URL est obligatoire (service comptable indépendant)")
    elif len(config.get("ACCOUNTING_API_TOKEN") or "") < 32:
        problems.append("ACCOUNTING_API_TOKEN doit contenir au moins 32 caractères")
    if config.get("PAYMENTS_SANDBOX"):
        problems.append("PAYMENTS_SANDBOX doit être désactivé")
    if config.get("WAVE_API_KEY") and len(config.get("WAVE_WEBHOOK_SECRET") or "") < 16:
        problems.append("WAVE_WEBHOOK_SECRET est obligatoire avec WAVE_API_KEY")
    if config.get("PAYTECH_API_KEY") and not config.get("PAYTECH_API_SECRET"):
        problems.append("PAYTECH_API_SECRET est obligatoire avec PAYTECH_API_KEY")
    if config.get("PAYTECH_API_KEY") and config.get("PAYTECH_ENV") != "prod":
        problems.append("PAYTECH_ENV doit valoir « prod » en production")
    for name in ("SERVICE_TOKEN", "YGPU_CALLBACK_SECRET", "TURN_SECRET"):
        if config.get(name) and len(config[name]) < 32:
            problems.append(f"{name} doit contenir au moins 32 caractères")
    if config.get("YGPU_ENABLED") and not config.get("YGPU_BASE_URL", "").startswith("https://") and \
            not config.get("YGPU_ALLOW_HTTP"):
        problems.append("YGPU_BASE_URL doit être en HTTPS (ou YGPU_ALLOW_HTTP pour un réseau interne)")
    if config.get("DATABASE_URL", "").startswith("sqlite"):
        problems.append("PostgreSQL est obligatoire en production")
    if problems:
        raise RuntimeError("Configuration de production refusée : " + " ; ".join(problems) + ".")
