"""
MGF Radar V2 — Main Window (VisPy + PyQtGraph + PySide6)
Polar plot rendered via VisPy OpenGL for hardware-locked aspect ratio.
Time domain and FFT rendered via PyQtGraph for scientific axis control.
Includes Waterfall, Orbit, Coil Alignment Routine, Speed Ramp Editor, and Session Manager.
"""
import sys
import time
import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QTabWidget
from PySide6.QtCore import QTimer, Qt, Slot

from .. import protocol
from ..analysis import Analyzer
from .. import session

from .plot_waterfall import WaterfallPlotWidget
from .plot_orbit import OrbitPlotWidget
from .alignment import CoilAlignmentWidget
from .ramp_editor import RampEditorWidget

from .control_panel import ControlPanelWidget
from .status_bar import StatusBarWidget
from .plot_radar import RadarPlotWidget
from .plot_linear import LinearPlotWidget
from .plot_fft import FftPlotWidget

pg.setConfigOption('background', '#282c34')
pg.setConfigOption('foreground', 'd')
pg.setConfigOptions(antialias=False)

class MainWindowVispy(QMainWindow):
    def __init__(self, conn, engine, settings):
        super().__init__()
        self.conn = conn
        self.engine = engine
        self.settings = settings
        self.analyzer = Analyzer()

        self.setWindowTitle("MGF Radar V2 — Order Analysis")
        self.resize(1400, 900)

        # SPS counter state
        self._last_sps_time = time.time()
        self._last_sps_count = 0

        self._build_ui()

        self.timer = QTimer()
        self.timer.timeout.connect(self.update_plots)
        self.timer.start(16)  # ~60 FPS

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(5, 5, 5, 5)

        self.setStyleSheet("""
            QWidget { background-color: #282c34; color: white; font-family: Segoe UI; }
            QGroupBox { border: 1px solid #5c6370; border-radius: 5px;
                        margin-top: 12px; padding-top: 15px; font-weight: bold; }
            QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; top: 0px; left: 10px;
                               color: #61afef; background-color: #282c34; padding: 0 5px; }
            QLineEdit, QComboBox { background-color: #3b4048; border: 1px solid #5c6370;
                                   padding: 5px; color: white; border-radius: 3px; }
            QPushButton { background-color: #616a6b; border: none; padding: 8px;
                          border-radius: 4px; min-width: 60px; }
            QPushButton:hover { background-color: #7f8c8d; }
            QPushButton#ServoBtn.on  { background-color: #98c379; color: black; }
            QPushButton#ServoBtn.off { background-color: #616a6b; }
            QTextEdit { background-color: #21252b; border: none;
                        font-family: Consolas; font-size: 9pt; }
            QLabel#LiveVal { font-family: 'Consolas', monospace;
                             font-size: 24pt; font-weight: bold; color: #98c379; }
            QLabel#LiveEnc { font-family: 'Consolas', monospace;
                             font-size: 16pt; color: #e5c07b; }
            QTabWidget::pane { border: 1px solid #5c6370; background-color: #282c34; }
            QTabBar::tab { background: #21252b; border: 1px solid #5c6370; padding: 8px 12px; min-width: 100px; }
            QTabBar::tab:selected { background: #282c34; border-bottom-color: #282c34; font-weight: bold; color: #61afef; }
            QTabBar::tab:hover { background: #3b4048; }
            QSlider::groove:horizontal { border: 1px solid #5c6370; height: 8px; background: #21252b; border-radius: 4px; }
            QSlider::handle:horizontal { background: #61afef; border: 1px solid #5c6370; width: 18px; margin: -5px 0; border-radius: 9px; }
            QSlider::handle:horizontal:hover { background: #98c379; }
        """)

        splitter = QSplitter(Qt.Horizontal)
        root.addWidget(splitter)

        # ---- LEFT PANEL (Control Panel & Status Bar) ----
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.control_panel = ControlPanelWidget(self)
        left_layout.addWidget(self.control_panel)

        self.status_bar = StatusBarWidget(self.engine)
        left_layout.addWidget(self.status_bar)

        left_panel.setFixedWidth(360)
        splitter.addWidget(left_panel)

        # ---- RIGHT PANEL (Tabs) ----
        right_panel = QWidget()
        right_lay = QVBoxLayout(right_panel)
        right_lay.setContentsMargins(0, 0, 0, 0)
        
        self.tabs = QTabWidget()
        right_lay.addWidget(self.tabs)

        # Tab 1: Dashboard (Splitter: Polar + Time + FFT)
        dashboard_widget = QWidget()
        dash_lay = QVBoxLayout(dashboard_widget)
        dash_lay.setContentsMargins(0, 0, 0, 0)
        
        splitter_p = QSplitter(Qt.Vertical)
        dash_lay.addWidget(splitter_p)

        self.plot_radar = RadarPlotWidget()
        splitter_p.addWidget(self.plot_radar)

        self.plot_linear = LinearPlotWidget()
        splitter_p.addWidget(self.plot_linear)

        self.plot_fft = FftPlotWidget()
        splitter_p.addWidget(self.plot_fft)

        splitter_p.setSizes([400, 250, 250])
        self.tabs.addTab(dashboard_widget, "Dashboard")
        
        # Tab 2: Waterfall / Spectrogram
        self.waterfall_widget = WaterfallPlotWidget()
        self.tabs.addTab(self.waterfall_widget, "Waterfall / Spectrogram")
        
        # Tab 3: Orbit (X-Y)
        self.orbit_widget = OrbitPlotWidget()
        self.tabs.addTab(self.orbit_widget, "Orbit (X-Y)")
        
        # Tab 4: Coil Alignment
        self.alignment_widget = CoilAlignmentWidget(self.engine)
        self.tabs.addTab(self.alignment_widget, "Coil Alignment")
        
        # Tab 5: Ramp Editor
        self.ramp_widget = RampEditorWidget(self.conn)
        self.tabs.addTab(self.ramp_widget, "Ramp Editor")

        splitter.addWidget(right_panel)

    def log(self, msg: str):
        self.status_bar.log(msg)

    def closeEvent(self, event):
        self.conn.disconnect()
        event.accept()

    @Slot()
    def update_plots(self):
        # Update active offset label occasionally if it changes outside
        if hasattr(self, 'alignment_widget'):
            self.alignment_widget.lbl_active_offset.setText(f"Active Offset: {self.engine.phase_offset_deg:.2f}°")

        # 1. Update data buffers
        if self.engine.replay_mode:
            if self.control_panel.replay_playing:
                # 60 FPS update, step index
                dt = 1.0 / 60.0
                step_size = int(self.engine.replay_rate_sps * dt * self.control_panel.replay_speed_mult)
                if step_size < 1:
                    step_size = 1
                actual = self.engine.step_replay(step_size)
                if actual > 0:
                    self.control_panel.replay_slider.blockSignals(True)
                    self.control_panel.replay_slider.setValue(self.engine.replay_idx)
                    self.control_panel.replay_slider.blockSignals(False)
                else:
                    self.control_panel.toggle_replay_play(False)
        else:
            self.engine.process_queue(self.conn.rx_queue)
            if getattr(self.engine, 'current_adc_config', None) is not None:
                self.control_panel.synchronize_ui(self.engine.current_adc_config)
                self.engine.current_adc_config = None

        now = time.time()

        # SPS counter (update every 0.5 s)
        if now - self._last_sps_time >= 0.5:
            if self.engine.total_samples_received < self._last_sps_count:
                self._last_sps_count = 0
            sps = (self.engine.total_samples_received - self._last_sps_count) / (now - self._last_sps_time)
            self.status_bar.lbl_stats.setText(f"Rate: {sps:.0f} SPS")
            self._last_sps_time = now
            self._last_sps_count = self.engine.total_samples_received

        # Live labels
        mode_voltage = self.control_panel.cb_mode.currentText() == "Voltage (V)"
        if mode_voltage:
            self.status_bar.lbl_live_val.setText(f"{self.engine.last_voltage:+.8f} V")
        else:
            self.status_bar.lbl_live_val.setText(f"{int(self.engine.last_raw)} RAW")
            
        min_v = self.engine.min_voltage if self.engine.min_voltage is not None else 0.0
        max_v = self.engine.max_voltage if self.engine.max_voltage is not None else 0.0
        min_r = self.engine.min_raw if self.engine.min_raw is not None else 0
        max_r = self.engine.max_raw if self.engine.max_raw is not None else 0
            
        self.status_bar.lbl_minmax_v.setText(
            f"Voltage Min: {min_v:+.5f} | Max: {max_v:+.5f}")
        self.status_bar.lbl_minmax_r.setText(
            f"Raw Min: {min_r} | Max: {max_r}")
        self.status_bar.lbl_live_enc.setText(f"Enc: {int(self.engine.current_angle_deg * 10):05d}")

        # Fetch data
        enc, adc = self.engine.get_latest_data(20000)
        if len(adc) == 0:
            return

        rate = 2400.0
        try:
            rate = float(self.control_panel.cb_rate.currentText().split()[0])
        except (ValueError, IndexError):
            pass

        # --- Time Domain ---
        try:
            window_s = float(self.control_panel.cb_time_window.currentText().replace("s", ""))
        except Exception:
            window_s = 3.0
        self.plot_linear.update_data(adc, rate, window_s)

        # --- Orbit ---
        self.orbit_widget.update_data(adc)

        # --- Polar ---
        polar_bins = self.engine.get_polar_data()
        self.plot_radar.update_data(polar_bins, self.engine.current_angle_deg, mode_voltage)

        # --- FFT / Order ---
        if len(adc) > 1024:
            orders, mag = self.analyzer.perform_fft(
                adc, rate, max(0.1, self.engine.motor_speed))
            self.plot_fft.update_data(orders, mag)
            if len(orders) > 0:
                self.waterfall_widget.update_data(orders, mag)
