import re
from enum import StrEnum
from uuid import UUID

from accounts.access import Actor, Unauthenticated
from catalog.services import event_guard
from catraca_platform.clock import clock_now
from coredata.models import Event, Ticket
from django.db import transaction
from ledger.services import transition_ticket


class Admission(StrEnum):
    INVALID = 'Ingresso inválido para este evento'
    CANCELLED = 'Evento cancelado'
    UNCONFIRMED = 'Ingresso não confirmado'
    USED = 'Ingresso já utilizado'
    ALLOWED = 'Entrada liberada'


def admit(actor: Actor, event_id: UUID, code: str) -> Admission:
    if actor is None:
        raise Unauthenticated
    with event_guard(event_id, actor) as event:
        value = code.strip() if isinstance(code, str) else ''
        if not re.fullmatch(r'[A-Za-z0-9]{12}', value):
            return Admission.INVALID
        try:
            ticket = (
                Ticket.objects.select_for_update()
                .only('status', 'checked_in_at')
                .get(event_id=event.pk, code=value.upper())
            )
        except Ticket.DoesNotExist:
            return Admission.INVALID
        if event.status == Event.Status.CANCELLED:
            return Admission.CANCELLED
        if ticket.status != Ticket.Status.CONFIRMED:
            return Admission.UNCONFIRMED
        if ticket.checked_in_at is not None:
            return Admission.USED
        ticket.checked_in_at = clock_now()
        ticket.save(update_fields=['checked_in_at'])
    return Admission.ALLOWED


class NotCancellable(Exception):
    pass


@transaction.atomic(durable=True)
def cancel_event(actor: Actor, event_id: UUID) -> Event.Status:
    if actor is None:
        raise Unauthenticated
    with event_guard(event_id, actor) as event:
        if event.status != Event.Status.PUBLISHED:
            raise NotCancellable

        event.status = Event.Status.CANCELLED
        event.cancelled_at = clock_now()
        event.save(update_fields=['status', 'cancelled_at'])

        targets = {
            Ticket.Status.CONFIRMED: Ticket.Status.REFUNDED,
            Ticket.Status.PENDING: Ticket.Status.CANCELLED,
        }
        tickets = (
            Ticket.objects.select_for_update()
            .filter(event_id=event.pk, status__in=targets)
            .only('status')
            .order_by('pk')
        )
        for ticket in tickets:
            if not transition_ticket(ticket, targets[ticket.status]):
                raise RuntimeError('Locked ticket did not transition during cancellation.')
    return Event.Status.CANCELLED
