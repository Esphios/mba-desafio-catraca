#!/usr/bin/env python3
"""TEST-A34 for the loopback Gunicorn runtime with isolated synthetic fixtures."""

import argparse
import json
import os
import re
from collections.abc import Iterable
from contextlib import closing
from http.client import HTTPConnection
from uuid import UUID, uuid4

API = '/api/partner/events'
CAP = 16_384
VALID = {'buyerEmail': ' Buyer@Example.test ', 'cardNumber': '4000000000000001'}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def encode(payload):
    return json.dumps(payload, separators=(',', ':')).encode('utf-8')


def exact_size(payload, size):
    padding = size - len(encode(payload | {'extra': ''}))
    require(padding >= 0, 'Payload cannot fit requested test size')
    result = encode(payload | {'extra': 'a' * padding})
    require(len(result) == size, 'Incorrect test payload size')
    return result


def response(client, label, status, error=None):
    reply = client.getresponse()
    require(reply.status == status, f'{label}: expected HTTP {status}, got {reply.status}')
    require(reply.getheader('Content-Type') == 'application/json', f'{label}: expected JSON')
    require(reply.getheader('Location') is None, f'{label}: unexpected redirect')
    body = json.loads(reply.read())
    if error is not None:
        require(body == {'error': error}, f'{label}: unexpected error payload')
    return body


def headers_then_response(port, path, field_lines, label):
    with closing(HTTPConnection('127.0.0.1', port, timeout=5)) as client:
        client.putrequest('POST', path)
        client.putheader('Content-Type', 'multipart/form-data; boundary=fixture')
        client.putheader('Content-Length', str(CAP + 1))
        client.putheader('Connection', 'close')
        for name, value in field_lines:
            client.putheader(name, value)
        client.endheaders()
        response(client, label, 401, 'unauthorized')
    print(f'A34 {label}: key_fields={len(field_lines)} body_sent=0 HTTP 401')


def send_body(port, key, path, label, body, status, error=None, *, content_type='application/json'):
    headers = {'X-Api-Key': key, 'Content-Type': content_type, 'Connection': 'close'}
    chunked = not isinstance(body, bytes)
    if chunked:
        headers['Transfer-Encoding'] = 'chunked'
    with closing(HTTPConnection('127.0.0.1', port, timeout=5)) as client:
        client.request('POST', path, body=body, headers=headers, encode_chunked=chunked)
        return response(client, label, status, error)


def chunks(body: bytes) -> Iterable[bytes]:
    for start in range(0, len(body), 1024):
        yield body[start : start + 1024]


def oversized_prefix(port, path, key, prefix):
    with closing(HTTPConnection('127.0.0.1', port, timeout=5)) as client:
        client.putrequest('POST', path)
        client.putheader('Content-Type', 'application/json')
        client.putheader('Content-Length', str(3 * CAP))
        client.putheader('X-Api-Key', key)
        client.putheader('Connection', 'close')
        client.endheaders(prefix)
        response(client, 'oversized prefix', 422, 'invalid_request')
    print(f'A34 oversized prefix: body_sent={len(prefix)} body_declared={3 * CAP} HTTP 422')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--available', type=UUID, required=True, help='fresh published event')
    parser.add_argument('--sold-out', type=UUID, required=True, help='published, exhausted event')
    args = parser.parse_args()
    key = os.environ.get('CAT_PARTNER_KEY', '')
    left, separator, right = key.partition(',')
    require(bool(left and separator and right), 'Configure a synthetic key containing a comma')
    require(args.available != args.sold_out, 'Provide distinct fixture events')

    available = f'{API}/{args.available}/purchases'
    sold_out = f'{API}/{args.sold_out}/purchases'
    missing = f'{API}/{uuid4()}/purchases'
    auth_cases = (
        ('missing', ()),
        ('invalid', (('X-Api-Key', key + '-wrong'),)),
        ('duplicate identical', (('X-Api-Key', key), ('X-Api-Key', key))),
        ('duplicate mixed case', (('X-Api-Key', key), ('x-api-KEY', key + '-wrong'))),
        ('duplicate coalesces to valid key', (('X-Api-Key', left), ('x-api-KEY', right))),
    )
    for label, field_lines in auth_cases:
        headers_then_response(args.port, missing, field_lines, label)

    boundary = exact_size(VALID | {'role': 'organizer'}, CAP)
    oversized = exact_size(VALID, CAP + 1)
    for path, label, status, error in (
        (missing, 'missing event', 404, 'event_not_available'),
        (sold_out, 'sold-out event', 409, 'sold_out'),
    ):
        for transfer, frame in (('content-length', lambda data: data), ('chunked', chunks)):
            send_body(args.port, key, path, label, frame(boundary), status, error)
            send_body(args.port, key, path, label, frame(oversized), 422, 'invalid_request')
            print(f'A34 {label}, {transfer}: {CAP} bytes HTTP {status}, {CAP + 1} bytes HTTP 422')
    oversized_prefix(args.port, missing, key, oversized)

    invalid = (
        ('truncated JSON', b'{', 'application/json'),
        ('null', b'null', 'application/json'),
        ('array', b'[]', 'application/json'),
        ('invalid UTF-8', b'{"extra":"\xff"}', 'application/json'),
        ('missing email', encode({'cardNumber': VALID['cardNumber']}), 'application/json'),
        ('invalid email', encode(VALID | {'buyerEmail': 'invalid-email'}), 'application/json'),
        (
            'canonical email too long',
            encode(VALID | {'buyerEmail': '\u00df' * 125 + '@x.test'}),
            'application/json',
        ),
        (
            'non-ASCII card',
            encode(VALID | {'cardNumber': VALID['cardNumber'][:-1] + '\u0661'}),
            'application/json',
        ),
        (
            'numeric card',
            encode(VALID | {'cardNumber': int(VALID['cardNumber'])}),
            'application/json',
        ),
        ('wrong content type', encode(VALID), 'text/plain'),
    )
    for label, body, media_type in invalid:
        for path in (missing, sold_out):
            send_body(
                args.port, key, path, label, body, 422, 'invalid_request', content_type=media_type
            )
        print(f'A34 {label}: HTTP 422 for missing and sold-out events')

    purchase = send_body(
        args.port,
        key,
        available,
        'available event',
        boundary,
        202,
        content_type='application/json; charset=utf-8',
    )
    require(set(purchase) == {'ticketId', 'code', 'status'}, 'Unexpected purchase fields')
    require(purchase['status'] == 'pending', 'Expected pending snapshot')
    require(str(UUID(purchase['ticketId'])) == purchase['ticketId'], 'Expected canonical UUID')
    require(re.fullmatch(r'[A-Z0-9]{12}', purchase['code']), 'Unexpected ticket code format')
    print(f'A34 single key and extra fields: {CAP} bytes HTTP 202')


if __name__ == '__main__':
    main()
