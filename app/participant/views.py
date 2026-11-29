from catalog.forms import EVENT_UI_TIME_ZONE, format_price
from catalog.services import public_catalog, public_detail
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET


@require_GET
def event_catalog(request):
    events = [(event, format_price(event.price_cents)) for event in public_catalog()]
    with timezone.override(EVENT_UI_TIME_ZONE):
        return render(request, 'participant/event_catalog.html', {'events': events})


@require_GET
def event_detail(request, event_id):
    event = public_detail(event_id)
    if event is None:
        raise Http404
    with timezone.override(EVENT_UI_TIME_ZONE):
        return render(
            request,
            'participant/event_detail.html',
            {'event': event, 'price': format_price(event.price_cents)},
        )
