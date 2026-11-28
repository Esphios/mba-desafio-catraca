from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from accounts.access import Actor, WrongRole
from accounts.models import User
from catraca_platform import clock
from coredata.models import MAX_CAPACITY, MAX_PRICE_CENTS, Event
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.timezone import is_aware


@dataclass(frozen=True, slots=True)
class EventEdit:
    name: str
    venue: str
    starts_at: datetime
    capacity: int
    price_cents: int


class InvalidEventInput(ValidationError):
    """One or more editable event fields violate the input contract."""


def _text_error(value: str, field: str) -> str | None:
    max_length = Event._meta.get_field(field).max_length
    if not value:
        return 'Este campo é obrigatório.'
    if '\x00' in value or len(value) > max_length:
        return f'Informe um texto válido com até {max_length} caracteres.'
    return None


def _future_utc(value: datetime, now: datetime) -> datetime | None:
    if not isinstance(value, datetime) or not is_aware(value):
        return None
    try:
        utc_value = value.astimezone(UTC)
    except OverflowError:
        return None
    return utc_value if utc_value > now else None


def _validate_edit(data: EventEdit) -> EventEdit:
    errors = {}
    name = data.name.strip() if isinstance(data.name, str) else ''
    venue = data.venue.strip() if isinstance(data.venue, str) else ''
    for field, value in (('name', name), ('venue', venue)):
        if error := _text_error(value, field):
            errors[field] = error

    starts_at = _future_utc(data.starts_at, clock.clock_now())
    if starts_at is None:
        errors['starts_at'] = 'Informe um início válido e no futuro.'
    if type(data.capacity) is not int or not 1 <= data.capacity <= MAX_CAPACITY:
        errors['capacity'] = f'Informe uma lotação inteira de 1 a {MAX_CAPACITY}.'
    if type(data.price_cents) is not int or not 1 <= data.price_cents <= MAX_PRICE_CENTS:
        errors['price_cents'] = f'Informe um preço de 1 a {MAX_PRICE_CENTS} centavos.'

    if errors:
        raise InvalidEventInput(errors)
    return EventEdit(name, venue, starts_at, data.capacity, data.price_cents)


@transaction.atomic
def create_event(actor: Actor, data: EventEdit) -> Event:
    if actor.role != User.Role.ORGANIZER:
        raise WrongRole

    validated = _validate_edit(data)
    return Event.objects.create(owner_id=actor.id, **asdict(validated))
