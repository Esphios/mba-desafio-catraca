from contextlib import contextmanager
from types import ModuleType
from uuid import uuid4

from catalog.urls import build_catalog_patterns
from coredata.models import Ticket
from django.test import override_settings
from django.urls import include, path


@contextmanager
def operation_hooks():
    with override_settings(
        MANAGEMENT_PARTIAL='operations.views.MANAGEMENT_PARTIAL',
        MANAGEMENT_OPERATIONS_URLCONF='operations.urls',
    ):
        routes = ModuleType('operations_test_routes')
        routes.urlpatterns = [
            path('conta/', include('accounts.urls')),
            path('', include((build_catalog_patterns(), 'catalog'))),
        ]
        with override_settings(ROOT_URLCONF=routes):
            yield


def make_ticket(event, status, **changes):
    fields = {
        'event': event,
        'status': status,
        'code': uuid4().hex[:12].upper(),
        'channel': Ticket.Channel.PARTNER,
        'buyer_email': 'buyer@example.test',
        'price_cents': event.price_cents,
    }
    return Ticket.objects.create(**(fields | changes))
