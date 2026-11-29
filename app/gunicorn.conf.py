def pre_request(_worker, request):
    # Gunicorn calls this before converting repeated headers into one WSGI value.
    key_header = 'X-API-KEY'
    if sum(name.upper() == key_header for name, _ in request.headers) > 1:
        request.headers = [
            (name, value) for name, value in request.headers if name.upper() != key_header
        ]
