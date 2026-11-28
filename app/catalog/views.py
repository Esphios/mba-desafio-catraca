from accounts.web import organizer_required
from config.management_provider import management_partial, management_snapshot
from coredata.models import Event
from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from catalog.forms import EVENT_UI_TIME_ZONE, EventEditForm, format_price
from catalog.management import list_owned_events
from catalog.services import (
    CapacityBelowOccupied,
    EventClosed,
    EventNotFound,
    InvalidEventInput,
    create_event,
    edit_event,
    publish_event,
)


@require_GET
@organizer_required
def event_list(request, *, actor):
    return render(request, 'catalog/event_list.html', {'events': list_owned_events(actor)})


@require_http_methods(['GET', 'POST'])
@organizer_required
def event_create(request, *, actor):
    form = EventEditForm(request.POST if request.method == 'POST' else None, label_suffix='')
    if request.method == 'POST' and form.is_valid():
        try:
            event = create_event(actor, form.to_event_edit())
        except InvalidEventInput as error:
            form.add_input_errors(error)
        else:
            messages.success(request, 'Evento criado como rascunho.')
            return redirect('catalog:event_management', event_id=event.pk)

    return render(
        request,
        'catalog/event_create.html',
        {'form': form},
        status=422 if form.is_bound else 200,
    )


def _render_management(request, actor, event_id, *, form=None, status=200):
    try:
        event = management_snapshot(actor, event_id)
    except EventNotFound:
        raise Http404 from None

    price = format_price(event.price_cents)
    if event.controls.can_edit and form is None:
        form = EventEditForm(
            initial={
                'name': event.name,
                'venue': event.venue,
                'starts_at': event.starts_at,
                'capacity': event.capacity,
                'price': price,
            },
            label_suffix='',
        )
    if event.status == Event.Status.CANCELLED and request.method == 'POST':
        status = 409

    with timezone.override(EVENT_UI_TIME_ZONE):
        return render(
            request,
            'catalog/event_management.html',
            {
                'event': event,
                'form': form,
                'price': price,
                'operations_partial': management_partial(),
            },
            status=status,
        )


@require_GET
@organizer_required
def event_management(request, event_id, *, actor):
    return _render_management(request, actor, event_id)


@require_POST
@organizer_required
def event_edit(request, event_id, *, actor):
    form = EventEditForm(request.POST, label_suffix='')
    if form.is_valid():
        try:
            edit_event(actor, event_id, form.to_event_edit())
        except EventNotFound:
            raise Http404 from None
        except EventClosed:
            return _render_management(request, actor, event_id, status=409)
        except CapacityBelowOccupied:
            form.add_error('capacity', 'A lotação não pode ser inferior à ocupação atual.')
        except InvalidEventInput as error:
            form.add_input_errors(error)
        else:
            messages.success(request, 'Evento atualizado.')
            return redirect('catalog:event_management', event_id=event_id)

    return _render_management(request, actor, event_id, form=form, status=422)


@require_POST
@organizer_required
def event_publish(request, event_id, *, actor):
    try:
        publish_event(actor, event_id)
    except EventNotFound:
        raise Http404 from None
    except EventClosed:
        return _render_management(request, actor, event_id, status=409)

    messages.success(request, 'Evento publicado.')
    return redirect('catalog:event_management', event_id=event_id)
