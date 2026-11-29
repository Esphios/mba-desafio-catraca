import json
import re
from functools import wraps
from hmac import compare_digest

from django.conf import settings
from django.http import HttpRequest, JsonResponse
from ledger.services import LedgerError, LedgerErrorCode, PartnerBuyer

MAX_BODY_BYTES = 16_384
LEDGER_ERROR_STATUS = {
    LedgerErrorCode.INVALID_REQUEST: 422,
    LedgerErrorCode.EVENT_NOT_AVAILABLE: 404,
    LedgerErrorCode.SOLD_OUT: 409,
}


class InvalidRequest(Exception):
    pass


def error_response(status: int, error: str) -> JsonResponse:
    return JsonResponse({'error': error}, status=status)


def partner_endpoint(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        # Gunicorn removes every occurrence of a duplicated key before WSGI.
        supplied_key = request.headers.get('X-Api-Key')
        if not supplied_key or not compare_digest(
            supplied_key.encode('utf-8'), settings.CAT_PARTNER_KEY.encode('utf-8')
        ):
            return error_response(401, 'unauthorized')

        try:
            return view(request, *args, **kwargs)
        except InvalidRequest:
            return error_response(422, 'invalid_request')
        except LedgerError as exc:
            return error_response(LEDGER_ERROR_STATUS[exc.code], exc.code.value)
        except Exception:  # noqa: BLE001
            # Exceptions can contain untrusted or sensitive input.
            return error_response(500, 'internal_error')

    return guarded


def _reject_non_json_number(_token):
    raise InvalidRequest


def parse_purchase(request: HttpRequest) -> tuple[PartnerBuyer, str]:
    if request.content_type != 'application/json':
        raise InvalidRequest

    stream = request
    if request.META.get('wsgi.input_terminated') and not request.META.get('CONTENT_LENGTH'):
        # Django's WSGI stream treats an absent Content-Length as zero.
        stream = request.META['wsgi.input']
    try:
        raw = stream.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            raise InvalidRequest
        # Neither contract field accepts numbers, so integers need only keep their type.
        payload = json.loads(
            raw.decode('utf-8'), parse_int=lambda _: 0, parse_constant=_reject_non_json_number
        )
    except (OSError, ValueError, RecursionError):
        raise InvalidRequest from None

    if not isinstance(payload, dict):
        raise InvalidRequest
    email = payload.get('buyerEmail')
    card_number = payload.get('cardNumber')
    if not isinstance(email, str) or not isinstance(card_number, str):
        raise InvalidRequest
    if not re.fullmatch(r'[0-9]{16}', card_number):
        raise InvalidRequest
    return PartnerBuyer(email), card_number
