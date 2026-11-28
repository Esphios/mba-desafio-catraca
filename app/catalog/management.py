from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from accounts.access import Actor, WrongRole
from accounts.models import User
from coredata.models import Event

from catalog.services import EventNotFound


@dataclass(frozen=True, slots=True)
class ManagementControls:
    can_edit: bool
    can_publish: bool


@dataclass(frozen=True, slots=True)
class BasicManagementView:
    id: UUID
    owner_id: UUID
    name: str
    venue: str
    starts_at: datetime
    capacity: int
    price_cents: int
    status: str
    controls: ManagementControls


def _owned_events(actor: Actor):
    if actor.role != User.Role.ORGANIZER:
        raise WrongRole
    return Event.objects.filter(owner_id=actor.id).values(
        'id', 'owner_id', 'name', 'venue', 'starts_at', 'capacity', 'price_cents', 'status'
    )


def _management_view(row) -> BasicManagementView:
    status = row['status']
    controls = ManagementControls(
        can_edit=status != Event.Status.CANCELLED,
        can_publish=status == Event.Status.DRAFT,
    )
    return BasicManagementView(**row, controls=controls)


def basic_management_snapshot(actor: Actor, event_id: UUID) -> BasicManagementView:
    try:
        row = _owned_events(actor).get(pk=event_id)
    except Event.DoesNotExist:
        raise EventNotFound from None
    return _management_view(row)


def list_owned_events(actor: Actor) -> list[BasicManagementView]:
    return [_management_view(row) for row in _owned_events(actor).order_by('starts_at', 'id')]
