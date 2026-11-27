"""The WSGI application. The apps and settings are imported from webapp/, so a server needs it on
its Python path, for example: gunicorn --pythonpath webapp osaid_review.wsgi"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "osaid_review.settings")
application = get_wsgi_application()
