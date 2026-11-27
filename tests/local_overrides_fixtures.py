"""@brief Footprints shared by the local-override tests: built WITHOUT any override.

Their rendered text was hashed with the writer as it stood at commit 841e03f
(before the overrides existed) and the digests are pinned in
tests/test_footprint_local_overrides.py: a footprint that sets no override
must stay byte-identical.
"""
from __future__ import annotations

import math
import re
import subprocess

import pytest

from kicadgen.core.footprint import Footprint, FpRect, LocalOverrides, Pad
from kicadgen.core.package_geometry import PackageGeometry, PinSpec
from kicadgen.generators.package import build_package
from kicadgen.generators.pin_header import PinHeaderParams, build_pin_header
from kicadgen.services.system_dependencies import find_kicad_cli


def package_geometry() -> PackageGeometry:
    """@brief A package mixing the pad kinds the writer treats differently.

    @return SMD roundrect and rect lands, a plated round hole, a plated slot
        and a mechanical hole, with a body, so every writer branch runs.
    """
    return PackageGeometry(
        name="OVR_PKG", family="custom", body_length_mm=4.0, body_width_mm=3.0,
        pins=[
            PinSpec("1", -2.5, -1.0, 1.0, 0.5, pad_type="smd", shape="roundrect"),
            PinSpec("2", -2.5, 1.0, 1.0, 0.5, pad_type="smd", shape="rect"),
            PinSpec("3", 2.5, -1.0, 1.7, 1.7, pad_type="thru_hole", shape="circle", drill_mm=1.0),
            PinSpec("4", 2.5, 1.5, 2.4, 1.6, pad_type="thru_hole", shape="oval", drill_mm=1.6,
                    drill_length_mm=0.8),
            PinSpec("MH", 0.0, 4.0, 1.2, 1.2, pad_type="np_thru_hole", shape="circle", drill_mm=1.2),
            PinSpec("EP", 0.0, 0.0, 1.6, 1.2, pad_type="smd", shape="rect"),
        ])


def direct_footprint() -> Footprint:
    """@brief A footprint assembled by hand, as a script caller would.

    @return Two SMD pads, one drilled pad and a courtyard rectangle.
    """
    footprint = Footprint(name="OVR_DIRECT", description="direct", tags="t", attr="smd")
    footprint.add_graphic(FpRect(start=(-2.0, -1.0), end=(2.0, 1.0), layer="F.CrtYd", width=0.05))
    footprint.add_pad(Pad("1", "smd", "roundrect", (-1.0, 0.0), (1.0, 0.6), ["F.Cu", "F.Paste", "F.Mask"],
                          roundrect_rratio=0.25))
    footprint.add_pad(Pad("2", "smd", "rect", (1.0, 0.0), (1.0, 0.6), ["F.Cu", "F.Paste", "F.Mask"],
                          rotation=90.0))
    footprint.add_pad(Pad("3", "thru_hole", "circle", (0.0, 2.0), (1.7, 1.7), ["*.Cu", "*.Mask"], drill=1.0))
    return footprint


#: Footprint-level margins of `SIZE_CASES`.
FOOTPRINT_MARGINS = LocalOverrides(solder_mask_margin_mm=0.05, solder_paste_margin_mm=-0.05)

#: (pad overrides, paste size, mask size) of a 2 x 1 mm rect pad under
#: `FOOTPRINT_MARGINS`, mm, as kicad-cli 10.0 plotted them (`fp export svg`,
#: 2026-11-18): pinned in tests/test_footprint_local_overrides.py and plotted
#: again by tests/test_footprint_openings_kicad.py where KiCad is installed.
SIZE_CASES = [
    # Inherits the footprint's margins.
    (None, (1.9, 0.9), (2.1, 1.1)),
    # The pad's own margins win.
    ({"solder_paste_margin_mm": -0.1, "solder_mask_margin_mm": 0.1}, (1.8, 0.8), (2.2, 1.2)),
    # Ratio of the pad ADDED to the margin inherited from the footprint.
    ({"solder_paste_margin_ratio": -0.1}, (1.5, 0.7), (2.1, 1.1)),
    # Margin and ratio of the pad together.
    ({"solder_paste_margin_mm": -0.1, "solder_paste_margin_ratio": -0.1}, (1.4, 0.6), (2.1, 1.1)),
    # An explicit zero is a value: it cancels the footprint's margin.
    ({"solder_paste_margin_mm": 0.0, "solder_mask_margin_mm": 0.0}, (2.0, 1.0), (2.0, 1.0)),
    # A positive paste margin.
    ({"solder_paste_margin_mm": 0.1}, (2.2, 1.2), (2.1, 1.1)),
]


def plot_layers(library, target, layers=("F.Mask", "F.Paste")) -> dict:
    """@brief Plot every footprint of a library with kicad-cli, one SVG per footprint and layer.

    @param library A `.pretty` folder (pathlib.Path).
    @param target An existing folder that receives one sub-folder per layer.
    @param layers The KiCad layer names to plot.
    @return {(footprint name, layer): shapes of `plotted_shapes`}.
    @note Skips the calling test where KiCad is not installed.
    """
    cli = find_kicad_cli()
    if not cli:
        pytest.skip("KiCad CLI not installed")
    result = {}
    for layer in layers:
        folder = target / layer.replace(".", "_")
        folder.mkdir()
        done = subprocess.run([cli, "fp", "export", "svg", "-o", str(folder), "-l", layer, str(library)],
                              capture_output=True, timeout=300,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert done.returncode == 0, done.stderr
        for svg in folder.glob("*.svg"):
            result[(svg.stem, layer)] = plotted_shapes(svg.read_text(encoding="utf-8"))
    return result


def plotted_shapes(svg: str) -> list:
    """@brief The filled shapes of a kicad-cli SVG plot as (core points, radius) or polygons.

    @param svg The SVG text of one plotted layer.
    @return One entry per shape, in the plot's own coordinates (mm, Y down):
        ("disc", [centre], radius) for a `<circle>`; ("stadium", [a, b],
        radius) for a round-capped stroke (how KiCad plots an oval pad);
        ("polygon", points, 0.0) for a filled outline, whose arcs KiCad has
        already turned into vertices ON the arc.
    """
    shapes = []
    stroke = 0.0
    pattern = re.compile(r'<g[^>]*style="(?P<g>[^"]*)"|<path[^>]*\sd="(?P<d>[^"]*)"'
                         r'|<circle cx="(?P<cx>[^"]*)" cy="(?P<cy>[^"]*)" r="(?P<r>[^"]*)"')
    for match in pattern.finditer(svg):
        if match.group("g") is not None:
            width = re.search(r"stroke-width:([0-9.]+)", match.group("g"))
            stroke = float(width.group(1)) if width else 0.0
        elif match.group("d") is not None:
            numbers = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", match.group("d"))]
            points = list(zip(numbers[0::2], numbers[1::2]))
            if len(points) == 2:
                shapes.append(("stadium", points, stroke / 2))
            elif points:
                shapes.append(("polygon", points, 0.0))
        else:
            shapes.append(("disc", [(float(match.group("cx")), float(match.group("cy")))],
                           float(match.group("r"))))
    return shapes


def _box(points, radius) -> tuple:
    """Axis-aligned box (x0, y0, x1, y1) of points grown by a radius."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius)


def _to_segment(point, a, b) -> float:
    """Distance from a point to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length2))
    return math.hypot(point[0] - a[0] - t * dx, point[1] - a[1] - t * dy)


def _to_outline(point, points) -> float:
    """Distance from a point to the closed outline through `points` (a point or a segment when degenerate)."""
    count = len(points)
    return min(_to_segment(point, points[i], points[(i + 1) % count]) for i in range(count))


def _key_points(core, radius) -> list:
    """Points ON the outline of a (core, radius) shape: per core corner, the two tangent points and the arc's middle."""
    count = len(core)
    if count == 1:
        return [(core[0][0] + radius * math.cos(a), core[0][1] + radius * math.sin(a))
                for a in (k * math.pi / 4 for k in range(8))]
    centre = (sum(p[0] for p in core) / count, sum(p[1] for p in core) / count)
    result = []
    for index, corner in enumerate(core):
        normals = []
        for other in (core[index - 1], core[(index + 1) % count]):
            nx, ny = corner[1] - other[1], other[0] - corner[0]
            norm = math.hypot(nx, ny)
            nx, ny = nx / norm, ny / norm
            # Outwards: away from the centre (both ways for a two-point core).
            if count == 2:
                normals.extend([(nx, ny), (-nx, -ny)])
            elif (corner[0] - centre[0]) * nx + (corner[1] - centre[1]) * ny < 0:
                normals.append((-nx, -ny))
            else:
                normals.append((nx, ny))
        result.extend((corner[0] + radius * nx, corner[1] + radius * ny) for nx, ny in normals)
        away = (corner[0] - centre[0], corner[1] - centre[1])
        if count == 2:
            norm = math.hypot(*away)
            result.append((corner[0] + radius * away[0] / norm, corner[1] + radius * away[1] / norm))
        else:
            mid = (normals[0][0] + normals[1][0], normals[0][1] + normals[1][1])
            norm = math.hypot(*mid)
            result.append((corner[0] + radius * mid[0] / norm, corner[1] + radius * mid[1] / norm))
    return result


def outline_mismatch(expected, plotted, on_arc: float = 0.002, chord: float = 0.006) -> str:
    """@brief Say how a (core, radius) shape of the program differs from one KiCad plotted; "" when it does not.

    @param expected (core points, radius) as `footprint_checks.pad_opening`
        returns it, or None for «nothing».
    @param plotted The `plotted_shapes` of the pad's layer (a list).
    @param on_arc Tolerance, mm, for a plotted vertex against the expected
        outline: KiCad puts its arc vertices ON the arc, so only the
        6-decimal text and the alignment of the two boxes count.
    @param chord Tolerance, mm, for an expected outline point against the
        plotted polygon, whose arcs are chords (KiCad's maximum arc error is
        0.005 mm), and per side for the box sizes (so twice it on a size).
    @return "" when the two are the same shape; otherwise what differs.
    @note The plot has its own origin: the two shapes are aligned on the
        centres of their boxes, then compared BOTH ways (every plotted
        vertex on the expected outline, every expected tangent and arc point
        on the plotted one), so a sharp corner is told from a rounded one
        and one radius from another. Both tolerances are far below the
        smallest difference the tests look for (0.02 mm, a 0.05 mm corner).
    @note A polygon that KiCad INFLATES (the mask of a trapezoid with a
        positive margin) has its arc vertices up to the arc error INSIDE the
        arc, not on it: pass `on_arc` = `chord` for it.
    """
    if expected is None or not plotted:
        return "" if expected is None and not plotted else f"expected {expected}, plotted {plotted}"
    if len(plotted) != 1:
        return f"{len(plotted)} shapes plotted"
    kind, points, radius = plotted[0]
    core, expected_radius = expected
    want, got = _box(core, expected_radius), _box(points, radius)
    for a, b in ((want[2] - want[0], got[2] - got[0]), (want[3] - want[1], got[3] - got[1])):
        if abs(a - b) > 2 * chord:
            return f"box {want[2] - want[0]:.4f} x {want[3] - want[1]:.4f} expected, {got[2] - got[0]:.4f} x {got[3] - got[1]:.4f} plotted"
    shift = ((want[0] + want[2] - got[0] - got[2]) / 2, (want[1] + want[3] - got[1] - got[3]) / 2)
    moved = [(x + shift[0], y + shift[1]) for x, y in points]
    if kind != "polygon":
        # A disc or a stadium is already a (core, radius): the same core and radius.
        if len(core) != len(moved) or abs(radius - expected_radius) > 1e-6:
            return f"{kind} of radius {radius} plotted, core {core} radius {expected_radius} expected"
        far = max(min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in core) for p in moved)
        return "" if far <= 1e-6 else f"{kind} axis differs by {far:.6f}"
    for vertex in moved:
        off = abs(_to_outline(vertex, core) - expected_radius)
        if off > on_arc:
            return f"plotted vertex {vertex} is {off:.4f} mm off the expected outline"
    for point in _key_points(core, expected_radius):
        off = _to_outline(point, moved)
        if off > chord:
            return f"expected outline point {point} is {off:.4f} mm off the plotted outline"
    return ""


def reference_footprints() -> dict:
    """@brief The footprints whose digests are pinned, by name.

    @return {"package", "header", "direct"} -> `Footprint`, none with an override.
    """
    return {
        "package": build_package(package_geometry()),
        "header": build_pin_header(PinHeaderParams(name="OVR_HDR", rows=2, cols=3)),
        "direct": direct_footprint(),
    }
