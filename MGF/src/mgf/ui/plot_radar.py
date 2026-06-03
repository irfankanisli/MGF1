import numpy as np
from PySide6.QtWidgets import QWidget, QVBoxLayout
from vispy import scene

PLOT_RADIUS = 48.0

class RadarPlotWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.canvas = scene.SceneCanvas(keys='interactive', show=True, bgcolor='#282c34')
        self.canvas.native.setMinimumHeight(350)
        layout.addWidget(self.canvas.native)
        
        self.view = self.canvas.central_widget.add_view()
        self.view.camera = 'panzoom'
        self.view.camera.aspect = 1.0
        self.view.camera.rect = (-55, -55, 110, 110)
        
        self._init_radar_grid()

    def _init_radar_grid(self):
        grid_color = (1.0, 1.0, 1.0, 0.15)
        theta = np.linspace(0, 2 * np.pi, 200)
        for r in [12, 24, 36, 48]:
            pos = np.column_stack((r * np.cos(theta), r * np.sin(theta)))
            scene.visuals.Line(pos=pos, color=grid_color, parent=self.view.scene)
        for deg in range(0, 360, 30):
            rad = np.radians(deg)
            pos = np.array([[0, 0], [48 * np.cos(rad), 48 * np.sin(rad)]])
            scene.visuals.Line(pos=pos, color=grid_color, parent=self.view.scene)
            
        self.scatter_pos = scene.visuals.Markers(parent=self.view.scene)
        self.scatter_neg = scene.visuals.Markers(parent=self.view.scene)
        self.sweep_line = scene.visuals.Line(parent=self.view.scene,
                                              color='#98c379', width=2.0)

    def update_data(self, polar_bins, current_angle_deg, mode_voltage):
        theta = np.deg2rad(np.arange(360))
        max_val = 2.5 if mode_voltage else 2147483647.0
        radii = (np.abs(polar_bins) / max_val) * PLOT_RADIUS
        x_pol = radii * np.cos(theta)
        y_pol = radii * np.sin(theta)

        mask = polar_bins >= 0
        if np.any(mask):
            self.scatter_pos.set_data(
                np.column_stack((x_pol[mask], y_pol[mask])),
                edge_color=None, face_color='#e06c75', size=3)
        else:
            self.scatter_pos.set_data(np.zeros((0, 2)))

        if np.any(~mask):
            self.scatter_neg.set_data(
                np.column_stack((x_pol[~mask], y_pol[~mask])),
                edge_color=None, face_color='#61afef', size=3)
        else:
            self.scatter_neg.set_data(np.zeros((0, 2)))

        ang = np.deg2rad(current_angle_deg)
        self.sweep_line.set_data(
            pos=np.array([[0, 0], [PLOT_RADIUS * np.cos(ang), PLOT_RADIUS * np.sin(ang)]]))
