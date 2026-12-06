from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import TestCase, override_settings

from api.models import Profile, SyncRun, SyncSchedule
from api.providers.base import ProviderError
from api.services.scheduling import queue_due_sync


@override_settings(
    SCHOLAR_AUTO_SYNC_ENABLED=True,
    SCHOLAR_AUTO_SYNC_PROVIDER="google_scholar",
    SCHOLAR_AUTO_SYNC_INTERVAL_HOURS=48,
)
class AutomaticSyncScheduleTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
        self.profile = Profile.objects.create(
            scholar_id="scheduled-author", name="Scheduled Author"
        )
        self.provider = self.enterContext(
            patch("api.services.scheduling.get_provider")
        )
        self.delay = self.enterContext(
            patch("api.tasks.process_sync_run_task.delay")
        )

    @override_settings(SCHOLAR_AUTO_SYNC_ENABLED=False)
    def test_disabled_schedule_creates_no_state_or_work(self):
        run, created = queue_due_sync(now=self.now)

        self.assertIsNone(run)
        self.assertFalse(created)
        self.assertFalse(SyncSchedule.objects.exists())
        self.assertFalse(SyncRun.objects.exists())
        self.provider.assert_not_called()
        self.delay.assert_not_called()

    def test_first_tick_snapshots_authors_and_queues_after_commit(self):
        other = Profile.objects.create(scholar_id="another-scheduled-author")

        with self.captureOnCommitCallbacks(execute=True):
            run, created = queue_due_sync(now=self.now)

        self.assertTrue(created)
        self.assertEqual(run.provider, "google_scholar")
        self.assertEqual(run.profile_ids, sorted([self.profile.pk, other.pk]))
        self.assertEqual(run.total_profiles, 2)
        self.assertIsNone(run.requested_by)
        schedule = SyncSchedule.objects.get(name="automatic")
        self.assertEqual(schedule.last_run_id, run.pk)
        self.assertEqual(schedule.next_run_at, self.now + timedelta(hours=48))
        self.delay.assert_called_once_with(run.pk)

    def test_future_deadline_does_not_queue(self):
        due = self.now + timedelta(hours=12)
        SyncSchedule.objects.create(name="automatic", next_run_at=due)

        run, created = queue_due_sync(now=self.now)

        self.assertIsNone(run)
        self.assertFalse(created)
        self.assertFalse(SyncRun.objects.exists())
        self.assertEqual(SyncSchedule.objects.get().next_run_at, due)
        self.delay.assert_not_called()

    def test_duplicate_tick_creates_only_one_run(self):
        SyncSchedule.objects.create(name="automatic", next_run_at=self.now)

        with self.captureOnCommitCallbacks(execute=True):
            first, created = queue_due_sync(now=self.now)
            _, duplicate_created = queue_due_sync(now=self.now)

        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(SyncRun.objects.count(), 1)
        self.assertEqual(SyncSchedule.objects.get().last_run_id, first.pk)
        self.delay.assert_called_once_with(first.pk)

    def test_overdue_deadline_catches_up_once_and_preserves_cadence(self):
        SyncSchedule.objects.create(
            name="automatic", next_run_at=self.now - timedelta(days=5)
        )

        run, created = queue_due_sync(now=self.now)

        self.assertTrue(created)
        self.assertIsNotNone(run)
        self.assertEqual(SyncRun.objects.count(), 1)
        self.assertEqual(
            SyncSchedule.objects.get().next_run_at,
            self.now + timedelta(days=1),
        )

    def test_pending_or_running_fetch_defers_due_schedule_across_providers(self):
        due = self.now - timedelta(hours=1)
        SyncSchedule.objects.create(name="automatic", next_run_at=due)
        active = SyncRun.objects.create(
            provider="openalex", status=SyncRun.Status.PENDING
        )

        for status in (SyncRun.Status.PENDING, SyncRun.Status.RUNNING):
            with self.subTest(status=status):
                active.status = status
                active.save(update_fields=["status"])

                _, created = queue_due_sync(now=self.now)

                self.assertFalse(created)
                self.assertEqual(SyncRun.objects.count(), 1)
                self.assertEqual(SyncSchedule.objects.get().next_run_at, due)

        self.delay.assert_not_called()

    def test_empty_database_does_not_queue_unbounded_all_author_run(self):
        Profile.objects.all().delete()

        run, created = queue_due_sync(now=self.now)

        self.assertIsNone(run)
        self.assertFalse(created)
        self.assertFalse(SyncRun.objects.exists())
        self.delay.assert_not_called()

    def test_missing_provider_configuration_records_error_without_advancing(self):
        due = self.now - timedelta(hours=1)
        SyncSchedule.objects.create(name="automatic", next_run_at=due)
        self.provider.side_effect = ProviderError("SERPAPI_API_KEY is not configured")

        run, created = queue_due_sync(now=self.now)

        self.assertIsNone(run)
        self.assertFalse(created)
        self.assertFalse(SyncRun.objects.exists())
        schedule = SyncSchedule.objects.get()
        self.assertEqual(schedule.next_run_at, due)
        self.assertIn("SERPAPI_API_KEY is not configured", schedule.error)
        self.delay.assert_not_called()

    def test_broker_outage_preserves_run_and_deadline_for_recovery(self):
        self.delay.side_effect = ConnectionError("Redis temporarily unavailable")

        with self.assertLogs("api.tasks", level="ERROR"):
            with self.captureOnCommitCallbacks(execute=True):
                run, created = queue_due_sync(now=self.now)

        self.assertTrue(created)
        run.refresh_from_db()
        self.assertEqual(run.status, SyncRun.Status.PENDING)
        self.assertEqual(run.profile_ids, [self.profile.pk])
        self.assertEqual(SyncSchedule.objects.get().last_run_id, run.pk)
        self.assertEqual(
            SyncSchedule.objects.get().next_run_at,
            self.now + timedelta(hours=48),
        )
