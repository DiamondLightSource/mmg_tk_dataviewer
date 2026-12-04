"""
MSMapper window: choose scans and options, run msmapper, then analyse the reciprocal space volume
    left:  scans, msmapper options, run buttons and the msmapper log
    right: summary and fits, histogram, cuts, images, Q, |Q| and two-theta, slices through the volume,
           and a 3D isosurface (optional pyqtgraph)
The steps follow mmg_toolbox's examples/example_msmapper.ipynb:
    1. check the first scan file and (for i16) write corrected copies of the scan files
    2. run msmapper on a few detector pixels to find the hkl step per pixel and check the detector centre
    3. run msmapper to create the volume
    4. load the volume, find the peak, then plot and fit cuts through it
"""
import os
import io
import json
import tempfile
import contextlib

from PySide6 import QtWidgets
from PySide6.QtCore import Qt, QProcess
from PySide6.QtGui import QTextCursor

from mmg_toolbox.diffraction import msmapper
from mmg_toolbox.fitting.models import PEAK_MODELS, BACKGROUND_MODELS, METHODS
from mmg_toolbox.utils.env_functions import get_processing_directory, scan_number_mapping
from mmg_toolbox.utils.file_functions import get_scan_number
from ..config import C
from ..common import (add_menus, show_window, button, tool_button, select_folder, monospace, PlotCanvas, popout,
                      run_safely)
from ..style import card, form, row, scrollable, fit_to_screen, heading
from ..multi_scan import ScanRange
from . import analysis as a
from . import draw, view3d
from .slices import SliceViewer

LOG_PLOTS = ('Images', 'Q')  # plots with a log-intensity option


class MsMapperWindow(QtWidgets.QMainWindow):
    """Run msmapper on a set of scans, then find, plot and fit the peak in the reciprocal space volume"""

    def __init__(self, config: dict, scan_numbers: list[int] | None = None, folder: str = ''):
        super().__init__()
        self.setWindowTitle('MSMapper')
        self.config = config
        folder = folder or config.get(C.current_dir, '')
        self.process: QProcess | None = None
        self.check: a.ScanCheck | None = None
        self.result: a.Analysis | None = None
        self.log_file = ''
        self._job = {}  # files, output, inputs and file stem of the current run

        # Scans
        self.data_dir = QtWidgets.QLineEdit(folder, placeholderText='Folder of scan files')
        self.proc_dir = QtWidgets.QLineEdit(
            config.get(C.current_proc) or (get_processing_directory(folder) if folder else ''),
            placeholderText='Folder for corrected scans, beans, logs and the volume')
        self.range = ScanRange(self.data_dir.text, scan_numbers, self)
        self.correct = QtWidgets.QCheckBox(
            'Correct i16 NeXus files', checked=config.get(C.beamline) in (None, 'i16'),
            toolTip='Write a copy of each scan with the DiffCalc UB matrix and full-length NXtransformations, '
                    'fixing common problems in i16 files, and map the copies')

        # msmapper
        self.msmapper = QtWidgets.QLineEdit(config.get(C.msmapper_path) or a.default_msmapper(),
                                            placeholderText='msmapper executable')
        self.output = QtWidgets.QLineEdit(
            placeholderText=f"automatic: {self.output_format()} in the processing folder",
            toolTip='Blank for the automatic name, set in the Config Editor (MSMapper › Output file)')

        # Options (the notebook's parameters)
        self.output_mode = QtWidgets.QComboBox()
        self.output_mode.addItems(a.OUTPUT_MODES)
        self.crystal_frame = QtWidgets.QCheckBox('Crystal frame', toolTip='Volume_Q: crystal frame, otherwise lab frame')
        self.splitter = QtWidgets.QComboBox(toolTip='How each pixel is shared between voxels')
        self.splitter.addItems(a.SPLITTERS)
        self.splitter_parameter = QtWidgets.QDoubleSpinBox(
            value=2, decimals=3, maximum=1000, toolTip="Splitter's distance to half-height of the weight function")
        self.scale_factor = QtWidgets.QDoubleSpinBox(
            value=2, decimals=2, maximum=100, toolTip='Oversampling factor for each image, to avoid gaps between pixels')
        self.step = QtWidgets.QLineEdit(
            placeholderText='blank: the pixel step from msmapper',
            toolTip='Voxel size: one value, or [dh, dk, dl]')
        self.start = QtWidgets.QLineEdit(placeholderText='automatic', toolTip='[h, k, l] of the bottom corner')
        self.shape = QtWidgets.QLineEdit(placeholderText='automatic', toolTip='[n, m, o] voxels in the volume')
        self.region = QtWidgets.QLineEdit(placeholderText='whole detector',
                                          toolTip='[sx, ex, sy, ey] region of interest on the detector')
        self.third_axis = QtWidgets.QLineEdit(placeholderText='none', toolTip='[h, k, l] direction of the z-axis')
        self.azi_normal = QtWidgets.QLineEdit(placeholderText='none',
                                              toolTip='[h, k, l] sets the x-axis, normal to the z-axis')
        self.normalisation = QtWidgets.QLineEdit('rc', toolTip='Monitor to normalise by')
        self.polarisation = QtWidgets.QCheckBox('Polarisation correction')
        self.reduce_box = QtWidgets.QCheckBox('Reduce to non-zero', checked=True,
                                              toolTip='Shrink the volume to its non-zero voxels')

        # Analysis options
        self.window_size = QtWidgets.QSpinBox(value=10, minimum=1, maximum=1000,
                                              toolTip='Voxels either side of the peak summed in the cuts and images')
        self.fit = QtWidgets.QCheckBox('Fit peaks', checked=True)
        self.solid_angle = QtWidgets.QCheckBox('Normalise by pixel solid angle', checked=True)
        # mmg_toolbox.fitting.multipeakfit options, used for every fit (the h, k, l cuts, |Q| and two-theta)
        options = a.FIT_OPTIONS
        self.n_peaks = QtWidgets.QSpinBox(minimum=0, maximum=10, value=options['npeaks'] or 0, specialValueText='auto',
                                          toolTip='Number of peaks to fit; auto finds them with a peak search')
        self.peak_power = QtWidgets.QLineEdit(
            placeholderText='auto', toolTip='Peak search: only peaks with more power than this. '
                                            'Auto compares against the standard deviation of the data')
        self.peak_distance = QtWidgets.QSpinBox(minimum=1, maximum=1000, value=options['peak_distance_idx'],
                                                toolTip='Peak search: maxima closer than this many points are one peak')
        self.peak_model = QtWidgets.QComboBox(toolTip='Peak shape')
        self.peak_model.addItems(list(PEAK_MODELS))
        self.peak_model.setCurrentText(options['model'])
        self.background_model = QtWidgets.QComboBox(toolTip='Background shape')
        self.background_model.addItems(list(BACKGROUND_MODELS))
        self.background_model.setCurrentText(options['background'])
        self.fit_method = QtWidgets.QComboBox(  # long names: don't widen the panel
            toolTip='lmfit minimisation method', minimumContentsLength=12,
            sizeAdjustPolicy=QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for key, name in METHODS.items():
            self.fit_method.addItem(f"{name} ({key})", key)
        self.fit_method.setCurrentIndex(self.fit_method.findData(options['method']))
        names = f"Parameter names: {a.FIT_PARAMETER_NAMES}. Applies to every fit: h, k, l, |Q| and two-theta"
        self.initial_parameters = QtWidgets.QLineEdit(
            placeholderText='e.g. p1_sigma=0.01', toolTip=f"Starting values, as name=value, ...\n{names}")
        self.fix_parameters = QtWidgets.QLineEdit(
            placeholderText='e.g. p1_fraction=0.5', toolTip=f"Values held fixed in the fit, as name=value, ...\n{names}")
        self.remove_peaks = QtWidgets.QCheckBox(
            'Remove insignificant peaks', checked=options['remove_peaks'],
            toolTip='Remove peaks consistent with zero, then fit again')
        self.fit_widgets = [self.n_peaks, self.peak_power, self.peak_distance, self.peak_model, self.background_model,
                            self.fit_method, self.initial_parameters, self.fix_parameters, self.remove_peaks]
        self.fit.toggled.connect(lambda on: [widget.setEnabled(on) for widget in self.fit_widgets])

        self.run_button = button('Run msmapper', self.run, self, primary=True)
        self.stop_button = button('Stop', self.stop, self)
        self.stop_button.setEnabled(False)
        self.console = QtWidgets.QPlainTextEdit(readOnly=True, lineWrapMode=QtWidgets.QPlainTextEdit.NoWrap)
        self.console.setFont(monospace())

        # Results
        self.summary = QtWidgets.QPlainTextEdit(readOnly=True)
        self.summary.setFont(monospace())
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Fit', 'Amplitude', 'Centre', 'FWHM', 'Background'])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.step_label = heading('Step: run msmapper or load a result', 1.15)  # the voxel size used
        self.step_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        summary = QtWidgets.QSplitter(Qt.Vertical, childrenCollapsible=False)
        summary.addWidget(self.summary)
        summary.addWidget(self.table)
        summary.setSizes([3, 1])
        summary_tab = QtWidgets.QWidget()
        summary_layout = QtWidgets.QVBoxLayout(summary_tab)
        summary_layout.addWidget(self.step_label)
        summary_layout.addWidget(summary)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(summary_tab, 'Summary')
        self.plots: dict[str, PlotCanvas] = {}
        self.log_scale: dict[str, QtWidgets.QCheckBox] = {}
        for name, (_, naxes) in draw.PLOTS.items():
            plot = self.plots[name] = PlotCanvas(self, 1, naxes)
            if name in LOG_PLOTS:
                check = self.log_scale[name] = QtWidgets.QCheckBox('Log')
                check.toggled.connect(lambda *_, n=name: self.redraw(n))
                plot.toolbar_row.addWidget(check)
            plot.toolbar_row.addWidget(tool_button('Pop out', lambda n=name: self.popout(n), 'Open in a larger window'))
            self.tabs.addTab(plot, name)
        self.slices = SliceViewer(config.get(C.default_colormap, 'viridis'), self)
        self.tabs.addTab(self.slices, 'Slices')
        # 3D isosurface: the OpenGL widget is made when the tab is first opened, so OpenGL problems stay in the tab
        self.view3d: view3d.Isosurface3D | None | bool = None  # False if OpenGL failed
        self.tab3d = QtWidgets.QWidget()
        QtWidgets.QVBoxLayout(self.tab3d).addWidget(QtWidgets.QLabel(
            '' if view3d.available() else view3d.INSTALL_HINT, objectName='muted', alignment=Qt.AlignCenter))
        self.tabs.addTab(self.tab3d, '3D')
        self.tabs.currentChanged.connect(self._tab_changed)

        # Layout
        def browse(line_edit, file=False):
            def fn():
                if file:
                    name, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'msmapper', line_edit.text())
                else:
                    name = select_folder(self, line_edit.text())
                line_edit.setText(name or line_edit.text())
            return row(line_edit, button('Browse', fn, self), stretch=0)

        inputs = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(inputs)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(card(layout=form(
            ('Data', browse(self.data_dir)),
            ('Processing', browse(self.proc_dir)),
            ('Scans', self.range),
            ('', row(self.correct, None, button('Check scans', self.check_scans, self))),
        ), title='Scans'))
        layout.addWidget(card(layout=form(
            ('msmapper', browse(self.msmapper, file=True)),
            ('Output', self.output),
            ('Mode', row(self.output_mode, self.crystal_frame, None)),
            ('Splitter', row(self.splitter, QtWidgets.QLabel('parameter', objectName='muted'),
                             self.splitter_parameter, None)),
            ('Scale factor', row(self.scale_factor, None)),
            ('Step', self.step),
            ('Start', self.start),
            ('Shape', self.shape),
            ('Region', self.region),
            ('Third axis', self.third_axis),
            ('Azi. normal', self.azi_normal),
            ('Monitor', self.normalisation),
            ('', row(self.polarisation, self.reduce_box, None)),
        ), title='Options'))
        def muted(text):
            return QtWidgets.QLabel(text, objectName='muted')
        layout.addWidget(card(layout=form(
            ('Window', row(self.window_size, self.fit, None)),
            ('', self.solid_angle),
            ('Peaks', row(self.n_peaks, muted('distance'), self.peak_distance, muted('power'), self.peak_power)),
            ('Model', row(self.peak_model, muted('background'), self.background_model, None)),
            ('Method', self.fit_method),
            ('Initial', self.initial_parameters),
            ('Fixed', self.fix_parameters),
            ('', self.remove_peaks),
        ), title='Analysis'))
        layout.addLayout(row(self.run_button, self.stop_button, None,
                             button('Load result…', self.choose_result, self),
                             button('Re-analyse', self.reanalyse, self)))
        layout.addStretch()
        inputs_scroll = scrollable(inputs)
        inputs_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inputs_scroll.setMinimumWidth(inputs.minimumSizeHint().width() + 16)  # room for the scroll bar
        left = QtWidgets.QSplitter(Qt.Vertical, childrenCollapsible=False)
        left.addWidget(inputs_scroll)
        left.addWidget(card(self.console, title='Log'))
        left.setStretchFactor(0, 1)  # the inputs get any extra height, not the log
        right = card(self.tabs, layout=row(
            None,
            button('Save analysis to NeXus', self.save_analysis, self),
            button('Open in NeXus viewer', self.open_nexus_viewer, self),
            button('Open log', self.open_log, self),
        ))
        main = QtWidgets.QSplitter(Qt.Horizontal, childrenCollapsible=False)
        main.addWidget(left)
        main.addWidget(right)
        main.setStretchFactor(1, 1)
        central = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(central)
        box.setContentsMargins(10, 10, 10, 10)
        box.addWidget(main)
        self.setCentralWidget(central)
        add_menus(self, {
            'File': {
                'Load result…': self.choose_result,
                'Open log': self.open_log,
                'Open in NeXus viewer': self.open_nexus_viewer,
            },
            'Export': {
                'Save analysis to NeXus': self.save_analysis,
                'Jupyter notebook…': self.export_notebook,
            },
        }, config)
        self.statusBar().showMessage('Choose scans, then Run msmapper')
        fit_to_screen(self, 1800, 1100)
        main.setSizes([inputs_scroll.minimumWidth() + 40, self.width()])
        log_height = max(160, self.height() // 6)
        left.setSizes([self.height() - log_height, log_height])

    """Inputs"""

    def output_format(self) -> str:
        return self.config.get(C.msmapper_output) or a.OUTPUT_FORMAT

    def scan_files(self) -> list[str]:
        numbers = self.range.scan_numbers()
        if not numbers:
            raise ValueError('Choose one or more scans')
        mapping = scan_number_mapping(self.data_dir.text())
        missing = [n for n in numbers if n not in mapping]
        if missing:
            raise FileNotFoundError(f"Scans not found in {self.data_dir.text()}: {missing}")
        return [mapping[n] for n in numbers]

    def inputs(self) -> a.Inputs:
        """The msmapper options, raising ValueError for any that can't be read"""
        def values(name: str, line_edit: QtWidgets.QLineEdit):
            try:
                return a.parse_list(line_edit.text())
            except ValueError:
                raise ValueError(f"{name}: '{line_edit.text()}' should be a number or a list like [1, 0, 0]")

        return a.Inputs(
            output_mode=self.output_mode.currentText(),
            crystal_frame=self.crystal_frame.isChecked(),
            splitter_name=self.splitter.currentText(),
            splitter_parameter=self.splitter_parameter.value(),
            scale_factor=self.scale_factor.value(),
            step=values('Step', self.step),
            start=values('Start', self.start),
            shape=values('Shape', self.shape),
            region=values('Region', self.region),
            third_axis=values('Third axis', self.third_axis),
            azi_plane_normal=values('Azi. normal', self.azi_normal),
            correct_polarisation=self.polarisation.isChecked(),
            reduce_box=self.reduce_box.isChecked(),
            normalisation=self.normalisation.text().strip(),
        )

    def fit_options(self) -> dict:
        """The multipeakfit options, raising ValueError for any that can't be read"""
        power = self.peak_power.text().strip()
        try:
            power = float(power) if power else None
        except ValueError:
            raise ValueError(f"Peak power '{power}' should be a number, or blank for automatic")
        return {
            **a.FIT_OPTIONS,
            'npeaks': self.n_peaks.value() or None,
            'min_peak_power': power,
            'peak_distance_idx': self.peak_distance.value(),
            'model': self.peak_model.currentText(),
            'background': self.background_model.currentText(),
            'method': self.fit_method.currentData(),
            'initial_parameters': a.parse_parameters(self.initial_parameters.text()),
            'fix_parameters': a.parse_parameters(self.fix_parameters.text()),
            'remove_peaks': self.remove_peaks.isChecked(),
        }

    def check_scans(self, files: list[str] | None = None) -> a.ScanCheck:
        """Check the hkl, detector, UB matrix and NXtransformations of the first scan"""
        files = files or self.scan_files()
        self.check = a.check_scan(files[0])
        self.log(f"Scans: {[get_scan_number(f) for f in files]}\n{self.check.summary()}")
        self.summary.setPlainText(self.check.summary())
        self.tabs.setCurrentIndex(0)
        return self.check

    """Running msmapper"""

    def log(self, text: str, newline: bool = True):
        text = text + '\n' if newline else text
        self.console.moveCursor(QTextCursor.MoveOperation.End)
        self.console.insertPlainText(text)
        self.console.ensureCursorVisible()
        if self.log_file:
            with open(self.log_file, 'a') as f:
                f.write(text)

    def capture(self, fn, *args):
        """Run a function, copying what it prints to the log"""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            fn(*args)
        self.log(out.getvalue().rstrip())

    def running(self) -> bool:
        return self.process is not None

    def _set_running(self, running: bool, message: str = ''):
        self.run_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        if message:
            self.statusBar().showMessage(message)

    def run(self):
        """Check and correct the scans, find the pixel step, then create the volume"""
        if self.running():
            return
        files = self.scan_files()
        program = self.msmapper.text().strip()
        if not os.path.isfile(program):
            raise FileNotFoundError(f"msmapper not found at '{program}'.\nSet the msmapper executable in Options.")
        inputs = self.inputs()
        proc_dir = self.proc_dir.text().strip()
        if not proc_dir:
            raise ValueError('Choose a processing folder')
        if not os.path.isdir(proc_dir) and not self.ask(
                f"The processing folder doesn't exist:\n{proc_dir}\n\nCreate it?", 'Create folder'):
            self.statusBar().showMessage('Stopped: the processing folder does not exist')
            return
        output = self.output.text().strip() or a.output_path(
            proc_dir, [get_scan_number(f) for f in files], self.output_format())
        if os.path.exists(output) and not self.ask(
                f"The output file already exists:\n{output}\n\nOverwrite it?", 'Overwrite'):
            self.statusBar().showMessage('Stopped: the output file already exists')
            return
        os.makedirs(proc_dir, exist_ok=True)
        os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
        self.config[C.msmapper_path] = program
        self.step_label.setText('Step: run msmapper or load a result')
        stem = os.path.splitext(output)[0]
        self.console.clear()
        self.log_file = stem + '.log'
        open(self.log_file, 'w').close()
        self.log(f"Log: {self.log_file}")

        check = self.check_scans(files)
        if self.correct.isChecked():
            corrected = [a.corrected_path(proc_dir, f) for f in files]
            for file, new_file in zip(files, corrected):
                self.capture(msmapper.create_corrected_i16_nexus, file, new_file)
            files = corrected
        self._job = dict(files=files, output=output, inputs=inputs, stem=stem)
        if check.shape:
            pixels = a.PIXEL_INDEXES + [check.centre]
            coords = os.path.join(tempfile.gettempdir(), f"{os.path.basename(stem)}_pixels.nxs")
            self.log('\nFinding the hkl step per pixel')
            self._start(a.coords_bean(files[0], coords, pixels), stem + '_pixels_bean.json',
                        lambda: self._pixel_step_done(coords, pixels), 'Finding the pixel step…')
        else:
            self._run_volume(None)

    def ask(self, question: str, action: str) -> bool:
        """Ask before doing something: True if the user clicks the action button"""
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, 'MSMapper', question, parent=self)
        yes = box.addButton(action, QtWidgets.QMessageBox.AcceptRole)
        box.addButton(QtWidgets.QMessageBox.Cancel)
        box.exec()
        return box.clickedButton() is yes

    def _pixel_step_done(self, coords: str, pixels: list[list[int]]):
        step = a.read_pixel_step(coords, pixels, self.check.hkl if self.check else None)
        self.log(step.text)
        if not step.ok:
            answer = QtWidgets.QMessageBox.question(
                self, 'MSMapper', f"{step.text}\n\nThe detector centre and the volume centre do not match, so the "
                                  f"volume may be wrong. Continue anyway?")
            if answer != QtWidgets.QMessageBox.Yes:
                self._set_running(False, 'Stopped: the detector centre and volume centre do not match')
                return
        if not self._job['inputs'].step:
            self.log('Using the pixel step as the voxel size')
        self._run_volume(step.step)

    def _run_volume(self, pixel_step: list[float] | None):
        job = self._job
        bean = job['inputs'].bean(job['files'], job['output'], pixel_step)
        job['step_source'] = 'entered in Options' if job['inputs'].step else 'the pixel step from msmapper'
        step = f"({', '.join(f'{s:.3g}' for s in bean['step'])})"
        self.step_label.setText(f"Step: {step}  ({job['step_source']})")
        self.log(f"\nCreating the reciprocal space volume, step {step} ({job['step_source']})")
        self._start(bean, job['stem'] + '_bean.json', lambda: self.load(job['output']), 'Running msmapper…')

    def _start(self, bean: dict, bean_file: str, then, message: str):
        """Run msmapper with a bean in the background, calling then() if it succeeds"""
        msmapper.write_bean(bean_file, bean)
        os.makedirs(msmapper.MSMAPPER_CONFIG, exist_ok=True)
        args = ['-configuration', msmapper.MSMAPPER_CONFIG, '-bean', bean_file]
        program = self.msmapper.text().strip()
        self.log(f"$ {program} {' '.join(args)}\n{json.dumps(bean, indent=2)}")
        process = self.process = QProcess(self)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(
            lambda: self.log(bytes(process.readAllStandardOutput()).decode(errors='replace'), newline=False))
        process.finished.connect(lambda code, status: self._finished(process, code, status, then))
        process.errorOccurred.connect(lambda error: self._error(process, error))
        self._set_running(True, message)
        process.start(program, args)

    def _error(self, process: QProcess, error):
        self.log(f"⚠ {process.errorString()}")
        if error == QProcess.FailedToStart:  # finished is not emitted
            self.process = None
            self._set_running(False, 'msmapper failed to start, see the log')

    def _finished(self, process: QProcess, code: int, status, then):
        self.process = None
        process.deleteLater()
        if status != QProcess.NormalExit or code != 0:
            self.log(f"⚠ msmapper stopped (exit code {code})")
            self._set_running(False, 'msmapper stopped, see the log')
            return
        self._set_running(False, 'msmapper finished')
        run_safely(self, then)

    def stop(self):
        if self.process is not None:
            self.log('Stopping msmapper')
            self.process.kill()

    def closeEvent(self, event):
        if self.process is not None:
            self.process.kill()
            self.process.waitForFinished(3000)
        super().closeEvent(event)

    """Analysis"""

    def choose_result(self):
        filename, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, 'msmapper result', self.proc_dir.text(), 'NeXus files (*.nxs *.h5 *.hdf5);;All files (*)')
        if filename:
            self.load(filename)

    def reanalyse(self):
        if self.result is None:
            raise ValueError('Run msmapper or load a result first')
        self.load(self.result.volume.filename)

    def load(self, filename: str):
        """Load an msmapper volume, find the peak and fit the cuts"""
        fit_options = self.fit_options()  # check the options before the slow part
        self.statusBar().showMessage(f"Analysing {filename}…")
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        QtWidgets.QApplication.processEvents()
        try:
            volume = a.load_volume(filename, self.solid_angle.isChecked())
            self.result = a.analyse(volume, fit_options, window_size=self.window_size.value(),
                                    fit=self.fit.isChecked())
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if os.path.isfile(filename):
            self.log(f"Loaded {filename}: {os.stat(filename).st_size / 1e6:.1f} MB, volume {volume.volume.shape}")
        self.show_result()

    def show_result(self):
        result = self.result
        text = result.summary()
        if self.check is not None:
            text = f"{text}\n\nFirst scan:\n{self.check.summary()}"
        if result.fits:
            text += f"\n\n{result.fit_text()}"
        self.summary.setPlainText(text)
        v = result.volume
        source = self._job.get('output') == v.filename and self._job.get('step_source') or 'from the volume axes'
        self.step_label.setText(f"Step: {a.step_text(v.axis_names, v.step)}  ({source})")
        rows = result.fit_table()
        self.table.setRowCount(len(rows))
        for n, values in enumerate(rows):
            for m, value in enumerate(values):
                self.table.setItem(n, m, QtWidgets.QTableWidgetItem(value))
        for name in self.plots:
            self.redraw(name)
        self.slices.set_result(result)
        if self.view3d:
            run_safely(self, self.view3d.set_result, result)
        position = ', '.join(f"{v:.3f}" for v in result.peak_position)
        self.statusBar().showMessage(
            f"Peak at ({position})" if result.is_peak else 'No peak found: the plots show sums over the volume')
        self.tabs.setCurrentWidget(self.plots['Cuts'])

    def _tab_changed(self):
        if self.tabs.currentWidget() is not self.tab3d or self.view3d is not None or not view3d.available():
            return
        layout = self.tab3d.layout()
        layout.takeAt(0).widget().deleteLater()
        try:
            self.view3d = view3d.Isosurface3D(self.tab3d)
        except Exception as e:  # e.g. PyOpenGL can't find libGL
            layout.addWidget(QtWidgets.QLabel(f"{view3d.GL_HINT}\n\n{e}", objectName='muted', wordWrap=True,
                                              alignment=Qt.AlignCenter))
            self.view3d = False  # don't try again
            return
        layout.addWidget(self.view3d)
        if self.result is not None:
            run_safely(self, self.view3d.set_result, self.result)

    def _draw_kwargs(self, name: str) -> dict:
        return {'log': self.log_scale[name].isChecked()} if name in self.log_scale else {}

    def redraw(self, name: str):
        if self.result is None:
            return
        plot = self.plots[name]
        for ax in plot.figure.axes:
            if ax not in plot.axes:  # colour bars
                ax.remove()
        plot.figure.suptitle('')
        plot.clear()
        try:
            getattr(draw, draw.PLOTS[name][0])(plot.axes, self.result, **self._draw_kwargs(name))
        except Exception as e:
            plot.ax.text(0.5, 0.5, f"Plot failed:\n{e}", ha='center', va='center', transform=plot.ax.transAxes)
        plot.style_axes()
        plot.draw()

    def popout(self, name: str):
        if self.result is None:
            return
        function, naxes = draw.PLOTS[name]
        kwargs = self._draw_kwargs(name)
        result = self.result
        popout(f"MSMapper {name}", lambda axes: getattr(draw, function)(axes, result, **kwargs), 1, naxes)

    """Outputs"""

    def save_analysis(self):
        if self.result is None:
            raise ValueError('Run msmapper or load a result first')
        self.capture(a.save_analysis, self.result)
        self.statusBar().showMessage(f"Analysis saved to {self.result.volume.filename}")

    def open_nexus_viewer(self):
        from ..nexus_viewer import NexusViewer
        filename = self.result.volume.filename if self.result else self.output.text().strip()
        if not filename or not os.path.isfile(filename):
            raise FileNotFoundError('No msmapper result yet')
        show_window(NexusViewer(filename, self.config))

    def open_log(self):
        from ..common import TextWindow
        if not self.log_file or not os.path.isfile(self.log_file):
            raise FileNotFoundError('No log yet: run msmapper first')
        with open(self.log_file) as f:
            show_window(TextWindow(f.read(), os.path.basename(self.log_file)))

    def export_notebook(self):
        from ..processing import create_notebook_file
        create_notebook_file(self, 'msmapper', self.config, self.data_dir.text(), self.scan_files())
