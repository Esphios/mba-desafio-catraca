import re
import secrets
import string
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from uuid import UUID

from accounts.email_policy import normalize_email
from coredata.models import PaymentJob, Ticket
from django.core.exceptions import ValidationError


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
