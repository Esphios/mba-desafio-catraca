from django.urls import path

from operations.views import admission

app_name = 'operations'
urlpatterns = [path('entrada/', admission, name='admit')]
