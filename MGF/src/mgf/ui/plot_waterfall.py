"""
Waterfall (Spectrogram) Plot Widget for MGF Radar V2.
Displays order spectrum magnitude over time as a 2D heatmap.
"""
import numpy as np
import pyqtgraph as pg
from PySide6.QtWidgets import QWidget, QVBoxLayout

class WaterfallPlotWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.plot_widget = pg.PlotWidget()
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setLabel('bottom', 'Order')
        self.plot_widget.setLabel('left', 'History (Frames)')
        
        # Add ImageItem for spectrogram
        self.img = pg.ImageItem()
        self.plot_widget.addItem(self.img)
        
        # Apply a nice color map (e.g., 'viridis' or 'inferno')
        colormap = pg.colormap.get('viridis')
        self.img.setLookupTable(colormap.getLookupTable())
        
        # Configure axes mapping: X scale goes up to order 30, Y scale goes to 100 frames
        self.history_len = 100
        self.num_bins = 256
        self.max_order = 30.0
        
        self.data = np.zeros((self.num_bins, self.history_len), dtype=np.float32)
        self.display_buf = np.zeros((self.num_bins, self.history_len), dtype=np.float32)
        self.write_index = 0
        
        # Transform the image boundaries to align with scientific plot axes
        rect = pg.QtCore.QRectF(0, 0, self.max_order, self.history_len)
        self.img.setRect(rect)
        
        self.plot_widget.setXRange(0, self.max_order)
        self.plot_widget.setYRange(0, self.history_len)
        
        layout.addWidget(self.plot_widget)
        
    def update_data(self, orders, mag):
        """Update spectrogram with latest FFT frame using circular buffer."""
        if len(orders) == 0 or len(mag) == 0:
            return
            
        # Interpolate/resample magnitudes to our fixed bin size (0 to 30 orders)
        order_bins = np.linspace(0, self.max_order, self.num_bins)
        resampled_mag = np.interp(order_bins, orders, mag, left=0.0, right=0.0)
        
        # Write new column at the circular write index
        self.data[:, self.write_index] = np.log10(np.clip(resampled_mag, 1e-6, None) * 1e4 + 1.0)
        
        # Re-assemble display buffer so index 0 is newest, going back in time
        k = self.write_index
        self.display_buf[:, :k+1] = self.data[:, k::-1]
        self.display_buf[:, k+1:] = self.data[:, :k:-1]
        
        self.img.setImage(self.display_buf, autoLevels=True)
        
        # Advance write index
        self.write_index = (self.write_index + 1) % self.history_len
        
    def clear(self):
        """Clear the waterfall history."""
        self.data.fill(0.0)
        self.display_buf.fill(0.0)
        self.write_index = 0
        self.img.setImage(self.display_buf, autoLevels=True)
