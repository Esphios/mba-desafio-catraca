from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import ValidationError

from accounts.email_policy import normalize_email
from accounts.models import User


class EmailBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if password is None:
            return None
        try:
            email = normalize_email(username if username is not None else kwargs.get('email'))
        except ValidationError:
            # Match the password hash work Django does for an unknown valid address.
            User().set_password(password)
            return None
        return super().authenticate(request, username=email, password=password)
