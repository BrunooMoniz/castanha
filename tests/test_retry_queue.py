"""Retomada automática isolada, sem credenciais, rede ou áudio pessoal."""
import json
import fcntl
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from castanha.storage import MeetingStorage
from castanha.sync import sync_pending


class TestRetryQueue(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.storage = MeetingStorage(base_dir=Path(self.temp.name))

    def meeting(self, slug, **metadata):
        directory = self.storage.bronze_dir / slug
        directory.mkdir()
        (directory / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        return directory

    def test_manual_queue_continues_after_one_corrupt_meeting(self):
        self.meeting("a")
        self.meeting("b")
        with patch("castanha.sync.sync_meeting", side_effect=[ValueError("fixture"), {"status": "ok"}]):
            result = sync_pending(storage=self.storage)
        self.assertEqual([r["status"] for r in result], ["error", "ok"])

    def test_retry_deadline_survives_another_process(self):
        from castanha.retry import drain_queue
        self.meeting("a")
        with patch("castanha.retry.sync_meeting", return_value={"status": "error"}) as sync:
            drain_queue(self.storage, now=100)
            drain_queue(self.storage, now=101)
            self.assertEqual(sync.call_count, 1)
            drain_queue(self.storage, now=161)
            self.assertEqual(sync.call_count, 2)

    def test_pending_that_never_advances_backs_off_to_one_hour(self):
        from castanha.retry import drain_queue
        directory = self.meeting("a")
        with patch("castanha.retry.sync_meeting", return_value={"status": "pending"}):
            now = 0
            for _ in range(25):
                drain_queue(self.storage, now=now)
                receipt = json.loads((directory / ".sync-retry.json").read_text())
                now = receipt["next_attempt_at"]
        self.assertEqual(receipt["next_attempt_at"] - receipt["last_attempt_at"], 3600)

    def recent(self, slug, status):
        from castanha.retry import drain_queue
        directory = self.meeting(slug)
        (directory / ".jobs").mkdir()
        (directory / ".jobs" / "job.json").write_text(
            json.dumps({"stage": "pending", "stopped_at": 1000.0, "duration_seconds": 600}))
        waits, now = [], 1000
        with patch("castanha.retry.sync_meeting", return_value={"status": status}):
            for _ in range(45):
                drain_queue(self.storage, now=now)
                receipt = json.loads((directory / ".sync-retry.json").read_text())
                waits.append(receipt["next_attempt_at"] - now)
                now = receipt["next_attempt_at"]
        return waits

    def test_recent_recording_is_checked_every_minute_then_backs_off_from_the_start(self):
        waits = self.recent("a", "pending")
        # Janela de 30 min + 10 min de gravação: 40 conferências de 1 min; depois o backoff começa em 1 min.
        self.assertEqual(waits[:40], [60] * 40)
        self.assertEqual(waits[40:], [60, 120, 240, 480, 960])

    def test_recent_recording_that_errors_keeps_the_exponential_backoff(self):
        self.assertEqual(self.recent("a", "error")[:6], [60, 120, 240, 480, 960, 1920])

    def test_crash_keeps_retry_lease_on_disk(self):
        from castanha.retry import drain_queue
        self.meeting("a")
        with patch("castanha.retry.sync_meeting", side_effect=SystemExit("simulated crash")):
            with self.assertRaises(SystemExit):
                drain_queue(self.storage, now=100)
        with patch("castanha.retry.sync_meeting", return_value={"status": "ok"}) as sync:
            drain_queue(self.storage, now=101)
            sync.assert_not_called()
            drain_queue(self.storage, now=161)
            sync.assert_called_once()

    def test_bad_meeting_does_not_starve_later_meetings(self):
        from castanha.retry import drain_queue
        self.meeting("a")
        self.meeting("b")
        with patch("castanha.retry.sync_meeting", side_effect=ValueError("fixture")) as sync:
            drain_queue(self.storage, now=100, limit=1)
            drain_queue(self.storage, now=101, limit=1)
        self.assertEqual([c.args[0] for c in sync.call_args_list], ["a", "b"])

    def test_tombstone_wins_over_unfinished_job(self):
        from castanha.retry import drain_queue
        directory = self.meeting("a", zinom={"status": "tombstoned"})
        (directory / ".jobs").mkdir()
        (directory / ".jobs" / "job.json").write_text('{"stage":"pending"}')
        with patch("castanha.retry.sync_meeting") as sync:
            drain_queue(self.storage, now=100)
            sync.assert_not_called()

    def test_facts_waiting_for_server_do_not_republish_delivered_note(self):
        from castanha.retry import drain_queue
        self.meeting("a", zinom={"status": "pending", "remember_id": "conversation:fixture",
                                 "facts_status": "pending_lineage"})
        with patch("castanha.retry.sync_meeting") as sync:
            drain_queue(self.storage, now=100)
            sync.assert_not_called()

    def test_corrupt_retry_receipt_preserves_content_and_other_work(self):
        from castanha.retry import drain_queue
        directory = self.meeting("a")
        receipt = directory / ".sync-retry.json"
        receipt.write_text("not json", encoding="utf-8")
        self.meeting("b")
        with patch("castanha.retry.sync_meeting", return_value={"status": "ok"}) as sync:
            result = drain_queue(self.storage, now=100)
        self.assertEqual(receipt.read_text(), "not json")
        self.assertEqual([c.args[0] for c in sync.call_args_list], ["b"])
        self.assertEqual(result[0]["status"], "error")

    def test_scheduler_does_not_wait_or_launch_overlapping_workers(self):
        from castanha.retry import RetryScheduler
        child = Mock()
        child.poll.return_value = None
        with patch("castanha.retry.subprocess.Popen", return_value=child) as launch:
            scheduler = RetryScheduler()
            scheduler.tick(now=100, capture_status="processing")
            launch.assert_not_called()
            scheduler.tick(now=100, capture_status="idle")
            scheduler.tick(now=200, capture_status="idle")
            launch.assert_called_once()
            child.wait.assert_not_called()
            child.poll.return_value = 0
            scheduler.tick(now=201, capture_status="idle")
            self.assertEqual(launch.call_count, 2)

    def test_scheduler_drains_while_recording_or_paused(self):
        from castanha.retry import RetryScheduler
        for status in ("recording", "paused"):
            with patch("castanha.retry.subprocess.Popen") as launch:
                RetryScheduler().tick(now=100, capture_status=status)
                launch.assert_called_once()

    def test_second_worker_cannot_drain_while_first_holds_lock(self):
        from castanha.retry import drain_queue
        self.meeting("a")
        with (self.storage.bronze_dir / ".sync-run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch("castanha.retry.sync_meeting") as sync:
                self.assertEqual(drain_queue(self.storage, now=100), [])
                sync.assert_not_called()

    def test_bad_metadata_does_not_prevent_retry_of_other_meeting(self):
        from castanha.retry import drain_queue
        directory = self.meeting("a")
        (directory / "metadata.json").write_text("[]")
        self.meeting("b")
        with patch("castanha.retry.sync_meeting", return_value={"status": "ok"}) as sync:
            result = drain_queue(self.storage, now=100)
        self.assertEqual([c.args[0] for c in sync.call_args_list], ["b"])
        self.assertEqual(result[0]["status"], "error")

    def test_disabled_scheduler_never_launches_a_process(self):
        from castanha.retry import RetryScheduler
        with patch("castanha.retry.subprocess.Popen") as launch:
            RetryScheduler(enabled=False).tick(now=100)
            launch.assert_not_called()

    def test_invalid_delivery_receipt_does_not_block_other_meetings(self):
        from castanha.retry import drain_queue
        directory = self.meeting("a", zinom="corrupt")
        original = (directory / "metadata.json").read_bytes()
        self.meeting("b")
        with patch("castanha.retry.sync_meeting", return_value={"status": "ok"}) as sync:
            result = drain_queue(self.storage, now=100)
        self.assertEqual([c.args[0] for c in sync.call_args_list], ["b"])
        self.assertEqual(result[0]["status"], "error")
        self.assertEqual((directory / "metadata.json").read_bytes(), original)

    def test_manual_queue_preserves_invalid_delivery_receipt(self):
        directory = self.meeting("a", zinom=["corrupt"])
        original = (directory / "metadata.json").read_bytes()
        self.meeting("b", title="Fixture", audio_status="ok")
        with patch("castanha.sync.ZinomAdapter") as adapter:
            adapter.return_value.ingest_meeting.return_value = {"status": "ok"}
            result = sync_pending(storage=self.storage)
        self.assertEqual([r["status"] for r in result], ["error", "ok"])
        self.assertEqual(adapter.call_count, 1)
        self.assertEqual((directory / "metadata.json").read_bytes(), original)

    def test_dead_finalizer_does_not_block_automatic_recovery(self):
        from castanha.retry import RetryScheduler
        with patch("castanha.retry.subprocess.Popen") as launch, \
             patch("castanha.retry.os.kill", side_effect=ProcessLookupError):
            RetryScheduler().tick(now=100, capture_status="processing", processing_pid=99999)
            launch.assert_called_once()

    def test_live_or_unknown_finalizer_is_not_interrupted(self):
        from castanha.retry import RetryScheduler
        with patch("castanha.retry.subprocess.Popen") as launch, patch("castanha.retry.os.kill"):
            RetryScheduler().tick(now=100, capture_status="processing", processing_pid=99999)
            RetryScheduler().tick(now=100, capture_status="processing")
            launch.assert_not_called()

    def test_manual_sync_never_publishes_invalid_metadata(self):
        from castanha.sync import sync_meeting
        directory = self.meeting("a")
        (directory / "metadata.json").write_text("[]")
        with patch("castanha.sync.ZinomAdapter") as adapter:
            self.assertEqual(sync_meeting("a", self.storage)["status"], "error")
            adapter.assert_not_called()
        self.assertEqual((directory / "metadata.json").read_text(), "[]")

    def test_drain_queue_refreshes_last_result_on_terminal_success(self):
        from castanha.retry import drain_queue
        from castanha.state import StateManager
        directory = self.meeting("reuniao-x", title="Reuniao X", zinom={"status": "pending"})
        state_dir = Path(self.temp.name) / "state"
        state_dir.mkdir()
        with patch("castanha.state.get_state_dir", return_value=state_dir):
            mgr = StateManager()
            mgr.write({"last_result": {"slug": "reuniao-x", "bronze_dir": str(directory),
                                       "zinom": {"status": "pending"}, "problemas": ["pendente"]}})

            def finish(slug, storage):
                (directory / "metadata.json").write_text(
                    json.dumps({"title": "Reuniao X", "processing_status": "complete",
                                "zinom": {"status": "ok", "facts_ingested": 3}}),
                    encoding="utf-8",
                )
                return {"slug": slug, "status": "ok"}

            with patch("castanha.retry.sync_meeting", side_effect=finish):
                drain_queue(self.storage, now=100, state_mgr=mgr)
            updated = mgr.read()["last_result"]
        self.assertEqual(updated["zinom"]["status"], "ok")
        self.assertEqual(updated["problemas"], [])

    def test_idle_scheduler_skips_subprocess_until_signature_or_due_or_sweep(self):
        from castanha.retry import RetryScheduler
        sched_file = self.storage.bronze_dir / ".sync-scheduler.json"
        sched_file.write_text(json.dumps({"next_due_at": None, "updated_at": 1000}), encoding="utf-8")
        sig = ["v1"]
        child = Mock()
        child.poll.return_value = 0
        with patch("castanha.retry.subprocess.Popen", return_value=child) as launch:
            scheduler = RetryScheduler(idle_signature=lambda **_: (sig[0],),
                                       scheduler_file=sched_file, idle_sweep_sec=1800)
            scheduler.tick(now=100, wall_now=1000)
            self.assertEqual(launch.call_count, 1)
            # Child exits cleanly -> next tick with unchanged signature skips subprocess
            scheduler.tick(now=135, wall_now=1035)
            self.assertEqual(launch.call_count, 1)
            scheduler.tick(now=170, wall_now=1070)
            self.assertEqual(launch.call_count, 1)
            # Signature changes -> wakes up immediately
            sig[0] = "v2"
            scheduler.tick(now=205, wall_now=1105)
            self.assertEqual(launch.call_count, 2)
            # Child exits cleanly with a future next_due_at -> waits until due
            sched_file.write_text(json.dumps({"next_due_at": 1500, "updated_at": 1105}), encoding="utf-8")
            scheduler.tick(now=240, wall_now=1140)
            self.assertEqual(launch.call_count, 2)
            scheduler.tick(now=275, wall_now=1501)
            self.assertEqual(launch.call_count, 3)



    def test_assinatura_ignora_escrita_do_proprio_sync_scheduler(self):
        from castanha.retry import retry_work_signature, write_json
        with tempfile.TemporaryDirectory() as tmp:
            st = MeetingStorage(tmp)
            st.bronze_dir.mkdir(parents=True, exist_ok=True)
            sig_before = retry_work_signature(st)
            write_json(st.bronze_dir / ".sync-scheduler.json", {"next_due_at": None, "updated_at": 1.0})
            sig_after = retry_work_signature(st)
            self.assertEqual(sig_before, sig_after)

if __name__ == "__main__":
    unittest.main()
