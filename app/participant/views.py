from accounts.web import participant_required
from catalog.forms import EVENT_UI_TIME_ZONE, format_price
from catalog.services import public_catalog, public_detail
from coredata.models import Ticket
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST
from ledger.services import (
    LedgerError,
    LedgerErrorCode,
    WebBuyer,
    list_participant_tickets,
    reserve,
)

_TICKET_LABELS = {
    Ticket.Status.PENDING: 'pendente',
    Ticket.Status.CONFIRMED: 'confirmado',
    Ticket.Status.DECLINED: 'recusado',
    Ticket.Status.CANCELLED: 'cancelado',
    Ticket.Status.REFUNDED: 'estornado',
}


@require_GET
@never_cache
def event_catalog(request):
    events = [(event, format_price(event.price_cents)) for event in public_catalog()]
    with timezone.override(EVENT_UI_TIME_ZONE):
        return render(request, 'participant/event_catalog.html', {'events': events})


def _render_detail(request, event, *, status=200):
    with timezone.override(EVENT_UI_TIME_ZONE):
        return render(
            request,
            'participant/event_detail.html',
            {
                'event': event,
                'price': format_price(event.price_cents) if event is not None else None,
                'sold_out': status == 409,
                'invalid_card': status == 422,
            },
            status=status,
        )


@require_GET
@never_cache
def event_detail(request, event_id):
    event = public_detail(event_id)
    if event is None:
        raise Http404
    return _render_detail(request, event)


@sensitive_post_parameters()
@require_POST
@participant_required
def purchase(request, event_id, *, actor):
    buyer = WebBuyer(actor.id, actor.email)
    try:
        reserve(event_id, buyer, request.POST.get('card_number', ''))
    except LedgerError as error:
        if error.code == LedgerErrorCode.EVENT_NOT_AVAILABLE:
            raise Http404 from None
        if error.code == LedgerErrorCode.INVALID_REQUEST:
            return _render_detail(request, public_detail(event_id), status=422)
        if error.code == LedgerErrorCode.SOLD_OUT:
            return _render_detail(request, public_detail(event_id), status=409)
        raise

    messages.success(request, 'Compra registrada.')
    return redirect('participant:tickets')


@require_GET
@participant_required
def tickets(request, *, actor):
    rows = [(ticket, _TICKET_LABELS[ticket.status]) for ticket in list_participant_tickets(actor)]
    return render(request, 'participant/tickets.html', {'tickets': rows})
