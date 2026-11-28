import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from coredata.models import MAX_CAPACITY, MAX_PRICE_CENTS, Event
from django import forms
from django.utils import timezone

from catalog.services import EventEdit, InvalidEventInput

EVENT_UI_TIME_ZONE = ZoneInfo('America/Sao_Paulo')


def format_price(price_cents: int) -> str:
    reais, centavos = divmod(price_cents, 100)
    return f'{reais},{centavos:02d}'


class EventStartField(forms.DateTimeField):
    def to_python(self, value):
        with timezone.override(EVENT_UI_TIME_ZONE):
            return super().to_python(value)

    def prepare_value(self, value):
        with timezone.override(EVENT_UI_TIME_ZONE):
            return super().prepare_value(value)


class CapacityField(forms.IntegerField):
    def to_python(self, value):
        if value and not re.fullmatch(r'[0-9]+', value.strip()):
            raise forms.ValidationError(self.error_messages['invalid'], code='invalid')
        return super().to_python(value)


class PriceField(forms.DecimalField):
    def to_python(self, value):
        if isinstance(value, str):
            value = value.strip()
            if value and not re.fullmatch(r'[0-9]+(?:[.,][0-9]{1,2})?', value):
                raise forms.ValidationError(self.error_messages['invalid'], code='invalid')
            value = value.replace(',', '.')
        return super().to_python(value)


class EventEditForm(forms.Form):
    name = forms.CharField(label='Nome', max_length=Event._meta.get_field('name').max_length)
    starts_at = EventStartField(
        label='Início',
        help_text='Horário de São Paulo.',
        widget=forms.DateTimeInput(
            format='%Y-%m-%dT%H:%M:%S', attrs={'type': 'datetime-local', 'step': '1'}
        ),
    )
    venue = forms.CharField(label='Local', max_length=Event._meta.get_field('venue').max_length)
    capacity = CapacityField(label='Lotação', min_value=1, max_value=MAX_CAPACITY)
    price = PriceField(
        label='Preço',
        min_value=Decimal('0.01'),
        max_value=Decimal(MAX_PRICE_CENTS).scaleb(-2),
        max_digits=16,
        decimal_places=2,
        help_text='Em reais, use vírgula ou ponto para os centavos, sem separador de milhares.',
        widget=forms.TextInput(attrs={'inputmode': 'decimal'}),
    )

    def to_event_edit(self) -> EventEdit:
        data = self.cleaned_data
        numerator, denominator = data['price'].as_integer_ratio()
        return EventEdit(
            name=data['name'],
            venue=data['venue'],
            starts_at=data['starts_at'],
            capacity=data['capacity'],
            price_cents=numerator * 100 // denominator,
        )

    def add_input_errors(self, error: InvalidEventInput) -> None:
        for field, errors in error.error_dict.items():
            self.add_error('price' if field == 'price_cents' else field, errors)
