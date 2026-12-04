"""
Plotting functions for msmapper results, each drawing onto a list of matplotlib axes,
so the same plot can be drawn in the window and in a larger pop-out window
"""
import numpy as np
from matplotlib.colors import LogNorm, Normalize

from ..style import CURRENT
from .analysis import Analysis, CUT_RATIOS, Q_LABELS, volume_slice

DATA, FIT = 'C0', 'C3'
PLOTS = {  # tab name: (draw function name, number of axes)
    'Histogram': ('draw_histogram', 1),
    'Cuts': ('draw_cuts', 3),
    'Images': ('draw_images', 3),
    'Q': ('draw_q', 3),
    '|Q| and 2θ': ('draw_magnitude', 2),
}


def mark_peak(ax, x=None, y=None):
    for value, line in ((x, ax.axvline), (y, ax.axhline)):
        if value is not None:
            line(value, color=CURRENT['muted'], lw=0.8, ls=':')


def plot_fit(ax, result: Analysis, name: str, x: np.ndarray):
    fit = result.fits.get(name)
    if fit is not None:
        ax.plot(*fit.fit_data(x), '-', color=FIT, label='Fit')
        ax.legend(fontsize=8, frameon=False)


def draw_histogram(axes, result: Analysis):
    """Histogram of log10(voxel intensity), with lines at fractions of the maximum and the mode"""
    ax = axes[0]
    counts, edges = result.histogram
    ax.stairs(counts, edges, fill=True, color=DATA, alpha=0.7)
    max_volume = result.volume.volume.max()
    for cut in CUT_RATIOS:
        ax.axvline(np.log10(cut * max_volume), color=CURRENT['text'], lw=0.8)
        ax.text(np.log10(cut * max_volume), counts.max(), f" {cut:g}×max", color=CURRENT['text'], fontsize=8,
                va='top')
    ax.axvline(np.log10(result.mode_background), color=FIT, ls='--', lw=1, label='mode')
    ax.set_xlabel('Log$_{10}$ Voxel Intensity')
    ax.set_ylabel('N')
    ax.set_title(result.volume.title, fontsize=9)
    ax.legend(fontsize=8, frameon=False)


def draw_cuts(axes, result: Analysis):
    """Sums along each axis through the peak, background subtracted and fitted if a peak was found"""
    v = result.volume
    for n, (ax, axis, cut) in enumerate(zip(axes, v.axes, result.cuts)):
        if result.is_peak:
            ax.plot(axis, cut - result.mode_background, 'o-', ms=3, color=DATA, label='Data')
            plot_fit(ax, result, v.axis_names[n], axis)
            mark_peak(ax, x=axis[result.max_index[n]])
            others = [i for i in range(3) if i != n]
            ax.set_title(', '.join(f"{v.axis_names[i]} = {v.axes[i][result.max_index[i]]:.4g}" for i in others),
                         fontsize=9)
        else:
            ax.plot(axis, cut, '-', color=DATA)
        ax.set_xlabel(v.label(n))
        ax.set_ylabel('Summed intensity')
    axes[0].figure.suptitle(v.title if result.is_peak else f"{v.title}\nNo peak found: sums over the volume",
                            fontsize=9, color=CURRENT['text'])


def draw_images(axes, result: Analysis, log: bool = False):
    """The volume summed along each axis (within the window around the peak)"""
    v = result.volume
    for n, ax in enumerate(axes):
        x, y = [i for i in range(3) if i != n]
        image = result.image(n)
        norm = LogNorm(vmin=max(image[image > 0].min(), 1e-12) if np.any(image > 0) else None) if log else None
        mesh = ax.pcolormesh(v.axes[x], v.axes[y], image.T, shading='auto', norm=norm)
        ax.set_xlabel(v.label(x))
        ax.set_ylabel(v.label(y))
        if result.is_peak:
            ax.set_title(f"{v.axis_names[n]} = {v.axes[n][result.max_index[n]]:.4g}", fontsize=9)
            mark_peak(ax, v.axes[x][result.max_index[x]], v.axes[y][result.max_index[y]])
    axes[-1].figure.colorbar(mesh, ax=axes[-1], label='Log Intensity' if log else 'Intensity')


def draw_q(axes, result: Analysis, log: bool = False):
    """The summed images in Cartesian coordinates, Q in inverse Angstroms"""
    if result.q is None:
        axes[0].text(0.5, 0.5, 'Q not available\n(no unit cell)', ha='center', va='center',
                     transform=axes[0].transAxes, color=CURRENT['muted'])
        return
    labels = Q_LABELS
    for n, ax in enumerate(axes[:3]):
        x, y = [i for i in range(3) if i != n]
        image = result.image(n)
        norm = LogNorm(vmin=max(image[image > 0].min(), 1e-12) if np.any(image > 0) else None) if log else None
        mesh = ax.pcolormesh(result.q[x].mean(axis=n), result.q[y].mean(axis=n), image, shading='auto', norm=norm)
        ax.set_xlabel(labels[x])
        ax.set_ylabel(labels[y])
    axes[-1].figure.colorbar(mesh, ax=axes[-1], label='Log Intensity' if log else 'Intensity')


def draw_magnitude(axes, result: Analysis):
    """Intensity binned by |Q| and two-theta, with fits"""
    if result.q_bins is None:
        axes[0].text(0.5, 0.5, '|Q| not available\n(no unit cell)', ha='center', va='center',
                     transform=axes[0].transAxes, color=CURRENT['muted'])
        return
    axes[0].plot(result.q_bins, result.q_sum, '-', color=DATA, label='Data')
    plot_fit(axes[0], result, 'q', result.q_bins)
    axes[0].set_xlabel('|Q| [Å$^{-1}$]')
    axes[0].set_ylabel('Intensity')
    if result.tth_bins is not None:
        axes[1].plot(result.tth_bins, result.q_sum, '-', color=DATA, label='Data')
        plot_fit(axes[1], result, 'tth', result.tth_bins)
        axes[1].set_xlabel('Two-Theta [Deg]')
        axes[1].set_ylabel('Intensity')
    axes[0].figure.suptitle(result.volume.title, fontsize=9, color=CURRENT['text'])


def draw_slice(axes, result: Analysis, axis: int, index: int, width: int = 1, q: bool = False,
               cmap: str = 'viridis', vmin: float | None = None, vmax: float | None = None, log: bool = False):
    """An image through the volume: width slices summed along axis, centred on index, in volume axes or Q.
    Returns the analysis.Slice drawn"""
    ax = axes[0]
    s = volume_slice(result, axis, index, width, q)
    if log:
        positive = s.image[s.image > 0]
        vmin = vmin if vmin and vmin > 0 else (max(positive.min(), 1e-12) if positive.size else None)
        norm = LogNorm(vmin=vmin, vmax=vmax)
    else:
        norm = Normalize(vmin=vmin, vmax=vmax)
    mesh = ax.pcolormesh(s.x, s.y, s.image, shading='auto', cmap=cmap, norm=norm)
    ax.set_xlabel(s.xlabel)
    ax.set_ylabel(s.ylabel)
    ax.set_title(s.title, fontsize=9)
    if q:
        ax.set_aspect('equal')
    ax.figure.colorbar(mesh, ax=ax, label='Intensity')
    return s
