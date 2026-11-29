from uuid import UUID

from catalog import services as catalog
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from ledger import services as ledger

from partner import serializers
from partner.boundary import error_response, parse_purchase, partner_endpoint


def _uuid(raw: str) -> UUID | None:
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return identifier if str(identifier) == raw.lower() else None


def _method_not_allowed(method: str) -> JsonResponse:
    response = error_response(405, 'method_not_allowed')
    response['Allow'] = method
    return response


@csrf_exempt
@partner_endpoint
def list_events(request: HttpRequest) -> JsonResponse:
    if request.method != 'GET':
        return _method_not_allowed('GET')
    return JsonResponse(
        [serializers.public_event(event) for event in catalog.public_catalog()], safe=False
    )


@csrf_exempt
@partner_endpoint
def purchase(request: HttpRequest, event_id: str) -> JsonResponse:
    if request.method != 'POST':
        return _method_not_allowed('POST')
    buyer, card_number = parse_purchase(request)
    identifier = _uuid(event_id)
    if identifier is None:
        # Preserve payload precedence without passing a synthetic ID to the ledger.
        ledger.prepare_buyer(buyer)
        return error_response(404, 'event_not_available')

    ticket = ledger.reserve(identifier, buyer, card_number)
    return JsonResponse(serializers.purchase_ticket(ticket), status=202)


@csrf_exempt
@partner_endpoint
def read_ticket(request: HttpRequest, ticket_id: str) -> JsonResponse:
    if request.method != 'GET':
        return _method_not_allowed('GET')
    identifier = _uuid(ticket_id)
    if identifier is None:
        return error_response(404, 'ticket_not_found')
    ticket = ledger.read_ticket(identifier)
    if ticket is None:
        return error_response(404, 'ticket_not_found')
    return JsonResponse(serializers.read_ticket(ticket))
