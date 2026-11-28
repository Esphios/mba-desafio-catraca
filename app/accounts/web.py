from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden
from django.views.decorators.cache import never_cache

from accounts.access import Unauthenticated, WrongRole, require_organizer, require_participant


def _web_guard(require_role):
    def decorate(view):
        @wraps(view)
        @never_cache
        def guarded(request, *args, **kwargs):
            try:
                actor = require_role(request.user)
            except Unauthenticated:
                if request.method == 'GET':
                    return redirect_to_login(request.get_full_path())
                return HttpResponseForbidden()
            except WrongRole:
                return HttpResponseForbidden()
            return view(request, *args, actor=actor, **kwargs)

        return guarded

    return decorate


participant_required = _web_guard(require_participant)
organizer_required = _web_guard(require_organizer)
