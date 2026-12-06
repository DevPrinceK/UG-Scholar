import os

from celery import Celery


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ug_scholar.settings")

app = Celery("ug_scholar")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
