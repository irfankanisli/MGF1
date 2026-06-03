"""
Rotating Coil Alignment Widget for MGF Radar V2.
Calculates the angular offset between the rotating coil and the incremental encoder,
plots raw measurement points vs encoder angle, and overlays the fitted dipole sine wave.
"""
import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QGroupBox, QLabel, 
    QComboBox, QPushButton, QGridLayout
)
from PySide6.QtCore import QTimer, Slot

class CoilAlignmentWidget(QWidget):
    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        
        self.setStyleSheet("""
            QGroupBox { border: 1px solid #5c6370; border-radius: 5px; margin-top: 12px; padding-top: 15px; font-weight: bold; }
            QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; top: 0px; left: 10px; color: #61afef; background-color: #282c34; padding: 0 5px; }
            QLabel { font-weight: normal; }
            QComboBox { background-color: #3b4048; border: 1px solid #5c6370; padding: 5px; color: white; border-radius: 3px; }
            QPushButton { background-color: #616a6b; border: none; padding: 8px; border-radius: 4px; color: white; }
            QPushButton:hover { background-color: #7f8c8d; }
            QPushButton#ScanBtn { background-color: #61afef; color: black; font-weight: bold; padding: 10px; }
            QPushButton#ScanBtn:hover { background-color: #8cc3f2; }
            QPushButton#ApplyBtn { background-color: #98c379; color: black; font-weight: bold; }
            QPushButton#ApplyBtn:hover { background-color: #a6d88c; }
        """)
        
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        # ---- LEFT PANEL: CONTROLS & NUMERICS ----
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(5, 5, 5, 5)
        left_panel.setFixedWidth(400)
        
        # Guidance Note
        grp_guidance = QGroupBox("Guide")
        lay_guide = QVBoxLayout(grp_guidance)
        lbl_guide = QLabel(
            "1. Rotate the coil at a constant speed (e.g. 2.0 Hz).\n"
            "2. Click 'Start Alignment Scan' to capture data.\n"
            "3. Click 'Apply Alignment Offset' to lock in the phase offset."
        )
        lbl_guide.setWordWrap(True)
        lay_guide.addWidget(lbl_guide)
        left_layout.addWidget(grp_guidance)
        
        # Settings
        grp_settings = QGroupBox("Alignment Settings")
        lay_set = QGridLayout(grp_settings)
        lay_set.addWidget(QLabel("Method:"), 0, 0)
        self.cb_method = QComboBox()
        self.cb_method.addItems(["1X Harmonic (Dipole Phase)", "Peak Voltage"])
        lay_set.addWidget(self.cb_method, 0, 1)
        left_layout.addWidget(grp_settings)
        
        # Actions
        self.btn_scan = QPushButton("START ALIGNMENT SCAN")
        self.btn_scan.setObjectName("ScanBtn")
        self.btn_scan.clicked.connect(self.start_scan)
        left_layout.addWidget(self.btn_scan)
        
        # Outputs
        grp_out = QGroupBox("Calculated Offset")
        lay_out = QVBoxLayout(grp_out)
        self.lbl_calc_offset = QLabel("Calculated Offset: —")
        self.lbl_calc_offset.setStyleSheet("font-weight: bold; font-size: 12pt; color: #61afef;")
        self.lbl_fit_amp = QLabel("Fit Amplitude: —")
        self.lbl_active_offset = QLabel(f"Active Offset: {self.engine.phase_offset_deg:.2f}°")
        self.lbl_active_offset.setStyleSheet("font-weight: bold; font-size: 10pt; color: #e5c07b;")
        
        lay_out.addWidget(self.lbl_calc_offset)
        lay_out.addWidget(self.lbl_fit_amp)
        lay_out.addWidget(self.lbl_active_offset)
        
        self.btn_apply = QPushButton("Apply Alignment Offset")
        self.btn_apply.setObjectName("ApplyBtn")
        self.btn_apply.clicked.connect(self.apply_offset)
        self.btn_apply.setEnabled(False)
        
        self.btn_reset = QPushButton("Reset Alignment (0°)")
        self.btn_reset.clicked.connect(self.reset_offset)
        
        lay_out.addWidget(self.btn_apply)
        lay_out.addWidget(self.btn_reset)
        left_layout.addWidget(grp_out)
        
        left_layout.addStretch()
        main_layout.addWidget(left_panel)
        
        # ---- RIGHT PANEL: GRAPH VIEW ----
        self.plot_widget = pg.PlotWidget(title="Coil Signal vs. Encoder Angle")
        self.plot_widget.setLabel('bottom', 'Encoder Angle (deg)')
        self.plot_widget.setLabel('left', 'Signal Amplitude')
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setXRange(0, 360)
        
        # Curves
        self.raw_scatter = self.plot_widget.plot(pen=None, symbol='o', symbolSize=3, symbolBrush='#61afef')
        self.fit_curve = self.plot_widget.plot(pen=pg.mkPen('#e06c75', width=2))
        
        main_layout.addWidget(self.plot_widget)
        
        # Timer for scan accumulation
        self.scan_timer = QTimer(self)
        self.scan_timer.setSingleShot(True)
        self.scan_timer.timeout.connect(self.finish_scan)
        
        self.calculated_offset = 0.0
        self.fitted_amp = 0.0
        
    def start_scan(self):
        self.btn_scan.setText("SCANNING (2s)...")
        self.btn_scan.setEnabled(False)
        self.btn_apply.setEnabled(False)
        
        # Reset labels
        self.lbl_calc_offset.setText("Calculated Offset: Calculating...")
        self.lbl_fit_amp.setText("Fit Amplitude: —")
        
        # Run scan timer for 2 seconds to gather rotating coil data
        self.scan_timer.start(2000)
        
    def finish_scan(self):
        self.btn_scan.setText("START ALIGNMENT SCAN")
        self.btn_scan.setEnabled(True)
        
        # Fetch last 5000 points of raw data from the engine
        enc, adc = self.engine.get_latest_data(5000)
        if len(adc) < 100:
            self.lbl_calc_offset.setText("Calculated Offset: Insufficient data")
            return
            
        # Standardize: make sure we use raw angles (subtract active offset to get raw coordinates)
        raw_enc = (enc + self.engine.phase_offset_deg) % 360.0
        
        # Math fitting
        dc = np.mean(adc)
        rads = np.radians(raw_enc)
        y_centered = adc - dc
        
        method = self.cb_method.currentText()
        if "1X Harmonic" in method:
            # Fourier integration of first harmonic
            a1 = np.sum(y_centered * np.cos(rads))
            b1 = np.sum(y_centered * np.sin(rads))
            phi_rad = np.arctan2(b1, a1)
            self.calculated_offset = np.degrees(phi_rad) % 360.0
            self.fitted_amp = 2.0 * np.sqrt(a1**2 + b1**2) / len(adc)
        else:
            # Peak value alignment
            max_idx = np.argmax(adc)
            self.calculated_offset = raw_enc[max_idx]
            self.fitted_amp = np.max(adc) - dc
            phi_rad = np.radians(self.calculated_offset)
            
        self.lbl_calc_offset.setText(f"Calculated Offset: {self.calculated_offset:.2f}°")
        self.lbl_fit_amp.setText(f"Fit Amplitude: {self.fitted_amp:.4f}")
        
        # Enable Apply button
        self.btn_apply.setEnabled(True)
        
        # Plot raw points
        self.raw_scatter.setData(raw_enc, adc)
        
        # Plot fitted curve (0 to 360 deg)
        fit_x = np.linspace(0, 360, 360)
        fit_x_rad = np.radians(fit_x)
        fit_y = dc + self.fitted_amp * np.cos(fit_x_rad - phi_rad)
        self.fit_curve.setData(fit_x, fit_y)
        
    def apply_offset(self):
        self.engine.phase_offset_deg = self.calculated_offset
        self.lbl_active_offset.setText(f"Active Offset: {self.engine.phase_offset_deg:.2f}°")
        self.btn_apply.setEnabled(False)
        
        # Clear plots to indicate alignment is committed
        self.raw_scatter.setData([], [])
        self.fit_curve.setData([], [])
        self.lbl_calc_offset.setText("Calculated Offset: Committed")
        
    def reset_offset(self):
        self.engine.phase_offset_deg = 0.0
        self.calculated_offset = 0.0
        self.fitted_amp = 0.0
        self.lbl_active_offset.setText(f"Active Offset: 0.00°")
        self.lbl_calc_offset.setText("Calculated Offset: —")
        self.lbl_fit_amp.setText("Fit Amplitude: —")
        self.btn_apply.setEnabled(False)
        self.raw_scatter.setData([], [])
        self.fit_curve.setData([], [])
