from django.urls import path

from catalog.views import event_create

app_name = 'catalog'

urlpatterns = [
    path('gestao/eventos/novo/', event_create, name='event_create'),
]
