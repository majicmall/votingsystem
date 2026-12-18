# atl_ballot/settings.py
from __future__ import annotations

import os
import dj_database_url
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


# ---------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------

SECRET_KEY = os.getenv(
    "SECRET_KEY",
    "dev-only-change-me-atl-hottest-voting-system",
)

DEBUG = os.getenv("DEBUG", "True").lower() in ("1", "true", "yes", "on")

ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    ".githubpreview.dev",
    ".preview.app.github.dev",
    ".app.github.dev",
]

extra_allowed = os.getenv("ALLOWED_HOSTS", "").strip()
if extra_allowed:
    ALLOWED_HOSTS += [h.strip() for h in extra_allowed.split(",") if h.strip()]

CSRF_TRUSTED_ORIGINS = [
    "http://localhost:8000",
    "https://localhost:8000",
    "http://127.0.0.1:8000",
    "https://127.0.0.1:8000",
    "http://0.0.0.0:8000",
    "https://0.0.0.0:8000",
    "https://*.githubpreview.dev",
    "https://*.preview.app.github.dev",
    "https://*.app.github.dev",
]

extra_csrf = os.getenv("CSRF_TRUSTED_ORIGINS", "").strip()
if extra_csrf:
    CSRF_TRUSTED_ORIGINS += [o.strip() for o in extra_csrf.split(",") if o.strip()]


# ---------------------------------------------------------------------
# Apps
# ---------------------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "ballot.apps.BallotConfig",
    "megaverse.apps.MegaverseConfig",
]


# ---------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    'ballot.middleware.VotingCampaignGateMiddleware',
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "ballot.nominee_outreach_middleware.OutreachAccountRestrictionMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",
]


ROOT_URLCONF = "atl_ballot.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            BASE_DIR / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                'ballot.context_processors.voting_campaign_status',
            ],
        },
    },
]

WSGI_APPLICATION = "atl_ballot.wsgi.application"


# ---------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------

DATABASES = {
    "default": {
        "ENGINE": os.getenv("DB_ENGINE", "django.db.backends.sqlite3"),
        "NAME": os.getenv("DB_NAME", str(BASE_DIR / "db.sqlite3")),
    }
}


# ---------------------------------------------------------------------
# Password validation
# ---------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# ---------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True


# ---------------------------------------------------------------------
# Static / media
# ---------------------------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

STATICFILES_DIRS = [
    BASE_DIR / "static",
]

STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"


# ---------------------------------------------------------------------
# Auth redirects
# ---------------------------------------------------------------------

LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/association/dashboard/"
LOGOUT_REDIRECT_URL = "/"

# ---------------------------------------------------------------------
# Session and authentication security
# ---------------------------------------------------------------------

# Sessions expire after 12 hours maximum.
SESSION_COOKIE_AGE = 60 * 60 * 12

# Also discard the authentication cookie when the browser is closed.
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# Protect session cookies from JavaScript access.
SESSION_COOKIE_HTTPONLY = True

# Prevent normal cross-site requests from carrying authentication cookies.
SESSION_COOKIE_SAMESITE = "Lax"

# Preserve Django's efficient session behavior.
SESSION_SAVE_EVERY_REQUEST = False

# CSRF cookie policy.
CSRF_COOKIE_SAMESITE = "Lax"

# Password reset links expire after 1 hour.
PASSWORD_RESET_TIMEOUT = 60 * 60

# ---------------------------------------------------------------------
# Authentication protection
# ---------------------------------------------------------------------

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# Lock an account after 5 failed login attempts.
AXES_FAILURE_LIMIT = 5
AXES_LOCK_OUT_AT_FAILURE = True

# Automatically allow another attempt after 30 minutes.
AXES_COOLOFF_TIME = 0.5

# Reset the recorded failures after a successful login.
AXES_RESET_ON_SUCCESS = True


# ---------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------

DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "ATL’s Hottest <noreply@localhost>")

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
)

EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in ("1", "true", "yes", "on")
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")


# ---------------------------------------------------------------------
# Deployment helpers
# ---------------------------------------------------------------------

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# -------------------------------------------------------------------
# Render / production overrides
# -------------------------------------------------------------------

DEBUG = os.environ.get("DEBUG", "True").lower() == "true"

SECRET_KEY = os.environ.get("SECRET_KEY", SECRET_KEY)

RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME")

if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

ALLOWED_HOSTS += [
    ".onrender.com",
    "atlshottestawards.onrender.com",
]

CSRF_TRUSTED_ORIGINS += [
    "https://*.onrender.com",
    "https://atlshottestawards.onrender.com",
]

DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    DATABASES["default"] = dj_database_url.parse(
        DATABASE_URL,
        conn_max_age=600,
        conn_health_checks=True,
    )

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"


STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

WHITENOISE_KEEP_ONLY_HASHED_FILES = False
WHITENOISE_MIMETYPES = {".webmanifest": "application/manifest+json"}

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True

    # HSTS rollout — begin conservatively and increase after production verification.
    SECURE_HSTS_SECONDS = 3600
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

# -------------------------------------------------------------------
# Email settings
# -------------------------------------------------------------------
# Local development stays on console email.
# Production/Render uses SMTP when EMAIL_HOST is provided.

EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True").lower() == "true"
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "False").lower() == "true"

DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL",
    "ATL’s Hottest Awards <noreply@atlshottestawards.com>",
)

SERVER_EMAIL = os.environ.get("SERVER_EMAIL", DEFAULT_FROM_EMAIL)

if EMAIL_HOST and EMAIL_HOST_USER and EMAIL_HOST_PASSWORD:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"


SITE_URL = os.environ.get("SITE_URL", "https://app.atlshottest.com").rstrip("/")

# -------------------------------------------------------------------
# MajicMall Megaverse integration
# -------------------------------------------------------------------
# ATL's Hottest connects to the shared MajicMall Megaverse platform
# through a server-to-server API. Credentials must remain in environment
# variables and must never be committed to the repository.

MEGAVERSE_API_BASE_URL = os.environ.get("MEGAVERSE_API_BASE_URL", "").rstrip("/")
MEGAVERSE_API_KEY = os.environ.get("MEGAVERSE_API_KEY", "")
MEGAVERSE_API_TIMEOUT = float(os.environ.get("MEGAVERSE_API_TIMEOUT", "10"))

# -------------------------------------------------------------------
# Stripe payments
# -------------------------------------------------------------------
# Secrets come from .env locally and Render environment variables
# in production. Never hard-code Stripe credentials in the repository.

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")


# ATL HOTTEST NOMINATION TURNSTILE SECURITY
NOMINATION_TURNSTILE_ENABLED = os.getenv("NOMINATION_TURNSTILE_ENABLED", "false").lower() == "true"
NOMINATION_TURNSTILE_SITE_KEY = os.getenv("NOMINATION_TURNSTILE_SITE_KEY", "")
NOMINATION_TURNSTILE_SECRET_KEY = os.getenv("NOMINATION_TURNSTILE_SECRET_KEY", "")


# Nominee Activation Gateway.
# Disabled until production validation is complete.
# Disabled unless explicitly enabled by deployment configuration.
import os as _activation_os

NOMINEE_ACTIVATION_ENABLED = (
    _activation_os.environ.get(
        "NOMINEE_ACTIVATION_ENABLED", "false"
    ).strip().lower() == "true"
)

# Seasonal public nomination visibility.
# Does not control existing nominee accounts or Check-Ins.
PUBLIC_NOMINEE_SUBMISSIONS_ENABLED = (
    os.getenv("PUBLIC_NOMINEE_SUBMISSIONS_ENABLED", "true")
    .strip().lower() == "true"
)
