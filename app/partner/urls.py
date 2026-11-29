from django.urls import path

from partner import views

app_name = 'partner'

urlpatterns = [
    path('events', views.list_events, name='events'),
    path('events/<str:event_id>/purchases', views.purchase, name='purchase'),
    path('tickets/<str:ticket_id>', views.read_ticket, name='ticket'),
]
