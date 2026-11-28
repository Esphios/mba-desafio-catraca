from dataclasses import FrozenInstanceError, fields
from uuid import uuid4

from coredata.models import PaymentJob, Ticket
from django.test import TestCase
from ledger.services import (
    LedgerError,
    PartnerBuyer,
    TicketView,
    WebBuyer,
    classify_card,
    generate_code,
    prepare_buyer,
)


class LedgerInputTests(TestCase):
    def test_gateway_mapping_exposes_only_outcome_and_default_delay(self):
        for suffix, outcome, seconds in (
            ('0001', 'approved', 3),
            ('0002', 'declined', 3),
            ('0003', 'approved', 34),
            ('0004', 'declined', 34),
            ('9999', 'declined', 3),
        ):
            with self.subTest(suffix=suffix):
                decision = classify_card('012345678901' + suffix)
                self.assertEqual(decision.outcome, outcome)
                self.assertEqual(decision.delay.total_seconds(), seconds)
                self.assertEqual([f.name for f in fields(decision)], ['outcome', 'delay'])

    def test_a17_invalid_card_fails_before_sql_without_echo_or_log(self):
        digits = '0123456789010001'
        for value in (
            digits[:-1],
            digits + '1',
            digits[:-1] + 'x',
            '０' + digits[1:],
            '١' + digits[1:],
            ' ' + digits,
            digits + '\n',
            int(digits),
            None,
        ):
            with self.assertNoLogs(level='DEBUG'), self.assertNumQueries(0):
                with self.assertRaises(LedgerError) as caught:
                    classify_card(value)
                self.assertEqual(caught.exception.code, 'invalid_request')
                self.assertNotIn(str(value), str(caught.exception))
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_a17_partner_email_canonicalization_preserves_discriminator(self):
        raw = PartnerBuyer('  Straße@Example.Test ')
        self.assertNotIn(raw.email, repr(raw))
        self.assertEqual(prepare_buyer(raw), PartnerBuyer('strasse@example.test'))
        with self.assertRaises(FrozenInstanceError):
            raw.email = 'different@example.test'

        web = WebBuyer(uuid4(), 'strasse@example.test')
        self.assertEqual(prepare_buyer(web), web)
        self.assertNotIn(web.email, repr(web))
        with self.assertRaises(FrozenInstanceError):
            web.participant_id = uuid4()

    def test_a17_partner_email_limit_applies_after_casefold(self):
        # A 64-character expanded local part and a 189-character domain total 254.
        domain = '.'.join(('a' * 63, 'b' * 63, 'c' * 61))
        local = 'ß' * 32
        accepted = local + '@' + domain
        self.assertEqual(prepare_buyer(PartnerBuyer(accepted)).email, 'ss' * 32 + '@' + domain)
        for value in ('invalid.email.example', '   ', accepted + 'd', None):
            with self.assertNoLogs(level='DEBUG'), self.assertNumQueries(0):
                with self.assertRaises(LedgerError) as caught:
                    prepare_buyer(PartnerBuyer(value))
                self.assertEqual(caught.exception.code, 'invalid_request')
                self.assertNotIn(str(value), str(caught.exception))
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_untyped_buyer_is_rejected(self):
        with self.assertRaises(LedgerError) as caught:
            prepare_buyer({'email': 'person@example.test'})
        self.assertEqual(caught.exception.code, 'invalid_request')

    def test_ticket_snapshot_is_immutable_and_contains_no_buyer_or_payment_data(self):
        view = TicketView(uuid4(), uuid4(), 'Evening show', 'A1BC23DEF456', 'pending', False, 5000)
        self.assertEqual(
            [f.name for f in fields(view)],
            ['id', 'event_id', 'event_name', 'code', 'status', 'checked_in', 'price_cents'],
        )
        with self.assertRaises(FrozenInstanceError):
            view.price_cents = 3000

    def test_generated_codes_use_twelve_uppercase_ascii_letters_or_digits(self):
        codes = {generate_code() for _ in range(32)}
        self.assertGreater(len(codes), 1)
        for code in codes:
            self.assertRegex(code, r'\A[A-Z0-9]{12}\Z')
