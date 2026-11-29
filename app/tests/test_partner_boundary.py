import json
from datetime import UTC, datetime
from io import BytesIO
from uuid import UUID

from catalog.services import PublicEvent
from coredata.models import Ticket
from django.core.handlers.wsgi import WSGIRequest
from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from ledger.services import LedgerError, LedgerErrorCode, PartnerBuyer, TicketView
from partner import boundary, serializers


class MeasuredStream(BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


@override_settings(CAT_PARTNER_KEY='fixture,with-comma')
class PartnerBoundaryTests(SimpleTestCase):
    def endpoint(self, request):
        @boundary.partner_endpoint
        def purchase_probe(request):
            buyer, card_number = boundary.parse_purchase(request)
            self.assertEqual(buyer, PartnerBuyer(' Buyer@Example.test '))
            self.assertEqual(card_number, '4000000000000001')
            return JsonResponse({'ok': True})

        return purchase_probe(request)

    def request(self, payload, *, key='fixture,with-comma', content_type='application/json'):
        stream = MeasuredStream(payload)
        environ = RequestFactory()._base_environ(
            REQUEST_METHOD='POST',
            CONTENT_TYPE=content_type,
            CONTENT_LENGTH=str(len(payload)),
            **{'wsgi.input': stream},
        )
        if key is not None:
            environ['HTTP_X_API_KEY'] = key
        request = WSGIRequest(environ)
        return request, stream

    def assert_error(self, response, status, error):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(json.loads(response.content), {'error': error})

    def test_a34_missing_and_invalid_key_leave_body_unread(self):
        for key in (None, '', 'wrong', 'fixture,with-comma,fixture,with-comma'):
            with self.subTest(key_present=key is not None):
                request, stream = self.request(b'{truncated', key=key)
                self.assert_error(self.endpoint(request), 401, 'unauthorized')
                self.assertEqual(stream.read_sizes, [])

    def test_a34_cap_is_inclusive_and_only_cap_plus_one_is_read(self):
        valid = b'{"buyerEmail":" Buyer@Example.test ","cardNumber":"4000000000000001","role":"organizer"}'
        for size, expected in ((16384, 200), (16385, 422), (20000, 422)):
            with self.subTest(size=size):
                payload = valid.ljust(size, b' ')
                request, stream = self.request(
                    payload, content_type='application/json; charset=utf-8'
                )
                response = self.endpoint(request)
                self.assertEqual(response.status_code, expected)
                if expected == 422:
                    self.assert_error(response, 422, 'invalid_request')
                self.assertEqual(stream.read_sizes, [min(size, 16385)])
                self.assertEqual(stream.tell(), min(size, 16385))

    def test_a34_cap_applies_to_terminated_wsgi_body_without_content_length(self):
        valid = b'{"buyerEmail":" Buyer@Example.test ","cardNumber":"4000000000000001"}'
        for size, expected in ((16384, 200), (16385, 422)):
            with self.subTest(size=size):
                stream = MeasuredStream(valid.ljust(size, b' '))
                request = WSGIRequest(
                    RequestFactory()._base_environ(
                        REQUEST_METHOD='POST',
                        CONTENT_TYPE='application/json',
                        HTTP_X_API_KEY='fixture,with-comma',
                        HTTP_TRANSFER_ENCODING='chunked',
                        **{'wsgi.input': stream, 'wsgi.input_terminated': True},
                    )
                )
                self.assertEqual(self.endpoint(request).status_code, expected)
                self.assertEqual(stream.read_sizes, [16385])
                self.assertEqual(stream.tell(), size)

    def test_a34_ignores_extra_json_numbers_even_when_they_do_not_fit_python_int(self):
        payload = (
            b'{"buyerEmail":" Buyer@Example.test ","cardNumber":"4000000000000001","extra":'
            + b'9' * 5000
            + b'}'
        )
        request, _ = self.request(payload)
        self.assertEqual(self.endpoint(request).status_code, 200)

    def test_a34_invalid_utf8_json_shape_types_card_and_content_type(self):
        for payload, content_type in (
            (b'{', 'application/json'),
            (b'{"bad":"\xff"}', 'application/json'),
            (b'null', 'application/json'),
            (b'[]', 'application/json'),
            (b'{"cardNumber":"4000000000000001"}', 'application/json'),
            (b'{"buyerEmail":1,"cardNumber":"4000000000000001"}', 'application/json'),
            (b'{"buyerEmail":"a","cardNumber":4000000000000001}', 'application/json'),
            (
                b'{"buyerEmail":"a","cardNumber":"400000000000000\\u0661"}',
                'application/json',
            ),
            (
                b'{"buyerEmail":"a","cardNumber":"4000000000000001","extra":NaN}',
                'application/json',
            ),
            (b'{"buyerEmail":"a","cardNumber":"4000000000000001"}', 'text/plain'),
        ):
            with self.subTest(content_type=content_type, size=len(payload)):
                request, _ = self.request(payload, content_type=content_type)
                self.assert_error(self.endpoint(request), 422, 'invalid_request')

    def test_expected_ledger_errors_and_unexpected_failures_are_exact_json(self):
        for exc, status, error in (
            (LedgerError(LedgerErrorCode.INVALID_REQUEST), 422, 'invalid_request'),
            (
                LedgerError(LedgerErrorCode.EVENT_NOT_AVAILABLE),
                404,
                'event_not_available',
            ),
            (LedgerError(LedgerErrorCode.SOLD_OUT), 409, 'sold_out'),
            (RuntimeError('private detail'), 500, 'internal_error'),
        ):
            with self.subTest(status=status):

                @boundary.partner_endpoint
                def failing_view(request, failure=exc):
                    raise failure

                request, _ = self.request(b'')
                self.assert_error(failing_view(request), status, error)

    def test_a21_a22_a23_serialization_projects_only_contract_fields(self):
        event_id = UUID('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
        ticket_id = UUID('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb')
        event = PublicEvent(
            str(event_id), 'Show', 'Venue', datetime(2027, 1, 2, tzinfo=UTC), 1000, 0
        )
        confirmed = TicketView(
            ticket_id,
            event_id,
            'Show',
            'ABCDEFGHIJ01',
            Ticket.Status.CONFIRMED,
            True,
            1000,
        )
        pending = TicketView(
            ticket_id,
            event_id,
            'Show',
            'ABCDEFGHIJ01',
            Ticket.Status.PENDING,
            False,
            1000,
        )

        self.assertEqual(
            serializers.public_event(event),
            {
                'id': str(event_id),
                'name': 'Show',
                'startsAt': '2027-01-02T00:00:00+00:00',
                'priceCents': 1000,
                'availableSeats': 0,
            },
        )
        self.assertEqual(
            serializers.purchase_ticket(pending),
            {'ticketId': str(ticket_id), 'code': 'ABCDEFGHIJ01', 'status': 'pending'},
        )
        self.assertEqual(
            serializers.read_ticket(confirmed),
            {
                'ticketId': str(ticket_id),
                'eventId': str(event_id),
                'code': 'ABCDEFGHIJ01',
                'status': 'confirmed',
                'checkedIn': True,
            },
        )
