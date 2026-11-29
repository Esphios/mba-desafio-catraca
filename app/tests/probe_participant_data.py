"""Synthetic data for the standalone F05 browser probe."""

from uuid import uuid4

from catraca_platform.clock import clock_now
from coredata.models import Event, PaymentJob, Ticket
from django.db import transaction

from tests.fixtures import fixture_factory


def _identity(role, tag, password):
    return fixture_factory(
        'organizer' if role == 'organizer' else 'participant',
        email=f'f05-{role}-{tag}@example.test',
        password=password,
    )


def _ticket(event, status, participant, email):
    ticket = Ticket.objects.create(
        event=event,
        status=status,
        participant=participant,
        buyer_email=email,
        channel=Ticket.Channel.WEB if participant else Ticket.Channel.PARTNER,
        code=uuid4().hex[:12].upper(),
        price_cents=event.price_cents,
    )
    return {'id': str(ticket.pk), 'code': ticket.code}


@transaction.atomic
def prepare(password):
    tag = uuid4().hex
    organizer = _identity('organizer', tag, password)
    owner = _identity('owner', tag, password)
    other = _identity('other', tag, password)
    history = fixture_factory(
        'event',
        owner=organizer,
        name=f'Histórico {tag[:8]}',
        capacity=10,
        status=Event.Status.PUBLISHED,
        published_at=clock_now(),
    )
    cancelled = fixture_factory(
        'event',
        owner=organizer,
        name=f'Cancelado {tag[:8]}',
        status=Event.Status.CANCELLED,
        published_at=clock_now(),
        cancelled_at=clock_now(),
    )
    purchase = fixture_factory(
        'event',
        owner=organizer,
        name=f'Última vaga {tag[:8]}',
        capacity=1,
        status=Event.Status.PUBLISHED,
        published_at=clock_now(),
    )
    owned = {
        status.value: _ticket(
            cancelled if status in {Ticket.Status.CANCELLED, Ticket.Status.REFUNDED} else history,
            status,
            owner,
            f'f05-previous-{tag}@example.test',
        )
        for status in Ticket.Status
    }
    return {
        'tag': tag,
        'owner_id': str(owner.pk),
        'other_id': str(other.pk),
        'purchase': {'id': str(purchase.pk), 'name': purchase.name},
        'cancelled': {'id': str(cancelled.pk), 'name': cancelled.name},
        'owned': owned,
        'other': _ticket(history, Ticket.Status.CONFIRMED, other, owner.email),
        'partner': _ticket(history, Ticket.Status.CONFIRMED, None, owner.email),
    }


def verify(fixture, observed):
    ticket = Ticket.objects.get(event_id=fixture['purchase']['id'])
    assert str(ticket.participant_id) == fixture['owner_id']
    assert ticket.channel == Ticket.Channel.WEB
    assert str(ticket.pk) == observed['id'] and ticket.code == observed['code']
    assert PaymentJob.objects.filter(ticket=ticket).count() == 1
    assert not Ticket.objects.filter(
        event_id=fixture['cancelled']['id'], payment_job__isnull=False
    ).exists()
    print('PostgreSQL: uma compra da sessão titular, um job e nenhuma compra no evento cancelado.')
