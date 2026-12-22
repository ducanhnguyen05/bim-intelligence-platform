"""Django settings. Everything environment-specific comes from environment variables (see .env.example).

BIM_ENV selects the profile:
  dev   local development (DEBUG on, HTTP cookies)
  test  pytest and end-to-end tests (DEBUG off, HTTP cookies, fast password hashing)
  prod  deployment behind an HTTPS reverse proxy (secure cookies, HSTS, SSL redirect)
"""

from __future__ import annotations

from pathlib import Path

from .env import env_bool, env_float, env_int, env_list, env_str, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BIM_ENV = env_str("BIM_ENV", "dev")
if BIM_ENV not in {"dev", "test", "prod"}:
    raise RuntimeError(f"BIM_ENV must be dev, test or prod, got {BIM_ENV!r}")

DEBUG = BIM_ENV == "dev"
# No default in prod: the server refuses to start without a real key.
SECRET_KEY = env_str("DJANGO_SECRET_KEY", None if BIM_ENV == "prod" else "insecure-dev-only-key-not-for-production")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "projects",
    "bim",
    "tasks",
    "logistics",
    "assistant",
    "service",
    "documents",
]

MIDDLEWARE = [
    "config.middleware.RequestBodyPolicy",  # first: refuses form/multipart bodies before anything reads them
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env_str("POSTGRES_DB", "bim_platform"),
        "USER": env_str("POSTGRES_USER", "bim_platform"),
        "PASSWORD": env_str("POSTGRES_PASSWORD", ""),
        "HOST": env_str("POSTGRES_HOST", "127.0.0.1"),
        "PORT": env_str("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        # A kept connection is checked before it is reused, so the first request after a database restart reconnects
        # instead of failing (once per server thread that held a connection).
        "CONN_HEALTH_CHECKS": True,
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
if BIM_ENV == "test":
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # speed only; never in dev/prod

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = Path(env_str("STATIC_ROOT", str(BASE_DIR / "staticfiles")))

# --- Application settings -------------------------------------------------------------------
# Uploaded IFC files, content-addressed by SHA-256. Never served directly; only via the authorized API.
STORAGE_ROOT = Path(env_str("STORAGE_ROOT", str(BASE_DIR.parent / ".local-storage")))
# 250 MB keeps accepted files processable within the default INGEST_MEMORY_LIMIT_MB (see backend/README.md).
MAX_UPLOAD_BYTES = env_int("MAX_UPLOAD_MB", 250) * 1024 * 1024
# Uploads that are queued or processing, per user; more get 429 until some finish.
MAX_PENDING_UPLOADS_PER_USER = env_int("MAX_PENDING_UPLOADS_PER_USER", 10)

# --- Ingestion resources (reasoning and measurements: backend/README.md, "Sizing") -----------------------
# Resident (physical) memory one ingestion job may use, in MB; the job is stopped and marked failed
# (memory_limit, not retried automatically) when it goes above. 0 disables the limit.
INGEST_MEMORY_LIMIT_MB = env_int("INGEST_MEMORY_LIMIT_MB", 3072)
# Hard cap on the job's virtual address space (RLIMIT_AS), a backstop for allocations faster than the memory
# watchdog can see. Virtual size is not physical memory; default: twice INGEST_MEMORY_LIMIT_MB. 0 disables it.
INGEST_ADDRESS_SPACE_LIMIT_MB = env_int("INGEST_ADDRESS_SPACE_LIMIT_MB", 2 * INGEST_MEMORY_LIMIT_MB)
# Jobs processing at the same time across ALL workers (enforced in the database when claiming).
INGEST_MAX_CONCURRENT = env_int("INGEST_MAX_CONCURRENT", 1)
ALLOW_SIGNUP = env_bool("ALLOW_SIGNUP", BIM_ENV == "dev")

# --- Operational documents (v0.6.0 CP3.1, ADR-007, CP3-D5) ---------------------------------------------------------
# PDFs live in STORAGE_ROOT/documents, apart from the IFC files and their clean-up.
DOCUMENT_MAX_UPLOAD_BYTES = env_int("DOCUMENT_MAX_UPLOAD_MB", 100) * 1024 * 1024
# The bytes of every retained revision of a project, counted even when identical bytes are stored once.
DOCUMENT_PROJECT_QUOTA_BYTES = env_int("DOCUMENT_PROJECT_QUOTA_MB", 5120) * 1024 * 1024
DOCUMENT_MAX_PENDING_PER_USER = env_int("DOCUMENT_MAX_PENDING_PER_USER", 10)  # revisions waiting for extraction
DOCUMENT_MAX_PENDING_PER_PROJECT = env_int("DOCUMENT_MAX_PENDING_PER_PROJECT", 50)
# Disk guards. Uploads are refused, and extraction waits ("deferred"), below these. The database guard needs the path
# of a directory on the database's filesystem (the cluster's data directory); without it the guard cannot check and
# `manage.py check` warns (documents.W001).
DOCUMENT_MIN_FREE_STORAGE_BYTES = env_int("DOCUMENT_MIN_FREE_STORAGE_MB", 5120) * 1024 * 1024
DOCUMENT_DB_DISK_PATH = env_str("DOCUMENT_DB_DISK_PATH", "")
DOCUMENT_MIN_FREE_DB_BYTES = env_int("DOCUMENT_MIN_FREE_DB_MB", 3072) * 1024 * 1024
# Extra room one extraction may need in the database (text, search index, write-ahead log), on top of the minimum.
DOCUMENT_EXTRACT_DB_RESERVE_BYTES = env_int("DOCUMENT_EXTRACT_DB_RESERVE_MB", 256) * 1024 * 1024
# One extraction: wall time, address space, pages, characters per page and in total (above them: "unsupported").
DOCUMENT_EXTRACT_TIMEOUT_SECONDS = env_int("DOCUMENT_EXTRACT_TIMEOUT_SECONDS", 120)
DOCUMENT_EXTRACT_MEMORY_MB = env_int("DOCUMENT_EXTRACT_MEMORY_MB", 1024)
DOCUMENT_MAX_PAGES = env_int("DOCUMENT_MAX_PAGES", 2000)
DOCUMENT_MAX_PAGE_CHARS = env_int("DOCUMENT_MAX_PAGE_CHARS", 100_000)
DOCUMENT_MAX_TOTAL_CHARS = env_int("DOCUMENT_MAX_TOTAL_CHARS", 10_000_000)

# --- Logistics (ADR-004) ------------------------------------------------------------------------
# The one currency of unit prices (ex VAT). There is no conversion; deliveries in another currency are refused.
LOGISTICS_CURRENCY = env_str("LOGISTICS_CURRENCY", "EUR")
# An open task whose materials are not ready is "at risk" when its deadline is at most this many days away.
LOGISTICS_RISK_DAYS = env_int("LOGISTICS_RISK_DAYS", 7)
SERVICE_TICK_SECONDS = env_int("SERVICE_TICK_SECONDS", 900)  # maintenance scheduler, run by the ingest worker
IMPORT_MAX_ROWS = env_int("IMPORT_MAX_ROWS", 2000)  # data rows per sheet of an Excel import

# --- AI assistant (v0.5.0, ADR-005) ----------------------------------------------------------------
# Off unless switched on. Providers: "local" (the operator's model server, docs/ai), "fake" (a scripted test
# provider, labelled as not AI; for tests, end-to-end runs and the Compose smoke test) or "disabled". No hosted
# provider exists in v0.5.0, and nothing ever falls back from one provider to another.
AI_ENABLED = env_bool("AI_ENABLED", False)
AI_PROVIDER = env_str("AI_PROVIDER", "disabled")
if AI_PROVIDER not in {"local", "fake", "disabled"}:
    raise RuntimeError(f"AI_PROVIDER must be local, fake or disabled (hosted ones are deferred), got {AI_PROVIDER!r}")
# The local model server: OpenAI-compatible Chat Completions (vLLM). Its address must resolve to a loopback
# address, or to one listed in AI_LOCAL_ALLOWED_ADDRESSES (a private model host); requests never follow redirects
# and never use HTTP proxies. The key file (mode 600) is read when needed, so a missing key or a stopped server
# makes the assistant unavailable without affecting the rest of the platform.
AI_LOCAL_BASE_URL = env_str("AI_LOCAL_BASE_URL", "http://127.0.0.1:8100/v1")
AI_LOCAL_MODEL = env_str("AI_LOCAL_MODEL", "qwen3.5-9b")
AI_LOCAL_MODEL_LABEL = env_str("AI_LOCAL_MODEL_LABEL", "Qwen3.5-9B")
AI_LOCAL_API_KEY_FILE = env_str("AI_LOCAL_API_KEY_FILE", "")
AI_LOCAL_ALLOWED_ADDRESSES = env_list("AI_LOCAL_ALLOWED_ADDRESSES", "")
# CP3.1: the active local model's profile (assistant/providers/profiles.py) and its reasoning effort (gpt-oss only;
# empty = the profile's default, medium since CP4). Selected by the operator; never by a request.
AI_LOCAL_PROFILE = env_str("AI_LOCAL_PROFILE", "qwen3.5")
if AI_LOCAL_PROFILE not in {"qwen3.5", "gpt-oss"}:
    raise RuntimeError(f"AI_LOCAL_PROFILE must be qwen3.5 or gpt-oss, got {AI_LOCAL_PROFILE!r}")
AI_LOCAL_REASONING_EFFORT = env_str("AI_LOCAL_REASONING_EFFORT", "")
if AI_LOCAL_REASONING_EFFORT not in {"", "low", "medium", "high"}:
    raise RuntimeError("AI_LOCAL_REASONING_EFFORT must be empty, low, medium or high")
# Sampling temperature for the local model (0.7: the Qwen non-thinking reference used in CP0 and CP1).
AI_LOCAL_TEMPERATURE = env_float("AI_LOCAL_TEMPERATURE", 0.7)
if not 0.0 <= AI_LOCAL_TEMPERATURE <= 2.0:
    raise RuntimeError(f"AI_LOCAL_TEMPERATURE must be between 0 and 2, got {AI_LOCAL_TEMPERATURE}")
# Context budget (CP0, docs/ai/cp0-local-inference.md): the model context is 16 384 tokens; the input is kept at
# about 8 K (accuracy drops with long raw inputs) and at least 1.5 K tokens are reserved for each answer.
AI_CONTEXT_TOKENS = env_int("AI_CONTEXT_TOKENS", 16384)
AI_INPUT_TOKEN_BUDGET = env_int("AI_INPUT_TOKEN_BUDGET", 8000)
AI_OUTPUT_TOKENS = env_int("AI_OUTPUT_TOKENS", 1500)
if AI_INPUT_TOKEN_BUDGET + AI_OUTPUT_TOKENS > AI_CONTEXT_TOKENS:
    raise RuntimeError("AI_INPUT_TOKEN_BUDGET + AI_OUTPUT_TOKENS must fit in AI_CONTEXT_TOKENS")
AI_RUN_DEADLINE_SECONDS = env_int("AI_RUN_DEADLINE_SECONDS", 60)  # inside the 120 s proxy and gunicorn timeouts
# One model call's timeout (CP4). By profile: Qwen3.5 needs about 31 s to write the 1 500-token output cap at about
# 48 tokens/s, so it gets 35 s; gpt-oss keeps 25 s (its slowest call in CP3.1 took 11.4 s). An explicit value applies
# to every profile. Every call, repairs included, also gets no more than the time left of the run's deadline.
AI_PROVIDER_TIMEOUT_SECONDS = env_int("AI_PROVIDER_TIMEOUT_SECONDS", {"qwen3.5": 35, "gpt-oss": 25}[AI_LOCAL_PROFILE])
if not 1 <= AI_PROVIDER_TIMEOUT_SECONDS <= AI_RUN_DEADLINE_SECONDS:
    raise RuntimeError("AI_PROVIDER_TIMEOUT_SECONDS must be between 1 and AI_RUN_DEADLINE_SECONDS")
AI_MAX_CONCURRENT_RUNS = env_int("AI_MAX_CONCURRENT_RUNS", 2)  # across every server process (advisory locks)
AI_USER_DAILY_TOKENS = env_int("AI_USER_DAILY_TOKENS", 500_000)  # input + output tokens per user per 24 h
# Switching the allowance off (0) is for explicitly configured smoke/evaluation environments only: repeated
# evaluation runs as the same demo users would exhaust it. Normal deployments keep a positive limit.
AI_EVALUATION_ENVIRONMENT = env_bool("AI_EVALUATION_ENVIRONMENT", False)
if AI_USER_DAILY_TOKENS < 0 or (AI_USER_DAILY_TOKENS == 0 and not (AI_EVALUATION_ENVIRONMENT and BIM_ENV != "prod")):
    raise RuntimeError(
        "AI_USER_DAILY_TOKENS must be positive; 0 (no allowance) needs AI_EVALUATION_ENVIRONMENT=true and is "
        "refused with BIM_ENV=prod"
    )
AI_RUN_RETENTION_DAYS = env_int("AI_RUN_RETENTION_DAYS", 90)  # ai_run metadata; purged by manage.py ai_purge_runs
# Assistant proposals (CP3): a pending proposal expires after AI_PROPOSAL_MINUTES; a user may have at most
# AI_MAX_PENDING_PROPOSALS waiting per project; rejected and expired ones are deleted after
# AI_PROPOSAL_CLOSED_RETENTION_DAYS, failed ones after AI_RUN_RETENTION_DAYS; confirmed ones are kept (audit).
AI_PROPOSAL_MINUTES = env_int("AI_PROPOSAL_MINUTES", 15)
AI_MAX_PENDING_PROPOSALS = env_int("AI_MAX_PENDING_PROPOSALS", 20)
AI_PROPOSAL_CLOSED_RETENTION_DAYS = env_int("AI_PROPOSAL_CLOSED_RETENTION_DAYS", 7)
if not 1 <= AI_PROPOSAL_MINUTES <= 60 or not 1 <= AI_MAX_PENDING_PROPOSALS <= 100:
    raise RuntimeError("AI_PROPOSAL_MINUTES must be 1-60 and AI_MAX_PENDING_PROPOSALS 1-100")
# Include each run's validated tool calls in the API response. For tests and evaluation only.
AI_EVAL_TRACE = env_bool("AI_EVAL_TRACE", False)

# --- Clients behind a reverse proxy ------------------------------------------------------------
# Number of reverse proxies in front of Django that append the client address to X-Forwarded-For (and set
# X-Forwarded-Proto). 0: use the socket address and ignore forwarded headers, which clients can forge.
TRUSTED_PROXY_COUNT = env_int("TRUSTED_PROXY_COUNT", 0)

# --- Cache (rate-limit counters) ------------------------------------------------------------------
# Throttle counters must be shared by every server process, or each process counts on its own. Production
# uses PostgreSQL (`manage.py createcachetable` creates the table). This makes the limits consistent; it is
# not denial-of-service protection: every throttled request still reaches Django and the database.
if BIM_ENV == "prod":
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "bim_cache"}}

# --- REST API -------------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["projects.access.SessionAuth"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
    # Without this, DRF identifies anonymous clients by the whole X-Forwarded-For header they send.
    "NUM_PROXIES": TRUSTED_PROXY_COUNT,
    "DEFAULT_THROTTLE_RATES": {
        "auth": env_str("THROTTLE_AUTH", "20/min"),
        "upload": env_str("THROTTLE_UPLOAD", "60/hour"),
        "documents": env_str("THROTTLE_DOCUMENTS", "60/hour"),  # PDF uploads (each is parsed by the worker)
        "document_search": env_str("THROTTLE_DOCUMENT_SEARCH", "1200/hour"),  # full-text queries
        "members": env_str("THROTTLE_MEMBERS", "30/min"),  # adding members reveals whether a username exists
        "import": env_str("THROTTLE_IMPORT", "30/hour"),  # Excel import uploads (parsing costs CPU)
        "assistant": env_str("THROTTLE_ASSISTANT", "30/hour"),  # assistant questions (each can take GPU seconds)
        "assistant_targets": env_str("THROTTLE_ASSISTANT_TARGETS", "600/hour"),  # Highlight/Isolate/Focus clicks
        # Confirm/Reject/list of assistant proposals: no model involved; bounds clicking and polling
        "assistant_proposals": env_str("THROTTLE_ASSISTANT_PROPOSALS", "600/hour"),
    },
}

# --- Security ---------------------------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
if BIM_ENV == "prod":
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    if TRUSTED_PROXY_COUNT:  # only a proxy we trust may tell Django that the client used HTTPS
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # One year by default. A local deployment on "localhost" sets 0: browsers would otherwise force HTTPS on
    # every localhost port for a year (HSTS is per host name, not per port).
    SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = SECURE_HSTS_SECONDS > 0
    # Preloading is a hard-to-undo decision for each deployment's domain, so it is not on by default.
    SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", False)
    if not SECURE_HSTS_PRELOAD:
        SILENCED_SYSTEM_CHECKS = ["security.W021"]
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "http://127.0.0.1:5174,http://localhost:5174")
if BIM_ENV == "prod" and not env_list("DJANGO_CSRF_TRUSTED_ORIGINS", ""):
    raise RuntimeError(
        "BIM_ENV=prod requires DJANGO_CSRF_TRUSTED_ORIGINS: the HTTPS origin(s) the viewer is served from, "
        "e.g. https://bim.example.org"
    )

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    # runserver's per-request log; the e2e script sets WARNING to keep test output readable
    "loggers": {"django.server": {"level": env_str("DJANGO_SERVER_LOG_LEVEL", "INFO")}},
}
