import numpy as np
import pyqtgraph as pg

class LinearPlotWidget(pg.PlotWidget):
    def __init__(self, parent=None):
        super().__init__(parent, title="Time Domain (5 s)")
        self.showGrid(x=True, y=True, alpha=0.3)
        self.setLabel('left', 'Voltage (V) / Raw')
        self.setLabel('bottom', 'Time (s)')
        self.setMouseEnabled(x=False, y=True)
        self.curve_linear = self.plot(pen=pg.mkPen('#e5c07b', width=1))

    def update_data(self, adc, rate, window_s=3.0):
        n = min(len(adc), int(window_s * rate))
        if n == 0:
            return
        adc_win = adc[-n:]
        x_lin = np.linspace(0, len(adc_win) / rate, len(adc_win), dtype=np.float32)
        self.curve_linear.setData(x_lin, adc_win)
        self.setTitle(f"Time Domain ({window_s} s)")
