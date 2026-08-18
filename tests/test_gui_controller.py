import json
import os
import sqlite3
from types import SimpleNamespace
from time import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from bms_can_monitor.data import (
    RecorderWriteError,
    RecordingReader,
    SessionMetadata,
    SessionRecorder,
)
from bms_can_monitor.canio import BusConfig
from bms_can_monitor.gui.controller import (
    DbcMismatchError,
    GuiController,
    LiveChannelConfig,
)
from bms_can_monitor.gui.demo import build_demo_frames
from bms_can_monitor.protocol import CanFrame


def qapp():
    return QApplication.instance() or QApplication([])


def count_rows(database, table):
    with sqlite3.connect(database) as connection:
        return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def table_exists(database, table):
    with sqlite3.connect(database) as connection:
        return connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None


def test_controller_drains_demo_frames_through_pipeline():
    app = qapp()
    controller = GuiController(start_timers=False)
    snapshots = []
    batches = []
    controller.snapshot_updated.connect(snapshots.append)
    controller.frames_processed.connect(batches.append)

    frames = build_demo_frames(time(), 0)
    assert controller.inject_frames(frames) == len(frames)
    assert controller.drain_once(time_budget_ms=100) == len(frames)
    app.processEvents()

    snapshot = controller.pipeline.state_store.snapshot()
    assert snapshot.signals["BattVolt"].value is not None
    assert len(snapshot.cell_voltages_mv) == 16
    assert len(batches[0]) == len(frames)
    assert snapshots[-1].timestamp == snapshot.timestamp
    controller.shutdown()


def test_controller_connects_four_channels_across_two_shared_devices(monkeypatch):
    leases = []
    adapters = []
    workers = []

    class FakeLease:
        def __init__(self, device_type, device_index, **kwargs):
            self.device_type = device_type
            self.device_index = device_index
            self.kwargs = kwargs
            leases.append(self)

    class FakeAdapter:
        def __init__(
            self,
            config,
            *,
            event_sink,
            device_slot,
            device_lease,
        ):
            self.config = config
            self.event_sink = event_sink
            self.device_slot = device_slot
            self.device_lease = device_lease
            self.is_started = False
            self.closed = False
            self.identity = None
            adapters.append(self)

        def connect(self):
            self.is_started = True

        def board_info(self):
            return SimpleNamespace(
                serial_number=f"SN-{self.config.device_index}"
            )

        def set_frame_identity(self, **identity):
            self.identity = identity

        def close(self, *, suppress_errors=False):
            self.closed = True
            self.is_started = False

    class FakeWorker:
        def __init__(self, adapter, output_queue, **kwargs):
            self.adapter = adapter
            self.output_queue = output_queue
            self.kwargs = kwargs
            self.started = False
            self.stopped = False
            self.stats = SimpleNamespace(frames_dropped=0)
            workers.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def join(self, timeout=None):
            return None

    monkeypatch.setattr(
        "bms_can_monitor.gui.controller.Canalyst2DeviceLease", FakeLease
    )
    monkeypatch.setattr(
        "bms_can_monitor.gui.controller.Canalyst2Adapter", FakeAdapter
    )
    monkeypatch.setattr(
        "bms_can_monitor.gui.controller.CanReceiveWorker", FakeWorker
    )
    controller = GuiController(start_timers=False)
    sources = tuple(
        LiveChannelConfig(
            slot,
            BusConfig(device_index=slot // 2, channel=slot % 2),
        )
        for slot in range(4)
    )

    controller.connect_live_channels(sources)
    controller._source_thread.join(1.0)

    assert controller.source_state.active is True
    assert len(leases) == 2
    assert len(adapters) == 4
    assert len(workers) == 4
    assert adapters[0].device_lease is adapters[1].device_lease
    assert adapters[2].device_lease is adapters[3].device_lease
    assert [adapter.identity for adapter in adapters] == [
        {"source_device": "SN-0", "device_slot": 0},
        {"source_device": "SN-0", "device_slot": 1},
        {"source_device": "SN-1", "device_slot": 2},
        {"source_device": "SN-1", "device_slot": 3},
    ]
    assert controller.control_ready is False

    controller.disconnect_source()
    controller._source_thread.join(1.0)

    assert controller.source_state.mode == "idle"
    assert all(worker.stopped for worker in workers)
    assert all(adapter.closed for adapter in adapters)
    controller.shutdown()


def test_controller_honors_drain_frame_limit():
    controller = GuiController(start_timers=False)
    frames = build_demo_frames(time(), 1)
    controller.inject_frames(frames)
    assert controller.drain_once(frame_limit=3, time_budget_ms=100) == 3
    assert controller.frame_queue.qsize() == len(frames) - 3
    controller.shutdown()


def test_live_stats_distinguish_received_errors_and_software_drops():
    controller = GuiController(start_timers=False)
    controller._receive_workers = {
        0: SimpleNamespace(
            stats=SimpleNamespace(
                frames_received=120,
                frames_dropped=3,
                errors=1,
            )
        )
    }
    controller._rate_started -= 0.5

    stats = controller.emit_stats()

    assert stats.source_received_frames == 120
    assert stats.source_dropped_frames == 3
    assert stats.source_receive_errors == 1
    assert stats.frames_per_second > 0
    controller._receive_workers = {}
    controller.shutdown()


def test_controller_emits_one_snapshot_per_changed_bms_address():
    app = qapp()
    controller = GuiController(start_timers=False)
    updates = []
    address_sets = []
    legacy = []
    controller.bms_snapshot_updated.connect(
        lambda address, snapshot: updates.append((address, snapshot))
    )
    controller.detected_addresses_changed.connect(address_sets.append)
    controller.snapshot_updated.connect(legacy.append)
    frames = [
        CanFrame(
            0x02F4 + address,
            bytes.fromhex("13 01 D7 11 33"),
            timestamp=time(),
        )
        for address in range(5)
    ]

    controller.inject_frames(frames)
    controller.drain_once(time_budget_ms=100)
    app.processEvents()

    assert [address for address, _ in updates] == [0, 1, 2, 3, 4]
    assert address_sets[-1] == (0, 1, 2, 3, 4)
    assert len(legacy) == 1
    assert legacy[0].timestamp == updates[0][1].timestamp
    controller.shutdown()


def test_controller_records_gui_pipeline_session(tmp_path):
    audit_path = tmp_path / "recording-audit.jsonl"
    controller = GuiController(
        start_timers=False,
        recording_audit_path=audit_path,
    )
    database = tmp_path / "gui-session.sqlite3"
    session_id = controller.start_recording(database, note="GUI test")
    frames = build_demo_frames(time(), 2)
    controller.inject_frames(frames)
    controller.drain_once(time_budget_ms=100)
    result = controller.stop_recording()

    assert session_id == 1
    assert count_rows(database, "raw_frames") == len(frames)
    assert table_exists(database, "signal_samples") is False
    summary = RecordingReader(database).session(session_id)
    assert summary.storage_mode == "raw_only"
    assert summary.detected_addresses == (0, 1, 2)
    assert summary.dbc_sha256 == controller.current_dbc_sha256
    assert result is not None and result.portable is True
    state = controller.recording_state
    assert state.active is False
    assert state.database_path == database
    assert state.session_id == session_id
    assert state.stop_reason == "user"
    assert state.stats is not None
    assert state.stats.frames_written == len(frames)
    assert state.checkpoint is not None and state.checkpoint.complete is True
    audit_rows = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [row["stage"] for row in audit_rows] == ["started", "stopped"]
    assert audit_rows[-1]["details"]["checkpoint"]["busy"] == 0
    controller.shutdown()


def test_demo_source_can_start_and_stop():
    controller = GuiController(start_timers=False)
    controller.inject_frames(build_demo_frames(time(), 1))
    controller.drain_once(time_budget_ms=100)
    assert controller.pipeline.ring_buffer.series("BattVolt", device_address=0)
    controller.start_demo()
    assert controller.source_state.mode == "demo"
    assert controller.source_state.active is True
    assert controller.pipeline.ring_buffer.series("BattVolt", device_address=0) == ()
    assert controller.pipeline.detected_addresses == ()
    controller.disconnect_source()
    assert controller.source_state.mode == "idle"
    controller.shutdown()


def create_sqlite_replay(controller, tmp_path, *, dbc_hash=None):
    database = tmp_path / "replay.sqlite3"
    recorder = SessionRecorder(database)
    session_id = recorder.start(
        SessionMetadata(
            started_at=1.0,
            dbc_sha256=(controller.current_dbc_sha256 if dbc_hash is None else dbc_hash),
        )
    )
    recorder.record_frame(
        CanFrame(0x02F4, bytes.fromhex("13 01 D7 11 33"), timestamp=2.0)
    )
    recorder.record_frame(
        CanFrame(0x02F5, bytes.fromhex("64 00 A0 0F 22"), timestamp=2.001)
    )
    recorder.stop(detected_addresses=(0, 1))
    return database, session_id


def test_controller_replays_sqlite_and_rebuilds_multiple_bms(tmp_path):
    controller = GuiController(start_timers=False)
    database, session_id = create_sqlite_replay(controller, tmp_path)

    controller.start_replay(database, session_id=session_id, speed=1000.0)
    controller._source_thread.join(1)
    replay_worker = controller._replay_worker
    assert replay_worker is not None
    replay_worker.join(1)
    controller.drain_once(time_budget_ms=100)

    assert controller.pipeline.detected_addresses == (0, 1)
    assert controller.pipeline.snapshot(0).signals["SOC"].value == 51
    assert controller.pipeline.snapshot(1).signals["SOC"].value == 34
    controller.shutdown()


def test_controller_defers_replay_terminal_until_frame_queue_is_drained(tmp_path):
    controller = GuiController(start_timers=False)
    try:
        database, session_id = create_sqlite_replay(controller, tmp_path)
        controller.start_replay(database, session_id=session_id, speed=1000.0)
        controller._source_thread.join(1)
        replay_worker = controller._replay_worker
        assert replay_worker is not None
        replay_worker.join(1)
        assert controller.frame_queue.qsize() == 2

        controller.drain_once(frame_limit=1, time_budget_ms=100)

        assert controller.frame_queue.qsize() == 1
        assert controller.source_state.mode == "replay"

        controller.drain_once(frame_limit=1, time_budget_ms=100)

        assert controller.frame_queue.empty()
        assert controller.source_state.mode == "idle"
        assert controller.pipeline.snapshot(1).signals["SOC"].value == 34
    finally:
        controller.shutdown()


def test_five_bms_raw_recording_replay_preserves_address_scoped_state(tmp_path):
    recorded = GuiController(
        start_timers=False,
        recording_audit_path=tmp_path / "five-bms-recording-audit.jsonl",
    )
    database = tmp_path / "five-bms-roundtrip.sqlite3"
    session_id = recorded.start_recording(database, note="5 BMS roundtrip")
    frames = build_demo_frames(time(), 20, range(5))
    recorded.inject_frames(frames)
    recorded.drain_once(frame_limit=2_000, time_budget_ms=100)
    expected = recorded.pipeline.snapshots()
    recorded.stop_recording()
    recorded.shutdown()

    replayed = GuiController(start_timers=False)
    replayed.start_replay(database, session_id=session_id, speed=1_000.0)
    replayed._source_thread.join(1)
    replay_worker = replayed._replay_worker
    assert replay_worker is not None
    replay_worker.join(2)
    replayed.drain_once(frame_limit=2_000, time_budget_ms=100)

    assert replayed.pipeline.detected_addresses == (0, 1, 2, 3, 4)
    for address in range(5):
        actual = replayed.pipeline.snapshot(address)
        for name in (
            "BattVolt",
            "BattCurr",
            "SOC",
            "SOH",
            "MaxCellTemp",
            "MinCellTemp",
            "AvrgCellTemp",
        ):
            assert actual.signals[name].value == expected[address].signals[name].value
        assert actual.cell_voltages_mv == expected[address].cell_voltages_mv
        assert len(actual.cell_voltages_mv) == 16
    replayed.shutdown()


def test_four_physical_sources_with_identical_can_ids_survive_recording_replay(
    tmp_path,
):
    database = tmp_path / "four-channel-roundtrip.sqlite3"
    recorded = GuiController(
        start_timers=False,
        recording_audit_path=tmp_path / "record-audit.jsonl",
    )
    session_id = recorded.start_recording(database, note="four physical channels")
    frames = tuple(
        CanFrame(
            0x02F4,
            bytes((0x90 + slot, 0x01, 0xA0, 0x0F, 50 + slot)),
            timestamp=10.0 + slot / 1000,
            channel=slot % 2,
            source="canalyst2",
            source_device=f"SN-{slot // 2}",
            device_slot=slot,
        )
        for slot in range(4)
    )
    recorded.inject_frames(frames)
    recorded.drain_once(time_budget_ms=100)
    recorded.stop_recording()
    recorded.shutdown()

    replayed = GuiController(start_timers=False)
    replayed.start_replay(database, session_id=session_id, speed=1_000.0)
    replayed._source_thread.join(1.0)
    replayed._replay_worker.join(1.0)
    replayed.drain_once(time_budget_ms=100)

    assert replayed.pipeline.detected_addresses == (0, 1, 2, 3)
    assert [
        replayed.pipeline.snapshot(slot).signals["SOC"].value
        for slot in range(4)
    ] == [50, 51, 52, 53]
    assert replayed.slot_source(0) == ("SN-0", 0)
    assert replayed.slot_source(3) == ("SN-1", 1)
    replayed.shutdown()


def test_controller_requires_explicit_consent_for_dbc_mismatch(tmp_path):
    controller = GuiController(start_timers=False)
    database, session_id = create_sqlite_replay(
        controller, tmp_path, dbc_hash="f" * 64
    )

    with pytest.raises(DbcMismatchError):
        controller.start_replay(database, session_id=session_id)

    controller.start_replay(
        database,
        session_id=session_id,
        speed=1000.0,
        allow_dbc_mismatch=True,
    )
    controller._source_thread.join(1)
    controller.shutdown()


def test_controller_blocks_replaying_active_recording_database(tmp_path):
    controller = GuiController(
        start_timers=False,
        recording_audit_path=tmp_path / "active-recording-audit.jsonl",
    )
    database = tmp_path / "active.sqlite3"
    controller.start_recording(database)

    with pytest.raises(RuntimeError, match="currently being recorded"):
        controller.start_replay(database)

    controller.stop_recording()
    controller.shutdown()


def test_recording_audit_failure_does_not_stop_sqlite_recording(tmp_path):
    audit_directory = tmp_path / "audit-is-a-directory"
    audit_directory.mkdir()
    controller = GuiController(
        start_timers=False,
        recording_audit_path=audit_directory,
    )
    database = tmp_path / "session.sqlite3"

    controller.start_recording(database)
    controller.inject_frames(build_demo_frames(time(), 1))
    controller.drain_once(time_budget_ms=100)
    result = controller.stop_recording()

    assert result is not None
    assert result.stats.frames_written > 0
    assert RecordingReader(database).session(result.session_id).is_finalized is True
    controller.shutdown()


def test_recorder_error_retains_failed_session_details(tmp_path, monkeypatch):
    audit_path = tmp_path / "recording-audit.jsonl"
    controller = GuiController(
        start_timers=False,
        recording_audit_path=audit_path,
    )
    database = tmp_path / "failed.sqlite3"
    session_id = controller.start_recording(database)
    recorder = controller._recorder
    assert recorder is not None
    monkeypatch.setattr(controller, "_stop_failed_recorder", lambda *_args: None)
    errors = []
    controller.error_raised.connect(errors.append)

    controller._handle_recorder_error(RecorderWriteError("disk full"))

    state = controller.recording_state
    assert state.active is False
    assert state.database_path == database
    assert state.session_id == session_id
    assert state.stop_reason == "error"
    assert state.message == "disk full"
    assert errors == ["数据记录已停止：disk full"]
    rows = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [row["stage"] for row in rows] == ["started", "failed"]
    assert rows[-1]["details"]["error"] == "disk full"
    recorder.stop()
    controller.shutdown()
