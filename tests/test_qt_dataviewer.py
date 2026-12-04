"""
Smoke tests for the Qt dataviewer: open each window on a small generated NeXus file.
Skipped if PySide6 (or the system libraries it needs) can't be loaded.
"""
import os

import numpy as np
import h5py
import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
QtWidgets = pytest.importorskip('PySide6.QtWidgets', exc_type=ImportError)


def make_scan(filename: str, scan_number: int, n_points: int = 11):
    """Write a minimal NeXus scan with a line scan and a detector image"""
    with h5py.File(filename, 'w') as nx:
        entry = nx.create_group('entry')
        entry.attrs['NX_class'] = 'NXentry'
        entry.attrs['default'] = 'data'
        entry.create_dataset('scan_command', data='scan x 0 1 0.1 pil 1')
        entry.create_dataset('entry_identifier', data=str(scan_number))
        x = np.linspace(0, 1, n_points)
        y = 100 * np.exp(-((x - 0.5) / 0.1) ** 2) + 5
        meas = entry.create_group('measurement')
        meas.attrs['NX_class'] = 'NXcollection'
        meas.create_dataset('x', data=x)
        meas.create_dataset('total', data=y)
        det = entry.create_group('instrument/pil')
        entry['instrument'].attrs['NX_class'] = 'NXinstrument'
        det.attrs['NX_class'] = 'NXdetector'
        det.create_dataset('data', data=np.random.rand(n_points, 20, 30))
        data = entry.create_group('data')
        data.attrs['NX_class'] = 'NXdata'
        data.attrs['signal'] = 'total'
        data.attrs['axes'] = ['x']
        data['x'] = meas['x']
        data['total'] = meas['total']


def make_xas_scan(filename: str, scan_number: int, pol: str = 'pc', field: float = 5., temp: float = 10.):
    """Write a minimal NXxas scan of an Fe L2,3 edge with circular dichroism"""
    energy = np.linspace(695, 735, 400)
    sign = np.sign(field) * (1 if pol == 'pc' else -1)
    step = 0.3 / (1 + np.exp(-(energy - 708) / 0.5)) + 0.15 / (1 + np.exp(-(energy - 721) / 0.5))
    l3 = (1 + 0.15 * sign) / (1 + ((energy - 708) / 1.0) ** 2)
    l2 = (0.5 - 0.1 * sign) / (1 + ((energy - 721) / 1.2) ** 2)
    signal = 1 + 0.002 * (energy - 695) + step + l3 + l2
    noise = np.random.default_rng(scan_number).normal(0, 0.005, energy.size)
    with h5py.File(filename, 'w') as nx:
        entry = nx.create_group('entry')
        entry.attrs.update({'NX_class': 'NXentry', 'default': 'tey'})
        entry['definition'] = 'NXxas'
        entry['entry_identifier'] = scan_number
        entry['scan_command'] = f'scan energy 695 735 0.1 pol {pol}'
        entry['start_time'] = '2026-11-25T10:00:00'
        entry.create_group('instrument').attrs['NX_class'] = 'NXinstrument'
        entry['instrument/name'] = 'i06-1'
        monitor = entry.create_group('monitor')
        monitor.attrs['NX_class'] = 'NXmonitor'
        monitor['data'] = np.full_like(energy, 1000.)
        sample = entry.create_group('sample')
        sample.attrs['NX_class'] = 'NXsample'
        sample['temperature'] = float(temp)
        sample['magnetic_field'] = float(field)
        beam = sample.create_group('beam')
        beam.attrs['NX_class'] = 'NXbeam'
        beam['incident_polarization'] = pol
        for mode, scale in (('tey', 1000), ('tfy', 400)):
            data = entry.create_group(mode)
            data.attrs.update({'NX_class': 'NXdata', 'signal': 'absorbed_beam', 'axes': ['energy']})
            data['mode'] = mode
            data['energy'] = energy
            data['absorbed_beam'] = scale * (signal + noise)


def make_xas_experiment(folder: str) -> list[str]:
    """pc, nc, nc, pc scans at +5 T and -5 T, at 10 K and 100 K"""
    files = []
    number = 1000
    for temp in (10, 100):
        for field in (5, -5):
            for pol in ('pc', 'nc', 'nc', 'pc'):
                number += 1
                files.append(os.path.join(folder, f'i06-1-{number}.nxs'))
                make_xas_scan(files[-1], number, pol, field, temp)
    return files


@pytest.fixture(scope='module')
def xas_experiment(tmp_path_factory):
    folder = str(tmp_path_factory.mktemp('xas'))
    make_xas_experiment(folder)
    return folder


@pytest.fixture(scope='module')
def experiment(tmp_path_factory):
    folder = tmp_path_factory.mktemp('experiment')
    for n in (1001, 1002, 1003):
        make_scan(str(folder / f'i16-{n}.nxs'), n)
    return str(folder)


@pytest.fixture(scope='module')
def app():
    from mmg_qt_dataviewer.common import get_app
    return get_app()


@pytest.fixture
def config(experiment):
    from mmg_qt_dataviewer.config import default_config, C
    cfg = default_config('i16')
    cfg[C.current_dir] = experiment
    cfg[C.roi] = []
    cfg[C.metadata_string] = '{filename}\ncmd = {scan_command}'
    return cfg


def test_data_viewer(app, experiment, config):
    from mmg_qt_dataviewer.data_viewer import DataViewer
    viewer = DataViewer(experiment, config)
    while viewer.scans._pending:
        viewer.scans._load_next_metadata()
    viewer.scans.select_first()
    files = viewer.scans.selected_files()
    assert len(files) == 1
    assert viewer.line.plot.ax.get_lines(), 'line plot is empty'
    assert viewer.line.x_axis.currentText() == 'x'
    assert viewer.image.plot.ax.get_images(), 'detector image not shown'
    assert 'i16-100' in viewer.details.text.toPlainText()
    # select two y-axes from the list beside the plot
    viewer.line.y_list.selectAll()
    assert set(viewer.line.y_names()) == {'x', 'total'}
    labels = [line.get_label() for line in viewer.line.plot.ax.get_lines()]
    assert 'x' in labels and 'total' in labels
    viewer.line.y_axis.setCurrentText('total')
    viewer.line.on_y_axis_change()
    assert viewer.line.y_names() == ['total']
    viewer.line.fit.setChecked(True)
    assert any(line.get_label() == 'fit' for line in viewer.line.plot.ax.get_lines())
    viewer.image.index.setValue(5)
    viewer.close()


def test_image_rois(app, experiment, config):
    """Config ROIs in the old 6-value form and the mmg_toolbox 0.8 9-value (peak search) form"""
    import hdfmap
    from mmg_qt_dataviewer.config import C
    from mmg_qt_dataviewer.plots import ImagePlot, LinePlot
    config[C.roi] = [
        ('old', 10, 15, 6, 8, 'pil'),
        ('fixed', 10, 15, 6, 8, 'pil', False, None, None),
        ('peak', 10, 15, 4, 4, 'pil', True, 10, 10),
        ('other', 10, 15, 6, 8, 'not_a_detector', False, None, None),
    ]
    image = ImagePlot(config)
    filename = os.path.join(experiment, 'i16-1001.nxs')
    image.update_file(filename)
    assert [roi[0] for roi in image.rois] == ['old', 'fixed', 'peak']
    with hdfmap.load_hdf(filename) as hdf:
        for name in ('old', 'fixed', 'peak'):
            assert image.map.eval(hdf, f"{name}_total").shape == (11,)
    assert len(image.plot.ax.lines) == 3, 'ROI boxes not drawn'
    # a drawn ROI is saved with peak search off
    image._roi_drawn(type('E', (), {'xdata': 2, 'ydata': 3}), type('E', (), {'xdata': 12, 'ydata': 9}))
    assert len(config[C.roi][-1]) == 9 and config[C.roi][-1][6] is False
    # the ROI totals are y-axis choices in the line plot
    line = LinePlot(config)
    line.update_files([filename], image.map)
    names = [line.y_axis.itemText(n) for n in range(line.y_axis.count())]
    assert {'old_total', 'fixed_total', 'peak_total', 'roi5_total', 'roi5_max', 'roi5_min', 'roi5_mean',
            'roi5_bkg', 'roi5_rmbkg'} <= set(names)
    assert 'other_total' not in names


def test_roi_editor(app, config):
    from mmg_qt_dataviewer.config import C
    from mmg_qt_dataviewer.roi_editor import RoiEditor
    config[C.roi] = [('old', 10, 15, 6, 8, 'pil'), ('peak', 'pil_cen', 15, 4, 4, 'pil', True, 10, None)]
    editor = RoiEditor(config, ['pil'])
    assert editor.table.rowCount() == 2
    assert editor.rois() == [('old', 10, 15, 6, 8, 'pil', False, None, None),
                             ('peak', 'pil_cen', 15, 4, 4, 'pil', True, 10, None)]
    editor.add_row()
    editor.table.item(2, 1).setText('5')
    editor.table.item(2, 2).setText('6')
    assert editor.rois()[2] == ('roi3', 5, 6, 30, 30, 'pil', False, None, None)
    editor.table.selectRow(0)
    editor.remove()
    editor.accept()
    assert [roi[0] for roi in config[C.roi]] == ['peak', 'roi3']
    editor.table.item(0, 3).setText('wide')
    with pytest.raises(ValueError):
        editor.rois()


def test_nexus_viewer(app, experiment):
    from mmg_qt_dataviewer.nexus_viewer import NexusViewer
    viewer = NexusViewer(os.path.join(experiment, 'i16-1001.nxs'))
    assert viewer.tree.topLevelItemCount() == 1
    assert viewer.namespace.topLevelItemCount() > 0
    viewer.expression.setText('mean(total)')
    viewer.evaluate()
    assert 'mean(total)' in viewer.output.toPlainText()
    viewer.tabs.setCurrentIndex(2)  # NeXus string view
    assert viewer.string_views['NeXus'].toPlainText()
    viewer.close()


def test_other_windows(app, experiment, config):
    from mmg_qt_dataviewer.file_browser import FileBrowser
    from mmg_qt_dataviewer.multi_scan import MultiScanAnalysis
    from mmg_qt_dataviewer.peak_fit import PeakFitting
    from mmg_qt_dataviewer.xmcd import XMCDVisualiser
    from mmg_qt_dataviewer.editors import PythonEditor
    from mmg_qt_dataviewer.config_editor import ConfigEditor
    from mmg_qt_dataviewer.plots import PlotWindow

    for mode in ('any', 'nexus', 'jupyter'):
        FileBrowser(experiment, mode, config).close()
    multi = MultiScanAnalysis(config, [1001, 1002], 'x', 'total', experiment)
    assert multi.range.scan_numbers() == [1001, 1002]
    multi.close()
    fit = PeakFitting(config, [1001, 1002, 1003], 'x', 'total', experiment, metadata='entry_identifier')
    fit.fit_all()
    assert fit.table.topLevelItem(0).text(3), 'centre not fitted'
    fit.close()
    XMCDVisualiser(config, [1001], experiment).close()
    PythonEditor('print(1)').close()
    ConfigEditor(dict(config)).close()
    PlotWindow([os.path.join(experiment, 'i16-1002.nxs')], config).close()


def test_xmcd_analysis(xas_experiment, tmp_path):
    """Pairs, processing chain, averages, sum rules and the generated script give the same answer"""
    import json
    import matplotlib
    from mmg_toolbox.xas import load_xas_scans
    from mmg_qt_dataviewer.xmcd import analysis as a

    files = sorted(os.path.join(xas_experiment, f) for f in os.listdir(xas_experiment))
    scans = [a.load_scan(f) for f in files]
    pol_pairs = [a.Pair(*p) for p in a.find_pairs(scans, 'polarisation')]
    assert len(pol_pairs) == 8
    assert all(p.scan1.metadata.pol == 'pc' and p.scan2.metadata.pol == 'nc' for p in pol_pairs)
    assert not any(p.warnings() for p in pol_pairs)
    field_pairs = [a.Pair(*p) for p in a.find_pairs(scans, 'field')]
    assert all(p.scan1.metadata.mag_field > 0 > p.scan2.metadata.mag_field for p in field_pairs)

    steps = a.default_steps() + [a.Step('trim', {'ev_from_start': 2})]
    assert a.chain_code(steps).endswith('.trim(ev_from_start=2)')
    processed = {id(s): a.apply_chain(s, steps) for s in scans}
    condition = pol_pairs[0].condition()
    for pair in pol_pairs:
        pair.include = pair.condition() == condition
    result = a.Result.calculate(pol_pairs, processed, steps, 'tey')
    assert len(result.pairs) == 2
    holes = a.n_holes('Fe', 2)
    assert holes == 4
    assert a.n_holes('Gd') is None
    orbital, spin = result.sum_rules(holes, result.default_split_energy())
    assert np.isfinite(orbital) and np.isfinite(spin)

    result.write_nexus(str(tmp_path / result.file_name()))
    reloaded, = load_xas_scans(str(tmp_path / result.file_name()))
    assert 'Subtraction' in type(reloaded).__name__

    matplotlib.use('Agg')
    namespace = {}
    exec(a.to_script([result], str(tmp_path / 'script')), namespace)
    (diff, script_orbital, script_spin), = namespace['results']
    assert np.isclose(script_orbital, orbital) and np.isclose(script_spin, spin)
    notebook = json.loads(a.to_notebook([result, result]))
    assert notebook['nbformat'] == 4 and len(notebook['cells']) > 4


def test_xmcd_visualiser(app, xas_experiment, config):
    from mmg_qt_dataviewer.xmcd import XMCDVisualiser
    from mmg_qt_dataviewer.xmcd.analysis import Step

    window = XMCDVisualiser(config, list(range(1001, 1009)), xas_experiment)
    assert window.browser.dls_loader.isChecked()
    window.browser.dls_loader.setChecked(False)  # the synthetic files don't have the beamline metadata
    while window.browser.is_loading():
        app.processEvents()
    app.processEvents()
    assert len(window.browser.loaded_scans()) == 8
    assert len(window.pairs) == 4, 'scans should be paired automatically'
    assert len(window.grid.cells) == 4
    assert all(not cell.isHidden() for cell in window.grid.cells), 'every pair should be shown after auto-pair'
    assert len(window.result.pairs) == 4 and '⚠' in window.average.info.text()  # two conditions mixed
    window.grid.condition.setCurrentIndex(1)
    assert len(window.result.pairs) == 2 and '⚠' not in window.average.info.text()
    window.pair_list.refreshRequested.emit()
    assert len(window.processed) == 8

    window.grid.cells[0].include.setChecked(False)
    assert len(window.result.pairs) == 1
    window.grid.include_all(True)
    assert len(window.result.pairs) == 2

    window.chain.add(Step('divide_by_postedge'))
    window.reprocess()
    assert 'divide_by_postedge' in [s.method for s in window.result.steps]
    window.chain.add(Step('divide_by_signal_at_energy', {'energy1': 'not a number'}))
    window.reprocess()
    assert window.result is None and window.errors
    window.chain.reset()
    window.reprocess()
    assert window.result is not None and not window.errors

    window.sum_rules.oxidation.setValue(3)
    assert window.sum_rules.holes.value() == 5
    window.sum_rules.set_split(714.)
    assert window.result.split_energy == 714.
    window.add_to_series()
    window.grid.condition.setCurrentIndex(window.grid.condition.count() - 1)
    window.add_to_series()
    assert len(window.results) == 2 and window.series.table.rowCount() == 2

    window.pair_list.by.setCurrentText('Field')
    window.pair_list.auto_pair()
    assert all(p.is_field_pair() for p in window.pairs)

    # pairs made before all scans are loaded update the modes; auto-pair uses the selected scans
    window.pair_list.clear()
    window.chain.mode.clear()
    for n in range(4):
        window.browser.tree.topLevelItem(n).setSelected(True)
    window.pair_list.by.setCurrentText('Polarisation')
    window.browser.autoPairRequested.emit()
    assert len(window.pairs) == 2 and window.chain.mode.count()
    window.browser.tree.clearSelection()
    window.browser.tree.topLevelItem(4).setSelected(True)
    window.browser.tree.topLevelItem(5).setSelected(True)
    window.browser.pairRequested.emit()
    assert len(window.pairs) == 3
    window.close()


def make_msmapper_volume(filename: str):
    """Write an msmapper output file: a Gaussian peak at (0, 0, 2) of a cubic a=4A cell, at 8 keV"""
    import h5py
    import numpy as np
    h = np.linspace(-0.05, 0.05, 41)
    k = np.linspace(-0.05, 0.05, 41)
    l = np.linspace(1.95, 2.05, 41)
    hh, kk, ll = np.meshgrid(h, k, l, indexing='ij')
    peak = 1e13 * np.exp(-(hh ** 2 + kk ** 2 + (ll - 2) ** 2) / (2 * 0.01 ** 2))
    volume = peak + np.random.default_rng(1).uniform(0.5, 1.5, hh.shape) * 1e8
    with h5py.File(filename, 'w') as nx:
        space = nx.create_group('processed/reciprocal_space')
        space['h-axis'], space['k-axis'], space['l-axis'] = h, k, l
        space['volume'], space['weight'] = volume, np.ones_like(volume)
        entry = nx.create_group('entry0')
        entry['scan_command'] = 'scan hkl [0, 0, 1.95] [0, 0, 2.05] [0, 0, 0.0025] pil 1'
        entry['sample/name'] = 'test crystal'
        entry['sample/unit_cell'] = [[4., 4., 4., 90., 90., 90.]]
        entry['sample/beam/incident_energy'] = 8.
        entry['instrument/temperature_controller/Tsample'] = 300.
        detector = entry.create_group('instrument/pil')
        detector.attrs['NX_class'] = 'NXdetector'
        detector['module/fast_pixel_direction'] = 0.172
        detector['transformations/origin_offset'] = 565.


def test_msmapper_analysis(tmp_path):
    """Peak, cuts, fits, |Q| and two-theta of a volume, and saving them back to the file"""
    import h5py
    from mmg_qt_dataviewer.msmapper import analysis as a

    filename = str(tmp_path / '1_workflows_msmapper.nxs')
    make_msmapper_volume(filename)
    result = a.analyse(a.load_volume(filename))
    assert result.is_peak
    assert result.max_index == (20, 20, 20)
    assert np.allclose(result.peak_position, [0, 0, 2])
    assert set(result.fits) == {'h', 'k', 'l', 'q', 'tth'}
    assert result.fits['l'].results()['center'] == pytest.approx(2, abs=1e-3)
    # Q includes 2pi: |Q| = 2pi * 2 / 4A, and two-theta for d = 2A at 8 keV
    assert result.fits['q'].results()['center'] == pytest.approx(np.pi, abs=0.01)
    assert result.fits['tth'].results()['center'] == pytest.approx(45.59, abs=0.1)
    assert result.image(0).shape == (41, 41)
    assert len(result.fit_table()) == 5
    a.save_analysis(result)
    a.save_analysis(result)  # replaces the earlier analysis
    with h5py.File(filename) as nx:
        assert nx['analysis/l_axis/fit'].shape == (41,)
        assert 'peak_fit' in nx['analysis']

    bean = a.Inputs(region=a.parse_list('[1, 2, 3, 4]')).bean(['1.nxs'], 'out.nxs', step=[0.001, 0.002, 0.003])
    assert bean['step'] == [0.001, 0.002, 0.003] and bean['region'] == [1, 2, 3, 4]
    assert 'start' not in bean and 'thirdAxis' not in bean
    assert a.Inputs(step=[0.01]).bean(['1.nxs'], 'out.nxs', step=[0.001])['step'] == [0.01]
    with pytest.raises(ValueError):
        a.Inputs().bean(['1.nxs'], 'out.nxs')
    assert a.parse_list(' ') is None and a.parse_list('1 0 0') == [1., 0., 0.]
    assert a.parse_parameters(' ') is None
    assert a.parse_parameters('p1_center=2, bkg_slope = 0;') == {'p1_center': 2., 'bkg_slope': 0.}
    for bad in ('p1_center', 'p1_center=two', '=2'):
        with pytest.raises(ValueError):
            a.parse_parameters(bad)
    assert a.output_path('/p', [5, 6, 9]) == '/p/5-9_workflows_msmapper.nxs'
    assert a.output_path('/p', [5], '{first}_{last}_{scans}.nxs') == '/p/5_5_5.nxs'
    with pytest.raises(ValueError):
        a.output_path('/p', [5], '{scan}.nxs')
    assert np.allclose(result.volume.step, 0.0025)  # make_msmapper_volume: 41 points over 0.1 r.l.u.
    assert 'Step (voxel size): dh, dk, dl = (0.0025, 0.0025, 0.0025)' in result.summary()

    # voxel indexes -> Cartesian Q, for the 3D isosurface
    v = result.volume
    ends = a.voxel_coordinates(v, [[0, 0, 0], [40, 40, 40], [20, 20, 20]])
    q = 2 * np.pi / 4  # a* of a cubic a=4A cell
    assert np.allclose(np.abs(ends[0]), [0.05 * q, 0.05 * q, 1.95 * q])
    assert np.allclose(np.abs(ends[1]), [0.05 * q, 0.05 * q, 2.05 * q])
    assert np.linalg.norm(ends[2]) == pytest.approx(np.pi)
    assert a.coordinate_label(v) == 'Qx, Qy, Qz (Å⁻¹)'
    levels = [level for _, level in a.iso_levels(result)]
    assert levels == sorted(levels, reverse=True) and levels[0] == pytest.approx(0.5 * v.volume.max())
    assert a.default_step((41, 41, 41)) == 1 and a.default_step((300, 300, 300), 2_000_000) == 3

    # slices through the volume
    assert a.slice_range(41, 20, 1) == slice(20, 21) and a.slice_range(41, 20, 3) == slice(19, 22)
    assert a.slice_range(41, 0, 5) == slice(0, 5) and a.slice_range(41, 40, 5) == slice(36, 41)
    assert a.slice_range(10, 5, 100) == slice(0, 10)
    s = a.volume_slice(result, 2, 20)  # l = 2, through the peak
    assert s.image.shape == s.x.shape == s.y.shape == (41, 41)
    assert np.allclose(s.image, v.volume[:, :, 20]) and s.title == 'l = 2'
    assert np.unravel_index(s.image.argmax(), s.image.shape) == (20, 20)
    s3 = a.volume_slice(result, 0, 20, width=3)
    assert np.allclose(s3.image, v.volume[19:22].sum(axis=0)) and '3 slices summed' in s3.title
    sq = a.volume_slice(result, 2, 20, q=True)  # cubic a=4: Qx = 2pi/4 h
    assert np.allclose(sq.x[:, 0], 2 * np.pi / 4 * v.axes[0]) and sq.xlabel.startswith('Q$_x$')
    assert sq.position == 'Qz = 3.142 Å⁻¹' and 'not a plane' not in sq.title

    # non-orthogonal cells: Q = B.hkl (Busing & Levy), so |a*| = |b*| = 4pi / (sqrt(3) a) for hexagonal
    import dataclasses
    hexagonal = dataclasses.replace(v, unit_cell=np.array([3., 3., 5., 90., 90., 120.]))
    astar, bstar, cstar = a.q_matrix(hexagonal)
    assert np.linalg.norm(astar) == pytest.approx(4 * np.pi / (np.sqrt(3) * 3))
    assert np.linalg.norm(bstar) == pytest.approx(np.linalg.norm(astar))
    assert np.allclose(cstar, [0, 0, 2 * np.pi / 5]) and astar[1] == astar[2] == 0
    hex_result = a.analyse(hexagonal, fit=False)
    assert 'not a plane' not in a.volume_slice(hex_result, 2, 20, q=True).title  # constant l is constant Qz
    assert 'not a plane of constant Qx' in a.volume_slice(hex_result, 0, 20, q=True).title


FAKE_MSMAPPER = '''
import sys, json
import numpy as np
import h5py
bean = json.load(open(sys.argv[sys.argv.index('-bean') + 1]))
print('fake msmapper', bean['outputMode'])
if bean['outputMode'] == 'Coords_HKL':
    with h5py.File(bean['output'], 'w') as nx:
        nx['processed/reciprocal_space/coordinates'] = [[0.001 * n, 0, 2] for n in range(len(bean['pixelIndexes']))]
else:
    make_msmapper_volume(bean['output'])
'''


@pytest.fixture
def exec_path(tmp_path):
    """A folder that can run scripts: tmp_path, or a temporary folder in tests/ if /tmp is mounted noexec"""
    import pathlib
    import tempfile
    probe = tmp_path / 'probe.sh'
    probe.write_text('#!/bin/sh\n')
    probe.chmod(0o755)
    if os.access(probe, os.X_OK):  # False on a noexec filesystem
        yield tmp_path
        return
    with tempfile.TemporaryDirectory(dir=os.path.dirname(__file__)) as folder:
        yield pathlib.Path(folder)


def test_msmapper_window(app, experiment, config, tmp_path, exec_path):
    """Run a fake msmapper from the window: pixel step, then the volume, then the analysis"""
    import sys
    import inspect
    from mmg_qt_dataviewer.msmapper import MsMapperWindow
    from mmg_qt_dataviewer.processing import processing_menu

    assert 'MSMapper' in processing_menu(None, config, lambda: experiment)
    fake = exec_path / 'msmapper'
    fake.write_text(f"#!{sys.executable}\n{inspect.getsource(make_msmapper_volume)}\n{FAKE_MSMAPPER}")
    fake.chmod(0o755)
    window = MsMapperWindow(config, [1001, 1002], experiment)
    window.correct.setChecked(False)  # the generated scans aren't i16 files
    window.msmapper.setText(str(fake))
    window.proc_dir.setText(str(tmp_path / 'processing'))
    questions = []
    window.ask = lambda question, action: questions.append(action) or answer
    answer = False  # don't create the missing processing folder
    window.run()
    assert questions == ['Create folder'] and window.process is None
    assert not os.path.exists(tmp_path / 'processing')
    answer = True
    window.run()
    for _ in range(5):  # pixel step, then the volume
        if window.process is None:
            break
        assert window.process.waitForFinished(60000), window.console.toPlainText()
        app.processEvents()
    output = str(tmp_path / 'processing' / '1001-1002_workflows_msmapper.nxs')
    assert os.path.isfile(output), window.console.toPlainText()
    assert window.result is not None and window.result.is_peak, window.console.toPlainText()
    assert window.result.volume.filename == output
    assert 'Pixel step' in window.console.toPlainText()
    assert os.path.isfile(str(tmp_path / 'processing' / '1001-1002_workflows_msmapper_bean.json'))
    assert window.table.rowCount() == 5
    assert window.step_label.text().startswith('Step: dh, dk, dl = (') and 'pixel step' in window.step_label.text()
    # multipeakfit options: make_msmapper_volume's peak is a Gaussian with sigma 0.01
    window.n_peaks.setValue(1)
    window.peak_model.setCurrentText('gaussian')
    window.background_model.setCurrentText('linear')
    window.fit_method.setCurrentIndex(window.fit_method.findData('nelder'))
    window.fix_parameters.setText('p1_sigma=0.01')
    window.reanalyse()
    options = window.result.fit_options
    assert (options['npeaks'], options['model'], options['background'], options['method']) == \
           (1, 'gaussian', 'linear', 'nelder')
    assert options['fix_parameters'] == {'p1_sigma': 0.01} and options['initial_parameters'] is None
    assert window.result.fits['l'].results()['p1_sigma'] == pytest.approx(0.01)
    assert window.table.rowCount() == 5
    window.peak_power.setText('strong')
    with pytest.raises(ValueError, match='Peak power'):
        window.reanalyse()
    window.peak_power.clear()
    window.fit.setChecked(False)
    assert not window.peak_model.isEnabled()
    window.fit.setChecked(True)
    questions.clear()
    answer = False  # don't overwrite the output
    window.run()
    assert questions == ['Overwrite'] and window.process is None
    assert window.plots['Cuts'].ax.get_lines()
    window.log_scale['Images'].setChecked(True)
    slices = window.slices
    assert slices.axis.currentText() == 'l' and slices.index.value() == 20  # starts at the peak
    assert slices.coordinates.currentText() == 'HKL' and slices.plot.ax.collections
    slices.coordinates.setCurrentIndex(1)  # Q
    assert [slices.axis.itemText(i) for i in range(3)] == ['Qx', 'Qy', 'Qz']
    assert slices.value.text() == 'Qz = 3.142 Å⁻¹'
    slices.axis.setCurrentIndex(0)
    slices.n_sum.setValue(41)  # the whole volume: the slider can only be in the middle
    assert (slices.slider.minimum(), slices.slider.maximum(), slices.index.value()) == (20, 20, 20)
    slices.n_sum.setValue(5)
    assert (slices.slider.minimum(), slices.slider.maximum()) == (2, 38)
    slices.n_sum.setValue(3)
    slices.colormap.setCurrentText('Greys')
    slices.vmin.setText('1e8')
    slices.log.setChecked(True)
    slices.slider.setValue(5)
    assert slices.index.value() == 5 and not slices.error.text()
    assert slices.plot.ax.get_xlabel().startswith('Q$_y$') and '3 slices summed' in slices.plot.ax.get_title()
    slices.vmax.setText('lots')
    slices.redraw()
    assert 'should be a number' in slices.error.text()
    slices.coordinates.setCurrentIndex(0)  # still redraws, with an automatic maximum
    assert slices.axis.currentText() == 'h' and slices.value.text().startswith('h = ')
    assert slices.plot.ax.get_xlabel().startswith('k-axis') and 'should be a number' in slices.error.text()
    slices.vmax.clear()
    slices.redraw()
    assert not slices.error.text()
    window.save_analysis()
    window.tabs.setCurrentWidget(window.tab3d)  # the 3D view, or the install hint without pyqtgraph
    app.processEvents()
    window.close()


def test_msmapper_3d(app, tmp_path):
    """Isosurface mesh of the volume (needs the optional pyqtgraph extra), and the 3D tab without pyqtgraph"""
    pytest.importorskip('pyqtgraph')
    from mmg_qt_dataviewer.msmapper import analysis as a, view3d

    filename = str(tmp_path / '1_workflows_msmapper.nxs')
    make_msmapper_volume(filename)
    result = a.analyse(a.load_volume(filename), fit=False)
    verts, faces = view3d.compute_mesh(result, 0.5 * result.volume.volume.max())
    assert len(faces) > 0
    assert np.linalg.norm(verts.mean(axis=0)) == pytest.approx(np.pi, abs=0.01)  # centred on (0, 0, 2)
    assert np.ptp(verts, axis=0).max() < 0.1  # a small surface around the peak
    assert len(view3d.compute_mesh(result, 2 * result.volume.volume.max())[1]) == 0
    assert view3d.volume_edges(result.volume).shape == (24, 3)
    try:
        widget = view3d.Isosurface3D()
    except Exception as e:  # no OpenGL offscreen
        pytest.skip(f"OpenGL unavailable: {e}")
    widget.set_result(result)
    assert widget.levels.count() == len(a.iso_levels(result))
    widget.opacity.setValue(50)
    widget.step.setValue(2)


def test_msmapper_3d_hint(app, config, monkeypatch):
    """Without pyqtgraph the 3D tab shows how to install it"""
    from mmg_qt_dataviewer.msmapper import MsMapperWindow, view3d
    monkeypatch.setattr(view3d, 'available', lambda: False)
    window = MsMapperWindow(config)
    window.tabs.setCurrentWidget(window.tab3d)
    assert window.view3d is None
    assert 'pip install' in window.tab3d.findChild(QtWidgets.QLabel).text()
    window.close()
