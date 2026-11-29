from catalog.services import PublicEvent
from ledger.services import TicketView


def public_event(event: PublicEvent) -> dict[str, str | int]:
    return {
        'id': str(event.id),
        'name': event.name,
        'startsAt': event.starts_at.isoformat(),
        'priceCents': event.price_cents,
        'availableSeats': event.available_seats,
    }


def purchase_ticket(ticket: TicketView) -> dict[str, str]:
    return {
        'ticketId': str(ticket.id),
        'code': ticket.code,
        'status': ticket.status.value,
    }


def read_ticket(ticket: TicketView) -> dict[str, str | bool]:
    return {
        'ticketId': str(ticket.id),
        'code': ticket.code,
        'eventId': str(ticket.event_id),
        'status': ticket.status.value,
        'checkedIn': ticket.checked_in,
    }
