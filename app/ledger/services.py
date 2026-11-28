import re
import secrets
import string
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from functools import partial
from uuid import UUID

from accounts.access import Actor, Unauthenticated, WrongRole
from accounts.email_policy import normalize_email
from accounts.models import User
from catalog import services as catalog
from coredata.models import Event, PaymentJob, Ticket
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models.functions import Now
from psycopg.errors import LockNotAvailable, UniqueViolation

from ledger.transactions import LedgerStorageError, database_now, run_transaction


@dataclass(frozen=True, slots=True)
class WebBuyer:
    participant_id: UUID
    email: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PartnerBuyer:
    email: str = field(repr=False)


type Buyer = WebBuyer | PartnerBuyer


@dataclass(frozen=True, slots=True)
class TicketView:
    id: UUID
    event_id: UUID
    event_name: str
    code: str
    status: Ticket.Status
    checked_in: bool
    price_cents: int


class LedgerErrorCode(StrEnum):
    INVALID_REQUEST = 'invalid_request'
    EVENT_NOT_AVAILABLE = 'event_not_available'
    SOLD_OUT = 'sold_out'


class LedgerError(Exception):
    def __init__(self, code: LedgerErrorCode):
        self.code = code
        super().__init__(code.value)


def prepare_buyer(buyer: Buyer) -> Buyer:
    """Partner input is raw. The web adapter supplies a canonical session identity."""
    if isinstance(buyer, WebBuyer) and isinstance(buyer.participant_id, UUID):
        return buyer
    if isinstance(buyer, PartnerBuyer):
        try:
            return PartnerBuyer(normalize_email(buyer.email))
        except ValidationError:
            pass
    raise LedgerError(LedgerErrorCode.INVALID_REQUEST)


@dataclass(frozen=True, slots=True)
class GatewayDecision:
    outcome: PaymentJob.Outcome
    delay: timedelta


_FAST = timedelta(seconds=3)
_SLOW = timedelta(seconds=34)
_DEFAULT = GatewayDecision(PaymentJob.Outcome.DECLINED, _FAST)
_DECISIONS = {
    '0001': GatewayDecision(PaymentJob.Outcome.APPROVED, _FAST),
    '0003': GatewayDecision(PaymentJob.Outcome.APPROVED, _SLOW),
    '0004': GatewayDecision(PaymentJob.Outcome.DECLINED, _SLOW),
}


def classify_card(card_number: str) -> GatewayDecision:
    if not isinstance(card_number, str) or re.fullmatch(r'[0-9]{16}', card_number) is None:
        raise LedgerError(LedgerErrorCode.INVALID_REQUEST)
    return _DECISIONS.get(card_number[-4:], _DEFAULT)


_CODE_ALPHABET = string.ascii_uppercase + string.digits


def generate_code() -> str:
    return ''.join(secrets.choice(_CODE_ALPHABET) for _ in range(12))


def _ticket_view(ticket: Ticket) -> TicketView:
    return TicketView(
        id=ticket.pk,
        event_id=ticket.event_id,
        event_name=ticket.event.name,
        code=ticket.code,
        status=Ticket.Status(ticket.status),
        checked_in=ticket.checked_in_at is not None,
        price_cents=ticket.price_cents,
    )


def read_ticket(ticket_id: UUID) -> TicketView | None:
    ticket = Ticket.objects.select_related('event').filter(pk=ticket_id).first()
    return _ticket_view(ticket) if ticket is not None else None


def list_participant_tickets(actor: Actor) -> list[TicketView]:
    if actor is None:
        raise Unauthenticated
    if actor.role != User.Role.PARTICIPANT:
        raise WrongRole
    tickets = (
        Ticket.objects.select_related('event')
        .filter(participant_id=actor.id)
        .order_by('-created_at', 'id')
    )
    return [_ticket_view(ticket) for ticket in tickets]


def _insert_ticket(event: Event, buyer: Buyer) -> Ticket:
    web = isinstance(buyer, WebBuyer)
    for attempt in range(5):
        try:
            with transaction.atomic():
                return Ticket.objects.create(
                    event=event,
                    code=generate_code(),
                    channel=Ticket.Channel.WEB if web else Ticket.Channel.PARTNER,
                    participant_id=buyer.participant_id if web else None,
                    buyer_email=buyer.email,
                    price_cents=event.price_cents,
                    status=Ticket.Status.PENDING,
                )
        except IntegrityError as exc:
            cause = exc.__cause__
            if not (
                isinstance(cause, UniqueViolation)
                and cause.diag.table_name == Ticket._meta.db_table
                and cause.diag.constraint_name == 'coredata_ticket_code_key'
            ):
                raise
    raise LedgerStorageError('Could not allocate a unique ticket code.')


def _reserve(event_id: UUID, buyer: Buyer, decision: GatewayDecision) -> TicketView:
    try:
        with catalog.event_guard(event_id) as event:
            if event.status != Event.Status.PUBLISHED:
                raise LedgerError(LedgerErrorCode.EVENT_NOT_AVAILABLE)
            if catalog.occupied_count(event.pk) >= event.capacity:
                raise LedgerError(LedgerErrorCode.SOLD_OUT)
            ticket = _insert_ticket(event, buyer)
            PaymentJob.objects.create(
                ticket=ticket,
                outcome=decision.outcome,
                due_at=database_now() + decision.delay * float(settings.CAT_GATEWAY_SCALE),
            )
            return _ticket_view(ticket)
    except catalog.EventNotFound:
        raise LedgerError(LedgerErrorCode.EVENT_NOT_AVAILABLE) from None


def reserve(event_id: UUID, buyer: Buyer, card_number: str) -> TicketView:
    decision = classify_card(card_number)
    del card_number
    return run_transaction(partial(_reserve, event_id, prepare_buyer(buyer), decision))


class Resolution(StrEnum):
    APPLIED = 'applied'
    IGNORED = 'ignored'
    NOT_DUE = 'not_due'


_ALLOWED_TRANSITIONS = frozenset(
    {
        (Ticket.Status.PENDING, Ticket.Status.CONFIRMED),
        (Ticket.Status.PENDING, Ticket.Status.DECLINED),
        (Ticket.Status.PENDING, Ticket.Status.CANCELLED),
        (Ticket.Status.CONFIRMED, Ticket.Status.REFUNDED),
    }
)


def transition_ticket(ticket: Ticket, target: Ticket.Status) -> bool:
    """Caller holds the event and ticket locks. True means a stored transition occurred."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('A ticket transition requires the event transaction.')
    if (ticket.status, target) not in _ALLOWED_TRANSITIONS:
        return False
    changed = Ticket.objects.filter(pk=ticket.pk, status=ticket.status).update(
        status=target, changed_at=Now()
    )
    if changed:
        ticket.status = target
    return bool(changed)


def due_job_routes(deferred_events: Collection[UUID] = ()) -> list[tuple[UUID, UUID]]:
    jobs = PaymentJob.objects.filter(state=PaymentJob.State.QUEUED, due_at__lte=Now())
    if deferred_events:
        jobs = jobs.exclude(ticket__event_id__in=deferred_events)
    return list(jobs.order_by('due_at', 'id').values_list('id', 'ticket__event_id')[:32])


def due_job_ids() -> list[UUID]:
    return [job_id for job_id, _ in due_job_routes()]


def _resolve_due(job_id: UUID) -> Resolution:
    # Discover only immutable routing IDs. Mutable fields are read under the locks below.
    route = (
        PaymentJob.objects.filter(pk=job_id).values_list('ticket__event_id', 'ticket_id').first()
    )
    if route is None:
        return Resolution.IGNORED
    event_id, ticket_id = route
    with catalog.event_guard(event_id) as event:
        ticket = Ticket.objects.select_for_update(of=('self',)).get(pk=ticket_id, event_id=event.pk)
        job = PaymentJob.objects.select_for_update(of=('self',)).get(pk=job_id, ticket_id=ticket.pk)
        if job.state != PaymentJob.State.QUEUED:
            return Resolution.IGNORED
        now = database_now()
        if job.due_at > now:
            return Resolution.NOT_DUE

        applied = False
        if event.status == Event.Status.PUBLISHED and ticket.status == Ticket.Status.PENDING:
            target = (
                Ticket.Status.CONFIRMED
                if job.outcome == PaymentJob.Outcome.APPROVED
                else Ticket.Status.DECLINED
            )
            applied = transition_ticket(ticket, target)
        job.state = PaymentJob.State.DONE if applied else PaymentJob.State.IGNORED
        job.processed_at = now
        job.save(update_fields=('state', 'processed_at'))
        return Resolution.APPLIED if applied else Resolution.IGNORED


def resolve_due(job_id: UUID) -> Resolution:
    return run_transaction(partial(_resolve_due, job_id))


class EventBusy(Exception):
    """A worker's short lock wait expired. The durable job remains queued."""


def try_resolve_due(job_id: UUID) -> Resolution:
    def attempt() -> Resolution:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '25ms'")
        try:
            return _resolve_due(job_id)
        except OperationalError as exc:
            if isinstance(exc.__cause__, LockNotAvailable):
                raise EventBusy from None
            raise

    return run_transaction(attempt)
