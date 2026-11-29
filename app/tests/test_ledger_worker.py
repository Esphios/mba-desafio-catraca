import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Event as ThreadEvent
from time import monotonic, sleep

from catalog import services as catalog
from coredata.models import Event, PaymentJob, WorkerHeartbeat
from django.db import connection, connections
from django.db.models.functions import Now
from django.test import TransactionTestCase, override_settings
from ledger import services
from worker.main import main

from tests.fixtures import fixture_factory


@override_settings(CAT_WORKER_ID='timing-worker', CAT_PROFILE='demo', CAT_GATEWAY_SCALE='1')
class RealWorkerTests(TransactionTestCase):
    def start_worker(self, worker_id='timing-worker'):
        # Fork inherits Django's isolated test database name, with no inherited PG sockets.
        connections.close_all()
        process = multiprocessing.get_context('fork').Process(target=main)
        with self.settings(CAT_WORKER_ID=worker_id):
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

    def test_a33_real_workers_settle_another_event_on_time_past_locked_due_batch(self):
        hot = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=35)
        independent = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=1)
        buyer = services.PartnerBuyer('worker-isolation@example.test')
        for _ in range(35):
            services.reserve(hot.pk, buyer, '0123456789010003')

        self.start_worker('contended-worker-1')
        self.start_worker('contended-worker-2')
        deadline = monotonic() + 5
        while WorkerHeartbeat.objects.filter(worker_id__startswith='contended-worker-').count() < 2:
            self.assertLess(monotonic(), deadline, 'two real workers did not start')
            sleep(0.05)

        locked = ThreadEvent()
        release = ThreadEvent()

        def hold_event():
            try:
                with catalog.event_guard(hot.pk):
                    locked.set()
                    if not release.wait(12):
                        raise AssertionError('test did not release event')
            finally:
                connection.close()

        hot_jobs = PaymentJob.objects.filter(ticket__event=hot)
        with ThreadPoolExecutor(max_workers=1) as executor:
            holder = executor.submit(hold_event)
            try:
                self.assertTrue(locked.wait(5))
                self.assertEqual(hot_jobs.update(due_at=Now()), 35)
                start = monotonic()
                other = services.reserve(independent.pk, buyer, '0123456789010001')
                while services.read_ticket(other.id).status == 'pending':
                    self.assertLess(
                        monotonic() - start, 5, 'unrelated event starved behind 35 locked jobs'
                    )
                    sleep(0.05)
                elapsed = monotonic() - start
                self.assertTrue(2 <= elapsed <= 5)
                self.assertEqual(services.read_ticket(other.id).status, 'confirmed')
                self.assertEqual(
                    hot_jobs.filter(state='queued', ticket__status='pending').count(), 35
                )
            finally:
                release.set()
            holder.result(timeout=5)

        deadline = monotonic() + 5
        while hot_jobs.filter(state='done', ticket__status='confirmed').count() < 35:
            self.assertLess(monotonic(), deadline, 'workers did not drain the released event')
            sleep(0.05)
        print(f'A33 two workers: independent confirmed in {elapsed:.3f}s, 35 queued then completed')
