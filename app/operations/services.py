import re
from enum import StrEnum
from uuid import UUID

from accounts.access import Actor, Unauthenticated
from catalog.services import event_guard
from catraca_platform.clock import clock_now
from coredata.models import Event, Ticket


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
