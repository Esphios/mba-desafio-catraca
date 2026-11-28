import re
import secrets
import string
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
from django.db import IntegrityError, transaction
from psycopg.errors import UniqueViolation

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
