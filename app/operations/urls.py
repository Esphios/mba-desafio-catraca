from django.urls import path

from operations.views import admission, cancellation

app_name = 'operations'
urlpatterns = [
    path('entrada/', admission, name='admit'),
    path('cancelar/', cancellation, name='cancel'),
]
