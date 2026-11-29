from django.urls import path

from participant import views

app_name = 'participant'

urlpatterns = [
    path('', views.event_catalog, name='catalog'),
    path('eventos/<uuid:event_id>/', views.event_detail, name='event_detail'),
    path('eventos/<uuid:event_id>/comprar/', views.purchase, name='purchase'),
    path('meus-ingressos/', views.tickets, name='tickets'),
]
