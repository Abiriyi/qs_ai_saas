# settings/base.py

from pathlib import Path

import os

from dotenv import load_dotenv

# --------------------------------------------------
# BASE DIRECTORY
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Prefer the repository .env file when present.
load_dotenv(dotenv_path=BASE_DIR / ".env")


# --------------------------------------------------
# SECURITY
# --------------------------------------------------

SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY"
)

# A missing secret key is a deployment misconfiguration. Fail fast and loudly
# instead of silently running with ``None`` (which would break sessions/CSRF
# the moment the app receives traffic).
if not SECRET_KEY:
    raise RuntimeError(
        "DJANGO_SECRET_KEY environment variable is not set. "
        "Generate one with: python -c \"from django.core.management.utils "
        "import get_random_secret_key as g; print(g())\""
    )

DEBUG = False

ALLOWED_HOSTS = []


# --------------------------------------------------
# APPLICATIONS
# --------------------------------------------------

DJANGO_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

THIRD_PARTY_APPS = [
    'django_redis',
    "storages",
    "rest_framework",
]

LOCAL_APPS = [
    'users',
    'projects',
    'core',
    'documents',
    'boq',
    'pricing',
    'tribunal',
    'audit',
]

INSTALLED_APPS = (
    DJANGO_APPS
    + THIRD_PARTY_APPS
    + LOCAL_APPS
)

# --------------------------------------------------
# MIDDLEWARE
# --------------------------------------------------

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    # WhiteNoise serves static files directly from the app process so no
    # separate web server / CDN is required in front of Gunicorn.
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',

    # tenant middleware
    'users.middleware.TenantMiddleware',

    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# --------------------------------------------------
# URLS / WSGI
# --------------------------------------------------

ROOT_URLCONF = 'qs_ai_saas.urls'

WSGI_APPLICATION = 'qs_ai_saas.wsgi.application'


# --------------------------------------------------
# TEMPLATES
# --------------------------------------------------

TEMPLATES = [
    {
        'BACKEND': (
            'django.template.backends.django.'
            'DjangoTemplates'
        ),
        'DIRS': [
            BASE_DIR / "templates",
        ],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                (
                    'django.template.context_processors.debug'
                ),
                (
                    'django.template.context_processors.request'
                ),
                (
                    'django.contrib.auth.context_processors.auth'
                ),
                (
                    'django.contrib.messages.'
                    'context_processors.messages'
                ),
            ],
        },
    },
]

# --------------------------------------------------
# DATABASE
# --------------------------------------------------

DATABASES = {
    "default": {
        "ENGINE": (
            "django.db.backends.postgresql"
        ),
        "NAME": os.getenv(
            "POSTGRES_DB",
            "qs_ai_db"
        ),
        "USER": os.getenv(
            "POSTGRES_USER",
            "qs_ai_user"
        ),
        "PASSWORD": os.getenv(
            "POSTGRES_PASSWORD"
        ),
        "HOST": os.getenv(
            "POSTGRES_HOST",
            "localhost"
        ),
        "PORT": os.getenv(
            "POSTGRES_PORT",
            "5432"
        ),
    }
}


# --------------------------------------------------
# PASSWORD VALIDATORS
# --------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'UserAttributeSimilarityValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'MinimumLengthValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'CommonPasswordValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'NumericPasswordValidator'
        ),
    },
]


# --------------------------------------------------
# INTERNATIONALIZATION
# --------------------------------------------------

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True


# --------------------------------------------------
# STATIC FILES
# --------------------------------------------------

STATIC_URL = '/static/'

STATICFILES_DIRS = [
    BASE_DIR / "static",
]

STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"

MEDIA_ROOT = BASE_DIR / "media"


# --------------------------------------------------
# DEFAULT PK
# --------------------------------------------------

# Media uploads use local filesystem storage by default so development and the
# test suite work offline without cloud credentials. Production overrides this
# to Tigris (S3-compatible) object storage in settings/production.py.
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = (
    'django.db.models.BigAutoField'
)


# --------------------------------------------------
# AUTH USER MODEL
# --------------------------------------------------

AUTH_USER_MODEL = "users.User"


# --------------------------------------------------
# DJANGO REST FRAMEWORK
# --------------------------------------------------
# Sensible, secure defaults for every API endpoint. Individual views may still
# override any of these, but nothing is left implicitly permissive.

REST_FRAMEWORK = {
    # Auth: session (for the browsable UI / dashboard) + basic (for scripts).
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework.authentication.BasicAuthentication",
    ],
    # Fail closed: endpoints are private unless a view opts out explicitly.
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    # Paginate every list endpoint by default so responses stay bounded.
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardResultsSetPagination",
    "PAGE_SIZE": 25,
    # Rate limiting. Scoped throttles (see core.throttling) protect the
    # expensive endpoints; anon/user throttles are a baseline for everything.
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/min",
        "user": "600/min",
        "document_upload": "20/hour",
        "boq_generate": "60/hour",
        "boq_price": "300/hour",
    },
    # Only render JSON in production-style responses; the browsable API is
    # handy but adds overhead, so it stays available for development only via
    # an override there.
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
    "DATETIME_FORMAT": "iso-8601",
}


# --------------------------------------------------
# REDIS CACHE
# --------------------------------------------------

REDIS_URL = os.getenv(
    "REDIS_URL",
    "redis://127.0.0.1:6379/1"
)

CACHES = {
    "default": {
        "BACKEND": (
            "django_redis.cache.RedisCache"
        ),
        "LOCATION": REDIS_URL,
        "OPTIONS": {
            "CLIENT_CLASS": (
                "django_redis.client.DefaultClient"
            ),
        }
    }
}

# --------------------------------------------------
# CELERY
# --------------------------------------------------

CELERY_BROKER_URL = REDIS_URL

CELERY_RESULT_BACKEND = REDIS_URL

CELERY_ACCEPT_CONTENT = ["json"]

CELERY_TASK_SERIALIZER = "json"

CELERY_RESULT_SERIALIZER = "json"

CELERY_TIMEZONE = "UTC"

CELERY_TASK_TRACK_STARTED = True

CELERY_TASK_TIME_LIMIT = 60 * 30

CELERY_TASK_SOFT_TIME_LIMIT = 60 * 25

CELERY_WORKER_PREFETCH_MULTIPLIER = 1

CELERY_TASK_ACKS_LATE = True

CELERY_TASK_REJECT_ON_WORKER_LOST = True

CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True


# --------------------------------------------------
# LOGGING
# --------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,

    "formatters": {
        "standard": {
            "format": (
                "[%(asctime)s] "
                "%(levelname)s "
                "%(name)s "
                "%(message)s"
            )
        },
    },

    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },

    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
}

AWS_ACCESS_KEY_ID = os.getenv("TIGRIS_ACCESS_KEY")
AWS_SECRET_ACCESS_KEY = os.getenv("TIGRIS_SECRET_KEY")

AWS_STORAGE_BUCKET_NAME = os.getenv("TIGRIS_BUCKET")

AWS_S3_ENDPOINT_URL = os.getenv(
    "TIGRIS_ENDPOINT_URL",
    "https://fly.storage.tigris.dev",
)

AWS_S3_SIGNATURE_VERSION = "s3v4"

AWS_S3_REGION_NAME = "auto"

AWS_DEFAULT_ACL = None
AWS_S3_FILE_OVERWRITE = False
AWS_QUERYSTRING_AUTH = False

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1")

# --- Groq (OpenAI-compatible, free tier) -------------------------------------
# Groq uses the same OpenAI Python client via a custom base URL.
# Get a free API key at https://console.groq.com/
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_BASE_URL = os.getenv(
    "GROQ_BASE_URL", "https://api.groq.com/openai/v1"
)
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "qwen/qwen3.8-27b")

# Maximum number of pages per drawing PDF sent to the Groq vision extractor.
BOQ_VISION_MAX_PAGES = int(os.getenv("BOQ_VISION_MAX_PAGES", "80"))

# AI provider selection: "groq" or "openai" (default: openai)
AI_PROVIDER = os.getenv("AI_PROVIDER", "openai")

# --------------------------------------------------
# EMAIL (password reset, notifications)
# --------------------------------------------------
# A default from address is required by Django's password-reset views and
# send_mail. Individual environments can override via EMAIL_BACKEND / SMTP
# settings in their own settings module.
DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL",
    "QS AI <no-reply@qs-ai.example>",
)
