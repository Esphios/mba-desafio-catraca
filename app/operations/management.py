from dataclasses import dataclass
from uuid import UUID

from accounts.access import Actor, Unauthenticated, WrongRole
from accounts.models import User
from catalog.forms import format_price
from catalog.management import BasicManagementView, ManagementControls
from catalog.services import EventNotFound
from coredata.models import Event, Ticket
from django.db.models import Count, Q, Sum


class InventoryInvariantError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ManagementMetrics:
    confirmed: int
    pending: int
    checkins: int
    available: int
    revenue_cents: int
    refunded: int

    @property
    def revenue_display(self) -> str:
        return f'R$ {format_price(self.revenue_cents)}'


@dataclass(frozen=True, slots=True)
class ManagementView(BasicManagementView):
    metrics: ManagementMetrics


def management_snapshot(actor: Actor, event_id: UUID) -> ManagementView:
    if actor is None:
        raise Unauthenticated
    if actor.role != User.Role.ORGANIZER:
        raise WrongRole

    confirmed = Q(tickets__status=Ticket.Status.CONFIRMED)
    try:
        event = (
            Event.objects.filter(pk=event_id, owner_id=actor.id)
            .annotate(
                confirmed=Count('tickets', filter=confirmed),
                pending=Count('tickets', filter=Q(tickets__status=Ticket.Status.PENDING)),
                checkins=Count(
                    'tickets', filter=confirmed & Q(tickets__checked_in_at__isnull=False)
                ),
                revenue=Sum('tickets__price_cents', filter=confirmed, default=0),
                refunded=Count('tickets', filter=Q(tickets__status=Ticket.Status.REFUNDED)),
            )
            .get()
        )
    except Event.DoesNotExist:
        raise EventNotFound from None

    occupied = event.confirmed + event.pending
    cancelled = event.status == Event.Status.CANCELLED
    if occupied > event.capacity or (cancelled and occupied):
        raise InventoryInvariantError('Ticket occupancy conflicts with event state or capacity.')

    return ManagementView(
        id=event.pk,
        owner_id=event.owner_id,
        name=event.name,
        venue=event.venue,
        starts_at=event.starts_at,
        capacity=event.capacity,
        price_cents=event.price_cents,
        status=event.status,
        controls=ManagementControls(
            can_edit=not cancelled, can_publish=event.status == Event.Status.DRAFT
        ),
        metrics=ManagementMetrics(
            confirmed=event.confirmed,
            pending=event.pending,
            checkins=event.checkins,
            available=0 if cancelled else event.capacity - occupied,
            revenue_cents=int(event.revenue),
            refunded=event.refunded,
        ),
    )
