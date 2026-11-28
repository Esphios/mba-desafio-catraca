import multiprocessing
from time import monotonic, sleep

from catalog import services as catalog
from coredata.models import Event, PaymentJob, WorkerHeartbeat
from django.db import connections
from django.test import TransactionTestCase, override_settings
from ledger import services
from worker.main import main

from tests.fixtures import fixture_factory


@override_settings(CAT_WORKER_ID='timing-worker', CAT_PROFILE='demo', CAT_GATEWAY_SCALE='1')
class RealWorkerTests(TransactionTestCase):
    def start_worker(self):
        # Fork inherits Django's isolated test database name, with no inherited PG sockets.
        connections.close_all()
        process = multiprocessing.get_context('fork').Process(target=main)
        process.start()
        self.addCleanup(self.stop_worker, process)
        return process

    @staticmethod
    def stop_worker(process):
        if process.is_alive():
            process.terminate()
        process.join(4)
        if process.is_alive():
            process.kill()
            process.join(4)

    def test_a15_a16_real_worker_deadlines_and_crash_restart_at_default_scale(self):
        process = self.start_worker()
        deadline = monotonic() + 5
        while not WorkerHeartbeat.objects.filter(pk='timing-worker').exists():
            self.assertLess(monotonic(), deadline, 'worker did not publish its first heartbeat')
            sleep(0.1)

        expectations = {}
        for suffix, target, low, high in (
            ('0001', 'confirmed', 2, 5),
            ('0002', 'declined', 2, 5),
            ('0003', 'confirmed', 30, 40),
            ('0004', 'declined', 30, 40),
            ('9999', 'declined', 2, 5),
        ):
            event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=1)
            start = monotonic()
            view = services.reserve(
                event.pk, services.PartnerBuyer('timing@example.test'), '012345678901' + suffix
            )
            self.assertEqual(view.status, 'pending')
            self.assertEqual(catalog.public_detail(event.pk).available_seats, 0)
            expectations[view.id] = (start, target, low, high)

        restarted = False
        observations = []
        while expectations:
            jobs = PaymentJob.objects.filter(ticket_id__in=expectations).select_related('ticket')
            for job in jobs:
                started, expected, low, high = expectations[job.ticket_id]
                elapsed = monotonic() - started
                self.assertLessEqual(elapsed, high, 'result was not visible within its window')
                if job.state == 'queued':
                    self.assertEqual(job.ticket.status, 'pending')
                    continue
                self.assertEqual((job.state, job.ticket.status), ('done', expected))
                self.assertGreaterEqual(elapsed, low)
                self.assertGreaterEqual(job.processed_at, job.due_at)
                actual = (job.processed_at - job.ticket.created_at).total_seconds()
                self.assertTrue(low <= actual <= high, f'persisted delay {actual:.3f}s')
                self.assertEqual(
                    catalog.public_detail(job.ticket.event_id).available_seats,
                    int(expected == 'declined'),
                )
                del expectations[job.ticket_id]
                observations.append((expected, round(elapsed, 3), round(actual, 3)))
            if len(expectations) == 2 and not restarted:
                process.kill()
                process.join(4)
                self.assertFalse(process.is_alive())
                self.assertEqual(
                    PaymentJob.objects.filter(ticket_id__in=expectations, state='queued').count(), 2
                )
                process = self.start_worker()
                restarted = True
            if expectations:
                sleep(0.1)
        self.assertTrue(restarted)
        self.assertTrue(process.is_alive())
        self.stop_worker(process)
        self.assertEqual(process.exitcode, 0)
        print('A15 default scale (status, observed_seconds, database_seconds)', observations)
