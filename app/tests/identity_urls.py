from accounts.access import owner_predicate
from accounts.web import organizer_required, participant_required
from config.urls import urlpatterns as product_urls
from coredata.models import Event
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import path
from django.views.decorators.http import require_http_methods


@organizer_required
@require_http_methods(['GET', 'POST'])
def event_fixture(request, event_id, *, actor):
    event = Event.objects.filter(id=event_id).first()
    if event is None or not owner_predicate(actor, event.owner_id):
        raise Http404
    if request.method == 'POST':
        event.name = request.POST['name']
        event.save(update_fields=['name'])
    return HttpResponse(event.name, content_type='text/plain')


@participant_required
@require_http_methods(['GET', 'POST'])
def participant_fixture(request, *, actor):
    return JsonResponse({'id': str(actor.id), 'role': actor.role, 'email': actor.email})


urlpatterns = [
    *product_urls,
    path('fixture/gestao/<uuid:event_id>/', event_fixture),
    path('fixture/participante/', participant_fixture),
]
