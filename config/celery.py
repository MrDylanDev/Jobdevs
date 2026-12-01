import os

from celery import Celery

from config.observability import init_datadog

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
init_datadog()

app = Celery('jobdevs')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
