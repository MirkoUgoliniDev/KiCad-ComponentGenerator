"""@brief Derive host-board lands without changing the photographed module geometry."""

from dataclasses import dataclass, fields, replace
from math import isfinite
from typing import Optional

from ..core.footprint import LocalOverrides
from ..core.package_geometry import PackageGeometry, PinSpec, pad_outline, polygon_separation
from ..services.messages import tx
from .castellated_module import CastellatedModuleParams, pad_positions, MIN_COPPER_GAP_MM
from .pin_header import (COURTYARD_MARGIN_MM as HEADER_COURTYARD_MARGIN_MM, PinHeaderParams,
                         pad_copper_gap, pin_key, validate_pad_overrides)


@dataclass
class HostLandGeometry(PackageGeometry):
    """@brief Host-board lands for pin headers: a PackageGeometry that declares its courtyard clearance.

    @note Pin headers are connectors, so their lands take the connector
        courtyard clearance `pin_header.COURTYARD_MARGIN_MM` (0.5 mm, user
        decision 2026-11-03), the margin the PinHeaderParams path already
        used; `generators.package.build_package` reads `courtyard_margin_mm`
        (review 2026-11-03, N8: the package path gave 0.25 mm). A subclass
        and not a new PackageGeometry field, so the physical geometry the
        analysis returns, its saved form and the keys derived from it stay
        exactly as they were.
    """
    #: Courtyard clearance around body and lands, mm.
    courtyard_margin_mm: Optional[float] = HEADER_COURTYARD_MARGIN_MM

    def validate(self) -> None:
        """@brief Validate the lands as a PackageGeometry, and the declared clearance.

        @throws ValueError As PackageGeometry.validate, or when the clearance
            is not a finite number >= 0.
        """
        super().validate()
        margin = self.courtyard_margin_mm
        if margin is not None and (isinstance(margin, bool) or not isinstance(margin, (int, float))
                                   or not isfinite(margin) or margin < 0):
            raise ValueError(tx("Il margine del courtyard deve essere >= 0."))


def _host_lands(geometry: PackageGeometry, **changes) -> HostLandGeometry:
    """`geometry` as HostLandGeometry with `changes` applied, every PackageGeometry field kept."""
    values = {field.name: getattr(geometry, field.name) for field in fields(PackageGeometry)}
    values.update(changes)
    return HostLandGeometry(**values)


def _land_gap(pin, other) -> float:
    """Free copper between two square-sized host lands, mm, from their real shape.

    Round lands ("circle", or "oval" with equal sides, which KiCad draws as a
    circle) and axis-aligned square lands use the exact geometry shared with
    the header generator (`pad_copper_gap`). A square land rotated by an angle
    that is not a multiple of 90 degrees falls back to the separating-axis gap
    of the rotated outlines, a lower bound of the true distance: it can only
    refuse more, never accept touching copper.
    """
    def is_round(p):
        return p.shape in {"circle", "oval"}

    def axis_aligned(p):
        return is_round(p) or float(p.rotation_deg) % 90.0 == 0.0

    if axis_aligned(pin) and axis_aligned(other):
        return pad_copper_gap(
            float(pin.x_mm), float(pin.y_mm), "circle" if is_round(pin) else "rect",
            float(pin.pad_length_mm) / 2,
            float(other.x_mm), float(other.y_mm), "circle" if is_round(other) else "rect",
            float(other.pad_length_mm) / 2)
    return polygon_separation(
        pad_outline(pin.x_mm, pin.y_mm, pin.pad_length_mm, pin.pad_width_mm, pin.rotation_deg),
        pad_outline(other.x_mm, other.y_mm, other.pad_length_mm, other.pad_width_mm,
                    other.rotation_deg))


def _validate_header_clearance(pins):
    """Reject host lands, as emitted (overrides applied), closer than MIN_COPPER_GAP_MM."""
    for index, pin in enumerate(pins):
        for other in pins[index + 1:]:
            if _land_gap(pin, other) < MIN_COPPER_GAP_MM - 1e-9:
                raise ValueError(tx("Le piazzole degli header sono troppo grandi per la distanza fra i contatti."))


def _same_hole(pin: PinSpec, footprint_overrides) -> PinSpec:
    """A mechanical hole of the module as the host footprint holds it: its effective local overrides made its own.

    The host footprint drops the module's footprint-level overrides
    (`header_footprint_params`, policy point 2), but this is the same hole:
    every value it inherited from that level is written on the hole itself,
    and a value the hole already sets wins, field by field, as along
    KiCad's pad -> footprint chain. The thermal fields exist at pad level
    only, so the footprint level never brings one. Without footprint-level
    overrides the pin is returned as it is.
    """
    inherited = LocalOverrides.from_mapping(footprint_overrides)
    if inherited is None:
        return pin
    own = LocalOverrides.from_mapping(pin.overrides)
    merged = {**inherited.to_dict(), **(own.to_dict() if own is not None else {})}
    return replace(pin, overrides=LocalOverrides(**merged))


def _checked_overrides(pad_overrides, numbers, drill) -> dict:
    """The validated overrides keyed by `pin_key`, {} for None or an empty mapping."""
    if not pad_overrides:
        return {}
    validate_pad_overrides(pad_overrides, {pin_key(number) for number in numbers}, drill)
    return {pin_key(number): override for number, override in pad_overrides.items()}


def header_footprint_params(params, pad_diameter=1.7, drill=1.0, shape="circle",
                           pad_overrides=None):
    """@brief Build independent host lands at the module's closed-hole centres.

    @param params Physical module parameters, never modified.
    @param pad_diameter Host copper diameter in mm, chosen by the user.
    @param drill Host drill diameter in mm, chosen for the header pins.
    @param shape Host copper shape (circle or square/rect).
    @param pad_overrides Optional {pin number: {"size": mm, "shape": str}}
        applied to single lands instead of the shared diameter and shape;
        an entry may hold "overrides", the land's own KiCad local overrides
        (`pin_header.validate_pad_overrides`).
    @note KiCad local overrides (solder mask, paste, clearance, zone
        connection), ONE policy for the three paths:
        1. An electrical land is a NEW pad for a header pin: it takes only
           the override declared on the header pad itself (the "overrides"
           of its `pad_overrides` entry), never the module pad's own.
        2. The host footprint does not inherit the module's footprint-level
           overrides: it is the header's land pattern, not the module's.
           (A PinHeaderParams IS the header: its own footprint-level
           overrides stay.)
        3. A mechanical hole (np_thru_hole) is the SAME hole, drilled in
           the host board where the module has it: its EFFECTIVE values are
           preserved. Each value it inherited from the module's footprint
           level, which point 2 drops, is carried on the copied hole as a
           pad-level override; its own pad-level values win, as in KiCad's
           chain (`_same_hole`).
        A castellated module has no local overrides of its own (its
        parameters do not hold any), so only point 1 applies to it.
    @return Independent parameters used only by footprint export and 2D preview.
        A package or castellated module gives a HostLandGeometry carrying the
        header courtyard clearance (`pin_header.COURTYARD_MARGIN_MM`): pin
        headers are connectors, and the PinHeaderParams path already used
        that margin (review 2026-11-03, N8: the package path gave 0.25 mm).
    @throws ValueError For missing closed holes, invalid sizes or overlapping lands,
        or an override that `pin_header.validate_pad_overrides` refuses (the
        same rule on every path: package and castellated modules included).
    """
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           or not isfinite(v) or v <= 0 for v in (pad_diameter, drill)):
        raise ValueError(tx("Dimensione pad e foro degli header devono essere positivi."))
    if shape not in {"circle", "rect"}:
        raise ValueError(tx("Forma pad header non valida."))
    if drill >= pad_diameter:
        raise ValueError(tx("Il foro degli header deve essere minore del lato/dimensione del pad."))
    if isinstance(params, PinHeaderParams):
        result = replace(params, pad_diameter=pad_diameter, drill=drill,
                         pad_shape=shape, pad_overrides=dict(pad_overrides or {}))
        result.validate()
        return result
    if isinstance(params, PackageGeometry):
        params.validate()
        electrical = [pin for pin in params.pins if pin.pad_type != "np_thru_hole"]
        if not electrical:
            raise ValueError(tx("Il montaggio con header richiede una scheda con fori passanti."))
        for pin in electrical:
            if pin.pad_type != "thru_hole":
                raise ValueError(tx("Il contatto {number} non ha un foro passante per gli header.",
                                    number=pin.number))
        # Same override rule as PinHeaderParams (review 2026-10-29, G7),
        # looked up by the shared text identity of a pin number.
        overrides = _checked_overrides(pad_overrides, (pin.number for pin in electrical), drill)
        # Preserve the declared source frame, numbering and mechanical holes.
        # Only already-drilled electrical lands receive the host dimensions.
        result_pins = []
        for pin in params.pins:
            if pin.pad_type == "np_thru_hole":
                result_pins.append(_same_hole(pin, params.overrides))
                continue
            override = overrides.get(pin_key(pin.number), {})
            size = float(override.get("size", pad_diameter))
            # Header pins are round: a slot of the module's own pad (a
            # connector tab) must not reach the host land.
            # The host land is a NEW pad: its hole takes a header pin, not
            # the module's terminal, and hole, size and shape are the
            # values the user chose for the headers. So it carries neither
            # the module pad's `lead` (the hole-versus-lead check would
            # judge the header hole against a terminal that never enters
            # it) nor its `sources` (review 2026-11-11, F9-1: the host
            # footprint was reported as «estimated pads»). None, not
            # «read»: «read» means printed in a document or verified on
            # the drawing, and no drawing was read for these values; None
            # states nothing, exactly as the lands the castellated path
            # builds below. A mechanical hole above keeps its own
            # provenance and its effective openings: it is the same hole
            # (`_same_hole`).
            result_pins.append(replace(
                pin, pad_length_mm=size, pad_width_mm=size,
                shape=override.get("shape", shape), drill_mm=drill, drill_length_mm=None,
                lead=None, sources=None,
                # Local overrides, policy point 1 (see the docstring): the
                # module pad's own belong to the module's pad, not to the
                # header land that replaces it; only an override declared
                # on the header pad itself applies.
                overrides=override.get("overrides")))
        _validate_header_clearance([pin for pin in result_pins if pin.pad_type != "np_thru_hole"])
        # Policy point 2: the module's footprint-level overrides are not
        # inherited by the host footprint, which is the header's land
        # pattern (the mechanical holes took their share above).
        result = _host_lands(params, pins=result_pins, overrides=None)
        result.validate()
        return result
    if not isinstance(params, CastellatedModuleParams):
        raise ValueError(tx("Il montaggio con header richiede una scheda con fori passanti."))
    params.validate()
    placements = list(pad_positions(params))
    overrides = _checked_overrides(pad_overrides, (placement.number for placement in placements), drill)
    pins = []
    for placement in placements:
        geometry = params.contact_geometry(placement)
        if not geometry.has_thru_holes:
            raise ValueError(tx("Il contatto {number} non ha un foro passante per gli header.",
                                number=placement.number))
        x, y = params.thru_hole_centre(placement)
        override = overrides.get(pin_key(placement.number), {})
        size = float(override.get("size", pad_diameter))
        pins.append(PinSpec(number=placement.number, x_mm=x, y_mm=y,
                            pad_length_mm=size, pad_width_mm=size,
                            side=placement.edge, name=params.silk_labels.get(placement.number, ""),
                            pad_type="thru_hole", shape=override.get("shape", shape),
                            drill_mm=drill,
                            # Policy point 1: the override declared on the
                            # header pad, validated by `_checked_overrides`.
                            overrides=override.get("overrides")))
    _validate_header_clearance(pins)
    result = HostLandGeometry(name=params.name, family="module",
                              body_length_mm=params.body_length,
                              body_width_mm=params.body_width,
                              confidence="high", needs_review=False, pins=pins)
    result.validate()
    return result
