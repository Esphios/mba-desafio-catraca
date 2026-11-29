from accounts.web import organizer_required
from catalog.services import EventNotFound
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.views.decorators.http import require_POST

from operations.services import NotCancellable, admit, cancel_event

MANAGEMENT_PARTIAL = 'operations/management.html'


@require_POST
@organizer_required
def admission(request, event_id, *, actor):
    try:
        outcome = admit(actor, event_id, request.POST.get('code', ''))
    except EventNotFound:
        raise Http404 from None
    messages.info(
        request, render_to_string('operations/admission_result.html', {'outcome': outcome})
    )
    return redirect('catalog:event_management', event_id=event_id)


@require_POST
@organizer_required
def cancellation(request, event_id, *, actor):
    try:
        cancel_event(actor, event_id)
    except EventNotFound:
        raise Http404 from None
    except NotCancellable:
        return HttpResponse('Somente eventos publicados podem ser cancelados.', status=409)
    return redirect('catalog:event_management', event_id=event_id)
