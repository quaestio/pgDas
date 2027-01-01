import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_list(name, default=""):
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


DEBUG = os.getenv("PGDAS_DEBUG", "0") == "1"

SECRET_KEY = os.getenv("PGDAS_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("Set PGDAS_SECRET_KEY (see .env.example) or run with PGDAS_DEBUG=1 for local development.")
    SECRET_KEY = "insecure-development-key-do-not-use-in-production"

# The release number shown in the footer of every page (and tagged in git as v<number>). See CHANGELOG.md.
PGDAS_VERSION = "1.2.0"

ALLOWED_HOSTS = env_list("PGDAS_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("PGDAS_CSRF_TRUSTED_ORIGINS")
# Proxies (addresses or ranges) whose X-Forwarded-For header may be believed when working out a visitor's address (see access_control.network).
TRUSTED_PROXIES = env_list("PGDAS_TRUSTED_PROXIES")

# How many organizations this installation serves. Set in .env only (nothing in the app can change it):
#   dedicated (default)  exactly one organization, created at /setup/; no registering or creating others
#   shared               many organizations, each with its own people, servers and audit log, completely separate
MODE = (os.getenv("PGDAS_MODE") or "dedicated").strip().lower()
if MODE not in ("dedicated", "shared"):
    raise RuntimeError("PGDAS_MODE must be dedicated or shared.")
# Shared mode only: may a visitor register a new organization at /register/ (and become its first Super User)? Off unless set to 1.
ALLOW_ORGANIZATION_REGISTRATION = os.getenv("PGDAS_ALLOW_ORGANIZATION_REGISTRATION", "0").strip() == "1"
MAX_ORGANIZATIONS = int(os.getenv("PGDAS_MAX_ORGANIZATIONS") or 0)             # 0 = no limit (shared mode)
# Where the Terms and Conditions that a registering organization must accept are read. Empty = the built-in page at /terms/.
TERMS_URL = os.getenv("PGDAS_TERMS_URL", "").strip()
# Which addresses a saved PostgreSQL server may have (see servers/netpolicy.py). "public": only addresses on the public internet (no
# loopback, private, link-local or cloud-metadata addresses), so a stranger who registers an organization cannot make PGDAS probe your
# internal network. "any": no restriction. Empty = public on a shared installation, any on a dedicated one.
SERVER_NETWORKS = (os.getenv("PGDAS_SERVER_NETWORKS") or "").strip().lower()
if SERVER_NETWORKS not in ("", "public", "any"):
    raise RuntimeError("PGDAS_SERVER_NETWORKS must be public or any (or empty).")
# Hosts, addresses or ranges that are always allowed, even when the policy is public (for example your own database server).
ALLOWED_SERVER_HOSTS = env_list("PGDAS_ALLOWED_SERVER_HOSTS")
SERVER_TESTS_PER_10_MINUTES = int(os.getenv("PGDAS_SERVER_TESTS_PER_10_MINUTES") or 20)      # "Test" clicks per person
# Sign-in throttling (access_control/throttle.py): failed attempts per email address, and per network address, in a window.
SIGNIN_MAX_FAILURES = int(os.getenv("PGDAS_SIGNIN_MAX_FAILURES") or 5)
SIGNIN_MAX_FAILURES_PER_ADDRESS = int(os.getenv("PGDAS_SIGNIN_MAX_FAILURES_PER_ADDRESS") or 20)
SIGNIN_LOCKOUT_MINUTES = int(os.getenv("PGDAS_SIGNIN_LOCKOUT_MINUTES") or 15)
REGISTRATIONS_PER_HOUR = int(os.getenv("PGDAS_REGISTRATIONS_PER_HOUR") or 5)    # registration attempts per address per hour
REGISTRATION_CONFIRM_HOURS = int(os.getenv("PGDAS_REGISTRATION_CONFIRM_HOURS") or 48)   # how long the emailed confirmation link works

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "audit",
    "servers",
    "explorer",
    "backups",
    "monitor",
    "watch",
    "dashboard",
    "access_control",
    "accounts",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "servers.middleware.ServerIdMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "access_control.middleware.AccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "pgdas.urls"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "access_control.context.installation",
        "pgdas.context.version",
    ]},
}]

WSGI_APPLICATION = "pgdas.wsgi.application"

# PGDAS keeps its own data (users, saved servers, audit log, sessions) in a database of its own, separate from the PostgreSQL
# servers it browses (those are added in the app). PGDAS_APP_DB_ENGINE chooses where:
#   postgresql  (default, recommended) a PostgreSQL database; see PGDAS_APP_DB_* in .env.example
#   sqlite      one file (PGDAS_SQLITE_PATH), nothing to install: for trying PGDAS out or a single person. SQLite allows one
#               writer at a time, so people changing things together can meet "database is locked".
APP_DB_ENGINE = (os.getenv("PGDAS_APP_DB_ENGINE") or "postgresql").strip().lower()
if APP_DB_ENGINE not in ("postgresql", "sqlite"):
    raise RuntimeError("PGDAS_APP_DB_ENGINE must be postgresql or sqlite.")


def app_db_setting(name, default=None):
    value = os.getenv(name, default)
    if value is None or value == "":
        raise RuntimeError(f"Set {name} (see .env.example): PGDAS keeps its own data in a PostgreSQL database.")
    return value


if APP_DB_ENGINE == "sqlite":
    SQLITE_PATH = Path(os.getenv("PGDAS_SQLITE_PATH") or BASE_DIR / "data" / "pgdas.sqlite3")
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": SQLITE_PATH,
            "OPTIONS": {
                # WAL lets readers and the one writer work together; IMMEDIATE makes a writer wait for its turn
                # (up to `timeout` seconds) instead of failing at once with "database is locked".
                "timeout": 20,
                "init_command": "PRAGMA journal_mode=WAL;",
                "transaction_mode": "IMMEDIATE",
            },
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": app_db_setting("PGDAS_APP_DB_NAME"),
            "USER": app_db_setting("PGDAS_APP_DB_USER"),
            "PASSWORD": os.getenv("PGDAS_APP_DB_PASSWORD", ""),
            "HOST": os.getenv("PGDAS_APP_DB_HOST") or "localhost",
            "PORT": os.getenv("PGDAS_APP_DB_PORT") or "5432",
            "CONN_MAX_AGE": 60,
            "OPTIONS": {"sslmode": os.getenv("PGDAS_APP_DB_SSLMODE") or "prefer"},
        }
    }
if sys.argv[1:2] == ["test"]:
    # Django's real password hashing is slow on purpose (about a second per user). Tests create many users, so
    # `manage.py test` uses a fast hasher. This applies only to the test command and never to a running server.
    # (On PostgreSQL the tests also need PGDAS_APP_DB_USER to be allowed to create a database: Django makes test_<name> for the run.\n    # On SQLite they use a throw-away in-memory database.)
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    # The tests do not depend on how this installation is set up: they run as a dedicated installation with nothing open to the
    # public, and a test that is about shared mode or registration says so (override_settings).
    MODE, ALLOW_ORGANIZATION_REGISTRATION, MAX_ORGANIZATIONS, TERMS_URL = "dedicated", False, 0, ""
    SERVER_NETWORKS, ALLOWED_SERVER_HOSTS = "any", []

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/?type=servers&system=1"      # the home page: the dashboard of the Servers node
LOGOUT_REDIRECT_URL = "login"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage" if not DEBUG
                    else "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
if sys.argv[1:2] == ["test"]:
    # Tests look for the scripts and styles by name and run without collectstatic: plain names, whether debug is on or off.
    # (A running server keeps the hashed, compressed names above.)
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["accounts.backends.EmployeeBackend", "django.contrib.auth.backends.ModelBackend"]
if os.getenv("PGDAS_LEGACY_UPGRADE") == "1":
    # Transitional mode only for the documented two-stage upgrade of an existing auth_user table.
    AUTH_USER_MODEL = "auth.User"

# Behind a reverse proxy (nginx) that terminates HTTPS and sends X-Forwarded-Proto: believe it, so links in emails and redirects use https.
# Set this only when the proxy is the one way in (the proxy must set that header itself, not pass the visitor's).
BEHIND_HTTPS_PROXY = os.getenv("PGDAS_BEHIND_HTTPS_PROXY", "0") == "1"
if BEHIND_HTTPS_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
if not DEBUG:
    SESSION_COOKIE_SECURE = os.getenv("PGDAS_SECURE_COOKIES", "1") == "1"
    CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE

# Server numbers in links are encrypted tokens (servers/ids.py). Plain numbers (old bookmarks, scripts) are still understood unless this is 1.
PGDAS_STRICT_SERVER_IDS = os.getenv("PGDAS_STRICT_SERVER_IDS", "0") == "1"

# Optional dedicated Fernet key for saved server passwords; otherwise derived from SECRET_KEY.
ENCRYPTION_KEY = os.getenv("PGDAS_ENCRYPTION_KEY", "")

# Backups: pg_dump files go here; PGDAS_PG_BIN is the folder holding pg_dump and pg_restore (blank = look on PATH).
BACKUP_DIR = Path(os.getenv("PGDAS_BACKUP_DIR") or BASE_DIR / "data" / "backups")
PG_BIN = os.getenv("PGDAS_PG_BIN", "")
# A second copy of every backup: a folder, or sftp://user@host/folder with a private key file (see backups/offsite.py).
BACKUP_COPY_TO = os.getenv("PGDAS_BACKUP_COPY_TO", "").strip()
BACKUP_COPY_KEY = os.getenv("PGDAS_BACKUP_COPY_KEY", "")
BACKUP_COPY_KEY_PASSPHRASE = os.getenv("PGDAS_BACKUP_COPY_KEY_PASSPHRASE", "")
BACKUP_COPY_KNOWN_HOSTS = os.getenv("PGDAS_BACKUP_COPY_KNOWN_HOSTS", "")

# Size trends and alerts (the Watch page). Samples are kept this many days; the thresholds decide when an alert shows.
WATCH_KEEP_DAYS = int(os.getenv("PGDAS_WATCH_KEEP_DAYS", "90"))                              # size history
# The statistics history behind the Dashboards page (see watch/metrics.py and watch/sampling.py). All of it is per saved server, for every organization.
WATCH_INTERVAL_SECONDS = int(os.getenv("PGDAS_WATCH_INTERVAL_SECONDS") or 300)             # how often each server is sampled
WATCH_METRIC_KEEP_DAYS = int(os.getenv("PGDAS_WATCH_METRIC_KEEP_DAYS") or 14)              # how long the detailed samples are kept
WATCH_WORKERS = int(os.getenv("PGDAS_WATCH_WORKERS") or 8)                                 # servers sampled at the same time
WATCH_SAMPLE_TIMEOUT_MS = int(os.getenv("PGDAS_WATCH_SAMPLE_TIMEOUT_MS") or 8000)         # one statistics query may take this long on the monitored server
WATCH_MAX_BACKOFF_SECONDS = int(os.getenv("PGDAS_WATCH_MAX_BACKOFF_SECONDS") or 3600)     # a dead server is tried at most this rarely
WATCH_RUN_LEASE_SECONDS = int(os.getenv("PGDAS_WATCH_RUN_LEASE_SECONDS") or 900)          # a run that has not finished after this long is considered dead
WATCH_BLOCKED_SECONDS = int(os.getenv("PGDAS_WATCH_BLOCKED_SECONDS", "30"))          # a session waiting on a lock this long
WATCH_IDLE_TX_SECONDS = int(os.getenv("PGDAS_WATCH_IDLE_TX_SECONDS", "300"))         # idle in a transaction this long
WATCH_SLOW_SECONDS = int(os.getenv("PGDAS_WATCH_SLOW_SECONDS", "300"))               # a query running this long
WATCH_CONNECTIONS_PERCENT = int(os.getenv("PGDAS_WATCH_CONNECTIONS_PERCENT", "80"))  # share of max_connections in use
WATCH_GROWTH_PERCENT = int(os.getenv("PGDAS_WATCH_GROWTH_PERCENT", "20"))            # growth over 7 days ...
WATCH_GROWTH_MIN_BYTES = int(os.getenv("PGDAS_WATCH_GROWTH_MIN_BYTES", str(100 * 1024 * 1024)))   # ... and at least this much

# Sending alerts (run_watch): a webhook (Slack, Teams, Discord, ...) and/or email. Both are off until set.
ALERT_WEBHOOK_URL = os.getenv("PGDAS_ALERT_WEBHOOK_URL", "")
ALERT_EMAIL_TO = env_list("PGDAS_ALERT_EMAIL_TO")
def _sender(text):
    """A sender such as  pgdas.org <no-reply@pgdas.org>  has a dot in its display name, which must be quoted or the mail library refuses to build the message.
    Re-writing it in the proper form means a value typed the natural way in .env just works."""
    from email.utils import formataddr, parseaddr
    name, address = parseaddr(text)
    return formataddr((name, address)) if address else text


ALERT_EMAIL_FROM = _sender(os.getenv("PGDAS_ALERT_EMAIL_FROM", "PGDAS <pgdas@localhost>"))
ALERT_MAX_PER_HOUR = int(os.getenv("PGDAS_ALERT_MAX_PER_HOUR") or 30)                    # messages one organization can send per hour (a guard against floods)
ALERT_MAX_RECIPIENTS = int(os.getenv("PGDAS_ALERT_MAX_RECIPIENTS") or 10)                  # confirmed or waiting addresses one organization may have
# The address people reach PGDAS at, used in the links inside emails sent without a web request (alerts). Empty = the first https origin / allowed host.
PUBLIC_URL = (os.getenv("PGDAS_PUBLIC_URL") or "").strip().rstrip("/")
ALERT_REPEAT_HOURS = int(os.getenv("PGDAS_ALERT_REPEAT_HOURS", "12"))              # remind about a critical alert this often; 0 = never
EMAIL_HOST = os.getenv("PGDAS_EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("PGDAS_EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("PGDAS_EMAIL_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("PGDAS_EMAIL_PASSWORD", "")
EMAIL_USE_SSL = os.getenv("PGDAS_EMAIL_SSL", "0") == "1"                           # port 465 style
EMAIL_USE_TLS = os.getenv("PGDAS_EMAIL_TLS", "1") == "1" and not EMAIL_USE_SSL     # STARTTLS, port 587 style
EMAIL_TIMEOUT = 15
# The public IP address of this PGDAS machine, shown in the help for people who must allow it in their database's firewall / pg_hba.conf.
PUBLIC_IP = (os.getenv("PGDAS_PUBLIC_IP") or "").strip()
# A server whose SSH key is set to "ask for the passphrase" is unlocked by a Super User for this many hours; then it locks again.
SSH_UNLOCK_HOURS = float(os.getenv("PGDAS_SSH_UNLOCK_HOURS") or 8)
# Kerberos (GSSAPI) sign-in to PostgreSQL uses the identity of THIS machine's PGDAS process (its ticket cache or keytab, set up by whoever runs
# PGDAS), so it is off unless switched on here. On a shared installation every organization would use that same identity: see the check W006.
KERBEROS = os.getenv("PGDAS_KERBEROS", "0") == "1"
EMAIL_VERIFICATION_RESEND_MINUTES = int(os.getenv("PGDAS_EMAIL_VERIFICATION_RESEND_MINUTES") or 5)
INVITATION_HOURS = int(os.getenv("PGDAS_INVITATION_HOURS") or 72)             # how long an emailed employee invitation works
if sys.argv[1:2] == ["test"]:
    EMAIL_HOST = ""                                  # tests never depend on this installation's mail server; a test about email says so
    BACKUP_COPY_TO = ""                              # nor do they send files to its backup copy place

# SQL runner safety limits.
STATEMENT_TIMEOUT_MS = int(os.getenv("PGDAS_STATEMENT_TIMEOUT_MS", "30000"))
MAX_ROWS = int(os.getenv("PGDAS_MAX_ROWS", "1000"))
MAX_EXPORT_ROWS = int(os.getenv("PGDAS_MAX_EXPORT_ROWS", "100000"))   # a table export (CSV, JSON, SQL) stops after this many rows
# A delete must fit in the audit log (every deleted row is saved there as JSON, so it can be re-inserted).
MAX_DELETE_ROWS = int(os.getenv("PGDAS_MAX_DELETE_ROWS", "10000"))
MAX_UNDO_ROWS = int(os.getenv("PGDAS_MAX_UNDO_ROWS", "10000"))      # an UPDATE touching more rows than this cannot be undone
