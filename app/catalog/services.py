from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import UUID

from accounts.access import Actor, Unauthenticated, WrongRole, owner_predicate
from accounts.models import User
from catraca_platform import clock
from coredata.models import MAX_CAPACITY, MAX_PRICE_CENTS, Event, Ticket
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils.timezone import is_aware


@dataclass(frozen=True, slots=True)
class EventEdit:
    name: str
    venue: str
    starts_at: datetime
    capacity: int
    price_cents: int


@dataclass(frozen=True, slots=True)
class PublicEvent:
    id: str
    name: str
    venue: str
    starts_at: datetime
    price_cents: int
    available_seats: int


class EventNotFound(Exception):
    pass


class EventClosed(Exception):
    pass


class CapacityBelowOccupied(Exception):
    pass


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


@contextmanager
def event_guard(event_id: UUID, actor: Actor | None = None) -> Iterator[Event]:
    """Hold the event row lock through the caller's aggregate writes."""
    events = Event.objects.select_for_update(of=('self',))
    if actor is not None:
        if actor.role != User.Role.ORGANIZER:
            raise WrongRole
        events = events.filter(owner_id=actor.id)

    with transaction.atomic():
        try:
            event = events.get(pk=event_id)
        except Event.DoesNotExist:
            raise EventNotFound from None
        if actor is not None and not owner_predicate(actor, event.owner_id):
            raise EventNotFound
        yield event


def _occupying_tickets(event_id):
    return Ticket.objects.filter(
        event_id=event_id, status__in=(Ticket.Status.PENDING, Ticket.Status.CONFIRMED)
    )


def occupied_count(event_id: UUID) -> int:
    """Count occupied seats in a new statement after acquisition of the write lock."""
    return _occupying_tickets(event_id).count()


def edit_event(actor: Actor, event_id: UUID, data: EventEdit) -> Event:
    if actor is None:
        raise Unauthenticated
    with event_guard(event_id, actor) as event:
        if event.status == Event.Status.CANCELLED:
            raise EventClosed
        validated = _validate_edit(data)
        if validated.capacity < occupied_count(event.pk):
            raise CapacityBelowOccupied
        fields = asdict(validated)
        for field, value in fields.items():
            setattr(event, field, value)
        event.save(update_fields=fields)
    return event


def publish_event(actor: Actor, event_id: UUID) -> Event:
    if actor is None:
        raise Unauthenticated
    with event_guard(event_id, actor) as event:
        if event.status == Event.Status.CANCELLED:
            raise EventClosed
        if event.status == Event.Status.DRAFT:
            event.status = Event.Status.PUBLISHED
            event.published_at = clock.clock_now()
            event.save(update_fields=['status', 'published_at'])
    return event


def _public_events():
    occupied = (
        _occupying_tickets(OuterRef('pk'))
        .values('event_id')
        .annotate(total=Count('*'))
        .values('total')
    )
    return (
        Event.objects.filter(status=Event.Status.PUBLISHED)
        .annotate(available_seats=F('capacity') - Coalesce(Subquery(occupied), 0))
        .values('id', 'name', 'venue', 'starts_at', 'price_cents', 'available_seats')
        .order_by('starts_at', 'id')
    )


def _public_event(row) -> PublicEvent:
    return PublicEvent(**(row | {'id': str(row['id'])}))


def public_catalog() -> list[PublicEvent]:
    return [_public_event(row) for row in _public_events()]


def public_detail(event_id: UUID) -> PublicEvent | None:
    row = _public_events().filter(pk=event_id).first()
    return _public_event(row) if row is not None else None
