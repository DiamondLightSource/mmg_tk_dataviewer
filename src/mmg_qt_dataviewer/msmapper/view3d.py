"""
3D isosurface of the msmapper volume, drawn with pyqtgraph's OpenGL widgets

pyqtgraph and PyOpenGL are optional (pip install 'mmg-tk-dataviewer[3d]'), so this is the only module that imports
them, and only inside functions. compute_mesh needs no OpenGL context, so it can be tested headless.
"""
import importlib.util
import itertools

import numpy as np
from PySide6 import QtWidgets
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QVector3D

from ..common import show_window, tool_button
from ..style import CURRENT, row, fit_to_screen
from . import analysis as a

INSTALL_HINT = "The 3D view needs the optional pyqtgraph extra:\n    pip install 'mmg-tk-dataviewer[3d]'"
GL_HINT = ('OpenGL could not be started. Over ssh -X try NoMachine or FastX instead, '
           'or start the viewer with LIBGL_ALWAYS_SOFTWARE=1')
SURFACE = '#3b82f6'  # isosurface colour, visible on light and dark backgrounds
PEAK = '#dc2626'


def available() -> bool:
    """True if the optional 3D packages are installed"""
    return all(importlib.util.find_spec(name) is not None for name in ('pyqtgraph', 'OpenGL'))


def compute_mesh(result: a.Analysis, level: float, step: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Isosurface (marching cubes) of the volume at an intensity level: vertices in coordinates, triangle faces"""
    from pyqtgraph import isosurface
    data = np.asarray(result.volume.volume[::step, ::step, ::step], dtype=np.float32)
    verts, faces = isosurface(data, level)
    if len(faces) == 0:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=int)
    return a.voxel_coordinates(result.volume, np.asarray(verts) * step), np.asarray(faces)


def volume_edges(volume: a.Volume) -> np.ndarray:
    """Pairs of points along the 12 edges of the volume, in coordinates (a parallelepiped for non-cubic cells)"""
    ends = [(0, len(axis) - 1) for axis in volume.axes]
    corners = list(itertools.product(*ends))
    pairs = [(c1, c2) for c1, c2 in itertools.combinations(corners, 2)
             if sum(i != j for i, j in zip(c1, c2)) == 1]
    return a.voxel_coordinates(volume, np.array(pairs).reshape(-1, 3))


def rgba(colour: str, alpha: float = 1.) -> tuple[float, float, float, float]:
    c = QColor(colour)
    return c.redF(), c.greenF(), c.blueF(), alpha


class Isosurface3D(QtWidgets.QWidget):
    """Rotatable isosurface of the volume, with the volume's edges and the peak, and level/step/opacity controls"""

    def __init__(self, parent=None):
        super().__init__(parent)
        import pyqtgraph.opengl as gl
        self.result: a.Analysis | None = None
        self.levels = QtWidgets.QComboBox(
            toolTip='Intensity of the surface: fractions of the maximum, as marked on the Histogram tab')
        self.step = QtWidgets.QSpinBox(
            minimum=1, maximum=50, suffix=' voxels',
            toolTip='Use every n-th voxel: larger is quicker, smaller shows more detail')
        self.opacity = QtWidgets.QSlider(Qt.Horizontal, minimum=10, maximum=100, value=100, maximumWidth=120,
                                         toolTip='Opacity of the surface')
        self.view = gl.GLViewWidget()
        self.mesh = gl.GLMeshItem(smooth=True, shader='shaded', color=rgba(SURFACE), glOptions='opaque')
        self.edges = gl.GLLinePlotItem(mode='lines', color=rgba(CURRENT['muted']), antialias=True)
        self.peak = gl.GLScatterPlotItem(color=rgba(PEAK), size=10)
        for item in (self.mesh, self.edges, self.peak):
            self.view.addItem(item)
        self.info = QtWidgets.QLabel(objectName='muted', wordWrap=True,
                                     textInteractionFlags=Qt.TextSelectableByMouse)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row(
            QtWidgets.QLabel('Level'), self.levels, QtWidgets.QLabel('Step'), self.step,
            QtWidgets.QLabel('Opacity'), self.opacity, None,
            tool_button('Reset view', self.reset_view, 'Centre the view on the volume'),
            tool_button('Pop out', self.popout, 'Open in a larger window'),
        ))
        layout.addWidget(self.view, 1)
        layout.addWidget(self.info)

        self.levels.currentIndexChanged.connect(self.update_mesh)
        self.step.valueChanged.connect(self.update_mesh)
        self.opacity.valueChanged.connect(self.update_style)
        QTimer.singleShot(1000, self.check_gl)

    def check_gl(self):
        """QOpenGLWidget doesn't raise if OpenGL fails, it just stays blank, so say so"""
        if self.view.isVisible() and not self.view.isValid():
            self.info.setText(GL_HINT)

    def set_result(self, result: a.Analysis, level: int | None = None, step: int | None = None):
        """Show the isosurface of a new analysis, at a level index of iso_levels and a voxel step"""
        self.result = result
        levels = a.iso_levels(result)
        for widget in (self.levels, self.step):
            widget.blockSignals(True)
        self.levels.clear()
        for name, value in levels:
            self.levels.addItem(f"{name} ({value:.3g})", value)
        names = [name for name, _ in levels]
        default = names.index('0.01×max') if '0.01×max' in names else 0
        self.levels.setCurrentIndex(default if level is None else level)
        self.step.setValue(step or a.default_step(result.volume.volume.shape))
        for widget in (self.levels, self.step):
            widget.blockSignals(False)
        self.edges.setData(pos=volume_edges(result.volume))
        peak = a.voxel_coordinates(result.volume, [result.max_index])
        self.peak.setData(pos=peak)
        self.peak.setVisible(result.is_peak)
        self.update_mesh()
        self.reset_view()

    def update_mesh(self):
        if self.result is None or self.levels.currentData() is None:
            return
        import pyqtgraph.opengl as gl
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            verts, faces = compute_mesh(self.result, self.levels.currentData(), self.step.value())
            if len(faces):
                self.mesh.setMeshData(meshdata=gl.MeshData(vertexes=verts, faces=faces))
            self.mesh.setVisible(len(faces) > 0)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        lo, hi = np.min(self.edges.pos, axis=0), np.max(self.edges.pos, axis=0)
        ranges = ', '.join(f"[{i:.3g}, {j:.3g}]" for i, j in zip(lo, hi))
        self.info.setText(f"{a.coordinate_label(self.result.volume)}: {ranges}. {len(faces):,} triangles. "
                          'Drag to rotate, scroll to zoom, middle-drag or Ctrl+drag to pan.')
        self.update_style()

    def update_style(self):
        alpha = self.opacity.value() / 100
        self.mesh.setColor(rgba(SURFACE, alpha))
        self.mesh.setGLOptions('opaque' if alpha == 1 else 'translucent')
        self.edges.setData(color=rgba(CURRENT['muted']))
        self.view.setBackgroundColor(CURRENT['base'])

    def reset_view(self):
        if self.result is None:
            return
        pos = self.edges.pos
        centre = (pos.min(axis=0) + pos.max(axis=0)) / 2
        size = float(np.linalg.norm(pos.max(axis=0) - pos.min(axis=0))) or 1.
        self.view.setCameraPosition(pos=QVector3D(*centre), distance=1.5 * size, elevation=20, azimuth=-60)

    def popout(self):
        if self.result is None:
            return
        window = QtWidgets.QMainWindow()
        window.setWindowTitle('MSMapper 3D')
        view = Isosurface3D(window)
        window.setCentralWidget(view)
        view.opacity.setValue(self.opacity.value())
        view.set_result(self.result, self.levels.currentIndex(), self.step.value())
        fit_to_screen(window, 1100, 750)
        show_window(window)
