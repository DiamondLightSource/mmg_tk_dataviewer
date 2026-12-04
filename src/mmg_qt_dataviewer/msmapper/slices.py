"""
Slices tab: step through the msmapper volume one image at a time, in the volume axes (e.g. h, k, l) or in Q
"""
from PySide6 import QtWidgets
from PySide6.QtCore import Qt

from ..config import COLORMAPS
from ..common import PlotCanvas, tool_button, popout
from ..style import row
from . import analysis as a
from .draw import draw_slice

SLIDER_TIP = ('Slice index: the centre of the summed slices. With an even number summed, '
              'it is the lower of the two middle slices, and the range shown under the image is what is summed.')
AXIS_TIP = 'Slice across this axis of the volume'
Q_AXIS_TIP = ('Slice across this axis. Each slice is a plane of the volume (constant h, k or l), drawn in Q. '
              'Across Qz the slices are planes of constant Qz; across Qx and Qy only if the cell axes are orthogonal.')


def level(line_edit: QtWidgets.QLineEdit, errors: list[str]) -> float | None:
    """A colour level typed as a number, e.g. 1e9, or None for automatic (adding to errors if it isn't a number)"""
    text = line_edit.text().strip()
    try:
        return float(text) if text else None
    except ValueError:
        errors.append(f"Colour level '{text}' should be a number like 1e9, or blank for automatic")
        return None


class SliceViewer(QtWidgets.QWidget):
    """Image of the volume at one position along an axis, with a slider to move through the volume"""

    def __init__(self, colormap: str = 'viridis', parent=None):
        super().__init__(parent)
        self.result: a.Analysis | None = None
        self.coordinates = QtWidgets.QComboBox(toolTip='Plot the image in the volume axes, or in Cartesian Q')
        self.axis = QtWidgets.QComboBox(toolTip=AXIS_TIP)
        self.n_sum = QtWidgets.QSpinBox(minimum=1, maximum=1000, value=1,
                                        toolTip='Number of slices summed, centred on the slider position')
        self.colormap = QtWidgets.QComboBox()
        self.colormap.addItems(COLORMAPS)
        self.colormap.setCurrentText(colormap)
        self.vmin = QtWidgets.QLineEdit(placeholderText='auto', maximumWidth=90, toolTip='Lowest colour level')
        self.vmax = QtWidgets.QLineEdit(placeholderText='auto', maximumWidth=90, toolTip='Highest colour level')
        self.log = QtWidgets.QCheckBox('Log')
        self.slider = QtWidgets.QSlider(Qt.Horizontal, toolTip=SLIDER_TIP)
        self.index = QtWidgets.QSpinBox(toolTip=SLIDER_TIP)
        self.value = QtWidgets.QLabel(objectName='muted', minimumWidth=160, toolTip='The slices summed')
        self.error = QtWidgets.QLabel(objectName='error', wordWrap=True)
        self.plot = PlotCanvas(self)
        for widget in (QtWidgets.QLabel('Colormap'), self.colormap, QtWidgets.QLabel('Min'), self.vmin,
                       QtWidgets.QLabel('Max'), self.vmax, self.log,
                       tool_button('Pop out', self.popout, 'Open in a larger window')):
            self.plot.toolbar_row.addWidget(widget)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row(self.coordinates, QtWidgets.QLabel('Slice across'), self.axis,
                             QtWidgets.QLabel('Sum'), self.n_sum, QtWidgets.QLabel('slices'), None))
        layout.addWidget(self.plot, 1)
        layout.addLayout(row(self.slider, self.index, self.value, stretch=0))
        layout.addWidget(self.error)

        self.slider.valueChanged.connect(self.index.setValue)
        self.index.valueChanged.connect(self.slider.setValue)
        self.index.valueChanged.connect(self.redraw)
        self.axis.currentIndexChanged.connect(self.axis_changed)
        self.coordinates.currentIndexChanged.connect(self.coordinates_changed)
        self.colormap.currentIndexChanged.connect(self.redraw)
        self.n_sum.valueChanged.connect(self.n_sum_changed)
        self.log.toggled.connect(self.redraw)
        for line_edit in (self.vmin, self.vmax):
            line_edit.editingFinished.connect(self.redraw)

    def set_result(self, result: a.Analysis):
        """Show a new volume, starting at the peak (the brightest voxel) across the last axis"""
        self.result = result
        v = result.volume
        for widget in (self.coordinates, self.axis):
            widget.blockSignals(True)
        q = self.coordinates.currentIndex() == 1
        self.coordinates.clear()
        self.coordinates.addItems([''.join(v.axis_names).upper() if v.is_hkl else 'Volume axes', 'Q'])
        q_item = self.coordinates.model().item(1)
        q_item.setEnabled(result.q is not None)
        q_item.setToolTip('' if result.q is not None else 'Q needs the unit cell, which is not in the file')
        self.coordinates.setCurrentIndex(1 if q and result.q is not None else 0)
        axis = max(self.axis.currentIndex(), 0) if self.axis.count() == 3 else 2
        self.axis.clear()
        self.axis.addItems(['', '', ''])
        self.axis.setCurrentIndex(axis)
        self._axis_names()
        for widget in (self.coordinates, self.axis):
            widget.blockSignals(False)
        self.axis_changed()

    def q_mode(self) -> bool:
        return self.coordinates.currentIndex() == 1

    def _axis_names(self):
        """Name the slicing axes Qx, Qy, Qz in Q, otherwise by the volume axes (e.g. h, k, l)"""
        names = a.Q_NAMES if self.q_mode() else self.result.volume.axis_names
        for n, name in enumerate(names):
            self.axis.setItemText(n, name)
        self.axis.setToolTip(Q_AXIS_TIP if self.q_mode() and self.result.volume.is_hkl else AXIS_TIP)

    def coordinates_changed(self):
        if self.result is None:
            return
        self._axis_names()
        self.redraw()

    def _set_range(self, index: int):
        """Limit the slider so the summed slices stay inside the volume, and move it to index"""
        size = self.result.volume.volume.shape[self.axis.currentIndex()]
        self.n_sum.setMaximum(size)
        width = min(self.n_sum.value(), size)
        lowest, highest = (width - 1) // 2, size - 1 - width // 2  # as analysis.slice_range
        for widget in (self.slider, self.index):
            widget.blockSignals(True)
            widget.setRange(lowest, highest)
            widget.setValue(min(max(index, lowest), highest))
            widget.blockSignals(False)
        self.redraw()

    def axis_changed(self):
        """Move to the peak along the new slicing axis"""
        if self.result is not None:
            self._set_range(int(self.result.max_index[self.axis.currentIndex()]))

    def n_sum_changed(self):
        if self.result is not None:
            self._set_range(self.index.value())

    def options(self, errors: list[str] | None = None) -> dict:
        """Options of draw_slice; levels that aren't numbers are automatic, and their errors added to errors"""
        errors = [] if errors is None else errors
        return dict(axis=self.axis.currentIndex(), index=self.index.value(), width=self.n_sum.value(),
                    q=self.q_mode(), cmap=self.colormap.currentText(),
                    vmin=level(self.vmin, errors), vmax=level(self.vmax, errors), log=self.log.isChecked())

    def redraw(self):
        if self.result is None:
            return
        self.error.clear()
        plot = self.plot
        for ax in plot.figure.axes:
            if ax not in plot.axes:  # colour bar
                ax.remove()
        plot.clear()
        errors = []
        try:
            self.value.setText(draw_slice(plot.axes, self.result, **self.options(errors)).position)
        except Exception as e:
            errors.append(str(e))
        self.error.setText('\n'.join(errors))
        plot.style_axes()
        plot.draw()

    def popout(self):
        if self.result is None:
            return
        result, options = self.result, self.options()
        popout('MSMapper slice', lambda axes: draw_slice(axes, result, **options))
