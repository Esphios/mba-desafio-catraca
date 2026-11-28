from dataclasses import dataclass
from uuid import UUID

from django.contrib.auth.models import AnonymousUser

from accounts.models import User


@dataclass(frozen=True, slots=True)
class Actor:
    id: UUID
    role: User.Role
    email: str


class Unauthenticated(Exception):
    pass


class WrongRole(Exception):
    pass


def _require_role(user: User | AnonymousUser, role: User.Role) -> Actor:
    if not user.is_authenticated or not user.is_active:
        raise Unauthenticated
    if user.role != role:
        raise WrongRole
    return Actor(id=user.pk, role=role, email=user.email)


def require_participant(user: User | AnonymousUser) -> Actor:
    return _require_role(user, User.Role.PARTICIPANT)


def require_organizer(user: User | AnonymousUser) -> Actor:
    return _require_role(user, User.Role.ORGANIZER)


def owner_predicate(actor: Actor, resource_owner_id: UUID) -> bool:
    return actor.id == resource_owner_id
