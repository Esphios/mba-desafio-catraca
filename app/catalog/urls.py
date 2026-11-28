from config.management_provider import management_operations_patterns
from django.urls import include, path

from catalog.views import event_create, event_edit, event_list, event_management, event_publish

app_name = 'catalog'


def build_catalog_patterns():
    management_patterns = [
        path('', event_list, name='event_list'),
        path('novo/', event_create, name='event_create'),
        path('<uuid:event_id>/', event_management, name='event_management'),
        path('<uuid:event_id>/editar/', event_edit, name='event_edit'),
        path('<uuid:event_id>/publicar/', event_publish, name='event_publish'),
        path('<uuid:event_id>/', include(management_operations_patterns())),
    ]
    return [path('gestao/eventos/', include(management_patterns))]


urlpatterns = build_catalog_patterns()
