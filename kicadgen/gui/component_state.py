"""@brief Non-graphical parameters of the component being generated.

@details The Footprint 2D and Genera tabs were removed on 2026-09-26 together
with the «Utente avanzato» mode. Their editors were, at the same time, the
store that the automatic generation reads: matrix and castellated footprint
parameters, the 3D body, description and tags. This module keeps that data
without any widget.

Each value keeps a default, a range and a precision (numbers are rounded to
0.01 mm for lengths). A value outside the range is clamped, and
`MainWindow._validate_automatic_input` rejects extracted values outside it
before they are applied. Since 2026-09-26 the ranges are PHYSICAL limits
(what cannot exist, e.g. a length of zero or beyond 300 mm, the largest board
the program handles), not the arbitrary spin-box limits of the removed
editors: a value that is merely unusual is applied and reported by a warning
in the log (`MainWindow._plausibility_warnings`), never refused.

@note The read/write methods deliberately keep the names the editors had
    (`value`/`setValue`, `text`/`setText`, `isChecked`/`setChecked`): every
    caller of the generation reads parameters through them, so replacing the
    storage does not change a single computation.
"""
from __future__ import annotations

import math
import re
import uuid
from typing import Callable

#: Largest length the program handles, in mm: the edge of the largest board
#: (and of the preview canvas). Same limit as the board and body fields.
MAX_LENGTH_MM = 300.0
#: Smallest height of a body or component, in mm (a thin film or a flat
#: shield; below it a solid cannot be modelled meaningfully).
MIN_HEIGHT_MM = 0.05
#: Smallest length of a body, in mm (same order as the smallest chip
#: packages, 01005 = 0.4 x 0.2 mm).
MIN_LENGTH_MM = 0.05
#: Height sources that are a reading, not a guess: typed by the user, taken
#: from a datasheet drawing, or measured.
MEASURED_HEIGHT_SOURCES = ("user", "datasheet", "measured")

#: Keys of a castellated side as stored in `MainWindow._sides`.
SIDE_KEYS = ("edge", "count", "pitch_mm", "offset_mm", "first_pin", "reverse", "contact_style",
             "half_hole_diameter_mm", "through_hole_drill_mm",
             "half_hole_diameter_declared", "through_hole_drill_declared",
             "pad_length_mm", "pad_width_mm", "pad_length_declared", "pad_width_declared")


class _Observable:
    """Hold change listeners; a failing listener never corrupts the value."""

    def __init__(self) -> None:
        """@brief Start with no listeners; `on_change` registers them.

        @note Subclasses call this before storing their first value, so a
            listener can never be notified about the initial assignment.
        """
        self._listeners: list[Callable] = []

    def on_change(self, callback: Callable) -> None:
        """@brief Call `callback(new_value)` after every actual change.

        @param callback Listener; called only when the stored value changes,
            like Qt's valueChanged/toggled/textChanged.
        """
        self._listeners.append(callback)

    def _notify(self, value) -> None:
        for callback in list(self._listeners):
            callback(value)


class BoundedValue(_Observable):
    """@brief A number with the range and precision of the editor it replaces.

    @note Same order as QDoubleSpinBox: round to the declared decimals, then
        clamp into [minimum, maximum]. Integers (`decimals=0, integer=True`)
        truncate like QSpinBox after rounding.
    """

    def __init__(self, value: float, minimum: float, maximum: float, *,
                 decimals: int = 2, integer: bool = False) -> None:
        """@brief Create the value already normalised.

        @param value Default value.
        @param minimum Lowest accepted value.
        @param maximum Highest accepted value.
        @param decimals Digits kept after the decimal point.
        @param integer True for counts: the value is an int.
        """
        super().__init__()
        if minimum > maximum:
            raise ValueError("minimum must not exceed maximum")
        self._minimum, self._maximum = minimum, maximum
        self._decimals, self._integer = decimals, integer
        self._value = self._normalise(value)

    def _normalise(self, value):
        number = round(float(value), 0 if self._integer else self._decimals)
        number = min(max(number, self._minimum), self._maximum)
        return int(number) if self._integer else number

    def value(self):
        """@brief Return the stored value (int for counts, float otherwise).

        @return The current value, already rounded and clamped.
        """
        return self._value

    def setValue(self, value) -> None:
        """@brief Store `value` rounded and clamped; notify when it changed.

        @param value New value; converted with float() first.
        @throws ValueError When `value` is a string that float() cannot parse.
        @throws TypeError When `value` is neither a number nor a string
            (None included).
        """
        normalised = self._normalise(value)
        if normalised != self._value:
            self._value = normalised
            self._notify(normalised)

    def minimum(self):
        """@brief Return the lowest accepted value.

        @return The lower clamp bound given at construction.
        """
        return self._minimum

    def maximum(self):
        """@brief Return the highest accepted value.

        @return The upper clamp bound given at construction.
        """
        return self._maximum


class TextValue(_Observable):
    """@brief A free text parameter (description, tags, colors, pin lists)."""

    def __init__(self, text: str = "") -> None:
        """@brief Create the value.

        @param text Default text.
        """
        super().__init__()
        self._text = str(text)

    def text(self) -> str:
        """@brief Return the stored text.

        @return The current text, "" when empty.
        """
        return self._text

    def setText(self, text) -> None:
        """@brief Store `text`; notify when it changed.

        @param text New text; None counts as empty.
        """
        text = "" if text is None else str(text)
        if text != self._text:
            self._text = text
            self._notify(text)

    def clear(self) -> None:
        """@brief Empty the text."""
        self.setText("")


class FlagValue(_Observable):
    """@brief An on/off parameter (castellated layout, 3D model requested)."""

    def __init__(self, checked: bool = False) -> None:
        """@brief Create the flag.

        @param checked Default state.
        """
        super().__init__()
        self._checked = bool(checked)

    def isChecked(self) -> bool:
        """@brief Return the stored state.

        @return True when the flag is on.
        """
        return self._checked

    def setChecked(self, checked) -> None:
        """@brief Store the state; notify when it changed.

        @param checked New state, converted with bool().
        """
        checked = bool(checked)
        if checked != self._checked:
            self._checked = checked
            self._notify(checked)


def normalised_side(side: dict | None, default_style: str | None = None) -> dict:
    """@brief One castellated side, with its values brought into physical ranges.

    @param side Extracted or serialised side; missing keys take the table's
        defaults (left edge, 2 contacts, 2.54 mm pitch, first pin 1). The
        per-side hole sizes (`half_hole_diameter_mm`, `through_hole_drill_mm`)
        stay None when the side does not declare them (2026-09-26), and so do
        the per-side pad sizes (`pad_length_mm`, `pad_width_mm`, 2026-09-28):
        a side without them uses the module-wide pad fields, as before.
    @param default_style Contact style used when the side declares none.
        None (the default) keeps the style UNKNOWN: since 2026-09-26 a style
        that nobody observed is asked to the user, never filled in.
    @return A new dict with exactly the keys in SIDE_KEYS.
    @note Ranges: count 1..10000, pitch 0..MAX_LENGTH_MM, offset
        -MAX_LENGTH_MM..MAX_LENGTH_MM, first pin 1..100000; lengths rounded to
        0.01 mm. They only keep the numbers finite and storable: whether the
        contacts fit their edge is checked by the generator
        (`CastellatedModuleParams.validate`), from the declared board size.
    @throws TypeError When count, pitch, offset or first pin is present but
        is not a number or a numeric string (None included).
    @throws ValueError When one of them is a string that is not a number,
        or a number that is not finite (NaN, infinity): clamping a NaN would
        store it unchanged, and a damaged side must be refused by the caller,
        never silently turned into another side (review 2026-10-29, A1).
    """
    side = side or {}
    count = BoundedValue(_side_number(side, "count", 2, int), 1, 10000, decimals=0, integer=True)
    pitch = BoundedValue(_side_number(side, "pitch_mm", 2.54, float), 0.0, MAX_LENGTH_MM)
    offset = BoundedValue(_side_number(side, "offset_mm", 0.0, float), -MAX_LENGTH_MM, MAX_LENGTH_MM)
    first = BoundedValue(_side_number(side, "first_pin", 1, int), 1, 100000, decimals=0, integer=True)
    return dict(edge=side.get("edge", "left"), count=count.value(), pitch_mm=pitch.value(),
                offset_mm=offset.value(), first_pin=first.value(),
                reverse=bool(side.get("reverse")),
                contact_style=side.get("contact_style") or default_style,
                half_hole_diameter_mm=_optional_size(side.get("half_hole_diameter_mm")),
                through_hole_drill_mm=_optional_size(side.get("through_hole_drill_mm")),
                # True ONLY if the analysis says it read or derived the
                # diameter from the documents: an estimate, a value without
                # provenance or a project saved before this key stay
                # estimates, which the generator may reduce, declaring it (26/09).
                half_hole_diameter_declared=side.get("half_hole_diameter_declared") is True,
                through_hole_drill_declared=side.get("through_hole_drill_declared") is True,
                # Pads of the side (28/09): same rule as the holes. Declared
                # only if read or derived from the documents (or typed by the
                # user); the generator reduces an estimate if it makes two
                # contacts touch, and writes so in the notes.
                pad_length_mm=_optional_size(side.get("pad_length_mm")),
                pad_width_mm=_optional_size(side.get("pad_width_mm")),
                pad_length_declared=side.get("pad_length_declared") is True,
                pad_width_declared=side.get("pad_width_declared") is True)


def _side_number(side: dict, key: str, default, convert):
    """One numeric entry of a side: `default` when the key is absent, else `convert` of a finite value.

    A present key is never replaced by the default: a None, a word or a NaN
    written in a project file is damage, and the exception lets the caller
    skip the side with a note instead of inventing its contacts.
    """
    if key not in side:
        return default
    value = side[key]
    if isinstance(value, bool):
        raise TypeError(f"{key}: {value!r} is not a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{key}: {value!r} is not a finite number")
    number = convert(value)
    if isinstance(number, float) and not math.isfinite(number):
        # A string such as "nan" or "inf" passes float() unchanged.
        raise ValueError(f"{key}: {value!r} is not a finite number")
    return number


def _optional_size(value):
    """A per-side hole or pad size in mm (0.01 mm steps), or None when absent or invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = round(float(value), 2)
    return number if 0 < number < 200 else None


#: Keys of a photo component row that can hold the source keyword of its
#: height, in the order they are consulted: the pipeline's attribute, then
#: the older spelling without the underscore.
HEIGHT_SOURCE_KEYS = ("_height_source", "height_source")


def declared_height_source(component: dict) -> str:
    """@brief The source keyword a photo component declares for its height, or "".

    @param component Photo component dict.
    @return The first of `HEIGHT_SOURCE_KEYS` holding a non-empty string; ""
        when neither does. A value of another type (a number, a list) is
        «not told», so the next spelling is consulted.
    @note The ONE reader of the keyword: the verdict
        (`declared_height_estimated`) and the provenance handed to the CAD
        box (`component_box_provenance`) both use it, so a row can never
        show a source without the verdict that source implies.
    """
    for key in HEIGHT_SOURCE_KEYS:
        value = component.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def declared_height_estimated(component: dict):
    """@brief What a photo component declares about its height: estimate, reading, or nothing.

    @param component Photo component dict.
    @return The declared `_height_estimated` flag when it is a bool (the
        pipeline's attribute, which wins); otherwise True when a height
        source is declared (`declared_height_source`, either spelling) and
        is not one of MEASURED_HEIGHT_SOURCES, False when it is one of them,
        and True when the dict has no `height_mm` at all (whatever is drawn
        is then a placeholder). None when a height is present with no
        declared provenance (older projects): nothing says whether it is a
        guess.
    """
    flag = component.get("_height_estimated")
    if isinstance(flag, bool):
        return flag
    source = declared_height_source(component)
    if source:
        return source not in MEASURED_HEIGHT_SOURCES
    return True if "height_mm" not in component else None


def height_is_estimated(component: dict) -> bool:
    """@brief Whether the height of a photo component is an estimate, not a reading.

    @param component Photo component dict.
    @return True when `declared_height_estimated` says it is an estimate. A
        height with no declared provenance (older projects) is not flagged:
        nothing says it is a guess.
    """
    return declared_height_estimated(component) is True


#: Key of a photo component row holding its stable identity (see
#: `ensure_component_uids`). Not `_`-prefixed and not in the extraction
#: whitelist (`datasheet_extractor._components_3d`): an AI answer can never
#: supply one, and a re-analysed body arrives without it.
COMPONENT_UID_KEY = "uid"


#: Number of hexadecimal digits of a uid: a UUID's 128 bits.
COMPONENT_UID_DIGITS = 32

#: The ONE form a uid has: exactly what `new_component_uid` returns,
#: `COMPONENT_UID_DIGITS` lowercase hexadecimal digits. Everything that reads
#: a uid (`valid_component_uid`) accepts this form only, so a value typed
#: into a project file -- of any length -- is never carried into the CAD
#: payload, the preview file or the saved choices. The FreeCAD child cannot
#: import this module and repeats the pattern (`freecad_build_body.py`,
#: COMPONENT_UID_PATTERN); `tests/test_component_identity.py` pins that both
#: are the same.
COMPONENT_UID_PATTERN = "[0-9a-f]{%d}" % COMPONENT_UID_DIGITS
_COMPONENT_UID = re.compile(COMPONENT_UID_PATTERN)


def new_component_uid() -> str:
    """@brief A fresh identity for a mounted component.

    @return 32 hexadecimal digits of a random UUID (version 4), lowercase:
        the form `COMPONENT_UID_PATTERN` describes.
    @note Random on purpose: the token encodes no name, class, row or
        position, so no rule can ever be built on its content, and two rows
        created apart (two windows, a duplicated project file) never need a
        shared counter to stay distinct.
    """
    return uuid.uuid4().hex


def valid_component_uid(value) -> str:
    """@brief A value read as a component uid: itself when well formed, else "".

    @param value Anything: a row's field, a payload field, a preview part's.
    @return `value` when it is a string of exactly the form
        `new_component_uid` produces (`COMPONENT_UID_PATTERN`); "" for every
        other value -- another type, blank, padded with spaces, upper case,
        shorter or longer. A malformed uid is an ABSENT uid, never a
        trimmed or repaired one.
    """
    if isinstance(value, str) and _COMPONENT_UID.fullmatch(value):
        return value
    return ""


def component_uid(component) -> str:
    """@brief The stable identity a photo component row carries, or "".

    @param component Photo component dict (anything else has no identity).
    @return The row's `COMPONENT_UID_KEY` when it is a well-formed uid
        (`valid_component_uid`); "" otherwise (a row no
        `ensure_component_uids` has seen yet, or a damaged value, which is
        not an identity).
    """
    return valid_component_uid(
        component.get(COMPONENT_UID_KEY) if isinstance(component, dict) else None)


def ensure_component_uids(components):
    """@brief Give every photo component row a stable identity, keeping the ones it has.

    @param components List of photo component dicts, CHANGED IN PLACE: a row
        without a valid uid receives a new one (`new_component_uid`); a row
        with one keeps it. Entries that are not dicts are left alone.
    @return The same list, so the call can wrap an argument.
    @note For callers that OWN their rows (a list they built or copied: the
        hand editor's rows, a project state being loaded, a test's rows). A
        caller holding somebody else's rows -- the result of an analysis,
        the rows a dialog emitted -- uses `with_component_uids`, which
        leaves its input untouched.
    @note Idempotent: a second call changes nothing. Together with
        `with_component_uids`, which applies the same rule, this is the ONE
        place a uid is born, and every way a row reaches the table goes
        through it: a new body (analysis, drawn or added by hand) arrives
        without a uid and gets one; an edited row (moved, resized, renamed,
        another model, another height) arrives with its uid and keeps it; a
        row of a project saved before uids existed gets one when the project
        is loaded, stable from the next save on. A malformed uid
        (`valid_component_uid`) is no uid and is replaced.
    @note A uid met twice in the list is a COPY of a row (a duplicate, a
        whole-row paste): the first row in list order keeps the uid and each
        later one gets a new uid, so no two rows ever share an identity.
        FALLBACK, declared: list order is all this function has to tell the
        original from its copy. It is right for a copy appended after its
        source; a caller that copies a whole row over an EARLIER row must
        keep the target's `COMPONENT_UID_KEY` itself (as `paste_format`
        does, which never copies it).
    @note The SAME dict object listed twice is one row, not a row and its
        copy: it is given its uid once and left alone the second time. Two
        positions holding one object cannot carry two identities; a caller
        that needs two rows passes two dicts (`with_component_uids` makes
        them).
    """
    seen = set()
    #: Identities (`id`) of the dict objects already handled.
    handled = set()
    for component in components or ():
        if not isinstance(component, dict) or id(component) in handled:
            continue
        handled.add(id(component))
        uid = component_uid(component)
        if not uid or uid in seen:
            uid = new_component_uid()
        seen.add(uid)
        component[COMPONENT_UID_KEY] = uid
    return components


def with_component_uids(components) -> list:
    """@brief The rows of `components` with a stable identity each, the input left untouched.

    @param components Iterable of photo component dicts, NEVER modified,
        neither the list nor its rows; None counts as empty.
    @return A new list. Every dict of the input becomes a NEW dict (a
        shallow copy: the values are shared with the input row) that carries
        a valid uid by the rule of `ensure_component_uids`: its own when it
        has a well-formed one that no earlier row of the list has, a new one
        otherwise. Entries that are not dicts are carried over as they are.
    @note The form for a caller that does not own its rows: the result of an
        analysis must stay as the analysis returned it, and the rows a
        dialog emitted are the dialog's. The copies are always new objects,
        also for a row whose uid is kept, so no later edit of the returned
        rows can reach the caller's.
    @note The same dict listed twice in the input becomes two rows with two
        identities here (the first keeps the uid, as for any copy): the
        result never holds one object at two positions.
    @note Stable across calls for rows that already have a uid; a row
        WITHOUT one gets a different uid at every call, so a caller keeps
        and passes on the returned rows (to the table AND to whatever is
        saved from them), never the input again.
    """
    rows = [dict(component) if isinstance(component, dict) else component
            for component in components or ()]
    return ensure_component_uids(rows)


#: Fields of `ComponentBox` that say WHO a mounted body is and where its
#: height comes from, never what it physically is: the keys of
#: `component_box_provenance`, and what a physical comparison of two bodies
#: leaves out (`cad3d.header_reuse`).
COMPONENT_BOX_PROVENANCE_FIELDS = ("uid", "height_source", "height_estimated")


def component_box_provenance(component: dict) -> dict:
    """@brief The identity and height provenance a photo row hands to its CAD box.

    @param component Photo component dict.
    @return Keyword arguments of `ComponentBox`, one per entry of
        `COMPONENT_BOX_PROVENANCE_FIELDS`: `uid` (`component_uid`, "" when
        the row has none), `height_source` (`declared_height_source`: the
        declared `_height_source`, else the older `height_source` spelling,
        "" when neither is a non-empty string) and `height_estimated`
        (`declared_height_estimated`, decided from the same source keyword:
        True, False, or None when the row does not say).
    @note The declared values, never a re-derivation: the 3D preview shows
        what the project states about the body.
    """
    return dict(zip(COMPONENT_BOX_PROVENANCE_FIELDS, (
        component_uid(component), declared_height_source(component),
        declared_height_estimated(component))))


def mark_height_measured(component: dict) -> None:
    """@brief Record that the user typed the height of `component` by hand.

    @param component Photo component dict, changed in place.
    @note From here on the height is the user's reading: the «stimata» mark
        disappears from the review and the component editor.
    """
    component["_height_source"] = "user"
    component["_height_estimated"] = False


def mark_kind_typed(component: dict) -> None:
    """@brief Record that the user typed the type of `component` by hand.

    @param component Photo component dict, changed in place.
    @note `_kind_source` says «user». The rating of the reading it replaces
        (`class_confidence`) is left where it is, because the model matching
        reads it; whoever needs to know that the type is the user's own
        declaration reads `_kind_source`
        (`kicad_models.has_reconstructed_shape`).
    """
    component["_kind_source"] = "user"


def mark_name_typed(component: dict) -> None:
    """@brief Record that the user typed the name of `component` by hand.

    @param component Photo component dict, changed in place.
    @note `_name_source` says «user»: a new analysis of the same photo names
        its bodies again by itself, and only a name marked this way is given
        back to the same body (`model_choices.restore_choices`).
    """
    component["_name_source"] = "user"


def mark_package_typed(component: dict) -> None:
    """@brief Record that the user typed the package of `component` by hand.

    @param component Photo component dict, changed in place.
    @note `_package_source` says «user». The package is part of the key the
        saved KiCad choices are found by (`model_choices.component_key`): a
        hand-typed one must come back after a new analysis, or the choices
        made after typing it are never found again.
    """
    component["_package_source"] = "user"


def set_shield_declared(component: dict, value) -> None:
    """@brief Store the user's own declaration of the shield can of `component`.

    @param component Photo component dict, changed in place.
    @param value «present», «absent», or None for «not declared».
    @note None removes the field: not told is never stored as absent.
        `_shield_source` says «user» while a value of the user is stored, so
        the review can tell it from the vision model's reading.
    """
    if value in ("present", "absent"):
        component["shield"] = value
        component["_shield_source"] = "user"
    else:
        component.pop("shield", None)
        component.pop("_shield_source", None)


def mark_marking_typed(component: dict) -> None:
    """@brief Record that the user typed the marking of `component` by hand.

    @param component Photo component dict, changed in place.
    @note From here on the text is the user's own declaration: the rating of
        the reading it replaces (`marking_confidence`) no longer describes
        it and is removed, and `_marking_source` says «user». The STEP
        builder prints on a reconstructed body only a marking typed by the
        user or read with high confidence
        (`freecad_build_body._marking_to_print`), and the marking readers
        leave a text of the user alone (`photo_markings`,
        `photo_crop_reading._choose_marking`).
    """
    component["_marking_source"] = "user"
    component.pop("marking_confidence", None)


def mark_height_placeholder(component: dict) -> None:
    """@brief Record that the height of a body added by hand is a placeholder.

    @param component Photo component dict, changed in place.
    """
    component["_height_source"] = "placeholder_not_measured"
    component["_height_estimated"] = True
