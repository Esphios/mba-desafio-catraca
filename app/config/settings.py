import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parents[1]
SECRET_KEY = os.environ.get('CAT_SECRET', 'local-development-secret')
CAT_PROFILE = os.environ.get('CAT_PROFILE', 'demo')
CAT_GATEWAY_SCALE = os.environ.get('CAT_GATEWAY_SCALE', '1')
CAT_PARTNER_KEY = os.environ.get('CAT_PARTNER_KEY', 'local-passgate-26')
CAT_WORKER_ID = os.environ.get('CAT_WORKER_ID', 'worker-1')
if CAT_PROFILE == 'demo' and CAT_GATEWAY_SCALE != '1':
    raise ImproperlyConfigured('CAT_PROFILE=demo requires CAT_GATEWAY_SCALE=1.')
DEBUG = False
ALLOWED_HOSTS = ['localhost', '127.0.0.1', 'testserver']
ROOT_URLCONF = 'config.urls'
MANAGEMENT_PROVIDER = 'operations.management.management_snapshot'
MANAGEMENT_PARTIAL = 'operations.views.MANAGEMENT_PARTIAL'
MANAGEMENT_OPERATIONS_URLCONF = 'operations.urls'
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'accounts',
    'coredata',
    'catraca_platform',
    'catalog',
]
INSTALLED_APPS += [
    package
    for package in ('participant', 'partner', 'operations')
    if (BASE_DIR / package / '__init__.py').is_file()
]
MIDDLEWARE = [
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
]
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]
AUTHENTICATION_BACKENDS = ['accounts.backends.EmailBackend']
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
SESSION_ENGINE = 'django.contrib.sessions.backends.db'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = '/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
AUTH_USER_MODEL = 'accounts.User'
USE_TZ = True
TEST_RUNNER = 'config.test_runner.NonEmptyRunner'
TIME_ZONE = 'UTC'
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'catraca',
        'HOST': os.environ.get('CAT_DB_HOST', 'db'),
        'USER': os.environ.get('CAT_DB_USER', 'catraca_runtime'),
        'PASSWORD': os.environ.get('CAT_DB_PASSWORD', ''),
        'PORT': os.environ.get('CAT_DB_PORT', '5432'),
        'CONN_MAX_AGE': 0,
    }
}
