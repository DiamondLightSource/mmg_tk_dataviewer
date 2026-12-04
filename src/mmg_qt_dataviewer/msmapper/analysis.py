"""
MSMapper processing without Qt: the bean of inputs, checks of the scan files, the pixel step,
and loading and analysing the reciprocal space volume.

Follows mmg_toolbox's examples/example_msmapper.ipynb, except that Q includes the factor of 2pi
(Q = 2pi B.hkl), so |Q| is in inverse Angstroms and two-theta is correct.
"""
import os
import shutil
from dataclasses import dataclass, field

import numpy as np
import h5py

from mmg_toolbox import fitting
from mmg_toolbox.diffraction import msmapper
from mmg_toolbox.diffraction.lattice import bmatrix, cal2theta
from mmg_toolbox.utils.xray_utils import photon_wavelength

OUTPUT_MODES = ['Volume_HKL', 'Volume_Q']
SPLITTERS = ['nearest', 'gaussian', 'negexp', 'inverse']
FIT_OPTIONS = dict(  # keyword arguments of mmg_toolbox.fitting.multipeakfit
    npeaks=None,
    min_peak_power=None,
    peak_distance_idx=10,
    model='pvoight',
    background='linear',
    initial_parameters=None,
    fix_parameters=None,
    method='leastsq',
    remove_peaks=True,
    print_result=False,
    plot_result=False,
)
FIT_PARAMETER_NAMES = ('p1_amplitude, p1_center, p1_sigma, p1_fraction (pvoight only); '
                       'bkg_slope, bkg_intercept (linear) or bkg_amplitude, bkg_decay (exponential)')
OUTPUT_FORMAT = '{scans}_workflows_msmapper.nxs'  # default output name; {scans} is 1234 or 1234-1240
PIXEL_INDEXES = [[0, 0, 0], [1, 1, 1], [2, 2, 2]]  # plus the detector centre, to find the hkl step per pixel
MAX_CENTRE_DIFFERENCE = 0.3  # largest |hkl| difference between the detector centre and the scan's hkl
RECIPROCAL_SPACE = '/processed/reciprocal_space'
CUT_RATIOS = (1e-3, 1e-2, 1e-1)  # fractions of the maximum intensity marked on the histogram
MAX_ISO_VOXELS = 2_000_000  # isosurfaces stride through larger volumes, to stay quick with software OpenGL


def default_msmapper() -> str:
    """The msmapper executable: the DLS install, else msmapper on the PATH"""
    if os.path.exists(msmapper.MSMAPPER):
        return msmapper.MSMAPPER
    return shutil.which('msmapper') or msmapper.MSMAPPER


def parse_list(text) -> list[float] | None:
    """'[1, 0, 0]', '1 0 0' or '0.001' -> list of floats, or None if blank"""
    text = str(text if text is not None else '').strip().strip('[]()')
    if not text or text.lower() == 'none':
        return None
    return [float(value) for value in text.replace(',', ' ').split()]


def parse_parameters(text: str) -> dict[str, float] | None:
    """Fit parameters typed as 'p1_center=2.0, bkg_slope=0', or None if blank"""
    parameters = {}
    for item in text.replace(';', ',').split(','):
        if not item.strip():
            continue
        name, sep, value = item.partition('=')
        try:
            if not sep or not name.strip():
                raise ValueError
            parameters[name.strip()] = float(value)
        except ValueError:
            raise ValueError(f"'{item.strip()}' should be name=value, e.g. p1_center=2.0")
    return parameters or None


def corrected_path(processing_dir: str, filename: str) -> str:
    name = os.path.splitext(os.path.basename(filename))[0]
    return os.path.join(processing_dir, f"{name}_corrected.nxs")


def output_path(processing_dir: str, scan_numbers: list[int], fmt: str = OUTPUT_FORMAT) -> str:
    """
    Name of the msmapper output file from a format like OUTPUT_FORMAT, e.g. 1234_workflows_msmapper.nxs
    The format can use {scans} (1234 or 1234-1240), {first} and {last}.
    """
    first, last = scan_numbers[0], scan_numbers[-1]
    scans = f"{first}" if len(scan_numbers) == 1 else f"{first}-{last}"
    try:
        name = fmt.format(scans=scans, first=first, last=last)
    except (KeyError, IndexError, ValueError) as e:
        raise ValueError(f"Bad msmapper output format '{fmt}' (use {{scans}}, {{first}} or {{last}}): {e}")
    return os.path.join(processing_dir, name)


def step_text(names: list[str], step: list[float]) -> str:
    """e.g. 'dh, dk, dl = (0.002, 0.002, 0.002)'"""
    return f"{', '.join('d' + n for n in names)} = ({', '.join(f'{s:.3g}' for s in step)})"


@dataclass
class Inputs:
    """The msmapper options, as in the notebook's parameters cell"""
    output_mode: str = 'Volume_HKL'
    crystal_frame: bool = False  # for Volume_Q: the crystal frame if True, otherwise the lab frame
    splitter_name: str = 'nearest'
    splitter_parameter: float = 2.0  # distance to half-height of the weight function
    scale_factor: float = 2.0  # oversampling factor for each image
    step: list[float] | None = None  # voxel size; None to use the pixel step
    start: list[float] | None = None  # [h, k, l] of the bottom corner of the volume
    shape: list[int] | None = None  # size of the volume in voxels
    region: list[int] | None = None  # [sx, ex, sy, ey] region of interest on the detector
    third_axis: list[float] | None = None  # [h, k, l] direction of the volume's z-axis
    azi_plane_normal: list[float] | None = None  # [h, k, l] sets the volume's x-axis, normal to z
    correct_polarisation: bool = False
    reduce_box: bool = True  # reduce the volume to its non-zero voxels
    normalisation: str = 'rc'  # monitor to normalise by

    def bean(self, inputs: list[str], output: str, step: list[float] | None = None) -> dict:
        """The msmapper bean (json options), using step if self.step is None"""
        step = self.step or step
        if not step:
            raise ValueError('No step size: enter a step, or estimate it from the pixel step')
        bean = {
            "inputs": list(inputs),
            "output": output,
            "splitterName": self.splitter_name,
            "splitterParameter": self.splitter_parameter,
            "scaleFactor": self.scale_factor,
            "step": [float(s) for s in step],
            "outputMode": self.output_mode,
            "toCrystalFrame": self.crystal_frame,
            "monitorName": self.normalisation,
            "correctPolarization": self.correct_polarisation,
            "reduceToNonZero": self.reduce_box,
        }
        optional = {
            "thirdAxis": self.third_axis,
            "aziPlaneNormal": self.azi_plane_normal,
            "region": [int(v) for v in self.region] if self.region else None,
            "start": self.start,
            "shape": [int(v) for v in self.shape] if self.shape else None,
        }
        bean.update({name: value for name, value in optional.items() if value})
        return bean


def coords_bean(filename: str, output: str, pixel_indexes: list[list[int]]) -> dict:
    """Bean asking msmapper for the hkl of some detector pixels"""
    return {
        "inputs": [filename],
        "output": output,
        "outputMode": "Coords_HKL",
        "pixelIndexes": pixel_indexes,
    }


@dataclass
class ScanCheck:
    """Values from a scan file that msmapper relies on, with any problems found"""
    filename: str
    hkl: np.ndarray | None = None
    hkl_range: str = ''
    detector: str = ''
    shape: tuple = ()
    ub_difference: float | None = None
    transformations: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def centre(self) -> list[int]:
        return [n // 2 for n in self.shape]

    def summary(self) -> str:
        lines = [
            f"File: {self.filename}",
            f"HKL: {np.round(self.hkl, 3).tolist() if self.hkl is not None else '?'} {self.hkl_range}",
            f"Detector: {self.detector or '?'}",
            f"Dataset shape: {self.shape}, centre: {self.centre}",
        ]
        if self.ub_difference is not None:
            lines.append(f"Difference between NeXus and DiffCalc UB matrices: {self.ub_difference:.4g}"
                         + (' (the corrected file uses the DiffCalc UB)' if self.ub_difference > 0.01 else ''))
        if self.transformations:
            lines += ['Transformations (measurement shape == transformation shape, mean values):',
                      *self.transformations]
        lines += [f"⚠ {error}" for error in self.errors]
        return '\n'.join(lines)


def check_scan(filename: str) -> ScanCheck:
    """Read the hkl, detector, UB matrix and NXtransformations from an (i16) scan file"""
    check = ScanCheck(filename)
    with h5py.File(filename, 'r') as hdf:
        try:
            group = 'entry/measurement' if 'h' in hdf.get('entry/measurement', {}) \
                else 'entry/instrument/diffractometer_sample'
            h, k, l = (np.asarray(hdf[f"{group}/{name}"][...]) for name in 'hkl')
            check.hkl = np.array([np.mean(h), np.mean(k), np.mean(l)])
            check.hkl_range = f"shape: {h.shape}"
            if h.size > 1:
                start = np.round([h.flat[0], k.flat[0], l.flat[0]], 3)
                end = np.round([h.flat[-1], k.flat[-1], l.flat[-1]], 3)
                check.hkl_range += f" {start}-{end}"
        except KeyError:
            check.errors.append('hkl not found in entry/measurement or entry/instrument/diffractometer_sample')

        detector = next((obj for obj in hdf.get('entry/instrument', {}).values()
                         if isinstance(obj, h5py.Group) and obj.attrs.get('NX_class') in (b'NXdetector', 'NXdetector')
                         and 'data' in obj), None)
        if detector is None:
            check.errors.append('NXdetector with data not found')
        else:
            check.detector = detector['data'].name
            check.shape = detector['data'].shape

        try:
            ub_matrix = hdf['entry/sample/ub_matrix'][0]
            diffcalc_ub = np.array([[hdf[f'entry/instrument/xtlinfo_extra/UB{n + 1}{m + 1}'][()]
                                     for m in range(3)] for n in range(3)], dtype=float)
            diffcalc_ub_lab = (msmapper.DIFFCALC2LAB @ diffcalc_ub) / (2 * np.pi)
            check.ub_difference = float(np.sum(np.square(ub_matrix - diffcalc_ub_lab)))
        except KeyError:
            check.errors.append('UB matrix not checked: needs entry/sample/ub_matrix and '
                                'entry/instrument/xtlinfo_extra/UB11...UB33 (DiffCalc)')

        for transformation, measurement in msmapper.TRANSFORMATIONS.items():
            name = transformation.split('/')[-1]
            if transformation not in hdf or measurement not in hdf:
                check.transformations.append(f" {name:>12}: missing")
                continue
            m_val, t_val = hdf[measurement][...], hdf[transformation][...]
            check.transformations.append(
                f" {name:>12}: {m_val.shape}=={t_val.shape}, {np.mean(m_val):.2f}=={np.mean(t_val):.2f}")
    return check


@dataclass
class PixelStep:
    step: list[float]
    hkl_centre: np.ndarray
    centre_difference: float
    text: str

    @property
    def ok(self) -> bool:
        return self.centre_difference <= MAX_CENTRE_DIFFERENCE


def read_pixel_step(coords_file: str, pixel_indexes: list[list[int]], file_hkl: np.ndarray | None) -> PixelStep:
    """Read the Coords_HKL output of msmapper: the hkl step per pixel, and check the detector centre"""
    with h5py.File(coords_file, 'r') as hdf:
        coords = hdf[f'{RECIPROCAL_SPACE}/coordinates'][...]
    hkl_centre = coords[-1, :]
    difference = float(np.linalg.norm(file_hkl - hkl_centre)) if file_hkl is not None else 0.
    step = np.abs(np.mean(np.diff(coords[:-1, :], axis=0), axis=0))
    if np.any(step == 0) and np.any(step > 0):  # a voxel can't have zero size
        step[step == 0] = step[step > 0].min()
    lines = ['Pixel -> hkl:'] + [f" {idx} -> {np.round(coord, 4)}" for idx, coord in zip(pixel_indexes, coords)]
    lines += [
        f"Detector centre hkl from msmapper: {np.round(hkl_centre, 3)}",
        f"Detector centre hkl in the scan file: {np.round(file_hkl, 3) if file_hkl is not None else '?'}",
        f"Difference: {difference:.3g}" + (' ⚠ the detector centre and volume centre do not match'
                                          if difference > MAX_CENTRE_DIFFERENCE else ''),
        'Pixel step (h, k, l) = (%.2g, %.2g, %.2g)' % tuple(step),
    ]
    return PixelStep(step.tolist(), hkl_centre, difference, '\n'.join(lines))


@dataclass
class Volume:
    """The reciprocal space volume made by msmapper, with metadata from the original scan"""
    filename: str
    axes: list[np.ndarray]
    axis_names: list[str]
    volume: np.ndarray
    scan_command: str = ''
    crystal: str = ''
    temperature: float = 0.
    unit_cell: np.ndarray | None = None
    energy: float = 0.  # keV
    solid_angle: float = 1.

    @property
    def is_hkl(self) -> bool:
        return self.axis_names == ['h', 'k', 'l']

    @property
    def step(self) -> list[float]:
        """Voxel size along each axis"""
        return [float(axis[1] - axis[0]) if axis.size > 1 else 0. for axis in self.axes]

    @property
    def title(self) -> str:
        command = self.scan_command if len(self.scan_command) <= 50 else \
            f"{self.scan_command[:25]}...{self.scan_command[-25:]}"
        return f"{os.path.basename(self.filename)} '{self.crystal}' {self.temperature:.3g} K\n{command}"

    def label(self, n: int) -> str:
        return f"{self.axis_names[n]}-axis" + (' (r.l.u.)' if self.is_hkl else '')


def load_volume(filename: str, normalise_solid_angle: bool = True) -> Volume:
    """Load the volume and its axes from an msmapper output file"""
    with h5py.File(filename, 'r') as hdf:
        def get(path, default=0.):
            dataset = hdf.get(path)
            return dataset[()] if isinstance(dataset, h5py.Dataset) else default

        def get_str(path) -> str:
            value = get(path, '')
            value = value.decode() if isinstance(value, bytes) else value
            return str(np.squeeze(value)) if not isinstance(value, str) else value

        group = hdf[RECIPROCAL_SPACE]
        names = [name[:-5] for name in group if name.endswith('-axis')]
        if all(n in names for n in 'hkl'):
            names = ['h', 'k', 'l']
        axes = [group[f"{name}-axis"][...] for name in names]
        volume = group['volume'][...]
        # metadata linked from the original scan file
        scan_command = get_str('/entry0/user_input/cmd') or get_str('/entry0/scan_command')
        unit_cell = np.squeeze(get('/entry0/sample/unit_cell', None)) if '/entry0/sample/unit_cell' in hdf else None
        # pixel size and detector distance (mm) of the first detector that has them
        pixel_size, distance = 0.1, 1000.
        for detector in hdf.get('/entry0/instrument', {}).values():
            if isinstance(detector, h5py.Group) and 'module/fast_pixel_direction' in detector:
                pixel_size = float(np.squeeze(detector['module/fast_pixel_direction'][()]))
                if 'transformations/origin_offset' in detector:
                    distance = float(np.squeeze(detector['transformations/origin_offset'][()]))
                break
        result = Volume(
            filename=filename,
            axes=axes,
            axis_names=names,
            volume=volume,
            scan_command=scan_command,
            crystal=get_str('/entry0/sample/name'),
            temperature=float(np.squeeze(get('/entry0/instrument/temperature_controller/Tsample'))),
            unit_cell=unit_cell,
            energy=float(np.squeeze(get('/entry0/sample/beam/incident_energy'))),
            solid_angle=pixel_size ** 2 / distance ** 2,
        )
    if normalise_solid_angle:  # average solid angle subtended by each pixel
        result.volume = result.volume * result.solid_angle
    return result


@dataclass
class Analysis:
    """Statistics, peak search, cuts, fits and |Q| of a volume, as in the msmapper notebook"""
    volume: Volume
    background: float
    signal: float
    mode_background: float  # most common voxel intensity
    max_index: tuple[int, int, int]
    histogram: tuple[np.ndarray, np.ndarray]  # counts and bin edges of log10(non-zero intensity)
    signal_voxels: int
    nonzero_voxels: int
    is_peak: bool
    window: tuple[slice, slice, slice]  # region around the peak used for the cuts and images
    cuts: list[np.ndarray]  # sums along each axis within the window
    q: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None  # Qx, Qy, Qz of each voxel (HKL volumes)
    q_bins: np.ndarray | None = None  # |Q| bin centres
    tth_bins: np.ndarray | None = None  # two-theta of the bin centres
    q_sum: np.ndarray | None = None
    q_mean: np.ndarray | None = None
    fit_options: dict = field(default_factory=dict)
    fits: dict = field(default_factory=dict)  # 'h', 'k', 'l', 'q', 'tth': FitResults
    errors: list[str] = field(default_factory=list)

    @property
    def peak_position(self) -> list[float]:
        return [float(axis[i]) for axis, i in zip(self.volume.axes, self.max_index)]

    def image(self, n: int) -> np.ndarray:
        """Volume summed along axis n within the window around the peak: the plane of the other two axes"""
        window = [slice(None)] * 3
        window[n] = self.window[n]
        return self.volume.volume[tuple(window)].sum(axis=n)

    def summary(self) -> str:
        v = self.volume
        lines = [
            f"File: {v.filename}",
            f"Crystal: {v.crystal}, T = {v.temperature:.3g} K, E = {v.energy:.4g} keV",
            f"Scan command: {v.scan_command}",
            f"Volume shape: {v.volume.shape}",
            f"Step (voxel size): {step_text(v.axis_names, v.step)}",
            *(f"{name}-axis: {axis.min():.4g} to {axis.max():.4g} ({axis.size} points)"
              for name, axis in zip(v.axis_names, v.axes)),
            f"Normalised by the solid angle of each pixel: {v.solid_angle:.4g} sr",
            '',
            f"Signal: {self.signal:.4g}",
            f"Background: {self.background:.4g}",
            f"Most common intensity (mode): {self.mode_background:.4g}",
            f"Signal / sqrt(background): {self.signal / np.sqrt(self.background):.4g}",
            f"Signal i, j, k: {self.max_index}",
            f"Signal {', '.join(v.axis_names)}: ({', '.join(f'{p:.3f}' for p in self.peak_position)})",
            f"Signal voxels: {self.signal_voxels} [{self.signal_voxels / self.nonzero_voxels:.3%}]",
            f"Peak found: {self.is_peak}",
        ]
        return '\n'.join(lines + [f"⚠ {error}" for error in self.errors])

    def fit_table(self) -> list[list[str]]:
        """Rows of [axis, amplitude, centre, fwhm, background] for each fit"""
        return [[name, *(fit.get_string(p) for p in ('amplitude', 'center', 'fwhm', 'background'))]
                for name, fit in self.fits.items()]

    def fit_text(self) -> str:
        return '\n\n'.join(f"### {name}\n{fit}" for name, fit in self.fits.items())


def bin_magnitude(qmag: np.ndarray, volume: np.ndarray, max_bins: int = 100):
    """Sum and mean of the volume in bins of |Q|; returns centres, sums, means"""
    qmag, volume = qmag.ravel(), volume.ravel()
    qmin, qrange = qmag.min(), np.ptp(qmag)
    diffs = np.diff(np.sort(qmag))
    diffs = diffs[diffs < 0.5 * qrange]
    width = np.max(diffs) if diffs.size else qrange / max_bins
    if width <= 0 or qrange / width > max_bins:
        width = qrange / max_bins
    centres = np.arange(qmin, qmag.max(), width) if width > 0 else np.array([qmin])
    index = np.clip(((qmag - qmin) / width).astype(np.int64) if width > 0 else 0, 0, len(centres) - 1)
    sums = np.bincount(index, weights=volume, minlength=len(centres))
    counts = np.bincount(index, minlength=len(centres))
    means = np.divide(sums, counts, out=np.zeros_like(sums), where=counts > 0)
    return centres, sums, means


def q_matrix(volume: Volume) -> np.ndarray | None:
    """
    (2π·B)ᵀ, so that Q = hkl @ q_matrix in Cartesian Å⁻¹, or None if the file has no unit cell.
    Busing & Levy: Q = B·hkl, so the rows of q_matrix are a*, b*, c*: a* is along x and b* is in the xy plane,
    so planes of constant l are planes of constant Qz.
    """
    if volume.unit_cell is None or np.size(volume.unit_cell) != 6:
        return None
    return 2 * np.pi * np.asarray(bmatrix(*np.asarray(volume.unit_cell, dtype=float).ravel())).T


def voxel_coordinates(volume: Volume, indexes: np.ndarray) -> np.ndarray:
    """
    Convert fractional voxel indexes (N×3, e.g. isosurface vertices) to coordinates:
    Cartesian Q (Å⁻¹) for HKL volumes with a unit cell, so non-cubic cells keep their true shape,
    otherwise the axis values (h, k, l without a unit cell, or Volume_Q, which is already in Q)
    """
    indexes = np.asarray(indexes, dtype=float).reshape(-1, 3)
    coords = np.column_stack([np.interp(indexes[:, n], np.arange(len(axis)), axis)
                              for n, axis in enumerate(volume.axes)])
    bmat = q_matrix(volume) if volume.is_hkl else None
    return coords @ bmat if bmat is not None else coords


def coordinate_label(volume: Volume) -> str:
    """Names and units of the coordinates returned by voxel_coordinates"""
    if volume.is_hkl:
        return 'Qx, Qy, Qz (Å⁻¹)' if q_matrix(volume) is not None else 'h, k, l (r.l.u.)'
    return f"{', '.join(volume.axis_names)} (Å⁻¹)"


Q_LABELS = ['Q$_x$ [Å$^{-1}$]', 'Q$_y$ [Å$^{-1}$]', 'Q$_z$ [Å$^{-1}$]']
Q_NAMES = ['Qx', 'Qy', 'Qz']


def slice_range(size: int, index: int, width: int = 1) -> slice:
    """width slices centred on index, kept inside 0 to size"""
    width = max(1, min(width, size))
    start = min(max(index - (width - 1) // 2, 0), size - width)
    return slice(start, start + width)


@dataclass
class Slice:
    """An image through the volume: intensity and x, y coordinates of each pixel, all the same 2D shape"""
    image: np.ndarray
    x: np.ndarray
    y: np.ndarray
    xlabel: str
    ylabel: str
    position: str  # where the slice is, e.g. 'l = 2' or 'Qz = 3.142 Å⁻¹'
    title: str


def volume_slice(result: Analysis, axis: int, index: int, width: int = 1, q: bool = False) -> Slice:
    """
    Sum width slices of the volume, centred on index along axis, as an image of the other two axes.
    q=True gives each pixel's Cartesian Q (Å⁻¹), as the Q tab does, so non-cubic cells keep their shape.
    """
    v = result.volume
    if q and result.q is None:
        raise ValueError('Q is not available: the file has no unit cell')
    selected = slice_range(v.volume.shape[axis], index, width)
    window = [slice(None)] * 3
    window[axis] = selected
    window = tuple(window)
    image = v.volume[window].sum(axis=axis)
    x, y = [i for i in range(3) if i != axis]
    if q:
        xs, ys = (result.q[i][window].mean(axis=axis) for i in (x, y))
        labels = Q_LABELS[x], Q_LABELS[y]
    else:
        xs, ys = np.meshgrid(v.axes[x], v.axes[y], indexing='ij')
        labels = v.label(x), v.label(y)
    values = v.axes[axis][selected]
    position = f"{v.axis_names[axis]} = {values[0]:.4g}" + (f" to {values[-1]:.4g}" if values.size > 1 else '')
    title = position
    if q:
        q_slice = result.q[axis][window]
        q_position = f"{Q_NAMES[axis]} = {q_slice.min():.4g}"
        if not np.isclose(q_slice.min(), q_slice.max()):
            q_position += f" to {q_slice.max():.4g}"
        q_position += ' Å⁻¹'
        title = q_position if not v.is_hkl else f"{q_position}   ({position})"
        first = [slice(None)] * 3
        first[axis] = selected.start
        if not np.allclose(result.q[axis][tuple(first)], q_slice.flat[0]):
            title += f"\nnot a plane of constant {Q_NAMES[axis]}: the cell axes aren't orthogonal"
        position = q_position
    if values.size > 1:
        title += f"   ({values.size} slices summed)"
    return Slice(image, xs, ys, *labels, position, title)


def iso_levels(result: Analysis) -> list[tuple[str, float]]:
    """Isosurface levels (name, intensity): half maximum, the histogram's fractions of the maximum, then the mode"""
    maximum = float(result.volume.volume.max())
    levels = [(f"{ratio:g}×max", ratio * maximum) for ratio in (0.5,) + tuple(sorted(CUT_RATIOS, reverse=True))]
    levels.append(('mode', float(result.mode_background)))
    return [(name, level) for name, level in levels if 0 < level < maximum]


def default_step(shape: tuple[int, ...], max_voxels: int = MAX_ISO_VOXELS) -> int:
    """Smallest stride through the volume that keeps the isosurface below max_voxels, for speed"""
    step = 1
    while np.prod([-(-n // step) for n in shape]) > max_voxels:
        step += 1
    return step


def analyse(volume: Volume, fit_options: dict | None = None, window_size: int = 10, fit: bool = True) -> Analysis:
    """Find the peak, sum cuts through it, fit them, and bin the volume by |Q|"""
    options = dict(FIT_OPTIONS if fit_options is None else fit_options)
    data = volume.volume
    nonzero = data[data > 0]
    if nonzero.size == 0:
        raise ValueError(f"The volume in {volume.filename} is empty")
    background = nonzero.min() + 1
    signal = nonzero.max() - background
    max_index = tuple(int(i) for i in fitting.max_index(data))
    counts, edges = np.histogram(np.log10(nonzero), 100)
    mode_background = 10 ** edges[np.argmax(counts)]
    signal_voxels = int(np.count_nonzero(nonzero > mode_background))
    is_peak = bool(signal_voxels / nonzero.size > 0.05 and signal > 3 * np.sqrt(background))
    if is_peak:
        window = tuple(slice(max(i - window_size, 0), i + window_size) for i in max_index)
    else:
        window = (slice(None),) * 3
    cuts = [
        data[:, window[1], window[2]].sum(axis=(1, 2)),
        data[window[0], :, window[2]].sum(axis=(0, 2)),
        data[window[0], window[1], :].sum(axis=(0, 1)),
    ]
    result = Analysis(
        volume=volume, background=background, signal=signal, mode_background=mode_background,
        max_index=max_index, histogram=(counts, edges), signal_voxels=signal_voxels,
        nonzero_voxels=int(nonzero.size), is_peak=is_peak, window=window, cuts=cuts, fit_options=options,
    )

    # Cartesian coordinates of each voxel, Q in inverse Angstroms (broadcast: volumes can be 100s of MB)
    a0, a1, a2 = (axis.reshape(shape) for axis, shape in zip(volume.axes, [(-1, 1, 1), (1, -1, 1), (1, 1, -1)]))
    full = np.zeros(data.shape)
    if volume.is_hkl:
        bmat = q_matrix(volume)
        if bmat is not None:
            result.q = tuple(a0 * bmat[0, i] + a1 * bmat[1, i] + a2 * bmat[2, i] + full for i in range(3))
        else:
            result.errors.append('No unit cell in the file, so Q is not calculated')
    else:
        result.q = (a0 + full, a1 + full, a2 + full)  # Volume_Q is already in Q
    del full
    if result.q is not None:
        qmag = np.sqrt(sum(qi ** 2 for qi in result.q))
        result.q_bins, result.q_sum, result.q_mean = bin_magnitude(qmag, data)
        if volume.energy > 0:
            with np.errstate(invalid='ignore'):
                result.tth_bins = cal2theta(result.q_bins, photon_wavelength(volume.energy))

    if fit and is_peak:
        fit_cuts(result)
    return result


def fit_cuts(result: Analysis):
    """Fit peaks to the background-subtracted cuts, and to |Q| and two-theta"""
    def fit(name, x, y):
        try:
            result.fits[name] = fitting.multipeakfit(x, y, **result.fit_options)
        except Exception as e:
            result.errors.append(f"{name} fit failed: {e}")

    result.fits.clear()
    for name, axis, cut in zip(result.volume.axis_names, result.volume.axes, result.cuts):
        cut = cut - result.mode_background
        fit(name, axis[cut > 0], cut[cut > 0])
    if result.q_bins is not None:
        keep = result.q_mean > 0
        edges = slice(10, -10)  # remove the edges after removing zeros
        fit('q', result.q_bins[keep][edges], result.q_sum[keep][edges])
        if result.tth_bins is not None:
            fit('tth', result.tth_bins[keep][edges], result.q_sum[keep][edges])


def save_analysis(result: Analysis):
    """Add the cuts, Q axes, |Q| averages and fits to the msmapper file, replacing any earlier analysis"""
    if not result.volume.is_hkl:
        raise ValueError('Only Volume_HKL results can be saved (the analysis links to the h, k and l axes)')
    if result.q is None or result.q_bins is None:
        raise ValueError('Q could not be calculated, so the analysis can not be saved')
    with h5py.File(result.volume.filename, 'a') as hdf:
        if 'analysis' in hdf:
            del hdf['analysis']
    names = ('h', 'k', 'l', 'q', 'tth')
    fitted = all(name in result.fits for name in names)
    tth = result.tth_bins if result.tth_bins is not None else np.zeros_like(result.q_bins)
    cuts = [cut - result.mode_background for cut in result.cuts] if result.is_peak else result.cuts
    msmapper.update_msmapper_nexus(
        filename=result.volume.filename,
        hkl_slice=tuple(cuts),
        orthogonal_axes=result.q,
        average_axes=(result.q_bins, tth, result.q_mean),
        fit_options=result.fit_options if fitted else None,
        **({f"{name}_result": result.fits[name] for name in names} if fitted else {}),
    )
