"""
Orbit Plot Widget for MGF Radar V2.
Generates a pseudo-orbit plot (X-Y trajectory) using FFT-based Hilbert transform for single-channel data.
"""
import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import QWidget, QVBoxLayout

class OrbitPlotWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.plot_widget = pg.PlotWidget(title="Shaft Orbit (X-Y)")
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setAspectLocked(True) # Ensure circle is circular
        
        # Center crosshairs
        self.plot_widget.addLine(x=0, pen=pg.mkPen('#5c6370', style=pg.QtCore.Qt.DashLine))
        self.plot_widget.addLine(y=0, pen=pg.mkPen('#5c6370', style=pg.QtCore.Qt.DashLine))
        
        # Trajectory curve
        self.curve = self.plot_widget.plot(pen=pg.mkPen('#61afef', width=1.5))
        
        layout.addWidget(self.plot_widget)
        
    def _compute_hilbert(self, data):
        """Compute the imaginary part of the analytical signal using FFT."""
        n = len(data)
        if n < 8:
            return np.zeros_like(data)
            
        f = np.fft.fft(data)
        h = np.zeros(n)
        if n % 2 == 0:
            h[0] = h[n // 2] = 1.0
            h[1:n // 2] = 2.0
        else:
            h[0] = 1.0
            h[1:(n + 1) // 2] = 2.0
            
        analytic = np.fft.ifft(f * h)
        return np.imag(analytic)
        
    def update_data(self, adc_data):
        """Update Orbit plot using the latest window of ADC data."""
        if len(adc_data) < 256:
            return
            
        # Limit to last 2000 points for a clear trail representation
        n = min(len(adc_data), 2000)
        win = adc_data[-n:]
        
        # Remove DC offset (center around 0,0)
        x = win - np.mean(win)
        
        # Calculate orthogonal Y component using Hilbert transform
        y = self._compute_hilbert(x)
        
        # Update curve
        self.curve.setData(x, y)
