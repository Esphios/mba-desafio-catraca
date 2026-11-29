"""Synthetic data for the standalone F05 browser probe."""

from uuid import uuid4

from catraca_platform.clock import clock_now
from coredata.models import Event, PaymentJob, Ticket
from django.conf import settings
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
    assert float(settings.CAT_GATEWAY_SCALE) == 1, 'The probe requires the default simulator scale.'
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
    _verify_payments(fixture, observed['payments'])


def _verify_payments(fixture, observed):
    for suffix, expected, outcome, minimum, maximum, current_price in (
        ('0001', Ticket.Status.CONFIRMED, PaymentJob.Outcome.APPROVED, 2, 5, 35000),
        ('0004', Ticket.Status.DECLINED, PaymentJob.Outcome.DECLINED, 30, 40, 37500),
    ):
        proof = observed[suffix]
        ticket = Ticket.objects.select_related('event', 'participant', 'payment_job').get(
            event_id=proof['event_id']
        )
        job = ticket.payment_job
        assert str(ticket.pk) == proof['ticket_id'] and ticket.code == proof['code']
        assert ticket.channel == Ticket.Channel.WEB
        assert ticket.participant.email == f'f05-checkout-{fixture["tag"]}@example.test'
        assert ticket.status == expected and job.outcome == outcome
        assert job.state == PaymentJob.State.DONE and job.processed_at >= job.due_at
        settlement_seconds = (job.processed_at - ticket.created_at).total_seconds()
        assert minimum <= settlement_seconds <= maximum, (suffix, settlement_seconds)
        assert ticket.price_cents == 35000 and ticket.event.price_cents == current_price
        print(
            f'{suffix} PostgreSQL created_at={ticket.created_at.isoformat()} '
            f'due_at={job.due_at.isoformat()} processed_at={job.processed_at.isoformat()} '
            f'elapsed={settlement_seconds:.3f}s status={ticket.status} '
            f'ticket_price_cents={ticket.price_cents} event_price_cents={ticket.event.price_cents}',
        )
