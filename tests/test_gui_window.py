import os
import sqlite3
from time import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from bms_can_monitor.canio.events import CanEvent, CanEventType
from bms_can_monitor.data import BmsSignalKey, SessionMetadata, SessionRecorder
from bms_can_monitor.gui.controller import GuiController, RecordingState, SourceState
from bms_can_monitor.gui.demo import build_demo_frames
from bms_can_monitor.gui.app import configure_application, create_application
from bms_can_monitor.gui.main_window import MainWindow
from bms_can_monitor.gui.replay_dialog import ReplayOptionsDialog
from bms_can_monitor.protocol import CanFrame


def test_main_window_builds_and_refreshes_offscreen():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    window.show()
    controller.inject_frames(build_demo_frames(time(), 3))
    controller.drain_once(time_budget_ms=100)
    app.processEvents()

    assert window.tabs.count() == 5
    assert window.bms_overview_tabs.count() == 3
    assert tuple(window.bms_dashboards) == (0, 1, 2)
    assert window.waveform_panel.selected_addresses == (0, 1, 2)
    assert len(window.waveform_panel._curves) == 9
    assert [
        window.bms_overview_tabs.tabText(index)
        for index in range(window.bms_overview_tabs.count())
    ] == ["BMS 0", "BMS 1", "BMS 2"]
    assert window.tabs.isTabEnabled(window.control_tab_index) is False
    assert window.control_action.isChecked() is False
    assert window.signal_model.rowCount() > 0
    assert window.cell_model.rowCount() == 16
    assert window.frame_model.rowCount() > 0
    assert window.voltage_metric.value_label.text().endswith(" V")
    assert window.temperature_metric.value_label.text().endswith(" °C")
    assert window.remaining_capacity_metric.value_label.text().endswith(" Ah")
    assert window.full_charge_capacity_metric.value_label.text().endswith(" Ah")
    assert window.cycle_capacity_metric.value_label.text().endswith(" Ah")
    assert window.cycle_count_metric.value_label.text().endswith(" 次")
    assert "#b42318" in window.delta_metric.high_value_label.styleSheet()
    assert "#13705a" in window.delta_metric.low_value_label.styleSheet()
    assert (
        window.bms_dashboards[0].voltage_metric.value_label.text()
        != window.bms_dashboards[1].voltage_metric.value_label.text()
    )
    assert (
        window.bms_dashboards[0].temperature_metric.value_label.text()
        != window.bms_dashboards[2].temperature_metric.value_label.text()
    )
    assert window.size().width() >= window.minimumWidth()

    dashboard = window.bms_dashboards[0]
    metric_widgets = (
        dashboard.voltage_metric,
        dashboard.current_metric,
        dashboard.soc_metric,
        dashboard.soh_metric,
        dashboard.delta_metric,
        dashboard.temperature_metric,
        dashboard.remaining_capacity_metric,
        dashboard.full_charge_capacity_metric,
        dashboard.cycle_capacity_metric,
        dashboard.cycle_count_metric,
    )
    for width, height in ((1024, 680), (1440, 900)):
        window.resize(width, height)
        app.processEvents()
        assert all(
            widget.width() > 0 and widget.height() > 0 for widget in metric_widgets
        )
        assert all(
            not first.geometry().intersects(second.geometry())
            for index, first in enumerate(metric_widgets)
            for second in metric_widgets[index + 1 :]
        )

    window.close()
    app.processEvents()


def test_main_window_creates_and_clears_five_bms_dashboards():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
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

    assert tuple(window.bms_dashboards) == (0, 1, 2, 3, 4)
    assert window.bms_overview_tabs.count() == 5

    window._clear_data()
    app.processEvents()
    assert tuple(window.bms_dashboards) == (0,)
    assert window.bms_dashboards[0].signal_model.rowCount() == 0
    assert window.waveform_panel.selected_addresses == ()
    assert window.waveform_panel._curves == {}

    window.close()
    app.processEvents()


def test_multi_channel_mode_defaults_to_one_box_and_can_enable_four_endpoints(
    monkeypatch,
):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    captured = []
    monkeypatch.setattr(
        controller,
        "connect_live_channels",
        lambda sources: captured.append(tuple(sources)),
    )

    window._connect_live()

    assert window.four_channel_check.isChecked() is True
    assert len(captured) == 1
    sources = captured[0]
    assert [source.device_slot for source in sources] == [0, 1]
    assert [
        (source.bus.device_index, source.bus.channel) for source in sources
    ] == [(0, 0), (0, 1)]

    window.multi_enabled_checks[2].setChecked(True)
    window.multi_enabled_checks[3].setChecked(True)
    window._connect_live()

    sources = captured[1]
    assert [source.device_slot for source in sources] == [0, 1, 2, 3]
    assert [
        (source.bus.device_index, source.bus.channel) for source in sources
    ] == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert all(source.bus.device_address == 0 for source in sources)
    window.close()
    app.processEvents()


def test_connection_panel_hides_inactive_and_advanced_settings():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    window.show()
    app.processEvents()

    assert window.multi_source_panel.isVisible() is True
    assert window.device_index_spin.isVisible() is False
    assert window.channel_combo.isVisible() is False
    assert window.address_spin.isVisible() is False
    assert window.advanced_panel.isVisible() is False

    window.four_channel_check.setChecked(False)
    app.processEvents()
    assert window.multi_source_panel.isVisible() is False
    assert window.device_index_spin.isVisible() is True
    assert window.channel_combo.isVisible() is True
    assert window.address_spin.isVisible() is True

    window.advanced_toggle.setChecked(True)
    app.processEvents()
    assert window.advanced_panel.isVisible() is True
    assert window.mode_combo.isVisible() is True
    assert window.dll_path_edit.isVisible() is True
    window.close()
    app.processEvents()


def test_replay_options_are_requested_after_file_selection(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    replay_path = tmp_path / "frames.csv"
    started = []
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(replay_path), ""),
    )

    def accept_options(dialog):
        dialog.speed_spin.setValue(5.0)
        dialog.loop_check.setChecked(True)
        return ReplayOptionsDialog.DialogCode.Accepted

    monkeypatch.setattr(ReplayOptionsDialog, "exec", accept_options)
    monkeypatch.setattr(
        controller,
        "start_replay",
        lambda *args, **kwargs: started.append((args, kwargs)),
    )

    window._open_replay()

    assert len(started) == 1
    assert started[0][0] == (replay_path,)
    assert started[0][1]["speed"] == 5.0
    assert started[0][1]["loop"] is True
    assert window._replay_speed == 5.0
    assert window._replay_loop is True
    window.close()
    app.processEvents()


def test_four_physical_sources_label_dashboards_by_slot_and_channel():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    frames = tuple(
        CanFrame(
            0x02F4,
            bytes.fromhex("90 01 A0 0F 32"),
            timestamp=time() + slot / 1000,
            channel=slot % 2,
            source="canalyst2",
            source_device=f"SN-{slot // 2}",
            device_slot=slot,
        )
        for slot in range(4)
    )

    controller.inject_frames(frames)
    controller.drain_once(time_budget_ms=100)
    app.processEvents()

    assert [
        window.bms_overview_tabs.tabText(index)
        for index in range(window.bms_overview_tabs.count())
    ] == [
        "BMS 1 · CAN1",
        "BMS 2 · CAN2",
        "BMS 3 · CAN1",
        "BMS 4 · CAN2",
    ]
    assert window.bms_overview_tabs.tabToolTip(0) == "SN-0 / CAN1"
    assert window.bms_overview_tabs.tabToolTip(3) == "SN-1 / CAN2"
    window.close()
    app.processEvents()


def test_replay_finish_keeps_last_waveform_visible():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    try:
        controller._set_source_state(
            SourceState("replay", "离线回放中", active=True)
        )
        controller.inject_frames(
            [
                CanFrame(
                    0x02F4,
                    bytes.fromhex("99 01 A0 0F 00"),
                    timestamp=10.0,
                )
            ]
        )
        controller.drain_once(time_budget_ms=100)
        app.processEvents()
        window.waveform_panel.refresh()
        key = BmsSignalKey(0, "BattVolt")
        before_x, before_y = window.waveform_panel._curves[key].getData()

        controller._enqueue_event(
            CanEvent(CanEventType.REPLAY_FINISHED, "CAN replay finished")
        )
        controller.drain_once(time_budget_ms=100)
        app.processEvents()

        assert controller.source_state.mode == "idle"
        assert window.waveform_panel.selected_addresses == (0,)
        assert key in window.waveform_panel._curves
        after_x, after_y = window.waveform_panel._curves[key].getData()
        assert list(after_x) == list(before_x)
        assert list(after_y) == list(before_y)
        assert list(after_y) == pytest.approx([40.9])
    finally:
        window.close()
        app.processEvents()


def test_unfinalized_recording_requires_confirmation_before_replay(
    tmp_path, monkeypatch
):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    database = tmp_path / "unfinalized.sqlite3"
    recorder = SessionRecorder(database)
    session_id = recorder.start(SessionMetadata(started_at=1.0))
    recorder.record_frame(
        CanFrame(0x02F4, bytes.fromhex("13 01 D7 11 33"), timestamp=2.0)
    )
    recorder.stop(ended_at=3.0)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE sessions SET ended_at = NULL WHERE id = ?", (session_id,)
        )

    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    warnings = []
    started = []
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(database), ""),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *args, **kwargs: (
            warnings.append((args, kwargs)) or QMessageBox.StandardButton.No
        ),
    )
    monkeypatch.setattr(
        controller,
        "start_replay",
        lambda *args, **kwargs: started.append((args, kwargs)),
    )
    try:
        window._open_replay()

        assert len(warnings) == 1
        assert "-wal/-shm" in warnings[0][0][2]
        assert started == []
    finally:
        window.close()
        app.processEvents()


def test_close_confirmation_cancel_keeps_window_running(monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller)
    prompts = []
    shutdown_calls = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: (
            prompts.append((args, kwargs)) or QMessageBox.StandardButton.No
        ),
    )
    monkeypatch.setattr(controller, "shutdown", lambda: shutdown_calls.append(True))

    event = QCloseEvent()
    window.closeEvent(event)

    assert event.isAccepted() is False
    assert window.waveform_timer.isActive() is True
    assert shutdown_calls == []
    assert len(prompts) == 1
    assert prompts[0][0][1] == "确认退出"
    assert prompts[0][0][4] == QMessageBox.StandardButton.No
    window.waveform_timer.stop()


def test_stop_recording_confirmation_cancel_keeps_recording(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    database = tmp_path / "active-recording.sqlite3"
    state = RecordingState(True, database, 17)
    controller._recording_state = state
    window._apply_recording_state(state)
    prompts = []
    stop_calls = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: (
            prompts.append((args, kwargs)) or QMessageBox.StandardButton.No
        ),
    )
    monkeypatch.setattr(
        controller, "stop_recording", lambda: stop_calls.append(True)
    )

    window.record_action.trigger()

    assert window.record_action.isChecked() is True
    assert stop_calls == []
    assert len(prompts) == 1
    assert prompts[0][0][1] == "确认停止记录"
    assert "#17" in prompts[0][0][2]
    assert str(database) in prompts[0][0][2]
    assert prompts[0][0][4] == QMessageBox.StandardButton.No
    window.waveform_timer.stop()


def test_stop_recording_confirmation_accepts_and_stops_once(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller, confirm_on_close=False)
    state = RecordingState(True, tmp_path / "active-recording.sqlite3", 18)
    controller._recording_state = state
    window._apply_recording_state(state)
    stop_calls = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        controller, "stop_recording", lambda: stop_calls.append(True)
    )

    window.record_action.trigger()

    assert window.record_action.isChecked() is False
    assert stop_calls == [True]
    window.waveform_timer.stop()


def test_close_confirmation_accepts_and_shuts_down_once(monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    controller = GuiController(start_timers=False)
    window = MainWindow(controller)
    shutdown_calls = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(controller, "shutdown", lambda: shutdown_calls.append(True))

    event = QCloseEvent()
    window.closeEvent(event)

    assert event.isAccepted() is True
    assert window.waveform_timer.isActive() is False
    assert shutdown_calls == [True]


def test_smoke_test_window_disables_close_confirmation():
    app, window = create_application(["--smoke-test"])

    assert window._confirm_on_close is False

    window.close()
    app.processEvents()
