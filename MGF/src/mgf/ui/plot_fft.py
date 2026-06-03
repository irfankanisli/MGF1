import pyqtgraph as pg

class FftPlotWidget(pg.PlotWidget):
    def __init__(self, parent=None):
        super().__init__(parent, title="Order Analysis")
        self.showGrid(x=True, y=True, alpha=0.3)
        self.setLabel('left', 'Magnitude')
        self.setLabel('bottom', 'Order (Freq / Speed)')
        self.setLogMode(x=False, y=True)
        self.setXRange(0, 30)
        self.curve_fft = self.plot(pen=pg.mkPen('#c678dd', width=1))

    def update_data(self, orders, mag):
        if len(orders) > 0:
            self.curve_fft.setData(orders, mag)
