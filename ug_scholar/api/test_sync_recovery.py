from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.test import TestCase

from api.models import Profile, SyncRun
from api.services.sync import process_sync_run
from api.services.locking import SYNC_LOCK_ID, sync_execution_lock
from api.tasks import dispatch_pending_sync_runs


class InterruptedSyncRecoveryTests(TestCase):
    def setUp(self):
        self.first = Profile.objects.create(scholar_id="already-completed")
        self.second = Profile.objects.create(scholar_id="unfinished")
        self.run = SyncRun.objects.create(
            provider="google_scholar",
            profile_ids=[self.first.pk, self.second.pk],
            total_profiles=2,
            processed_profiles=1,
            status=SyncRun.Status.RUNNING,
        )

    @patch("api.services.sync.sync_execution_lock")
    @patch("api.services.sync.get_provider")
    def test_live_worker_lock_prevents_duplicate_provider_call(self, provider, lock):
        lock.return_value.__enter__.return_value = False

        result = process_sync_run(self.run)

        self.assertEqual(result.status, SyncRun.Status.RUNNING)
        provider.assert_not_called()

    @patch("api.services.sync.sync_execution_lock")
    @patch("api.services.sync.get_provider")
    @patch("api.services.sync.sync_profile")
    def test_abandoned_postgres_run_resumes_after_completed_author(
        self, sync_profile, provider, lock
    ):
        lock.return_value.__enter__.return_value = True
        sync_profile.return_value = {"publications": 3}

        with patch.object(connection, "vendor", "postgresql"):
            result = process_sync_run(self.run)

        self.assertEqual(result.status, SyncRun.Status.SUCCEEDED)
        self.assertEqual(result.processed_profiles, 2)
        self.assertEqual(result.updated_publications, 3)
        self.assertEqual(sync_profile.call_count, 1)
        self.assertEqual(sync_profile.call_args.args[0].pk, self.second.pk)

    @patch("api.services.sync.get_provider")
    @patch("api.services.sync.sync_profile")
    def test_soft_time_limit_preserves_current_author_for_retry(self, sync_profile, _):
        self.run.status = SyncRun.Status.PENDING
        self.run.save(update_fields=["status"])
        sync_profile.side_effect = SoftTimeLimitExceeded()

        with self.assertRaises(SoftTimeLimitExceeded):
            process_sync_run(self.run)

        self.run.refresh_from_db()
        self.assertEqual(self.run.status, SyncRun.Status.PENDING)
        self.assertEqual(self.run.processed_profiles, 1)
        self.assertEqual(self.run.failed_profiles, 0)
        self.assertIsNotNone(self.run.next_attempt_at)

    @patch("api.tasks.process_sync_run_task.delay")
    def test_recovery_dispatcher_redelivers_running_run(self, delay):
        self.assertEqual(dispatch_pending_sync_runs.run(), 1)
        delay.assert_called_once_with(self.run.pk)

    def test_postgres_execution_lock_is_released_after_failure(self):
        with patch.object(connection, "vendor", "postgresql"), patch.object(
            connection, "cursor"
        ) as cursor:
            cursor.return_value.__enter__.return_value.fetchone.return_value = (True,)
            with self.assertRaisesRegex(RuntimeError, "worker failure"):
                with sync_execution_lock() as acquired:
                    self.assertTrue(acquired)
                    raise RuntimeError("worker failure")

        calls = cursor.return_value.__enter__.return_value.execute.call_args_list
        self.assertEqual(calls[0].args, (
            "SELECT pg_try_advisory_lock(%s)", [SYNC_LOCK_ID]
        ))
        self.assertEqual(calls[1].args, (
            "SELECT pg_advisory_unlock(%s)", [SYNC_LOCK_ID]
        ))

    @patch("api.services.sync.get_provider")
    @patch("api.services.sync.sync_profile")
    def test_deleting_completed_author_does_not_skip_next_author(self, sync_profile, _):
        self.first.delete()
        self.run.status = SyncRun.Status.PENDING
        self.run.save(update_fields=["status"])
        sync_profile.return_value = {"publications": 3}

        result = process_sync_run(self.run)

        self.assertEqual(result.processed_profiles, 2)
        self.assertEqual(sync_profile.call_count, 1)
        self.assertEqual(sync_profile.call_args.args[0].pk, self.second.pk)

    @patch("api.services.sync.get_provider")
    @patch("api.services.sync.sync_profile")
    def test_deleted_unfinished_target_is_checkpointed_without_fetch(self, sync_profile, _):
        self.second.delete()
        self.run.status = SyncRun.Status.PENDING
        self.run.save(update_fields=["status"])

        result = process_sync_run(self.run)

        self.assertEqual(result.status, SyncRun.Status.SUCCEEDED)
        self.assertEqual(result.processed_profiles, 2)
        sync_profile.assert_not_called()

    @patch("api.services.sync._process_claimed_sync_run")
    @patch("api.services.sync.sync_execution_lock")
    def test_unexpected_failure_is_checkpointed_before_lock_release(self, lock, process):
        lock.return_value.__enter__.return_value = True
        process.side_effect = RuntimeError("unexpected worker failure")

        def verify_checkpoint(*args):
            self.run.refresh_from_db()
            self.assertEqual(self.run.status, SyncRun.Status.PENDING)
            self.assertIsNotNone(self.run.next_attempt_at)

        lock.return_value.__exit__.side_effect = verify_checkpoint
        with self.assertRaisesRegex(RuntimeError, "unexpected worker failure"):
            process_sync_run(self.run)
