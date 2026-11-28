from accounts.web import organizer_required
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from catalog.forms import EventEditForm
from catalog.services import InvalidEventInput, create_event


@require_http_methods(['GET', 'POST'])
@organizer_required
def event_create(request, *, actor):
    form = EventEditForm(request.POST if request.method == 'POST' else None, label_suffix='')
    if request.method == 'POST' and form.is_valid():
        try:
            create_event(actor, form.to_event_edit())
        except InvalidEventInput as error:
            form.add_input_errors(error)
        else:
            messages.success(request, 'Evento criado como rascunho.')
            return redirect('catalog:event_create')

    return render(
        request,
        'catalog/event_create.html',
        {'form': form},
        status=422 if form.is_bound else 200,
    )
