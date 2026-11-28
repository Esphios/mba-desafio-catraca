from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from accounts.email_policy import normalize_email
from accounts.models import User


def email_input():
    return forms.TextInput(attrs={'autocomplete': 'email', 'inputmode': 'email'})


class SignupForm(forms.Form):
    name = forms.CharField(
        label='Nome', max_length=200, widget=forms.TextInput(attrs={'autocomplete': 'name'})
    )
    email = forms.CharField(label='E-mail', widget=email_input())
    password = forms.CharField(
        label='Senha',
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )

    def clean_email(self):
        try:
            return normalize_email(self.cleaned_data['email'])
        except ValidationError as exc:
            raise ValidationError('Informe um e-mail válido.') from exc

    def clean(self):
        cleaned = super().clean()
        if {'name', 'email', 'password'} <= cleaned.keys():
            try:
                validate_password(
                    cleaned['password'], User(name=cleaned['name'], email=cleaned['email'])
                )
            except ValidationError as exc:
                self.add_error('password', exc)
        return cleaned

    def register(self):
        email = self.cleaned_data['email']
        try:
            with transaction.atomic():
                User.objects.create_user(
                    email=email,
                    name=self.cleaned_data['name'],
                    password=self.cleaned_data['password'],
                    role=User.Role.PARTICIPANT,
                )
        except IntegrityError:
            if not User.objects.filter(email=email).exists():
                raise
            self.add_error('email', 'Já existe uma conta com este e-mail.')
            return False
        return True


class LoginForm(forms.Form):
    email = forms.CharField(label='E-mail', required=False, widget=email_input())
    password = forms.CharField(
        label='Senha',
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )

    def __init__(self, request, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.user = None

    def clean(self):
        cleaned = super().clean()
        self.user = authenticate(
            self.request, email=cleaned.get('email'), password=cleaned.get('password')
        )
        if self.user is None:
            raise ValidationError('E-mail ou senha inválidos.')
        return cleaned
