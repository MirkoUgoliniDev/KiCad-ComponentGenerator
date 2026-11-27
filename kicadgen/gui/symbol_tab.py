"""@brief Editable electrical pin mapping and a preview of the exported symbol layout."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import csv
import hashlib
import json
import math
import os
import logging
import tempfile
import time
from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, pyqtSignal, QSize, QPoint, QRectF, QPointF, QItemSelectionModel
from PyQt6.QtGui import (QPalette, QAction, QColor, QContextMenuEvent, QFont, QKeySequence, QPainter, QPen, QIcon)
from PyQt6.QtWidgets import (QHBoxLayout, QGridLayout, QFrame, QScrollArea, QAbstractItemView, QComboBox, QGraphicsScene, QGraphicsView, QHeaderView, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QMenu, QPushButton, QToolButton, QSplitter, QTableWidget, QTableWidgetItem, QListWidget, QToolBar, QSizePolicy, QVBoxLayout, QWidget, QLineEdit, QCheckBox)

from ..generators.symbol import (ELECTRICAL_TYPES, PIN_GRID_MM, PIN_NAMES_HIDDEN_KEY, PROPERTIES_KEY, PROPERTY_KEYS,
                                 symbol_pin_names_hidden,
                                 PROPERTY_ANCHOR_BOTTOM_LEFT, PROPERTY_ANCHOR_FIELD, property_anchors,
                                 normalize_pins, property_texts, symbol_inputs, layout_symbol,
                                 symbol_property_positions, primary_pin_names_enabled,
                                 set_primary_pin_names, summarize_pin_notes,
                                 DEFAULT_PIN_GRAPHIC_STYLE, PIN_GRAPHIC_STYLES, PIN_GRAPHIC_STYLE_KEY,
                                 pin_graphic_style_of, pin_style_marks,
                                 LAYOUT_ROW_KEYS, PIN_RAIL_KEY, PIN_RAILS, POWER_PIN_TYPES,
                                 arrange_by_function, pin_rail_of, pin_stack_problem, pin_stacks,
                                 PIN_STACK_HIDDEN_KEY, PIN_STACK_SHOWN_KEY, PinStackError, lone_hidden_power_pins,
                                 rows_without_orphan_stack_flags, SYMBOL_FIELDS_KEY, custom_field_positions,
                                 fields_to_rows_value, pin_side, row_stack_groups, symbol_fields,
                                 validate_symbol_fields, readable_symbol_fields, FIELDS_INCONSISTENT,
                                 two_column_side)
from . import symbol_pin_table
from .symbol_pin_table import (COLUMN_HIDDEN, COLUMN_KEYS, COLUMN_NAME, COLUMN_NUMBER, COLUMN_RAIL, COLUMN_SIDE,
                               COLUMN_SOURCES, COLUMN_STACK, COLUMN_STYLE, COLUMN_TYPE, RAIL_NONE_TOKEN,
                               ChoiceDelegate, CsvDamagedUtf8Error, CsvEncodingError, CsvFormatError,
                               clipboard_cell, header_word,
                               natural_key, plan_paste, records_text, split_tsv_reading, vocabulary)
from .symbol_fields_editor import SymbolFieldsEditor
from .status_row import ElidedLabel, StatusRowLayout
from ..core.kicad_text import KICAD_PIN_NUMBER_ANCHOR_MM, SCHEMATIC_DEFAULT_PEN_MM, kicad_unescape
from .kicad_text_item import REFERENCE_PX, cap_height_px, kicad_text_item, reference_font, text_baseline_px
from . import canvas_menus
from .canvas_menus import ElementClipboard, MenuEntry
from .canvas_selection import IndexSelection, RubberBand, encloses, is_click
from .canvas_camera import Camera
from .canvas_hit import (RANK_HANDLE, RANK_PIN, RANK_STROKE, RANK_TEXT, OutlineEllipseItem, OutlinePathItem,
                         OutlineRectItem, PointerTracker, ReachFeedback, pick)
from .canvas_clicktools import ANGLE_FREE, ANGLE_MODES, ClickToolRouter, PointCollector, ToolSpec
from .canvas_tool_hints import PROPERTIES_SHORTCUT, SELECT_SHORTCUT, TOOL_SHORTCUTS, step_hint, tooltip as tool_tooltip
from .canvas_toolpalette import OUTSIDE_KEY, ToolGrid, select_arrow_icon
from .canvas_properties import EMPTY_TEXT, MIXED_PLACEHOLDER, FieldSpec, PropertiesPanel, bind_panel_escape
from .canvas_snap_marker import make_snap_marker_items
from ..core import object_snap
from ..core.draw_constraints import constrain_to_grid
from .canvas_measure import (CLEAR_MEASURES_SOURCE, MEASURE_KEY, MEASURE_SPEC, MEASURE_TOOLTIP_SOURCE,
                             TAG_PIN_END, MeasureTool, SnapTargets, bounds_without_measures, circle_polygon)

from .theme import BLUE

#: Hit radius of a pin connection point for the measuring tool, mm: a
#: quarter of the 2.54 mm pin grid, so the hit areas of neighbouring pins
#: never overlap (a pointing area, like a pad's copper in the footprint).
PIN_MEASURE_HIT_MM = 0.635

from .footprint_view import SIDE_PANEL_WIDTH_PX, TOOL_ICON_PX

#: Width in px of the right column (palette above, «Proprietà» below; plan
#: docs/footprint-drawing-kicad-plan.md C3). It was 150 px for the palette
#: alone, then 200 px. CONTRACT CHANGED 2026-11-19 (item 6): the width of the
#: footprint preview's side panel, one value for the three tabs
#: (`footprint_view.SIDE_PANEL_WIDTH_PX`, 250 px).
PANEL_COLUMN_WIDTH = SIDE_PANEL_WIDTH_PX

#: Tooltip of «Tabella pin/pad» (item 19), the same text in the symbol and
#: the footprint bars (Italian source).
PIN_PAD_TABLE_TOOLTIP = ('Tabella pin/pad: ogni pin del simbolo accanto al pad del footprint con lo stesso '
                         'numero; segnala i pin senza pad e i pad senza pin.')

#: Magnet radius of the object snap, in SCREEN pixels (plan B1): an alias of
#: the ONE reach both tabs use (`object_snap.SNAP_REACH_PX`), converted to mm
#: with the current zoom at each query. A UI reach, no physical meaning.
OBJECT_SNAP_REACH_PX = object_snap.SNAP_REACH_PX

#: Configuration keys of the symbol editor's drawing settings (`bind_settings`).
#: Symbol-specific: the footprint preview keeps its own angle mode and snap.
CONFIG_ANGLE_MODE = 'symbol_angle_mode'
CONFIG_OBJECT_SNAP = 'symbol_object_snap'
#: Canvas theme of the symbol editor: "light" (KiCad's schematic colours, the
#: default, user decision 2026-11-13) or "dark" (the application's). Only an
#: explicit "dark" keeps the dark canvas.
CONFIG_CANVAS_THEME = 'symbol_canvas_theme'

#: Tag of the typed snap marker items this tab adds to its scene.
SNAP_MARKER_TAG = 'symbol-object-snap'

#: Shape tools whose segments follow the angle mode (plan A6): the segment
#: from the previous point to the pointer. Rectangle and circle are axis-bound
#: or radial; arc, Bezier and text points are not segment ends.
ANGLE_CONSTRAINED_TOOLS = ('line', 'polygon')

#: Labels of the angle modes in the toolbar control: «Libero» is an Italian
#: source translated by `tx`, the degree labels are language-neutral (`_angle_label`).
ANGLE_MODE_LABELS = {'free': 'Libero', '90': '90°', '45': '45°'}
from .canvas_origin import readout_text
from .canvas_grid import DARK_GRID_DOT_COLOR, ExposedRegion, GridStyle, dots_legible, paint_grid
from .canvas_gestures import (HANDLE_SIZE_PX, HOVER_MARGIN_PX, CancelOnEscapeAndHide, DeferredCheckpoint,
                              DragPlan, GestureController, HoverGroups, Identity, KeyRepeatFilter,
                              bind_shortcuts, install_canvas_filters)
from .pinout_dialog import pin_sort_key
from ..services.i18n import set_item_source
from ..generators.symbol_edit import transform_selection

SCENE_UNITS_PER_MM = 10.0
#: Distance (mm) from a pin line to the bottom anchor of its number, as
#: KiCad 10 draws it (user decision 2026-10-16): text offset 4 mil + pin text
#: margin 4 mil + pin pen 6 mil = 0.3556 mm, measured with kicad-cli (see
#: `kicadgen.core.kicad_text.KICAD_PIN_NUMBER_ANCHOR_MM`). The baseline lies
#: KICAD_BOTTOM_TO_BASELINE x size higher (`kicad_pin_number_baseline`).
#: Before 2026-10-16 it was 0.178 mm, about 0.18 mm too low.
PIN_NUMBER_GAP_MM = KICAD_PIN_NUMBER_ANCHOR_MM
GRID_MM = PIN_GRID_MM
#: Zoom limits of the symbol view (viewport px per scene unit).
ZOOM_MIN, ZOOM_MAX = 0.15, 20.0

#: Superseded drafts kept per project beside the recovery file (one file per
#: pinout change that could not carry a pending draft over). Disk-usage bound,
#: not a semantic limit: beyond it the OLDEST snapshot is removed, so a
#: project folder holds at most this many files of `_SNAPSHOT_MAX_BYTES` each.
MAX_SUPERSEDED_DRAFTS = 5

#: A superseded snapshot larger than this (bytes) is not read back: it holds
#: two copies of the rows (old baseline and draft), twice the 2 MB bound the
#: recovery file itself is read with (`symbol_draft.load_draft`).
_SNAPSHOT_MAX_BYTES = 4_000_000


#: Types `copy_rows` returns as they are: immutable scalars of JSON data.
_ATOMIC = (str, int, float, bool, type(None))


def copy_rows(value):
    """@brief Deep copy of draft data (dicts, lists, tuples and JSON scalars), equal to `deepcopy`'s.

    @param value Rows, one row or any part of them.
    @return An independent copy: no list or dict is shared with `value`.
    @note The editor copies the whole draft several times per edit (the
        draft, the drag key, the redraw's copy, the history entry). The rows
        are plain JSON data, and `copy.deepcopy` spends most of its time on
        its memo and dispatch: this copy is about four times faster
        (2026-10-17: 80 rows with 5 drawn elements, 12.5 ms against 3.1 ms).
        Any other type falls back to `deepcopy`.
    @note Like `deepcopy`, a list referenced twice inside `value` is copied
        once and the copy is referenced twice (review 2026-10-29, C1): the
        editor gives every row the SAME `symbol_graphics` list object
        (`SymbolTab._with_graphics`), so a copy of the rows costs
        O(pins + elements) instead of O(pins x elements) and keeps sharing.
        Only lists are memoised (the shared container); dicts are copied
        every time they are met.
    """
    return _copy_rows(value, {})


def _copy_rows(value, memo):
    """The body of `copy_rows`; `memo` maps id() of an already copied list to its copy."""
    kind = type(value)
    if kind is dict:
        return {key: item if type(item) in _ATOMIC else _copy_rows(item, memo) for key, item in value.items()}
    if kind is list:
        found = memo.get(id(value))
        if found is not None:
            return found
        copied = [item if type(item) in _ATOMIC else _copy_rows(item, memo) for item in value]
        # The source list stays alive (reachable from `value`) for the whole
        # copy, so its id cannot be reused by another list meanwhile.
        memo[id(value)] = copied
        return copied
    if kind in _ATOMIC:
        return value
    if kind is tuple:
        return tuple(_copy_rows(item, memo) for item in value)
    return deepcopy(value)


def _rename_pin_anchors(graphics, renames):
    """Rename, in place, the pin numbers named by the wire-point anchors of `graphics` (`{"kind": "pin", "number"}`)."""
    for instance in graphics:
        if not isinstance(instance, dict):
            continue
        for primitive in instance.get('primitives') or ():
            if not isinstance(primitive, dict):
                continue
            for point in primitive.get('points') or ():
                anchor = point.get('anchor') if isinstance(point, dict) else None
                if isinstance(anchor, dict) and anchor.get('kind') == 'pin':
                    number = str(anchor.get('number', '')).strip()
                    if number in renames:
                        anchor['number'] = renames[number]


def renumbered_symbol_rows(rows, renames):
    """@brief Symbol rows with their pin numbers renamed all at once, wire anchors included.

    @param rows Symbol editor rows (dicts with "pin"); not modified.
    @param renames {old number: new number}, stripped texts, applied at once
        (a swap 1 <-> 2 stays a swap).
    @return An independent copy (`copy_rows`, the shared `symbol_graphics`
        list stays shared) where every row's "pin" in `renames` carries its
        new number and every wire point anchored to a renamed pin names the
        new number; None when two rows would end on one number (a row whose
        number is a rename target without being renamed itself).
    @note The wire anchors follow the pin they were attached to: renamed,
        a wire drawn to pin 1 stays on that pin under its new number instead
        of jumping to the pin that took the number 1.
    """
    result = copy_rows([row for row in rows if isinstance(row, dict)])
    renamed_graphics = set()
    for row in result:
        number = str(row.get('pin', '')).strip()
        if number in renames:
            row['pin'] = renames[number]
        graphics = row.get('symbol_graphics')
        # One shared list for every row (`_share_graphics`): renamed once.
        if isinstance(graphics, list) and id(graphics) not in renamed_graphics:
            renamed_graphics.add(id(graphics))
            _rename_pin_anchors(graphics, renames)
    numbers = [str(row.get('pin', '')).strip() for row in result]
    numbers = [number for number in numbers if number]
    if len(numbers) != len(set(numbers)):
        return None
    return result


def _without_graphics(rows):
    """Shallow copies of `rows` whose `symbol_graphics` value is None, keeping the key order.

    For callers that copy the rows and then give every row a new graphics
    list: the old lists are not deep-copied only to be thrown away.
    """
    return [{key: None if key == 'symbol_graphics' else item for key, item in row.items()}
            if isinstance(row, dict) else row for row in rows]


def _whole_pitches(value):
    """True when `value` mm is a whole number of pin-grid steps (to 1e-6 of a step)."""
    steps = value / GRID_MM
    return abs(steps - round(steps)) < 1e-6


def glyph_grid_reference(instance):
    """@brief Offset (dx, dy) in mm, from an element's origin, of the point that must sit on the pin grid.

    @param instance A placed record (`symbol_glyphs` instance), with its
        current rotation and mirror.
    @return The outer end (where a pin connects) of the reference terminal,
        turned and mirrored with the element, for a glyph with terminals;
        (0, 0) for a glyph without terminals, a wire or a shape.
    @note User decision D2 (2026-10-14): the glyph geometry is never changed.
        Many catalogue glyphs copy KiCad's Device symbols, whose terminals
        sit at +-3.81 mm from the origin; snapping the origin would leave
        them at half pitch where no pin can meet them. The reference is the
        terminal that puts the MOST terminals on the grid, i.e. the one with
        the most other terminals a whole number of pitches away on both
        axes; ties keep the earliest terminal, so the choice is
        deterministic. When every terminal is a whole number of pitches from
        the others (R, C, L, diodes...) all land on the grid; otherwise only
        the largest such group does (the potentiometer: both ends on the
        grid, the wiper of the catalogue glyph at half pitch).
        Works for imported glyphs too (terminals read from the library file,
        `terminals_of`).
    """
    from ..generators.symbol_glyphs import is_shape, is_wire, placed_terminals
    if not isinstance(instance, dict) or is_wire(instance) or is_shape(instance):
        return 0.0, 0.0
    terminals = placed_terminals(dict(instance, x=0.0, y=0.0))
    if not terminals:
        return 0.0, 0.0
    best, best_count = terminals[0], -1
    for candidate in terminals:
        count = sum(1 for other in terminals
                    if _whole_pitches(other.x - candidate.x) and _whole_pitches(other.y - candidate.y))
        if count > best_count:
            best, best_count = candidate, count
    return float(best.x), float(best.y)


def snap_glyph_origin(instance, x, y):
    """@brief The origin closest to (x, y) that puts the element's grid reference on the 2.54 mm pin grid.

    @param instance Placed record whose rotation and mirror apply (its own x/y are ignored).
    @param x Wanted origin X, symbol mm.
    @param y Wanted origin Y, symbol mm, Y up.
    @return (x, y) rounded to 0.0001 mm. For a glyph whose first terminal is
        already a whole number of pitches from the origin, or that has no
        terminal, this is the origin snapped on the grid as before.
    @note Applied only when the user places, moves or turns an element: a
        glyph of an older project saved with its origin on the grid (its
        terminals at half pitch) is never moved on load, and comes onto the
        terminal grid the first time the user moves it.
    """
    ox, oy = glyph_grid_reference(instance)
    return tuple(round(round((float(v) + o) / GRID_MM) * GRID_MM - o, 4) for v, o in ((x, ox), (y, oy)))

_TYPE_LABELS = {
    'input': 'Ingresso', 'output': 'Uscita', 'bidirectional': 'Bidirezionale',
    'tri_state': 'Tre stati', 'passive': 'Passivo', 'free': 'Libero',
    'unspecified': 'Non specificato', 'power_in': 'Ingresso alimentazione',
    'power_out': 'Uscita alimentazione', 'open_collector': 'Collettore aperto',
    'open_emitter': 'Emettitore aperto', 'no_connect': 'Non connesso',
}

#: Italian source label of every pin graphic style (`PIN_GRAPHIC_STYLES`),
#: shown translated in the «Stile grafico» (graphic style) combo of the pin dialog.
_STYLE_LABELS = {
    'line': 'Linea', 'inverted': 'Invertito (pallino)', 'clock': 'Clock',
    'inverted_clock': 'Clock invertito', 'input_low': 'Ingresso attivo basso',
    'clock_low': 'Clock attivo basso', 'output_low': 'Uscita attiva bassa',
    'edge_clock_high': 'Clock sul fronte di discesa', 'non_logic': 'Non logico',
}

#: Italian source label of every declared supply rail (`PIN_RAILS`) and of
#: «none declared» (the empty key), shown translated in the combo
#: «Polarità alimentazione» (supply rail) of the pin dialog.
_RAIL_LABELS = {'': 'Non dichiarata', 'positive': 'Positiva (in alto)', 'ground': 'Massa (in basso)',
                'negative': 'Negativa (in basso)'}

#: Italian source label of every body side (`symbol.pin_side`), shown in
#: the read-only «Lato» (side) column of the pin table.
_SIDE_LABELS = {'left': 'Sinistra', 'right': 'Destra', 'top': 'Sopra', 'bottom': 'Sotto'}

#: Italian source of the placeholder of the pin table's filter box.
PIN_FILTER_SOURCE = 'Filtra per numero o nome del pin'
#: Italian sources of the CSV buttons under the pin table.
PIN_CSV_IMPORT_SOURCE = 'Importa CSV…'
PIN_CSV_EXPORT_SOURCE = 'Esporta CSV…'
#: Italian source of the file filter of «Importa CSV…»: Excel saves its
#: «Testo Unicode» (Unicode text, UTF-16 with tabs) as .txt, which a filter
#: of *.csv alone hid (R3-L4 of 2026-11-21); the reader takes either. The
#: first entry, the one the dialog preselects, shows both kinds (review
#: 2026-11-21, S3-F4: preselecting «CSV (*.csv)» still hid the .txt files).
PIN_CSV_IMPORT_FILTER_SOURCE = 'CSV / Testo (*.csv *.txt);;CSV (*.csv);;Testo (*.txt);;Tutti i file (*)'
#: Italian sources of the button that moves the pin panel into a window of
#: its own and back (user request 2026-11-21: the panel was cut in the narrow
#: column; a separate, NON-modal window keeps the drawing live beside it).
PIN_TABLE_DETACH_SOURCE = 'Finestra separata'
PIN_TABLE_DETACH_TIP_SOURCE = ('Apre la tabella pin in una finestra separata, da allargare o spostare su un altro '
                               'schermo; il disegno resta attivo accanto.')
PIN_TABLE_DOCK_SOURCE = 'Riaggancia'
PIN_TABLE_DOCK_TIP_SOURCE = 'Rimette la tabella pin nella scheda Simbolo. Anche chiudere la finestra la riaggancia.'
#: Italian source of the title of the detached pin table window.
PIN_TABLE_WINDOW_TITLE_SOURCE = 'Tabella pin'
#: Italian source of the tooltip of the pin table: how sorting, the bulk
#: edit and the clipboard work (one convention, said where it is used).
PIN_TABLE_TOOLTIP_SOURCE = ('Clic su un’intestazione: ordina la vista (di nuovo: inverso, una terza volta: ordine '
                            'dei pin). Con più righe selezionate, il tipo, lo stile, «Nascosto» e la polarità '
                            'scelti in una di esse valgono per tutte. Ctrl+C copia le righe selezionate, Ctrl+V '
                            'incolla testo separato da tabulazioni.')
#: Italian sources of the words a pasted header may use for a column besides
#: its title (`SymbolTab._paste_header_names`): the column's own word where
#: the grid titles it otherwise. The name column is titled «Funzione»
#: (function) while its key, and the word a spreadsheet heading usually
#: carries, is «name» («Nome» in Italian).
HEADER_WORD_SOURCES = {'name': ('Nome',)}
#: Italian sources of the outcome of a paste (status line).
PASTE_APPLIED_SOURCE = 'Valori incollati su {count} pin: premi Applica per confermare.'
# CHANGED 2026-11-19 (review finding 2): a single column is a valid paste
# (one value per line), so the remedy no longer asks for tab-separated cells.
PASTE_NOTHING_SOURCE = ('Nessun valore da incollare: copia dal foglio di calcolo una o più colonne (una riga per '
                        'pin) e incolla di nuovo.')
PASTE_REFUSED_SOURCE = ('Riga {line} rifiutata (pin {pin}): «{text}» non è un valore valido per «{column}». '
                        'Correggi la cella e incolla di nuovo.')
PASTE_IGNORED_SOURCE = ('{count} righe in più rispetto alle righe selezionate non sono state usate: seleziona '
                        'più righe e incolla di nuovo.')
#: Italian source of header columns that name a column already named by an
#: earlier cell of the same header (e.g. «Name» and «Function»): their values
#: were not used, the first column's were (review of 2026-11-20).
PASTE_DUPLICATE_COLUMN_SOURCE = ('Colonne {columns} non usate: nell’intestazione nominano una colonna già indicata '
                                 'da una cella precedente, e vale la prima. Se servono quei valori, incolla quella '
                                 'colonna da sola.')
#: Italian source of a paste with no row to receive its lines (no current
#: row and no pin column): both ways of pasting are named.
PASTE_NO_TARGET_SOURCE = ('Nessuna riga selezionata: {count} righe non sono state usate. Seleziona le righe da '
                          'riempire, oppure una cella della colonna «Pin» se la prima colonna incollata contiene i '
                          'numeri dei pin, e incolla di nuovo.')
#: Italian source of the note under a paste whose text stops being CSV
#: quoting at some line (`symbol_pin_table.split_tsv_reading`): that line
#: and the later ones were read literally, quotes kept (review 2026-11-21,
#: S3-F2). Lines are numbered as in `PASTE_REFUSED_SOURCE`.
PASTE_READ_LITERALLY_SOURCE = ('Dalla riga {line} il testo incollato è stato letto così com’è, con le virgolette '
                               'nei valori: una virgoletta non è chiusa o è seguita da altro testo. Se le '
                               'virgolette non fanno parte dei nomi, correggi quella riga e incolla di nuovo.')
#: Italian sources of the outcome of a CSV import (status line): the same
#: outcomes as a paste, with the remedy of a file.
IMPORT_APPLIED_SOURCE = 'Valori importati su {count} pin: premi Applica per confermare.'
IMPORT_NOTHING_SOURCE = ('Nessun valore da importare: ogni riga del file deve avere il numero del pin e almeno un '
                         'valore, come nel file scritto da «Esporta CSV…».')
IMPORT_REFUSED_SOURCE = ('Riga {line} rifiutata (pin {pin}): «{text}» non è un valore valido per «{column}». '
                         'Correggi il file CSV e importalo di nuovo.')
IMPORT_IGNORED_SOURCE = ('{count} righe senza il numero del pin non sono state usate: aggiungi la colonna «pin» '
                         '(come nel file scritto da «Esporta CSV…») e importa di nuovo.')
#: Italian source of a pasted or imported line left out because it would
#: make a pin stack illegal; `{reason}` is the stack's own message.
STACK_LINE_REFUSED_SOURCE = 'Riga {line} non applicata (pin {pin}): {reason}'
#: Italian sources of the CSV file outcomes: import and export say different things.
CSV_UNREADABLE_SOURCE = ('File CSV non leggibile: {error}. Chiudi il file se è aperto in un altro programma e '
                         'importalo di nuovo.')
CSV_ENCODING_SOURCE = ('Il file CSV non è in UTF-8 né nella codifica di Windows: salvalo dal foglio di calcolo '
                       'come «CSV UTF-8» e importalo di nuovo.')
CSV_FALLBACK_SOURCE = ('File letto con la codifica di Windows {encoding}, non UTF-8: controlla le lettere '
                       'accentate dei nomi; per evitarlo salva il file come «CSV UTF-8».')
#: Italian source of a UTF-8 CSV file with a few bytes that do not decode
#: (`symbol_pin_table.CsvDamagedUtf8Error`): refused, never read in the
#: Windows code page; the first bad byte is named.
CSV_DAMAGED_UTF8_SOURCE = ('Il file CSV è in UTF-8 ma contiene un byte non valido alla riga {line} (byte {position}): '
                           'correggi quella riga oppure salva il file dal foglio di calcolo come «CSV UTF-8», poi '
                           'importalo di nuovo.')
#: Italian source of a CSV file with a quoting defect
#: (`symbol_pin_table.CsvFormatError` with `quote` True): the line where
#: the record starts is named, never the reader's own English text (review
#: 2026-11-21, C3-L2), and so is the defect itself (S3-F3).
CSV_MALFORMED_SOURCE = ('Il file CSV non si legge come tabella alla riga {line}: una virgoletta non è chiusa o è '
                        'seguita da altro testo. Correggi quella riga, oppure salva il file dal foglio di calcolo '
                        'come «CSV UTF-8», e importalo di nuovo.')
#: Italian source of a CSV record that is not a quoting defect (a cell
#: longer than the CSV reader's size limit, `quote` False): the earlier
#: wording of `CSV_MALFORMED_SOURCE`, kept with its catalog entry.
CSV_UNPARSABLE_RECORD_SOURCE = ('Il file CSV non si legge come tabella alla riga {line}: salvalo dal foglio di '
                                'calcolo come «CSV UTF-8» e importalo di nuovo.')
#: Italian source of the tooltip of «Esporta CSV…»: what the file is (UTF-8
#: with its mark, comma-separated) and how a spreadsheet whose list
#: separator is «;» (the Italian Excel) opens it in columns (review
#: 2026-11-21, C3-L1).
PIN_CSV_EXPORT_TOOLTIP_SOURCE = ('Salva tutti i pin in un file CSV UTF-8 con i valori separati da virgola. In un Excel '
                                 'che separa con «;» aprilo da Dati › Da testo/CSV.')
#: Italian source of a pasted or imported line whose supply rail was not
#: written: after the other lines the pin is no longer a power pin (review E).
RAIL_LINE_REFUSED_SOURCE = ('Riga {line} non applicata (pin {pin}): la polarità «{rail}» vale solo per un pin di '
                            'alimentazione e, con le altre righe, il pin diventa di tipo «{type}». Dai al pin un '
                            'tipo di alimentazione e ripeti l’operazione.')
#: Italian source of a pasted or imported line refused because an earlier
#: line gave the same pin (or its stack) another electrical type (review F).
TYPE_CONFLICT_LINE_SOURCE = ('Riga {line} non applicata (pin {pin}): la riga {first} dà già il tipo «{first_type}» '
                             'a questo pin o alla sua pila, questa dà «{type}». Lascia un solo tipo e ripeti '
                             'l’operazione.')
#: Italian source of the status line when a renumbering of the pins (the
#: footprint pads were renumbered) drops undo steps that named other pins (review C).
RENUMBER_HISTORY_SOURCE = ('Pin rinumerati come le piazzole del footprint; passi di annullamento tolti perché '
                           'riferiti a pin che non esistono più: {count}.')
CSV_WRITE_FAILED_SOURCE = ('File CSV non salvato: {error}. Chiudi il file se è aperto in un altro programma o '
                           'scegli un’altra cartella, poi esporta di nuovo.')
CSV_WRITTEN_SOURCE = 'Tabella dei pin salvata in {path}.'
#: Italian sources of the status line when the stored user fields cannot be
#: read as one list (`readable_symbol_fields`): what the «Campi» section
#: shows and the action that settles it.
FIELDS_INCONSISTENT_SOURCE = ('Campi del simbolo diversi fra i pin: la sezione «Campi» mostra quelli del pin {pin}. '
                              'Correggili o toglili lì (la modifica vale per tutti i pin), poi premi «Applica».')
FIELDS_MALFORMED_SOURCE = ('Campi del simbolo non validi nei dati salvati: la sezione «Campi» mostra quelli '
                           'leggibili. Correggili o toglili lì (la modifica vale per tutti i pin), poi premi '
                           '«Applica».')


class _MirroredLabel(QLabel):
    """@brief A `QLabel` that also announces every text set from Python, for a second view of the same status.

    @note The symbol tab writes its status line in several places; the
        detached pin window shows the same line (review of the detachable
        table, 2026-11-21, finding 1) without each writer knowing about it.
    """

    #: Emitted after every `setText`, with the text now shown.
    text_set = pyqtSignal(str)

    def setText(self, text):
        """@brief Set the text, then emit `text_set`.

        @param text The new text.
        """
        super().setText(text)
        self.text_set.emit(self.text())


class _PinTableWindow(QWidget):
    """@brief Non-modal top-level window that hosts the detached pin panel.

    @note Owned by the symbol tab (destroyed with it) but shown as a window of
        its own, so it can be resized or moved to another screen while the
        drawing stays usable. Closing it never discards the panel: `on_close`
        hands the panel back to the tab first (`SymbolTab._pin_table_window_closed`).
    @note Known and accepted: the main window's menu shortcuts (Ctrl+N,
        Ctrl+O, F1...) are window-context shortcuts and do not fire while
        this window is the active one; undo is bound to the drawing view in
        both layouts, so it behaves the same docked or detached.
    """

    def __init__(self, on_close, parent):
        """@brief Build the window: room for the panel above, the tab's status line below.

        @param on_close Called on every close, before the window hides.
        @param parent The symbol tab that owns the window.
        """
        super().__init__(parent, Qt.WindowType.Window)
        self._on_close = on_close
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        #: The symbol tab's status line, repeated here: the outcome of an
        #: import, a paste or a refused edit is read where it was made.
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setProperty('i18n_skip', True)
        layout.addWidget(self.status)

    def set_panel(self, panel):
        """@brief Put the pin panel above the status line.

        @param panel The symbol tab's pin panel.
        """
        self.layout().insertWidget(0, panel, 1)

    def closeEvent(self, event):
        """@brief Give the panel back to the tab, then close as usual.

        @param event The close event.
        """
        self._on_close()
        super().closeEvent(event)


class _PinTable(QTableWidget):
    """The pin grid: a `QTableWidget` whose Ctrl+C and Ctrl+V act on whole pin rows.

    Qt's own item views copy only the current cell; the symbol tab copies
    the selected rows as tab-separated text and pastes such text into the
    draft (`SymbolTab.copy_pin_rows`, `SymbolTab.paste_pin_rows`). An open
    cell editor keeps its own clipboard keys.
    """

    #: Ctrl+C pressed on the grid.
    copy_requested = pyqtSignal()
    #: Ctrl+V pressed on the grid.
    paste_requested = pyqtSignal()

    def event(self, event):
        """@brief Claim Copy and Paste before a window-wide shortcut takes them.

        @param event The Qt event.
        @return Qt's result.
        """
        if event.type() == QEvent.Type.ShortcutOverride and (
                event.matches(QKeySequence.StandardKey.Copy) or event.matches(QKeySequence.StandardKey.Paste)):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        """@brief Copy or paste whole pin rows; every other key as Qt handles it.

        @param event The key event.
        """
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_requested.emit()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

#: Source of the «Disponi per funzione» (arrange by function) button: its
#: name and what it does, shown as the tooltip while the command is enabled.
ARRANGE_SOURCE = ('Disponi per funzione: ingressi a sinistra, uscite a destra, alimentazioni in alto e masse '
                  'in basso, secondo il tipo elettrico dichiarato di ogni pin')
#: Why «Disponi per funzione» is disabled when no pin it could place has a
#: confirmed electrical type (`SymbolTab._arrangeable_pins`): the reason and
#: the remedy, as the tooltip and on the status line.
ARRANGE_UNCONFIRMED_SOURCE = ('Disponi per funzione: nessun pin ha il tipo elettrico confermato, quindi nessuno ha '
                              'un lato dato dalla sua funzione e non c’è nulla da disporre. Conferma il tipo nella '
                              'colonna «Tipo elettrico» della tabella dei pin, poi ripeti il comando.')
#: Italian sources of the confirmation «Impila i pin selezionati» (stack the
#: selected pins) asks before stacking pins that are not power pins
#: (`SymbolTab.stack_pins`): its title, its question with the pin numbers,
#: and the status line when the user cancels.
STACK_CONFIRM_TITLE_SOURCE = 'Impila i pin selezionati'
STACK_CONFIRM_SOURCE = ('I pin {pins} non sono pin di alimentazione: impilati diventano un solo punto di '
                        'connessione, cioè una sola rete nello schema, e saranno collegati fra loro. Impilarli '
                        'comunque?')
STACK_CANCELLED_SOURCE = 'Pin non impilati: {pins} restano separati.'
#: Italian source of the tooltip of a stack's visible pin, with the count
#: and the numbers of the stacked pins.
STACK_TOOLTIP_SOURCE = 'Pila di {count} pin: {pins}'
#: Why «Impila i pin selezionati» (stack the selected pins) is disabled, by
#: reason code (`SymbolTab.stack_refusal`): Italian sources for the tooltip.
_STACK_REFUSAL_SOURCES = {
    'count': 'Seleziona almeno due pin da impilare.',
    'stacked': 'I pin selezionati sono già una pila.',
    'names': 'I pin selezionati hanno nomi diversi: una pila di pin ha un solo nome (KLC S4.3).',
    'types': 'I pin selezionati hanno tipi elettrici diversi: i pin di una pila hanno lo stesso tipo (KLC S4.3).',
    'no_connect': 'I pin non connessi non si impilano (KLC S4.3).',
}


def glyph_icon(glyph, size: int = 36, *, stroke: str | None = None) -> QIcon:
    """@brief Icon of a palette element, drawn from its own primitives (no asset file).

    @param glyph Catalogue glyph.
    @param size Icon side in pixels.
    @param stroke Colour of the strokes and outline fills (any QColor name);
        None keeps the theme text colour, pixel-identical to the icon drawn
        before this keyword existed. The footprint tints its tools with the
        active layer colour; terminal dots keep their own green.
    @return A transparent icon with the glyph's polylines, arcs, circles and
        rectangles scaled to fit, light strokes, and its terminals as dots:
        the stylised picture of what will be inserted (user, 2026-10-10:
        «una palette grafica stilizzata»).
    """
    from PyQt6.QtGui import QPixmap, QPainterPath
    from ..generators.symbol_glyphs import instance_from_glyph, placed_primitives, placed_terminals, primitive_outline
    instance = instance_from_glyph(glyph, 0, 0)
    primitives = placed_primitives(instance)
    terminals = placed_terminals(instance)
    xs, ys = [], []
    for p in primitives:
        for x, y in p.points:
            xs.append(x)
            ys.append(y)
        if p.kind == 'circle':
            (cx, cy), r = p.points[0], p.radius
            xs.extend((cx - r, cx + r))
            ys.extend((cy - r, cy + r))
    for t in terminals:
        xs.append(t.x)
        ys.append(t.y)
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor(0, 0, 0, 0))
    if not xs:
        return QIcon(pixmap)
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6)
    margin = 4
    scale = (size - 2 * margin) / span
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2

    def to_px(x, y):
        return (size / 2 + (x - cx) * scale, size / 2 - (y - cy) * scale)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    ink = QColor(stroke) if stroke is not None else QColor('#cdd6f4')
    pen = QPen(ink, 1.4)
    painter.setPen(pen)
    for p in primitives:
        fill = QColor(ink) if p.fill == 'outline' else QColor(0, 0, 0, 0)
        painter.setBrush(fill)
        if p.kind in ('polyline', 'arc', 'bezier'):
            points = primitive_outline(p)
            path = QPainterPath()
            path.moveTo(*to_px(*points[0]))
            for x, y in points[1:]:
                path.lineTo(*to_px(x, y))
            painter.drawPath(path)
        elif p.kind == 'circle':
            (x, y), r = p.points[0], p.radius * scale
            px, py = to_px(x, y)
            painter.drawEllipse(QPointF(px, py), r, r)
        elif p.kind == 'rectangle':
            (x0, y0), (x1, y1) = p.points
            left, top = to_px(min(x0, x1), max(y0, y1))
            painter.drawRect(QRectF(left, top, abs(x1 - x0) * scale, abs(y1 - y0) * scale))
        elif p.kind == 'text':
            text_font = QFont(painter.font())
            text_font.setPixelSize(max(6, int(size * 0.6)))
            painter.setFont(text_font)
            painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, p.text)
    painter.setPen(QPen(QColor('#a6e3a1'), 1.0))
    painter.setBrush(QColor('#a6e3a1'))
    for t in terminals:
        px, py = to_px(t.x, t.y)
        painter.drawEllipse(QPointF(px, py), 1.6, 1.6)
    painter.end()
    return QIcon(pixmap)


def _object_snap_icon(size: int = 20) -> QIcon:
    """@brief Icon of the «Aggancia agli oggetti» toggle: a snap square on a line end, drawn in code.

    @param size Icon side in pixels.
    @return A transparent icon: a short diagonal line ending in the square the
        snap marker draws for an endpoint (`canvas_snap_marker`), in the theme
        text colour.
    """
    from PyQt6.QtGui import QPixmap
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor('#cdd6f4'), 1.4))
    painter.drawLine(QPointF(size * 0.12, size * 0.88), QPointF(size * 0.62, size * 0.38))
    painter.setPen(QPen(QColor('#94e2d5'), 1.6))
    painter.drawRect(QRectF(size * 0.5, size * 0.12, size * 0.38, size * 0.38))
    painter.end()
    return QIcon(pixmap)


def _moved_element_copy(record, dx, dy):
    """@brief A pasted copy of a clipboard element: new identity, origin moved by (dx, dy) mm.

    Translate callback of the tab's `ElementClipboard`.
    @param record Element record held by the clipboard (already detached from pins).
    @param dx Shift right, mm.
    @param dy Shift up (symbol Y up), mm.
    @return A new record; `record` is not changed.
    """
    from ..generators.symbol_glyphs import detached_copy
    copy = detached_copy(record)
    copy['x'] = round(float(copy.get('x', 0.0)) + dx, 4)
    copy['y'] = round(float(copy.get('y', 0.0)) + dy, 4)
    return copy


#: The KiCad fill modes and their labels (Italian source, translated by `tx`).
FILL_LABELS = (('none', 'Nessuno'), ('outline', 'Contorno'), ('background', 'Sfondo'))

#: Grid steps offered for the drawing tools, mm (100, 50, 25 and 10 mil).
DRAWING_GRIDS_MM = (2.54, 1.27, 0.635, 0.254)

#: Default step of the drawing grid, mm: one tenth of the pin grid (user,
#: 2026-10-13:
#: «una griglia puntinata a un decimo di quella attuale per ancorare gli elementi grafici»
#: (a dotted grid at one tenth of the current one to anchor the graphic
#: elements)). Pins keep snapping to GRID_MM.
DEFAULT_DRAWING_GRID_MM = GRID_MM / 10

#: Smallest on-screen spacing, in viewport pixels, at which the dots of the
#: drawing grid are painted. This is a legibility threshold, not geometry:
#: below it the dots would merge into a smear that hides the drawing, so
#: the canvas shows only the pin-grid lines. Snapping is unaffected.
FINE_GRID_MIN_PX = 5.0

#: The KiCad stroke types and their labels (Italian source, translated by `tx`).
STYLE_LABELS = (('default', 'Predefinito'), ('solid', 'Continua'), ('dash', 'Tratteggiata'),
                ('dot', 'Punteggiata'), ('dash_dot', 'Tratto-punto'), ('dash_dot_dot', 'Tratto-punto-punto'))

#: Qt pen style of every KiCad stroke type ("default" is drawn solid, as KiCad does).
PEN_STYLES = {'default': Qt.PenStyle.SolidLine, 'solid': Qt.PenStyle.SolidLine, 'dash': Qt.PenStyle.DashLine,
              'dot': Qt.PenStyle.DotLine, 'dash_dot': Qt.PenStyle.DashDotLine,
              'dash_dot_dot': Qt.PenStyle.DashDotDotLine}

#: Palette tooltip of every tool, by key (Italian source, translated by `tx`).
#: Margin around the selected element inside which its handles are shown,
#: in SCREEN pixels at any zoom (the squares, `HANDLE_SIZE_PX`, ignore the
#: view transform and the margin is divided by the view scale when the
#: pointer is tested; review, 2026-10-12). Shared with the footprint preview
#: through `canvas_gestures.HOVER_MARGIN_PX`: this name is its alias.
HANDLE_HOVER_MARGIN = HOVER_MARGIN_PX

#: Diagnostics of the symbol editor that are not shown to the user (a draft
#: skipped because its project folder no longer exists).
_LOG = logging.getLogger(__name__)

#: Status notice (Italian source, translated by `tx`) shown once when a draft
#: cannot be checkpointed because the bound project folder no longer exists.
DRAFT_FOLDER_MISSING = ('Bozza non salvata: la cartella del progetto non esiste più (rinominata o eliminata), '
                        'il recupero dopo un arresto è disattivato. Riapri il progetto per riattivarlo.')


def _add_kept_item(scene, item):
    """@brief Add a Python-constructed graphics item to `scene` and return it.

    @param scene Scene that takes ownership of the item.
    @param item Item built with its Python constructor (e.g. `QGraphicsRectItem(...)`).
    @return `item`, now on the scene.
    @note Use it for every item whose wrapper this tab keeps after drawing
        (`_handle_groups`, `_wire_cursor_item`). An item made by
        `scene.addRect()`/`addPath()` is a plain C++ object: when Qt deletes it
        (scene cleared or destroyed with the window) PyQt is not told, so a
        wrapper still referenced from Python stays registered at the freed
        address and a later item allocated there comes back from
        `scene.items()` with the wrong Python type (a pad ellipse seen as a
        QGraphicsRectItem; tests/test_kept_scene_items.py). Items built in
        Python report their deletion, so their wrappers are unregistered.
    """
    scene.addItem(item)
    return item

TOOL_HINTS = {
    'wire': 'Filo: clicca i punti nel simbolo; doppio clic o tasto destro per chiudere',
    'line': ('Linea: clicca i punti sulla griglia; doppio clic, Invio o tasto destro per terminare, '
             'clic sul primo punto (da quattro punti) per chiudere un poligono, Esc per annullare'),
    'polygon': ('Poligono: clicca i vertici; clic sul primo punto, doppio clic, Invio o tasto destro '
                'per chiuderlo (almeno tre vertici), Esc per annullare'),
    'rectangle': 'Rettangolo: clicca un angolo e poi quello opposto; Esc per annullare',
    'circle': 'Cerchio: clicca il centro e poi un punto sul bordo; Esc per annullare',
    'arc': 'Arco: clicca l’inizio, la fine e poi un punto intermedio; Esc per annullare',
    'bezier': 'Bézier: clicca l’inizio, i due punti di controllo e la fine; Esc per annullare',
    'text': 'Testo: clicca il punto di ancoraggio, poi scrivi il testo; Esc per annullare',
    # Footprint only: the symbol has no dimensions.
    'dimension': 'Quota: clicca i due punti da misurare, poi dove mettere la linea di quota; Esc per annullare',
}


class TextDialog(QDialog):
    """@brief Content and font size of a symbol text (insert or edit).

    @note No justification choice (user, 2026-10-14): a text drawn with the
        Text tool is always anchored at its bottom-left corner
        (`symbol_glyphs.shape_instance`).
    """

    def __init__(self, tx, text='', size=1.27, parent=None):
        """@brief Build the dialog with the current values.

        @param tx Translator of Italian source strings.
        @param text Current text.
        @param size Current font size in mm.
        @param parent Parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle(tx('Testo del simbolo'))
        form = QFormLayout(self)
        self.text_edit = QLineEdit(text)
        self.text_edit.setMaxLength(200)
        form.addRow(tx('Testo'), self.text_edit)
        self.size_box = QDoubleSpinBox()
        self.size_box.setRange(0.1, 25.4)
        self.size_box.setSingleStep(0.127)
        self.size_box.setDecimals(3)
        self.size_box.setSuffix(' mm')
        self.size_box.setValue(float(size))
        form.addRow(tx('Dimensione'), self.size_box)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.text_edit.setFocus()
        self.text_edit.selectAll()

    def values(self):
        """@brief (text, size in mm) as typed.

        @return Tuple (text, size): the text string and its height in mm.
        """
        return (self.text_edit.text(), float(self.size_box.value()))

#: Colours of the symbol canvas. "dark": the application's own theme.
#: "kicad": the default colour scheme of KiCad's schematic editor, so the
#: preview shows what the schematic will (user, 2026-10-10: body yellow
#: with dark drawings, as in KiCad).
CANVAS_THEMES = {
    'dark': {
        'canvas': '#181825', 'grid': '#36364b', 'grid_dots': DARK_GRID_DOT_COLOR, 'body_fill': '#242438', 'outline': '#89b4fa',
        'graphic': '#cdd6f4', 'graphic_fill': '#242438', 'pin': '#89b4fa', 'pin_name': '#cdd6f4',
        'pin_number': '#cdd6f4', 'selected': '#f9e2af', 'terminal': '#a6e3a1', 'handle': '#a6e3a1',
        'wire': '#f9e2af',
    },
    'kicad': {
        'canvas': '#ffffff', 'grid': '#d9d9d9', 'grid_dots': '#bdbdbd', 'body_fill': '#ffffc2', 'outline': '#840000',
        'graphic': '#840000', 'graphic_fill': '#ffffc2', 'pin': '#840000', 'pin_name': '#008484',
        'pin_number': '#840000', 'selected': '#0a7bd6', 'terminal': '#2e8b57', 'handle': '#2e8b57',
        'wire': '#0a7bd6',
    },
}


class PalettePanel(QWidget):
    """@brief Vertical palette with collapsible groups of element icons (user, 2026-10-10).

    @note One checkable action per element; choosing one emits `chosen(key)`
        and leaves it checked until `release()`. Groups open and close
        independently; the state lives for the session only.
    """
    chosen = pyqtSignal(str)
    #: A tool of the palette was clicked ("wire").
    tool_chosen = pyqtSignal(str)

    def __init__(self, tx, parent=None):
        """@brief Build the panel from the catalogue.

        @param tx Translation callable for labels.
        @param parent Parent widget.
        """
        super().__init__(parent)
        self.tx = tx
        self._actions = []
        self._tool_actions = {}
        self._groups = {}
        #: The «Disegno» tool grid (`ToolGrid`), rebuilt with the panel.
        self.tool_grid = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content = QWidget()
        # The content never asks for more width than the panel: long group
        # titles elide instead of widening the hidden-scroll area, which
        # pushed the icon columns out of view (offscreen check, 2026-10-10).
        self._content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(2, 2, 2, 2)
        self._content_layout.setSpacing(2)
        self.scroll.setWidget(self._content)
        outer.addWidget(self.scroll)
        # The right column also holds the «Proprietà» panel (plan C3).
        self.setFixedWidth(PANEL_COLUMN_WIDTH)
        # Same dark ground as the canvas, whatever the application style: the
        # element strokes are light and would vanish on a light panel.
        for widget in (self.scroll.viewport(), self._content):
            widget.setAutoFillBackground(True)
            palette = widget.palette()
            palette.setColor(QPalette.ColorRole.Window, QColor('#181825'))
            palette.setColor(QPalette.ColorRole.WindowText, QColor('#cdd6f4'))
            palette.setColor(QPalette.ColorRole.ButtonText, QColor('#cdd6f4'))
            widget.setPalette(palette)
        self.rebuild()

    def rebuild(self):
        """@brief Fill (again) the groups and icons from the catalogue, keeping open/closed states.

        @note The active drawing tool shown by the «Disegno» grid survives the
            rebuild (a language change while a tool is armed).
        """
        from ..generators.symbol_glyphs import grouped_catalogue
        open_state = {key: section.isChecked() for key, (section, _body) in self._groups.items()}
        active_tool = self.tool_grid.active_key() if self.tool_grid is not None else None
        outside = self.tool_grid.outside_active() if self.tool_grid is not None else False
        # The actions are children of the panel, not of the buttons deleted
        # below: without this they piled up at every language change (audit
        # L1, 2026-10-15). `setParent(None)` detaches them at once (so
        # `findChildren` no longer sees them) and hands them to their Python
        # wrappers: they are deleted when the lists below drop the last
        # reference, or by `deleteLater` if a reference survives. Either way
        # a deleted QAction removes itself from the buttons still showing it.
        for action in self._actions + list(self._tool_actions.values()):
            action.setParent(None)
            action.deleteLater()
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._actions = []
        self._tool_actions = {}
        self._groups = {}
        self.tool_grid = None
        # Tools first (user, 2026-10-10: «il filo lo vorrei nella palette», I
        # would like the wire in the palette).
        from ..generators.symbol_glyphs import Glyph, Primitive
        wire_glyph = Glyph('wire', 'Filo', (Primitive('polyline', ((0, 0), (2.54, 0), (2.54, 2.54), (5.08, 2.54)),
                                                      0.0, 'none', 0.254),), (), 'tool')
        self._add_section('tools', 'Collegamenti', [wire_glyph], open_state.get('tools', False), tool=True)
        # Free drawing (user, 2026-10-12: «tracciare disegni, linee curve»,
        # draw drawings, curved lines): the shared tool grid with the Select
        # arrow first (plan docs/footprint-drawing-kicad-plan.md, A1).
        from ..generators.symbol_glyphs import shape_tool_glyphs
        self._add_tool_grid('drawing', 'Disegno', shape_tool_glyphs(), open_state.get('drawing', False))
        if active_tool:
            self.tool_grid.set_active(active_tool)
        elif outside:
            self.tool_grid.set_active(OUTSIDE_KEY)
        for key, label, glyphs in grouped_catalogue():
            self._add_section(key, label, glyphs, open_state.get(key, False))
        self._content_layout.addStretch(1)

    def _new_section(self, key, label, is_open):
        """One collapsible group: its header button and its (still empty) body, mounted in the panel.

        @return The body widget; the caller lays its content out.
        """
        header = QToolButton()
        header.setText(self.tx(label))
        header.setCheckable(True)
        header.setChecked(is_open)
        header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        header.setArrowType(Qt.ArrowType.DownArrow if header.isChecked() else Qt.ArrowType.RightArrow)
        header.setAutoRaise(True)
        header.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.setMinimumWidth(0)
        header.setProperty('i18n_skip', True)
        body = QWidget()
        body.setAutoFillBackground(True)
        body.setPalette(self._content.palette())
        header.toggled.connect(lambda checked, b=body, h=header: (
            b.setVisible(checked),
            h.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)))
        self._content_layout.addWidget(header)
        self._content_layout.addWidget(body)
        # Mounted first, shown after: an unparented body made visible is a
        # top-level window, one flash per open group at start-up
        # (user, 2026-10-13).
        body.setVisible(header.isChecked())
        self._groups[key] = (header, body)
        return body

    def _add_section(self, key, label, glyphs, is_open, tool=False):
        """One collapsible group: a header and a grid of icon buttons (elements or tools)."""
        body = self._new_section(key, label, is_open)
        grid = QGridLayout(body)
        grid.setContentsMargins(4, 0, 0, 4)
        grid.setSpacing(2)
        grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        for index, glyph in enumerate(glyphs):
            action = QAction(glyph_icon(glyph), self.tx(glyph.label), self)
            action.setCheckable(True)
            action.setData(glyph.key)
            action.setToolTip(self.tx(glyph.label) + ' — ' + self.tx('clicca, poi clicca nel simbolo'))
            if tool:
                action.setToolTip(self.tx(TOOL_HINTS.get(glyph.key, glyph.label)))
                action.triggered.connect(lambda checked=False, k=glyph.key: self.tool_chosen.emit(k))
            else:
                action.triggered.connect(lambda checked=False, k=glyph.key: self._pick(k))
            button = QToolButton()
            button.setDefaultAction(action)
            button.setIconSize(QSize(36, 36))
            button.setFixedSize(42, 42)
            button.setAutoRaise(True)
            button.setProperty('i18n_skip', True)
            button.setAccessibleName(self.tx(glyph.label))
            grid.addWidget(button, index // 3, index % 3, Qt.AlignmentFlag.AlignLeft)
            if tool:
                self._tool_actions[glyph.key] = action
            else:
                self._actions.append(action)

    def _add_tool_grid(self, key, label, glyphs, is_open):
        """The «Disegno» group: a shared `ToolGrid` (Select first, then the shape tools).

        The grid emits only on user clicks; `tool_chosen` carries the tool key,
        or "" for Select (and for a click on the active tool), which the tab
        turns into "disarm". Tooltips are the translated tool hint followed by
        its shortcut (`canvas_tool_hints.tooltip`).
        """
        body = self._new_section(key, label, is_open)
        column = QVBoxLayout(body)
        column.setContentsMargins(4, 0, 0, 4)
        column.setSpacing(0)
        grid = ToolGrid(columns=3, icon_size=36, button_size=42)
        # The theme accent: the palette ground is always dark (see __init__).
        grid.set_accent(BLUE)
        select = grid.add_select(select_arrow_icon(36), f"{self.tx('Seleziona')} ({SELECT_SHORTCUT})")
        select.setAccessibleName(self.tx('Seleziona'))
        select.setProperty('i18n_skip', True)
        for glyph in glyphs:
            button = grid.add_tool(glyph.key, glyph_icon(glyph),
                                   tool_tooltip(self.tx(TOOL_HINTS.get(glyph.key, glyph.label)), glyph.key),
                                   self.tx(glyph.label))
            button.setProperty('i18n_skip', True)
        grid.tool_triggered.connect(self.tool_chosen.emit)
        column.addWidget(grid)
        self.tool_grid = grid

    def set_tool_checked(self, key, checked):
        """@brief Show a palette tool as active or not; unknown keys are ignored.

        @param key Catalogue key of the tool: "wire" (its action) or a shape
            tool of the «Disegno» grid.
        @param checked True to show the tool as active. False on a grid tool
            that is not the active one changes nothing (the active one stays shown).
        @note Silent: never emits `tool_chosen` (the tab mirrors its armed tool here).
        """
        action = self._tool_actions.get(key)
        if action is not None:
            action.setChecked(bool(checked))
            return
        grid = self.tool_grid
        if grid is None or not key or grid.button(key) is None:
            return
        if checked:
            grid.set_active(key)
        elif grid.active_key() == key:
            grid.set_active(None)

    def show_outside_tool(self, armed):
        """@brief Show that a tool living outside the «Disegno» grid is armed, or that it ended (review S4).

        @param armed True while the wire, the «Misura» ruler or a glyph placing
            is armed: no grid button is checked, not even Select, so the grid
            never claims the user is selecting. False drops that state back to
            Select, only when the grid was showing it (a grid tool shown as
            active is left alone).
        @note Silent: never emits `tool_chosen`.
        """
        grid = self.tool_grid
        if grid is None:
            return
        if armed:
            grid.set_active(OUTSIDE_KEY)
        elif grid.outside_active():
            grid.set_active(None)

    def checked_tools(self):
        """@brief The tools shown as active, sorted: the wire and/or the active drawing tool.

        @return Sorted list of tool keys (empty when Select is shown and the wire is off).
        """
        keys = [key for key, action in self._tool_actions.items() if action.isChecked()]
        if self.tool_grid is not None and self.tool_grid.active_key():
            keys.append(self.tool_grid.active_key())
        return sorted(keys)

    def _pick(self, key):
        for action in self._actions:
            action.setChecked(action.data() == key)
        self.chosen.emit(key)

    def actions(self):
        """@brief Every element action, in palette order (checkable, data = catalogue key).

        @return New list of QAction objects.
        """
        return list(self._actions)

    def release(self):
        """@brief Uncheck every element (placement done or cancelled)."""
        for action in self._actions:
            action.setChecked(False)

    def set_group_open(self, key, open_):
        """@brief Open or close one group; unknown keys are ignored.

        @param key Group key as registered by `rebuild`.
        @param open_ True to expand the group, False to collapse it.
        """
        section = self._groups.get(key)
        if section is not None:
            section[0].setChecked(bool(open_))

    def group_is_open(self, key):
        """@brief Whether a group is open; False for an unknown key.

        @param key Group key as registered by `rebuild`.
        @return True when the group header is checked (expanded).
        """
        section = self._groups.get(key)
        return bool(section is not None and section[0].isChecked())


class _SymbolView(QGraphicsView):
    selection_toggled = pyqtSignal(str)
    #: Ctrl+click on a placed element: toggle it in the element selection.
    graphic_toggled = pyqtSignal(int)
    region_selected = pyqtSignal(object, bool)
    #: A left click on the empty background (no drag), or an Escape with
    #: nothing else to cancel: the host clears its selection.
    clear_selection_requested = pyqtSignal()
    pointer_changed = pyqtSignal(object)
    #: The pointer left the viewport: hover-revealed handles go away.
    pointer_left = pyqtSignal()
    camera_changed = pyqtSignal()
    pin_context_requested = pyqtSignal(str, object)
    #: A click while placing a glyph (scene point), or None when placing is cancelled.
    place_requested = pyqtSignal(object)
    graphic_context_requested = pyqtSignal(int, object)
    #: Right click on a property text (Reference/Value) or its anchor square:
    #: the key and the screen position of the menu (review 2026-10-27, D3).
    property_context_requested = pyqtSignal(str, object)

    def __init__(self, parent=None):
        """@brief Build the symbol canvas with its shared camera, grid region and scene.

        @param parent Optional Qt parent widget.
        @note The camera and the exposed-region helper are the same components
            the footprint preview uses, so zoom, pan and grid behave alike.
        """
        super().__init__(parent)
        #: Zoom, wheel, pan and fit, shared with the footprint preview (`canvas_camera`);
        #: `auto_fit` and `camera_changed` below are the view's public names for it.
        self.camera = Camera(self, limits=(ZOOM_MIN, ZOOM_MAX))
        self.camera.changed.connect(self.camera_changed)
        #: Region of the paint event in progress, read by `drawBackground` (`canvas_grid`).
        self.exposed = ExposedRegion(self)
        self.setScene(QGraphicsScene(self))
        #: True while the next left click places the chosen glyph.
        self.placing = False
        #: `PointCollector` of the wire and shape tools, set by the tab that hosts
        #: them (`SymbolTab`); None until then.
        self.collector = None
        #: True from a right press consumed by a click tool until the next press: the
        #: context-menu event that follows that press must not open a menu.
        self._tool_took_right_press = False
        #: `ClickToolRouter` of the same tools (press, release, double click, keys,
        #: move, leave, hide), set together with `collector`.
        self.clicktools = None
        #: The shared measuring tool (`canvas_measure.MeasureTool`), set by the
        #: tab; its Escape ladder runs before the router's key handling.
        self.measure = None
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Navigation space is independent from the symbol bounds used by Fit.
        self.setSceneRect(-1000000, -1000000, 2000000, 2000000)
        self.selection_mode = False
        #: Selection rubber band, shared with the footprint preview (`canvas_selection`).
        self.band = RubberBand(self)
        #: Viewport position of a plain left press on no target (empty background,
        #: or an untagged item such as the body outline), until its release: a
        #: release on the same spot is a click that clears the selection.
        self._clear_press = None
        self.theme = CANVAS_THEMES['dark']
        self.setBackgroundBrush(QColor(self.theme['canvas']))
        self.camera.auto_fit = True
        self.show_grid = True
        #: Step of the dotted drawing grid, mm; equal to GRID_MM means no dots.
        self.drawing_grid_mm = GRID_MM
        #: `GestureController` of the drags, created by the tab that hosts
        #: them (`SymbolTab.gesture_begin/step/end`); None until then.
        self.controller = None
        #: `KeyRepeatFilter` installed on this view by the tab (`take_key_repeat`).
        self.key_filter = None
        #: Hover cursor of the item a press would take, out to the press
        #: margin (shared `canvas_hit.ReachFeedback`, as the footprint preview).
        self.reach = ReachFeedback(self)
        #: The pointer at its last move inside the view, None once it left
        #: (shared `canvas_hit.PointerTracker`, as the footprint preview): the
        #: E key's target (`SymbolTab._hovered_graphic`) and the readout and
        #: hover after a camera change read it, mapped through the CURRENT
        #: viewport geometry and camera (review 2026-11-09, points 1 and 3).
        self.pointer = PointerTracker(self)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def pointer_viewport_point(self):
        """@brief The viewport point under the pointer NOW (current viewport geometry).

        @return QPoint, or None when the pointer is not over the view.
        """
        return self.pointer.viewport_point()

    def pointer_scene_point(self):
        """@brief The scene point under the pointer NOW (current camera and viewport geometry).

        @return QPointF in scene units, or None when the pointer is not over the view.
        @note The readout and the hover handles read it after a camera
            change, which moves the scene under a still pointer (review
            2026-11-09, points 4 and 5), as the footprint preview's.
        """
        return self.pointer.scene_point()

    def take_key_repeat(self):
        """@brief Tell, once, whether the shortcut being handled was triggered by an auto-repeated key.

        @return `KeyRepeatFilter.take()` of the filter the tab installed;
            False when none is installed.
        """
        return self.key_filter.take() if self.key_filter is not None else False

    @property
    def gesture(self):
        """@brief The target of the running drag (`('pin', n)`, `('property', key)`...), None when idle.

        @return `controller.target`; read-only, the controller owns the state.
        """
        return None if self.controller is None else self.controller.target

    @property
    def wiring(self):
        """@brief True while a click tool (the wire or a shape tool) is armed.

        @return `collector.armed`; read-only, the collector owns the state.
        """
        return self.collector is not None and self.collector.armed

    def mouseDoubleClickEvent(self, event):
        """@brief Qt override: a left double click ends the wire being drawn.

        @param event The mouse event; other double clicks reach the base class.
        @note While a click tool is armed the router takes the double click: it adds
            the point under the pointer (quietly) and then finishes the tool.
        """
        if self.clicktools is not None and self.clicktools.double_click(event):
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        """@brief Qt override: route a press to wiring, placement, selection, pan or a drag gesture.

        @param event The mouse event; unhandled presses reach the base class.
        @note The view grabs the mouse for rubber-band selection, pan and drags
            until the matching release or `cancel_interaction`.
        """
        # Hidden handles are not hit-tested: a press whose pointer arrived
        # without a move (touch, automation, coalesced events) must first
        # reveal them like a move would (review, 2026-10-12).
        self.pointer_changed.emit(self.mapToScene(event.pos()))
        self._tool_took_right_press = False
        self._clear_press = None
        if (self.measure is not None and event.button() == Qt.MouseButton.RightButton
                and not self.band.active and not self.camera.pan_active and self.gesture is None
                and self.measure.context_menu(event.pos(), event.globalPosition().toPoint(), self)):
            # A right press on a measure opens its menu («Rimuovi misura»,
            # remove measure); the context-menu event that follows must not
            # open the pin or element menu underneath.
            self._tool_took_right_press = True
            event.accept()
            return
        if self.band.active:
            # A right or middle press while the band grows is swallowed: no
            # context menu, no selection change until the band is released.
            event.accept()
            return
        if self.clicktools is not None and self.clicktools.press(event):
            self._tool_took_right_press = event.button() == Qt.MouseButton.RightButton
            return
        if self.camera.pan_active and event.button() != Qt.MouseButton.MiddleButton:
            # A left or right press while a pan runs is swallowed: no drag,
            # band, toggle, placement or menu starts under a moving camera
            # (review 2026-10-29, C2/C9, the same rule in the footprint
            # preview). A middle press restarts the pan, as before.
            event.accept()
            return
        if self.placing and event.button() == Qt.MouseButton.LeftButton:
            self.place_requested.emit(self.mapToScene(event.pos()))
            event.accept()
            return
        if self.placing and event.button() == Qt.MouseButton.RightButton:
            self.placing = False
            self.place_requested.emit(None)
            # This right press cancelled the placement: the context-menu event
            # that follows it must not open the menu of the pin or element
            # under it, as after a right press that ends a click tool
            # (review 2026-11-16, R5-4).
            self._tool_took_right_press = True
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.gesture is None:
            if self.selection_mode or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.band.begin(event.pos(), bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
                event.accept()
                return
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                # Same precedence as a plain press (`press_target`): a handle
                # toggles its element, as the footprint's handle its drawing;
                # the property texts are not part of the selection.
                target = self.press_target(event.pos(), self.TOGGLE_KINDS)
                if target and target[0] == 'pin':
                    self.selection_toggled.emit(target[1])
                    self.setFocus()
                    event.accept()
                    return
                if target:
                    self.graphic_toggled.emit(target[1])
                    self.setFocus()
                    event.accept()
                    return
        # The background is every point with no item carrying a drag target
        # (`data(0)`): the empty canvas, the inside of the body outline and
        # the inside of an unfilled drawing alike (review 2026-10-29, C6: the
        # tooltip promises a pan on empty space, and the body covers most of
        # the symbol; H1, 2026-11-09: an empty outline is hit on its stroke).
        background = event.button() == Qt.MouseButton.LeftButton and self.press_target(event.pos()) is None
        if (background and self.gesture is None
                and not event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            # Candidate click-to-clear; a Ctrl (additive) click never clears.
            self._clear_press = QPoint(event.pos())
        if (event.button() == Qt.MouseButton.MiddleButton or background) and self.gesture is None:
            # A click without a move keeps auto-fit; the first real pan step
            # turns it off (review 2026-10-29, C4, as the footprint preview).
            self.camera.pan_begin(event.button(), event.pos(), grab_mouse=True, keep_auto_fit=True)
            self.setFocus()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.controller is not None:
            target = self.press_target(event.pos())
            if target is not None:
                # Auto-fit is off BEFORE the host begins (its selection
                # redraw must not refit the camera); back on if refused.
                auto_fit, self.auto_fit = self.auto_fit, False
                # The hover's cursor goes before the drag sets its own (D3).
                self.reach.release()
                if self.controller.press(target, self.mapToScene(event.pos())):
                    self.setFocus()
                    event.accept()
                    return
                self.auto_fit = auto_fit
        super().mousePressEvent(event)

    #: Precedence rank of each drag-target kind (`data(0)[0]`), shared with
    #: the footprint preview (`canvas_hit.RANK_*`, coordinator decision
    #: 2026-11-09): handles (a wire vertex, a shape point, a body resize
    #: handle) > property texts > pins > element strokes. A text laid over a
    #: pin wins over it (verification 2026-11-09, D2), as over a footprint pad.
    TARGET_RANKS = {'vertex': RANK_HANDLE, 'shape_point': RANK_HANDLE, 'resize': RANK_HANDLE,
                    'property': RANK_TEXT, 'pin': RANK_PIN, 'graphic': RANK_STROKE}
    #: Kinds a Ctrl+click toggles (a handle stands for its element).
    TOGGLE_KINDS = ('pin', 'graphic', 'vertex', 'shape_point')
    #: Kinds with a context menu (a body resize handle has none: the right click falls to what lies beneath).
    MENU_KINDS = ('pin', 'graphic', 'property', 'vertex', 'shape_point')

    def _pick(self, pos, kinds=None):
        """The `canvas_hit.Pick` of a press at a viewport point (kinds: `target[0]` filter, None = any)."""
        ranks = self.TARGET_RANKS

        def classify(item):
            target = item.data(0)
            if not target or (kinds is not None and target[0] not in kinds):
                return None
            rank = ranks.get(target[0])
            return None if rank is None else (rank, target)
        return pick(self, pos, classify, canvas_menus.CONTEXT_HIT_MARGIN_PX)

    def press_target(self, pos, kinds=None):
        """@brief The drag target (`data(0)`) a left press at a viewport point takes, or None for the background.

        @param pos Viewport point (QPoint).
        @param kinds Target kinds to consider (`target[0]`, e.g.
            TOGGLE_KINDS for a Ctrl+click toggle); None takes any.
        @return The target chosen by the shared precedence (`canvas_hit.pick`):
            the items exactly under the point first, then those within
            `canvas_menus.CONTEXT_HIT_MARGIN_PX` screen pixels; inside a pass
            a handle beats a property text, a text a pin, a pin an element
            stroke (TARGET_RANKS). None for the background.
        @note CONTRACT CHANGED (coordinator decision, 2026-11-09): pins,
            texts and handles get the margin too (before, only element
            strokes did), and the rank decides inside a pass instead of the
            z order, the same rule as the footprint preview's pads, texts and
            handles and as the right click (`_context_target`). The margin is
            the ``accuracy`` term of KiCad's hit test (`EDA_SHAPE::hitTest`:
            ``width / 2 + accuracy``): element items answer on their stroke
            only (`canvas_hit`, H1), a stroke a pixel wide at any zoom.
        @note CONTRACT CHANGED (coordinator decision after verification D2,
            2026-11-09): a property text laid over a pin is taken before the
            pin (it was the other way round), the same rule as a footprint
            text over a pad.
        """
        found = self._pick(pos, kinds)
        return None if found is None else found.target

    def contextMenuEvent(self, event):
        """@brief Qt override: ask for the context menu of the pin or element under the pointer.

        @param event The context-menu event; ignored on the background, during a
            drag, a rubber band or a pan (review 2026-10-29, C9: a menu
            opened with the pan armed left the camera following the pointer).
        """
        if self.gesture is not None or self.band.active or self.camera.pan_active:
            event.accept()
            return
        if self._tool_took_right_press and event.reason() == QContextMenuEvent.Reason.Mouse:
            # The right press that finished or swallowed a click tool owns this context
            # event: the wire it just made (or the pin under it) must not open a menu (X).
            self._tool_took_right_press = False
            event.accept()
            return
        target = self._context_target(event.pos())
        if target is None:
            event.ignore()
            return
        if target[0] == 'pin':
            self.pin_context_requested.emit(target[1], event.globalPos())
        elif target[0] == 'graphic':
            self.graphic_context_requested.emit(target[1], event.globalPos())
        else:
            # The Reference/Value texts have a menu like the footprint's
            # texts (plan docs/canvas-menus-plan.md C-M6): a moved
            # property can be put back without the properties dialog.
            self.property_context_requested.emit(target[1], event.globalPos())
        event.accept()

    def _context_target(self, pos):
        """@brief The menu target under a viewport point: ('pin'|'graphic'|'property', key), or None.

        @param pos Viewport point (QPoint).
        @return The target tuple, or None on the background.
        @note The left press's target (`press_target`): ONE precedence for
            both buttons and both tabs (coordinator decision, 2026-11-09),
            the items exactly under the point before those within
            `canvas_menus.CONTEXT_HIT_MARGIN_PX` screen pixels (through the
            shared `canvas_hit.items_near`), and inside a pass handles > texts
            > pins > strokes. A wire's 'vertex' or a shape's 'shape_point'
            handle opens the menu of the element it belongs to; a body resize
            handle has no menu and is skipped (MENU_KINDS), as before.
        @note CONTRACT CHANGED (2026-11-09): a selected wire whose end handle
            sits exactly on a pin end now opens the WIRE's menu (the handle
            ranks above the pin, as on a left press, which drags that
            vertex); before, the exact pass skipped handles and the pin kept
            its menu (verification review 2026-11-09). A pin a few pixels
            from a stroke still wins over it in the margin pass.
        """
        target = self.press_target(pos, self.MENU_KINDS)
        if target is None:
            return None
        if target[0] in ('vertex', 'shape_point'):
            return ('graphic', target[1])
        return (target[0], target[1])

    def _hover_item(self, pos):
        """The item whose cursor and tooltip the hover shows: the one a press there would take, or None."""
        found = self._pick(pos)
        return None if found is None else found.item

    def reach_tooltip(self, pos) -> str:
        """@brief The tooltip the hover shows at a viewport point, out to the press margin ("" lets Qt answer).

        @param pos Viewport point (QPoint).
        @return The tooltip of the item a press there would take, or "".
        """
        item = self._hover_item(pos)
        return item.toolTip() if item is not None else ""

    def _idle(self) -> bool:
        """True when no tool, placement, pan, drag or band owns the pointer: the hover feedback may show."""
        return not (self.wiring or self.placing or self.gesture is not None or self.band.active
                    or self.camera.pan_active)

    def tool_armed(self) -> bool:
        """@brief Whether a drawing tool waits for clicks: a click tool (wire, shape, the measuring tool) or a glyph placement.

        @return True while Escape on the canvas would end such a tool; the
            «Proprietà» panel's second Escape forwards it then
            (`canvas_properties.bind_panel_escape`, as `FootprintView.tool_armed`).
        """
        return self.wiring or self.placing

    def is_idle(self) -> bool:
        """@brief Whether no tool, placement, pan, drag or band owns the pointer (the shared camera-refresh rule).

        @return True when the hover, the handles, the tool preview, the reach
            cursor and the readout's point may follow a camera change (VER5 C,
            as `FootprintView.is_idle`).
        """
        return self._idle()

    def refresh_reach(self) -> None:
        """@brief Recompute the reach cursor and an open tooltip for the pointer where it is now (idle only).

        @note Called by the tab after a camera change, once the handles
            follow the pointer (`ReachFeedback.refresh`, VER5 E, as the
            footprint preview's `refresh_hover`): nothing is done while the
            view is not idle; with the pointer outside the view the cursor is
            released.
        """
        if not self._idle():
            return
        pos = self.pointer.viewport_point()
        self.reach.refresh(None if pos is None else self._hover_item(pos), pos)

    def viewportEvent(self, event):
        """@brief Qt override: a tooltip shows the item a press would take, out to the press margin.

        @param event Any viewport event; only ToolTip is looked at, when idle.
        @return True when the tooltip was shown here, else the base answer.
        """
        if event.type() == QEvent.Type.ToolTip and self._idle():
            if ReachFeedback.show_tooltip(event, self._hover_item(event.pos())):
                return True
        return super().viewportEvent(event)

    def leaveEvent(self, event):
        """@brief Qt override: report that the pointer left the view (hides the hover handles).

        @param event The leave event.
        """
        self.pointer.left()
        self.pointer_left.emit()
        if self.clicktools is not None:
            self.clicktools.leave()
        if self.measure is not None:
            self.measure.hover_measure(None)
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        """@brief Qt override: update the pointer readout, rubber band, pan or the running drag.

        @param event The mouse event.
        """
        self.pointer.moved(event.pos())
        if self.clicktools is not None:
            # Not consuming: the readout and the pan/drag below go on. It runs
            # BEFORE `pointer_changed`, whose readout hovers the tool again
            # (`ClickToolRouter.hover_at`): that call finds this very point
            # already snapped and does not snap it twice (review 2026-11-16,
            # R5-5: two snaps per move, each an object-snap search).
            self.clicktools.move(event)
        self.pointer_changed.emit(self.mapToScene(event.pos()))
        if self.measure is not None and event.buttons() == Qt.MouseButton.NoButton:
            # Hovering a measure highlights it (Delete / right click remove it).
            self.measure.hover_measure(event.pos())
        buttons = event.buttons()
        if self.band.lost_release(buttons) or self.camera.pan_lost_release(buttons):
            # The band or the pan lost its release (a dialog, Alt+Tab): the
            # shared components drop it, as the drag below (review 2026-11-16,
            # R5-1, as the footprint preview); this move starts nothing.
            event.accept()
            return
        if self.band.move(event.pos()):
            event.accept()
            return
        if self.camera.pan_active:
            self.camera.pan_move(event.pos())
            event.accept()
            return
        if self.gesture is not None:
            # A drag whose left button is no longer held lost its release
            # (a dialog, Alt+Tab): the shared controller cancels it instead of
            # stepping (review 2026-11-16, R5-1, as the footprint preview).
            if not self.controller.lost_release(event.buttons()):
                self.controller.move(self.mapToScene(event.pos()))
            event.accept()
            return
        # The cursor follows the press reach (`ReachFeedback`): three pixels
        # off a thin stroke the move cursor shows where the press takes it;
        # beyond the margin the arrow comes back. An armed tool keeps its
        # cross (`ClickToolRouter`'s keeper), as in the footprint preview.
        idle = self._idle()
        if idle:
            self.reach.before_move()
        super().mouseMoveEvent(event)
        if idle:
            self.reach.after_move(self._hover_item(event.pos()))
        if self.clicktools is not None:
            self.clicktools.settle_cursor(event)

    def mouseReleaseEvent(self, event):
        """@brief Qt override: finish the rubber band, pan or drag at the actual drop point.

        @param event The mouse event.
        """
        if self.clicktools is not None and self.clicktools.release(event):
            return
        if self.band.active:
            if event.button() == Qt.MouseButton.LeftButton:
                additive = self.band.additive
                rect = self.band.finish(event.pos())
                # None: a Shift+click without a drag, which selects nothing.
                if rect is not None:
                    self.region_selected.emit(rect, additive)
            event.accept()
            return
        if self.camera.pan_active and event.button() == self.camera.pan_button:
            self.camera.pan_end(event.pos())
            self._finish_clear_click(event)
            event.accept()
            return
        if self.gesture is not None and event.button() == Qt.MouseButton.LeftButton:
            # Windows can coalesce move events: the controller re-sends the
            # actual drop point as a move before the drop.
            self.controller.release(self.mapToScene(event.pos()))
            event.accept()
            return
        self._finish_clear_click(event)
        super().mouseReleaseEvent(event)

    def _finish_clear_click(self, event):
        """Ask the host to clear its selection when this left release ends a click on no target.

        A plain left press on the empty background or on an untagged item (the
        body outline) released on the same spot is a click, not a pan or a
        drag: it clears the selection (user, 2026-10-18).
        """
        press, self._clear_press = self._clear_press, None
        if press is not None and event.button() == Qt.MouseButton.LeftButton and is_click(press, event.pos()):
            self.clear_selection_requested.emit()

    def keyPressEvent(self, event):
        """@brief Qt override: Enter/Escape finish or cancel wiring, placement and drags.

        @param event The key event; other keys reach the base class.
        @note With the measuring tool armed its Escape ladder runs first
            (`MeasureTool.escape`, plan docs/canvas-measure-plan.md D-M3).
        """
        if self.measure is not None and self.measure.escape(event, self.camera):
            return
        if self.clicktools is not None and self.clicktools.key(event):
            return
        if event.key() == Qt.Key.Key_Escape and self.placing:
            self.placing = False
            self.place_requested.emit(None)
            event.accept()
            return
        # A running drag never gets here: `CancelOnEscapeAndHide` (installed
        # on this view) consumes the Escape that cancels it; what is left is
        # the pan and the rubber band, which the view owns.
        if event.key() == Qt.Key.Key_Escape and (self.camera.pan_active or self.band.active):
            self.cancel_interaction()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self.gesture is None:
            # Nothing else to cancel: Escape clears the selection (user,
            # 2026-10-18); the key still goes on as before.
            self.clear_selection_requested.emit()
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        """@brief Qt override: report key releases to the click tools (review M2).

        @param event The key event; always handed to the base class too.
        @note A Shift release re-runs the last hover with the constraints back
            on (`ClickToolRouter.key_release`), so the ghost leaves the free
            grid point and returns to the snapped one without a mouse move.
        """
        if self.clicktools is not None:
            self.clicktools.key_release(event)
        super().keyReleaseEvent(event)

    def cancel_interaction(self):
        """@brief Release capture and roll back unfinished edits before leaving the view.

        @note The drag is cancelled through the controller (which releases
            its capture and tells the host once); the rubber band and the
            pan are the view's own and are dropped here.
        """
        # The hover's move cursor goes first: the interaction that follows
        # (a glyph placement, an armed tool) is not idle and would never undo
        # it (verification 2026-11-09, D3). The camera releases its own
        # capture and cursor; the band releases the viewport grab and cursor
        # it took.
        self.reach.release()
        self.band.cancel()
        self._clear_press = None
        self.camera.pan_cancel()
        if self.controller is not None:
            self.controller.cancel()
        if self.placing:
            # INVARIANT (review 2026-10-27, D4; plan docs/canvas-clicktools-plan.md
            # C14): an armed glyph placement is an interaction like a drag or a
            # band and ends with them (Hide, a project switch, a tool arming):
            # the first click in the re-shown tab must select or pan, never
            # drop the glyph chosen before the tab was left. Same cancel path
            # as Escape and the right click, so the host resets its status.
            self.placing = False
            self.place_requested.emit(None)

    def hideEvent(self, event):
        """@brief Qt override: roll back an unfinished interaction before the view is hidden.

        @param event The hide event.
        @note The end of a key repeat is reported by the `KeyRepeatFilter`
            the tab installed, which sees the Hide event before this method.
        """
        self.cancel_interaction()
        if self.clicktools is not None:
            self.clicktools.hide(event.spontaneous())
        super().hideEvent(event)

    def set_grid_visible(self, visible):
        self.show_grid = bool(visible)
        self.viewport().update()

    def set_drawing_grid(self, step_mm):
        """@brief Set the step (mm) of the dotted drawing grid and repaint.

        @param step_mm Drawing grid step in mm; when it equals GRID_MM the
            dots coincide with the pin-grid crossings and none are drawn.
        """
        self.drawing_grid_mm = float(step_mm)
        self.viewport().update()

    def fine_grid_visible(self):
        """@brief True when the dotted drawing grid is painted at the current zoom.

        @return False when the grid is hidden, when the drawing step equals
            the pin grid or when the dots would be closer than FINE_GRID_MIN_PX.
        """
        if not self.show_grid or math.isclose(self.drawing_grid_mm, GRID_MM, abs_tol=1e-9):
            return False
        return dots_legible(self.drawing_grid_mm * SCENE_UNITS_PER_MM, self.transform().m11(), FINE_GRID_MIN_PX)

    def drawBackground(self, painter, rect):
        """@brief Paint the pin grid as lines and the drawing grid as dots.

        @param painter Scene painter.
        @param rect Exposed scene rectangle.
        @note Both grids share the scene origin, so every pin-grid crossing
            is also a node of the drawing grid; the dots are skipped when the
            drawing step equals the pin grid or is too dense on screen
            (`fine_grid_visible`).
        @note Only the lines, columns and rows that reach the region being
            painted are laid out (`ExposedRegion.indices`); each line still spans
            `rect`, in the same order as before, so the pixels are those of
            the full grid (tests/test_symbol_grid_paint_region.py).
        """
        super().drawBackground(painter, rect)
        if not self.show_grid:
            return
        theme = self.theme
        paint_grid(painter, rect, exposed=self.exposed, step=GRID_MM * SCENE_UNITS_PER_MM,
                   style=GridStyle(QColor(theme['grid']), QColor(theme['grid_dots']), 1.5, False),
                   fine_step=self.drawing_grid_mm * SCENE_UNITS_PER_MM if self.fine_grid_visible() else None,
                   dots_first=True)

    @property
    def auto_fit(self):
        """@brief Whether the picture follows the symbol bounds (until the user zooms or pans).

        @return The camera's flag; writable (`main_window` and the press routing set it).
        """
        return self.camera.auto_fit

    @auto_fit.setter
    def auto_fit(self, value):
        self.camera.auto_fit = bool(value)

    def fit(self):
        """@brief Fit the symbol in the view and keep fitting it (auto-fit) until the user zooms or pans.

        @note Nothing is refitted when the camera is still the one the previous
            fit left (`Camera.fit` memo): `fitInView` resets and scales the
            transform, which repaints the whole viewport, and every redraw of
            the symbol calls this while auto-fit is on (2026-10-17: about
            60 ms of a name edit with 900 pins).
        """
        self.camera.auto_fit = True
        self.camera.fit(self.scene().sceneRect())

    def zoom(self, factor, position=None):
        """@brief Zoom by `factor` about the viewport point `position` (the centre when None).

        @param factor Scale multiplier.
        @param position Viewport point kept fixed, or None.
        @note The result is clamped to [ZOOM_MIN, ZOOM_MAX] (`Camera.zoom`).
        """
        self.camera.zoom(factor, position)

    def wheelEvent(self, event):
        """@brief Qt override: zoom about the pointer, never during a drag or pan.

        @param event The wheel event; always accepted so the page does not scroll.
        """
        self.camera.wheel(event, blocked=self.gesture is not None or self.camera.pan_active)

    def resizeEvent(self, event):
        """@brief Qt override: refit the symbol after a resize while auto-fit is on.

        @param event The resize event.
        """
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit()

    def showEvent(self, event):
        """@brief Qt override: refit the symbol when the view is shown while auto-fit is on.

        @param event The show event.
        """
        super().showEvent(event)
        if self.auto_fit:
            self.fit()


class SymbolTab(QWidget):
    """@brief Draft edits are local until Apply; exports always use applied rows.

    ``set_data`` accepts existing pinout dictionaries (``pin``, ``name``),
    preserving their metadata. Pin IDs cannot be edited. ``pad_ids`` optionally
    supplies the actual footprint IDs, including pads without a pinout name.
    The owner persists edits_applied and performs export_requested.
    """
    edits_applied = pyqtSignal(list)
    #: «Simbolo funzionale» toggled by the user: True = compose coil and
    #: contacts from the declared pin functions, False = the plain box.
    functional_symbol_toggled = pyqtSignal(bool)
    pin_types_ai_requested = pyqtSignal()
    export_requested = pyqtSignal()
    export_enabled_changed = pyqtSignal(bool)
    #: A detail line for the log/registro (already in the interface
    #: language), e.g. the per-pin space rewrites summarised on the status
    #: line; sent once per distinct text. The owner appends it to its log.
    log_message = pyqtSignal(str)
    #: The canvas colour scheme changed (`set_kicad_colors`): other views that
    #: borrow `theme` (the footprint selection highlight) restyle on it.
    theme_changed = pyqtSignal()
    #: The «draft differs from the applied state» flag flipped: True when a
    #: draft becomes pending, False when it stops (applied, undone back,
    #: cancelled, or the tab's data replaced). Emitted only on a flip, so a
    #: drag or a run of edits on an already pending draft emits nothing.
    draft_pending_changed = pyqtSignal(bool)
    #: The selected pins changed (item 17, cross-probing): their numbers, in
    #: row order ([] when nothing is selected). Emitted by `_draw`, the one
    #: place every selection change passes through, only when the set differs
    #: from the last one told.
    pins_selection_changed = pyqtSignal(list)
    #: «Tabella pin/pad» pressed (item 19): the owner opens the table, which
    #: needs the footprint pads the tab does not have.
    pin_pad_table_requested = pyqtSignal()

    def __init__(self, parent=None, tx=None):
        """@brief Build the symbol tab: editor canvas, pin table and toolbar.

        @param parent Optional Qt parent widget.
        @param tx Translation function for user-visible texts; identity when
            omitted (tests and stand-alone use).
        @note The tab never writes files itself: it emits `edits_applied` and
            `export_requested` and the owner persists and exports.
        """
        super().__init__(parent)
        self.tx = tx or (lambda value: value)
        self._baseline = []
        #: The loaded rows before their user texts took the bottom-left
        #: anchor, None when the load migrated nothing (`set_data`).
        self._premigration_baseline = None
        self._original = []
        self._loading = False
        #: Last value of «the draft differs from the applied baseline» told
        #: through `draft_pending_changed` (`_changed`).
        self._draft_pending = False
        #: Pin numbers whose stored graphic style was unknown and was put
        #: back to the plain line when the rows entered the editor
        #: (`_repair_stored_styles`); the status line names them until the
        #: repaired rows are applied or other data is loaded.
        self._style_repairs = []
        #: {pin: stored value} of the unknown graphic styles the last
        #: `set_data` took out of the editor's rows: the applied baseline
        #: keeps them (`_with_stored_styles`) until the repair is applied.
        self._stored_styles = {}
        #: How the stacked pins of the drawn symbol are shown
        #: (`_stack_marks_of`), refreshed by every `_draw`.
        self._stack_marks = {}
        self._name = ''
        #: Designator prefix drawn as «U?» (KiCad's symbol editor shows the
        #: Reference property that way); see `set_reference`.
        self._reference = 'U'
        self._footprint = ''
        self._source_key = None
        self._error = ''
        self._history = []
        self._history_index = -1
        self._replaying = False
        #: Pin numbers REQUESTED by another view's selection (item 17,
        #: `set_probe_pins`): a VIEW state, never in the draft, the history or
        #: a file. Which of them are ringed is decided at draw time from the
        #: drawn symbol (`_probe_split`), so a pin that appears later gets
        #: its ring (review of W5b, probe 6).
        self._probe_numbers = frozenset()
        #: The probe rings drawn by the last `_draw` (Python-built items),
        #: forgotten with the scene (`_forget_scene_items`).
        self._probe_items = []
        #: The selection last told through `pins_selection_changed`.
        self._announced_selection = frozenset()
        #: True after another view took the cross-probe over
        #: (`probe_taken_elsewhere`): the next pin selection the user makes
        #: here is told again even when it equals `_announced_selection`, so
        #: re-selecting the same pin takes the probe back (probe 4).
        self._retell_selection = False
        #: Depth of the program actions that redraw a selection the user did
        #: not change (`renumber_pins`): while > 0, `_draw` tells nothing and
        #: keeps the probe, so the cross-probe is never taken without a user
        #: action (review R2 of 2026-11-19, L2).
        self._selection_untold = 0
        #: Why the last pin-table edit was refused ('' when it was not):
        #: `_commit_table_rows` writes it, `set_pin_name`/`set_pin_type`
        #: return it to the pin/pad table (review of W5b, table 6).
        self._table_refusal = ''
        #: Rows the running drag started from (its steps are rebuilt from
        #: them), None outside a drag: the model snapshot stays in the tab,
        #: the drag state itself is the controller's (`_gestures`).
        self._gesture_before = None
        #: Target of the running drag (`gesture_begin`), None outside a drag.
        self._gesture_target = None
        #: Hover group owner the running drag keeps revealed (`_update_handle_visibility`).
        self._gesture_owner = None
        #: The draft object current at the press of the running drag: while
        #: `_draft` is still this very object no step has committed anything
        #: (`_gesture_committed`), None outside a drag.
        self._gesture_press_draft = None
        #: (path, file size and mtime, baseline, rows) of the last recovery
        #: write, so an identical checkpoint is not written again
        #: (`_checkpoint_draft`); None when unknown.
        self._last_checkpoint = None
        #: Drawn Reference and Value texts with their anchor squares, kept
        #: between redraws for the live drag: key -> (text item, square).
        self._property_items = {}
        self._selected_pin = None
        self._selected_pins = set()
        self._syncing_selection = False
        self._cursor_position = None
        self._pointer_inside = True
        self._body_locked = False
        self._recovery_path = None
        #: True while the bound project folder is missing and the user has
        #: already been told that crash recovery is off (`_draft_folder_missing`).
        self._draft_folder_notice = False
        self._recoverable = None
        #: Draft `set_data` could not rebase (different pins), offered by «Recupera bozza».
        self._stale_recoverable = None
        #: Superseded snapshot file the offered draft comes from, retired on recovery.
        self._recoverable_snapshot = None
        #: Recovery file of the project the editor content belongs to: the
        #: project identity (two projects may share a component name).
        self._draft_owner = None
        #: Project id (`project_id_path`) read when `_draft_owner` was bound:
        #: recognises the same project after its folder moved.
        self._draft_owner_id = None
        #: (recovery file, project id) of the project the pin table's filter
        #: text and view sort were set on, None while no recovery file was
        #: bound. Kept apart from `_draft_owner`, which `set_data` clears on
        #: a new name: the view's identity is decided by the next recovery
        #: file, so a rename keeps the view (R3-L6 of 2026-11-21).
        self._pin_view_owner = None
        #: True while `set_data` loaded another component name and left the
        #: view to the next `set_recovery_path` to judge.
        self._pin_view_pending = False
        #: The last `set_data` load WITHOUT the wires frozen on the strength of
        #: the component name, until `set_recovery_path` confirms the project.
        self._unconfirmed_plain = None
        #: True when the offered draft is the one the recovery file holds
        #: (not a superseded snapshot nor an in-memory draft).
        self._recoverable_from_main = False
        #: Draft carried over by `set_data`, confirmed or dropped by the next
        #: `set_recovery_path`: {'old_baseline', 'draft', 'kept'}.
        self._carry = None
        #: The renamed baseline `renumber_pins` rebound the recovery file to,
        #: or None: `_refresh_offer` tries it when the file does not match the
        #: baseline loaded after the renumbering (review A, 2026-11-19).
        self._renumbered_binding = None
        #: (number, copper identity) of the footprint pads the applied rows
        #: and the draft are numbered for, as the owner said (`set_draft_pads`),
        #: or None when unknown. Written into the recovery file, so a NEW
        #: process can renumber a crash draft made for pads the footprint
        #: draft had renumbered (`_crash_draft_for_other_pads`).
        self._draft_pads = None
        self._applying = False
        self._text_bounds = []
        #: Drawn pins kept between redraws (`_draw_pins`): pin number ->
        #: (key, root item, text areas). A pin whose key is unchanged keeps
        #: its items; only the pins that changed are rebuilt.
        self._pin_items = {}
        #: The drawn body outline kept between redraws: (key, item) or None.
        self._body_item = None
        #: Whether the current draft hides the pin names (read in `_draw`).
        self._names_hidden = False
        #: (pins, body, layout, names_hidden) `_accept_geometry` validated,
        #: read once by the `_changed` it calls (`_changed` lays out again on
        #: any difference, the hidden-names flag included).
        self._accepted_layout = None
        self._symbol = None
        #: Selected elements (shared `canvas_selection.IndexSelection`): its
        #: primary is `_selected_graphic`, its members `_selected_graphics`.
        self._element_selection = IndexSelection()
        #: Copied element records (`detached_copy`), pasted with Ctrl+V one
        #: step further each time (shared `canvas_menus.ElementClipboard`).
        self._clipboard = ElementClipboard(_moved_element_copy)
        #: Grid step of the drawing tools and shape handles, mm (pins keep GRID_MM).
        self._grid_mm = DEFAULT_DRAWING_GRID_MM
        #: False: shape points are not snapped (rounded to 0.01 mm).
        self._snap = True
        #: Canvas theme key: 'dark' (application) or 'kicad' (schematic colours).
        self._theme_key = 'dark'
        #: The rubber band path item of the tool being drawn (the wire or a shape),
        #: reshaped in place on hover (`tool_preview_changed`); None when not drawn.
        #: The points of the wire being drawn (`_wire_points`) are `[x, y]` (symbol mm)
        #: for a free grid point, `{"x", "y", "anchor"}` for a point attached
        #: to a pin's inner end or an element terminal (symbol_glyphs anchors).
        self._wire_cursor_item = None
        #: True while `finish` of a tool runs inside `start_wire`/`start_shape` (arming
        #: another tool): the cancelled tool does not redraw, the new one will.
        self._arming = False
        #: True when `tool_finished` has just redrawn and kept the tool armed: the
        #: re-arm's own empty-points redraw is skipped (`tool_points_changed`).
        self._stay_redraw_done = False
        #: Outcome of the last `tool_finished` (what `finish_wire`/`finish_shape` return).
        self._finish_result = False
        #: True: each new wire segment is horizontal or vertical (Shift frees it).
        self._wire_orthogonal = True
        #: True: shape points catch the hot points of pins, elements and shapes (plan B3).
        self._object_snap = True
        #: (draft, layout, SnapIndex) of the last object-snap build: rebuilt only
        #: when the draft or the layout object changed (`_snap_index`).
        self._snap_cache = None
        #: (point, kind) of the last shape snap that caught an object, None after
        #: a grid or free point: the typed marker of the hovered point.
        self._last_snap = None
        #: The snap marker items on the scene and what they show ((kind, x, y) or None).
        self._marker_items = []
        self._marker_shown = None
        #: Application configuration and its saver (`bind_settings`); None until bound.
        self._settings = None
        self._settings_save = None
        #: True while settings are being applied from the configuration (no save back).
        self._restoring_settings = False
        layout = QVBoxLayout(self)
        self.title = QLabel(self.tx('Simbolo'))
        layout.addWidget(self.title)
        self.hint = QLabel(self.tx('Verifica nomi e tipi elettrici prima di esportare. I tipi non confermati sono passivi.'))
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.footprint_label = QLabel()
        self.footprint_label.setWordWrap(True)
        layout.addWidget(self.footprint_label)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        self._table_width = 400
        #: True while the program writes pin-table cells from the draft
        #: (`_write_pin_cells`, `_refresh_pin_cells`): no handler reacts.
        self._writing_cells = False
        #: View sort of the pin table: (column, descending) or None for the
        #: row order. Only the vertical header's visual order changes: the
        #: draft, the table's logical rows and every command keep the row
        #: order («Disponi per funzione», the default layout, `draft_rows`).
        self._pin_sort = None
        # The pin grid (item 12, 2026-11-19): number, name, electrical type,
        # graphic style, side, hidden, rail, stack. Columns 0-2 keep their
        # place and widgets (the type stays a combo per row).
        self.table = _PinTable(0, len(COLUMN_KEYS))
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COLUMN_NAME, QHeaderView.ResizeMode.Interactive)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.sectionClicked.connect(self._sort_clicked)
        for column, width in ((COLUMN_NUMBER, 55), (COLUMN_NAME, 150), (COLUMN_TYPE, 180), (COLUMN_STYLE, 150),
                              (COLUMN_SIDE, 70), (COLUMN_HIDDEN, 70), (COLUMN_RAIL, 150), (COLUMN_STACK, 70)):
            self.table.setColumnWidth(column, width)
        self.table.setMinimumWidth(260)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed | QAbstractItemView.EditTrigger.SelectedClicked)
        self._style_delegate = ChoiceDelegate(
            lambda _row: [(self.tx(_STYLE_LABELS[style]), style) for style in PIN_GRAPHIC_STYLES], self.table)
        self._rail_delegate = ChoiceDelegate(
            lambda _row: [(self.tx(source), rail) for rail, source in _RAIL_LABELS.items()], self.table)
        self.table.setItemDelegateForColumn(COLUMN_STYLE, self._style_delegate)
        self.table.setItemDelegateForColumn(COLUMN_RAIL, self._rail_delegate)
        self.table.itemChanged.connect(self._name_changed)
        self.table.itemSelectionChanged.connect(self._table_selection)
        self.table.copy_requested.connect(self.copy_pin_rows)
        self.table.paste_requested.connect(self.paste_pin_rows)
        # The panel around the grid: filter box above, CSV buttons below;
        # the toolbar toggle shows and hides it as a whole.
        self.table_panel = QWidget()
        panel_column = QVBoxLayout(self.table_panel)
        panel_column.setContentsMargins(0, 0, 0, 0)
        panel_column.setSpacing(2)
        self.pin_filter = QLineEdit()
        self.pin_filter.setClearButtonEnabled(True)
        self.pin_filter.textChanged.connect(self._apply_pin_filter)
        # The filter shares its row with the button that moves the whole
        # panel into a window of its own and back (user request 2026-11-21).
        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(4)
        filter_row.addWidget(self.pin_filter, 1)
        #: Detaches the pin panel into `_table_window`, or docks it back.
        self.table_detach_button = QPushButton()
        self.table_detach_button.setProperty('i18n_skip', True)
        self.table_detach_button.clicked.connect(lambda _checked=False: self.toggle_pin_table_window())
        filter_row.addWidget(self.table_detach_button)
        panel_column.addLayout(filter_row)
        #: The window of the detached panel, built on first use (None before).
        self._table_window = None
        #: True while the pin panel lives in `_table_window` instead of the splitter.
        self._table_detached = False
        #: Geometry of the detached window, kept for this session (None: never shown).
        self._table_window_geometry = None
        #: True when the detached window was hidden because the tab was
        #: (another main tab chosen, the project closed): shown again with it.
        self._table_window_hidden_with_tab = False
        panel_column.addWidget(self.table, 1)
        csv_row = QHBoxLayout()
        csv_row.setContentsMargins(0, 0, 0, 0)
        self.import_csv_button = QPushButton(self.tx(PIN_CSV_IMPORT_SOURCE))
        self.import_csv_button.clicked.connect(lambda: self.import_pin_csv())
        self.export_csv_button = QPushButton(self.tx(PIN_CSV_EXPORT_SOURCE))
        self.export_csv_button.setToolTip(self.tx(PIN_CSV_EXPORT_TOOLTIP_SOURCE))
        self.export_csv_button.clicked.connect(lambda: self.export_pin_csv())
        csv_row.addWidget(self.import_csv_button)
        csv_row.addWidget(self.export_csv_button)
        csv_row.addStretch(1)
        panel_column.addLayout(csv_row)
        self.table_panel.setMinimumWidth(260)
        self.table_panel.setMaximumWidth(1000)
        splitter.addWidget(self.table_panel)
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        toolbar = QToolBar()
        toolbar.setMovable(False)
        preview_layout.addWidget(toolbar)
        self._icon_buttons = []

        def icon_button(asset, text, callback=None):
            action = QAction(QIcon(str(Path(__file__).parent / 'assets' / asset)), self.tx(text), toolbar)
            action.setToolTip(self.tx(text))
            if callback is not None:
                action.triggered.connect(callback)
            toolbar.addAction(action)
            button = toolbar.widgetForAction(action)
            button.setProperty('i18n_skip', True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setIcon(QIcon(str(Path(__file__).parent / 'assets' / asset)))
            # The icon size of the three tab bars (item 6, `TOOL_ICON_PX`;
            # was 20 px here); the 32 px button holds it with a 5 px border.
            button.setIconSize(QSize(TOOL_ICON_PX, TOOL_ICON_PX))
            button.setFixedSize(32, 32)
            button.setToolTip(self.tx(text))
            button.setAccessibleName(self.tx(text))
            self._icon_buttons.append((button, text))
            return button

        def separator():
            toolbar.addSeparator()

        self.view = _SymbolView()
        #: Hover handle groups of the scene (`_handle_groups` is their list).
        self._hover = HoverGroups(self.view, HANDLE_HOVER_MARGIN)
        self.view.set_drawing_grid(self._grid_mm)
        self.view.selection_toggled.connect(self._toggle_selection)
        self.view.graphic_toggled.connect(self._toggle_graphic)
        self.view.region_selected.connect(self._select_region)
        self.view.clear_selection_requested.connect(self.clear_selection)
        self.view.pointer_changed.connect(self._update_readout)
        self.view.pointer_left.connect(self._on_pointer_left)
        self.view.camera_changed.connect(self._on_camera_changed)
        self.view.pin_context_requested.connect(self._pin_context_menu)
        self.view.place_requested.connect(self._place_requested)
        self.view.graphic_context_requested.connect(self._graphic_context_menu)
        self.view.property_context_requested.connect(self._property_context_menu)
        # The wire and the shape tools collect points through the shared click-tool
        # state machine (`canvas_clicktools`); this tab is its host (`tool_*`).
        self._collector = PointCollector(self, self)
        self._router = ClickToolRouter(self.view, self._collector, self.view.camera,
                                       on_arm=self.view.cancel_interaction)
        self.view.collector = self._collector
        self.view.clicktools = self._router
        #: The shared measuring tool (user, 2026-10-31), the same as the footprint
        #: preview's: pin connection points, body corners and edges, 10 units per mm.
        self._measure = MeasureTool(self.view, self._collector, units_per_mm=SCENE_UNITS_PER_MM,
                                    translate=self.tx, centre_tag=TAG_PIN_END,
                                    on_changed=self._measures_changed)
        self._measure.router = self._router
        self.view.measure = self._measure
        self.view.setToolTip(self.tx('Sinistro sullo spazio vuoto: sposta la vista. Rotella: zoom sul cursore. Adatta: mostra tutto.'))
        # Item 6 (2026-11-19): the footprint preview's grouping order, the
        # same in the three tabs -- view (zoom, fit, grid, measure), undo and
        # redo, the draft (Annulla, Applica, Recupera bozza), the tables, then
        # the tab's own commands. CONTRACT CHANGED: the pin-table toggle was
        # the first button and «Recupera bozza» sat among the checks.
        icon_button('zoom-in.svg', 'Zoom avanti', lambda: self.view.zoom(1.2))
        icon_button('zoom-out.svg', 'Zoom indietro', lambda: self.view.zoom(1 / 1.2))
        icon_button('view-fit.svg', 'Adatta', self.view.fit)
        self.grid_check = icon_button('symbol-grid.svg', 'Griglia 0.1 in (2.54 mm)')
        self.grid_check.defaultAction().setCheckable(True)
        self.grid_check.defaultAction().setChecked(True)
        self.grid_check.defaultAction().toggled.connect(self.view.set_grid_visible)
        self.measure_button = icon_button('measure-ruler.svg', MEASURE_TOOLTIP_SOURCE, self.toggle_measure)
        self.measure_button.defaultAction().setCheckable(True)
        # KiCad's measure shortcut, the same as the footprint preview's (review P3).
        self.measure_button.setProperty('shortcut_hint', TOOL_SHORTCUTS[MEASURE_KEY])
        measure_tip = f'{self.tx(MEASURE_TOOLTIP_SOURCE)} ({TOOL_SHORTCUTS[MEASURE_KEY]})'
        self.measure_button.defaultAction().setToolTip(measure_tip)
        self.measure_button.setToolTip(measure_tip)
        self.clear_measures_button = icon_button('delete.svg', CLEAR_MEASURES_SOURCE, self.clear_measures)
        self.clear_measures_button.defaultAction().setEnabled(False)
        separator()
        self.undo_button = icon_button('edit-undo.svg', 'Annulla modifica', self.undo)
        self.redo_button = icon_button('edit-redo.svg', 'Ripeti modifica', self.redo)
        self.undo_button.setProperty('shortcut_hint', 'Ctrl+Z')
        self.redo_button.setProperty('shortcut_hint', 'Ctrl+Shift+Z / Ctrl+Y')
        separator()
        self.cancel_button = icon_button('cancel.svg', 'Annulla', self._cancel_edits)
        self.apply_button = icon_button('confirm-use.svg', 'Applica', self.apply)
        # «Recupera bozza» beside Annulla/Applica, as in the footprint bar.
        self.recovery_button = icon_button('project-open.svg', 'Recupera bozza', self.recover_draft)
        self.recovery_button.defaultAction().setEnabled(False)
        # Click: recover. Arrow: the explicit discard, the only other way an
        # offered draft goes away (`discard_draft`).
        recovery_menu = QMenu(self.recovery_button)
        for text, callback in (('Recupera bozza', self.recover_draft), ('Scarta bozza', self.discard_draft)):
            action = recovery_menu.addAction(self.tx(text))
            action.setData(text)
            action.triggered.connect(lambda checked=False, run=callback: run())
        self.discard_draft_action = recovery_menu.actions()[1]
        self.discard_draft_action.setEnabled(False)
        self.recovery_button.setMenu(recovery_menu)
        self.recovery_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.recovery_button.setFixedSize(44, 32)
        separator()
        self.table_toggle = icon_button('pinout-table.svg', 'Mostra/nascondi tabella pin')
        self.table_toggle.defaultAction().setCheckable(True)
        self.table_toggle.defaultAction().toggled.connect(self._toggle_pin_table)
        # The one pin/pad table (item 19), the same command as the footprint
        # bar's: the owner opens it, with the footprint's pads.
        self.pin_pad_table_button = icon_button('pin-pad-table.svg', PIN_PAD_TABLE_TOOLTIP,
                                                lambda: self.pin_pad_table_requested.emit())
        separator()
        self.layout_reset_button = icon_button('tab-symbol.svg', 'Ripristina disposizione', self.reset_layout)
        # «Disponi per funzione» (arrange by function, KLC S4.2): an explicit
        # command beside the restore, never the default layout, so a project
        # opens as it was saved. Disabled with the reason as its tooltip for
        # a composed symbol or without pins (`_refresh_arrange_action`).
        self.arrange_button = icon_button('pin-type-apply.svg', ARRANGE_SOURCE, self.arrange_by_function)
        self.reset_button = icon_button('wf-regenerate.svg', 'Ripristina gli ultimi valori caricati.',
                                        lambda: self._populate(self._original))
        # The export command is hosted by the dedicated KiCad tab. This button
        # is NOT in the toolbar (no duplicate command, nothing in the overflow
        # menu) and stays hidden; its action carries the editor's validity
        # state for the KiCad tab. It is not an invisible toolbar action
        # because Qt reports an invisible action as disabled, and the validity
        # read False whatever the rows (review of 2026-10-10: six symbol tests).
        export_action = QAction(QIcon(str(Path(__file__).parent / 'assets' / 'install-project.svg')),
                                self.tx('Esporta simbolo KiCad…'), self)
        export_action.triggered.connect(lambda: self.export_requested.emit())
        self.export_button = QToolButton(self)
        self.export_button.setDefaultAction(export_action)
        self.export_button.hide()
        separator()
        self.selection_button = icon_button('tool-select.svg', 'Selezione multipla (Maiusc + trascina)')
        self.selection_button.defaultAction().setCheckable(True)
        self.selection_button.defaultAction().toggled.connect(lambda value: setattr(self.view, 'selection_mode', value))
        self.align_button = icon_button('symbol-align.svg', 'Allinea e distribuisci')
        align_menu = QMenu(self.align_button)
        for text, operation in [('Allinea X al pin attivo', 'align_x'), ('Allinea Y al pin attivo', 'align_y'),
                                ('Distribuisci orizzontalmente', 'distribute_x'), ('Distribuisci verticalmente', 'distribute_y')]:
            action = align_menu.addAction(self.tx(text))
            action.setData(text)
            action.triggered.connect(lambda checked=False, op=operation: self._transform_selected(op))
        self.align_button.defaultAction().setMenu(align_menu)
        self.align_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.theme_button = icon_button('tab-kicad.svg', 'Colori come KiCad (anteprima con il tema dello schema)')
        self.theme_button.defaultAction().setCheckable(True)
        self.theme_button.defaultAction().toggled.connect(self.set_kicad_colors)
        self.lock_button = icon_button('symbol-lock.svg', 'Blocca/sblocca rettangolo')
        self.lock_button.defaultAction().setCheckable(True)
        self.lock_button.defaultAction().toggled.connect(self._set_body_locked)
        self.review_button = icon_button('wf-review.svg', 'Controlla simbolo', self.show_review)
        self.pin_types_ai_button = icon_button('wf-relaunch-ai.svg', 'Suggerisci tipi pin con AI', self.pin_types_ai_requested.emit)
        # The only way out of «pin assenti dal footprint» (review pass 3, H1):
        # before it, rows of pads a regenerated footprint no longer has could
        # not be removed anywhere, «Applica» stayed disabled and the symbol
        # file kept the old pins for good.
        self.absent_pins_button = icon_button('cancel.svg', 'Rimuovi i pin assenti dal footprint',
                                              self.remove_absent_pins)
        self.absent_pins_button.defaultAction().setEnabled(False)
        self.properties_button = icon_button('sliders.svg', 'Posizione e orientamento del pin', self._edit_selected_pin)
        separator()
        # Palette of graphic elements (user, 2026-10-10): KiCad's own drawings
        # when KiCad is installed, standard shapes otherwise. One click on
        # «Inserisci», one click in the symbol.
        # The chosen element lives in a hidden combo (one source of truth for
        # tests and for placement); the user sees a strip of icons, each the
        # stylised drawing of its element, below the main toolbar.
        self.glyph_combo = QComboBox()
        self.glyph_combo.setToolTip(self.tx('Elemento grafico da inserire nel simbolo'))
        self.glyph_combo.setProperty('i18n_skip', True)
        self.glyph_combo.hide()
        self._fill_glyph_combo()
        self.glyph_insert_button = icon_button('tool-draw.svg', 'Inserisci elemento grafico', self._start_placing)
        # Functional symbol (user, 2026-11-05): a relay drawn as coil and
        # contacts from the pin functions the analysis DECLARED; enabled only
        # when the rows carry such functions (`set_functional_symbol`).
        self.functional_button = icon_button('symbol-relay.svg', 'Simbolo funzionale: bobina e contatti dalle funzioni dichiarate dei pin (spento: riquadro con i nomi)')
        self.functional_button.defaultAction().setCheckable(True)
        self.functional_button.defaultAction().setEnabled(False)
        self.functional_button.defaultAction().toggled.connect(self._functional_toggled)
        # Wires (user, 2026-10-10): polylines from a pin's inner end to an
        # element terminal, or between any grid points.
        self.wire_button = icon_button('wf-contact.svg', 'Filo: clic sui punti, doppio clic o tasto destro per chiudere, Esc per annullare', self.start_wire)
        self.wire_button.defaultAction().setCheckable(True)
        # Orthogonal wires like KiCad (user, 2026-10-10:
        # «deve essere un CAD un po' come KiCad» (it must be a CAD a bit
        # like KiCad)): each segment horizontal or vertical, Shift frees it.
        self.orthogonal_button = icon_button('symbol-align.svg', 'Fili ortogonali (Maiusc libera il segmento)')
        self.orthogonal_button.defaultAction().setCheckable(True)
        self.orthogonal_button.defaultAction().setChecked(True)
        self.orthogonal_button.defaultAction().toggled.connect(self.set_wire_orthogonal)
        # Drawing grid (user, 2026-10-12: precision): the step of the shape
        # tools and handles. Pins and glyph terminals stay on the 2.54 mm
        # pin grid whatever is chosen here, so connections remain valid.
        self.grid_combo = QComboBox()
        for step in DRAWING_GRIDS_MM:
            self.grid_combo.addItem(f'{step:g} mm', step)
        self.grid_combo.setCurrentIndex(self.grid_combo.findData(DEFAULT_DRAWING_GRID_MM))
        self.grid_combo.setToolTip(self.tx('Passo della griglia del disegno (i pin restano sulla griglia da 2.54 mm)'))
        self.grid_combo.currentIndexChanged.connect(lambda _i: self.set_drawing_grid(self.grid_combo.currentData()))
        toolbar.addWidget(self.grid_combo)
        self.snap_button = icon_button('symbol-grid.svg', 'Aggancio alla griglia del disegno')
        self.snap_button.defaultAction().setCheckable(True)
        self.snap_button.defaultAction().setChecked(True)
        self.snap_button.defaultAction().toggled.connect(self.set_snap)
        # Angle mode of lines and polygons (plan A6), cycled by Shift+Space while
        # a tool is armed; the combo follows the router both ways
        # (`tool_angle_mode_changed`). The wire keeps its own orthogonal button.
        self.angle_combo = QComboBox()
        self.angle_combo.setProperty('i18n_skip', True)
        for mode in ANGLE_MODES:
            self.angle_combo.addItem(self._angle_label(mode), mode)
        self.angle_combo.currentIndexChanged.connect(
            lambda _i: self.set_angle_mode(self.angle_combo.currentData()))
        toolbar.addWidget(self.angle_combo)
        # Object snap (plan B3): shape points catch pin ends, terminals, vertices,
        # midpoints, centres and intersections within a 10 px magnet.
        self.object_snap_button = icon_button('measure-ruler.svg', 'Aggancia agli oggetti')
        self.object_snap_button.setIcon(_object_snap_icon(20))
        self.object_snap_button.defaultAction().setIcon(_object_snap_icon(20))
        self.object_snap_button.defaultAction().setCheckable(True)
        self.object_snap_button.defaultAction().setChecked(True)
        self.object_snap_button.defaultAction().toggled.connect(self.set_object_snap)
        icon_button('info.svg', 'Trascina i pin sulla griglia. Tasto destro per ruotare. Maniglie per ridimensionare; Esc annulla.')
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        self.dimensions = QLabel()
        self.dimensions.setProperty('i18n_skip', True)
        toolbar.addWidget(self.dimensions)
        # Vertical palette on the left of the canvas, groups that open and
        # close independently (user, 2026-10-10).
        self.palette = PalettePanel(self.tx)
        self.palette.setToolTip(self.tx('Palette: clicca un elemento, poi clicca nel simbolo per inserirlo.'))
        self.palette.chosen.connect(self._palette_chosen)
        self.palette.tool_chosen.connect(self._tool_chosen)
        canvas_row = QHBoxLayout()
        canvas_row.setContentsMargins(0, 0, 0, 0)
        canvas_row.addWidget(self.view, 1)
        # Right column (user, 2026-10-10: on the right): the palette above, the
        # live «Proprietà» of the selection below (plan C3, shared widget).
        side = QWidget()
        side.setFixedWidth(PANEL_COLUMN_WIDTH)
        #: The right column (item 6: the same width as the footprint's and the STEP tab's panels).
        self.side_panel = side
        side_column = QVBoxLayout(side)
        side_column.setContentsMargins(0, 0, 0, 0)
        side_column.setSpacing(2)
        side_column.addWidget(self.palette, 1)
        # «Proprietà» as the footprint panel's group (item 6): a collapsible
        # group box whose title folds it, open here as it always was (the
        # symbol's panel has no other group to make room for).
        # `properties_title` names the group: its title is the old label.
        from .collapsible_group import CollapsibleGroupBox
        self.properties_title = CollapsibleGroupBox(self.tx('Proprietà'), expanded=True)
        self.properties_title.setProperty('i18n_skip', True)
        properties_column = QVBoxLayout(self.properties_title.body)
        properties_column.setContentsMargins(0, 4, 0, 0)
        side_column.addWidget(self.properties_title)
        self.properties_panel = PropertiesPanel(mixed_placeholder=self.tx(MIXED_PLACEHOLDER))
        self.properties_panel.set_empty(self.tx(EMPTY_TEXT))
        self.properties_panel.committed.connect(self._property_committed)
        # Two-step Escape (user decision 2026-11-16, R5-7, as the footprint
        # preview): the first restores a typed field, the second ends the
        # armed drawing tool exactly as Escape on the canvas.
        bind_panel_escape(self.properties_panel, self.view, self.view.tool_armed)
        properties_column.addWidget(self.properties_panel)
        # «Campi» (item 15, 2026-11-19): the user's own fields of the symbol,
        # under the properties; each action commits once (`set_symbol_fields`).
        self.fields_editor = SymbolFieldsEditor(self.tx)
        self.fields_editor.fields_edited.connect(self.set_symbol_fields)
        side_column.addWidget(self.fields_editor)
        #: What the panel shows: ('none',), ('element', index), ('elements', indices) or ('pins', numbers).
        self._properties_subject = ('none',)
        canvas_row.addWidget(side)
        preview_layout.addLayout(canvas_row, 1)
        # Every key of the view goes through the deferred checkpoint
        # (`_key_action`): an auto-repeated key defers the recovery-file
        # write to the end of the repeat, which the key filter reports.
        self._keys = KeyRepeatFilter(self.view)
        self.view.key_filter = self._keys
        self._checkpoint = DeferredCheckpoint(self._keys, self._checkpoint_draft)

        def rotate_selected(degrees):
            if self._selected_pin is None and self._selected_graphic is not None:
                self._edit_selected_graphics('rotate', degrees)
            else:
                self.rotate_pin(self._selected_pin, degrees)

        bindings = [('Ctrl+Z', self.undo), ('Ctrl+Shift+Z', self.redo), ('Ctrl+Y', self.redo)]
        bindings += [(key, lambda x=dx, y=dy: self._nudge_selected(x, y))
                     for key, dx, dy in [('Left', -1, 0), ('Right', 1, 0), ('Up', 0, 1), ('Down', 0, -1)]]
        bindings += [(key, lambda d=degrees: rotate_selected(d)) for key, degrees in [('R', -90), ('Shift+R', 90)]]
        # A hovered measure takes Delete first (it is an overlay, no draft edit).
        bindings.append(('Delete', lambda: self._measure.remove_hovered() or self._delete_selected_graphic()))
        # Clipboard of elements (user, 2026-10-12): copy, paste, duplicate.
        bindings += [('Ctrl+C', self.copy_selected), ('Ctrl+V', self.paste), ('Ctrl+D', self.duplicate_selected)]
        # Drawing tools as KiCad (plan A7): only the symbol's own tools (the
        # dimension and the text box are footprint-only), plus E = properties.
        from ..generators.symbol_glyphs import SHAPE_TOOLS
        bindings += [(TOOL_SHORTCUTS[key], lambda k=key: self.start_shape(k))
                     for key, _label, _kind, _count in SHAPE_TOOLS if key in TOOL_SHORTCUTS]
        bindings.append((PROPERTIES_SHORTCUT, self.edit_properties))
        # Ctrl+Shift+M toggles the ruler, as in the footprint preview (review P3).
        bindings.append((TOOL_SHORTCUTS[MEASURE_KEY], self.toggle_measure))
        bind_shortcuts(self.view, bindings, self._checkpoint.run, Qt.ShortcutContext.WidgetShortcut)
        # The drag state machine of the view, hosted by this tab
        # (`gesture_begin/step/end`), and the filters cancelling a drag on
        # Escape or Hide and reporting the end of a key repeat (rule 12: the
        # key filter first, the cancel filter second).
        self._gestures = GestureController(self.view, self, grab_mouse=True)
        self.view.controller = self._gestures
        # A lost release (focus out, window deactivated) also drops the band
        # and the pan, as in the footprint preview (review 2026-11-16, R5-1).
        install_canvas_filters(self.view, self._keys, CancelOnEscapeAndHide(
            self._gestures, band=self.view.band, camera=self.view.camera))
        splitter.addWidget(preview)
        splitter.setSizes([400, 800])
        splitter.setStretchFactor(1, 1)
        self.table_panel.hide()
        layout.addWidget(splitter, 1)
        # Elided, not clipped, when a long message leaves it less than its
        # text (`status_row.StatusRowLayout` gives the message the width first).
        self.readout = ElidedLabel()
        self.readout.setProperty('i18n_skip', True)
        # A mirrored label: the detached pin window repeats this line.
        self.status = _MirroredLabel()
        self.status.setWordWrap(True)
        # One status line under the canvas, the footprint preview's (item 6):
        # the message on the left, taking the free width, the pointer readout
        # on the right. CONTRACT CHANGED: the readout was a line of its own
        # ABOVE the status, on the left (the footprint had it on the right).
        # The message gets the width it needs on one line first, the readout
        # the rest (`StatusRowLayout`): in a plain QHBoxLayout the message
        # wrapped and unwrapped with the readout's width at every pointer
        # move or longer step hint, the canvas changed height and its
        # auto-fit moved the drawing under the pointer while drawing.
        status_row = StatusRowLayout(spacing=12)
        status_row.addWidget(self.status)
        status_row.addWidget(self.readout)
        #: The status row (item 6): `status` left, `readout` right.
        self.status_row = status_row
        layout.addLayout(status_row)
        self.set_data('', [])
        self.retranslate()

    def _toggle_pin_table(self, visible):
        """@brief «Mostra/nascondi tabella pin»: show or hide the pin panel where it lives.

        @param visible The new state of the toolbar toggle.
        @note While the panel is detached, «show» brings its window to the
            front and «hide» docks it back hidden: the toggle always says
            whether the table is on screen, docked or not.
        """
        self.view.cancel_interaction()
        if self._table_detached:
            if visible:
                self._raise_pin_table_window()
            else:
                self._dock_pin_table(visible=False)
            return
        if not visible:
            self._table_width = max(260, self.table_panel.width())
        self.table_panel.setVisible(visible)
        if visible:
            self._splitter.setSizes([self._table_width, max(260, self._splitter.width() - self._table_width)])

    def pin_table_detached(self):
        """@brief Whether the pin panel is in its own window.

        @return True while the panel lives in the detached window, False while it is in the tab.
        """
        return self._table_detached

    def toggle_pin_table_window(self):
        """@brief The panel's «Finestra separata» / «Riaggancia» button: detach it, or dock it back shown."""
        if self._table_detached:
            self._dock_pin_table(visible=True)
        else:
            self._detach_pin_table()

    def _set_table_toggle(self, checked):
        """Set the toolbar toggle without running `_toggle_pin_table` (the caller already did the move)."""
        action = self.table_toggle.defaultAction()
        blocked = action.blockSignals(True)
        try:
            action.setChecked(checked)
        finally:
            action.blockSignals(blocked)

    def _detach_pin_table(self):
        """@brief Move the pin panel into a non-modal window of its own and show it.

        @note The panel object moves as it is (filter, grid, selection, sort,
            CSV buttons): every signal it is wired to keeps working, so the
            drawing and the table stay linked while the window is open.
        """
        self.view.cancel_interaction()
        if self._table_detached:
            self._raise_pin_table_window()
            return
        if self._table_window is None:
            self._table_window = _PinTableWindow(self._pin_table_window_closed, self)
            self.status.text_set.connect(self._table_window.status.setText)
        self._table_window.status.setText(self.status.text())
        if self.table_panel.isVisible():
            self._table_width = max(260, self.table_panel.width())
        # The tab's column caps the panel at 1000 px; a window of its own may be wider.
        self.table_panel.setMaximumWidth(16777215)
        self._table_window.set_panel(self.table_panel)
        self.table_panel.show()
        self._table_detached = True
        self._table_window_hidden_with_tab = False
        self._set_table_toggle(True)
        self._retranslate_pin_table_window()
        if self._table_window_geometry is not None:
            self._table_window.restoreGeometry(self._table_window_geometry)
        else:
            self._place_new_pin_table_window()
        self._raise_pin_table_window()

    def _place_new_pin_table_window(self):
        """@brief First opening: wide enough for every column, never larger than the screen, centred on the main window.

        @note Bounded by the available area of the main window's screen
            (review of the detachable table, finding 4: on a scaled laptop
            the full column width opened partly off-screen).
        """
        window = self._table_window
        header = self.table.horizontalHeader()
        columns = sum(header.sectionSize(column) for column in range(self.table.columnCount()))
        width, height = max(640, columns + 60), max(420, self.height() // 2)
        host = self.window()
        screen = host.screen() if host is not None else None
        if screen is None:
            window.resize(width, height)
            return
        area = screen.availableGeometry()
        # A margin for the frame and title bar the window manager adds.
        width = min(width, max(320, area.width() - 40))
        height = min(height, max(240, area.height() - 80))
        window.resize(width, height)
        centre = host.frameGeometry().center()
        left = min(max(area.left(), centre.x() - width // 2), area.right() - width)
        top = min(max(area.top(), centre.y() - height // 2), area.bottom() - height)
        window.move(max(area.left(), left), max(area.top(), top))

    def _raise_pin_table_window(self):
        """Show the detached window in front of the others, restored if it was minimised."""
        if self._table_window is None:
            return
        state = self._table_window.windowState()
        if state & Qt.WindowState.WindowMinimized:
            self._table_window.setWindowState(state & ~Qt.WindowState.WindowMinimized)
        self._table_window.show()
        self._table_window.raise_()
        self._table_window.activateWindow()

    def hideEvent(self, event):
        """@brief Qt override: the detached pin window leaves with the tab (another main tab, project closed).

        @param event The hide event.
        @note A child `Qt.Window` is not hidden with its parent widget
            (review of the detachable table, finding 2): without this the
            symbol's pin table floated over the Footprint or 3D tab, or over
            the start page with an empty table.
        """
        super().hideEvent(event)
        window = self._table_window
        if self._table_detached and window is not None and window.isVisible():
            self._table_window_hidden_with_tab = True
            window.hide()

    def showEvent(self, event):
        """@brief Qt override: the detached pin window comes back with the tab.

        @param event The show event.
        """
        super().showEvent(event)
        if self._table_detached and self._table_window_hidden_with_tab and self._table_window is not None:
            self._table_window_hidden_with_tab = False
            self._table_window.show()

    def _dock_pin_table(self, visible):
        """@brief Put the detached pin panel back into the tab, shown or hidden.

        @param visible True to show it in the tab («Riaggancia»), False to
            keep it hidden (the window closed, or the toolbar toggle off).
        """
        if not self._table_detached:
            return
        self._table_detached = False
        self._table_window_hidden_with_tab = False
        window = self._table_window
        if window is not None:
            self._table_window_geometry = window.saveGeometry()
        self.table_panel.setMaximumWidth(1000)
        self._splitter.insertWidget(0, self.table_panel)
        self.table_panel.setVisible(visible)
        if visible:
            self._splitter.setSizes([self._table_width, max(260, self._splitter.width() - self._table_width)])
        self._set_table_toggle(visible)
        if window is not None and window.isVisible():
            window.hide()
        self._retranslate_pin_table_window()

    def _pin_table_window_closed(self):
        """The detached window is closing (its X, Alt+F4): the panel goes back to the tab, hidden."""
        self._dock_pin_table(visible=False)

    def _retranslate_pin_table_window(self):
        """Texts of the detach button and of the detached window in the current language and state."""
        if self._table_detached:
            text, tip = PIN_TABLE_DOCK_SOURCE, PIN_TABLE_DOCK_TIP_SOURCE
        else:
            text, tip = PIN_TABLE_DETACH_SOURCE, PIN_TABLE_DETACH_TIP_SOURCE
        self.table_detach_button.setText(self.tx(text))
        self.table_detach_button.setToolTip(self.tx(tip))
        self.table_detach_button.setAccessibleName(self.tx(text))
        if self._table_window is not None:
            title = self.tx(PIN_TABLE_WINDOW_TITLE_SOURCE)
            self._table_window.setWindowTitle(f'{title} · {self._name}' if self._name else title)

    def set_data(self, name, pinout, footprint='', pad_ids=None, force=False):
        """@brief Load a changed project baseline without ever losing an unapplied draft.

        @param name Component name; a different name is another project. The
            same name is NOT enough to be the same project: the identity is
            the recovery file given by the next `set_recovery_path`.
        @param pinout Pinout rows (`pin`, `name`, metadata). Pin numbers are
            stripped of surrounding blanks here, once: «1 » and «1» are one pin.
        @param footprint Footprint identifier «Library:Name».
        @param pad_ids Actual footprint pad numbers (stripped too), or None.
        @param force Reload even when the inputs did not change.
        @note A pending draft of the same project is rebased onto the new
            baseline when the pin identities are unchanged (each edited field
            keeps the draft value, the others take the new values) unless the
            new data changed one of the same fields differently. With
            different pins, such a conflict, or a merge whose layout does not
            validate while the draft's did, it is kept recoverable instead:
            «Recupera bozza» brings back the edits of the pins that still exist.
            The status tells the user which case happened. Nothing is written
            here: the owner calls `set_recovery_path` right after, which
            confirms the project and makes the outcome durable (rebased: the
            recovery file bound to the new baseline; kept: a superseded
            snapshot, `superseded_draft_paths`), or drops the carried draft
            when the path is another project's.
        @note The pin filter text and the view sort belong to a project
            (review 2026-11-21, C3-L3): another project clears them
            (`_reset_pin_view`). The identity is the recovery file whenever
            there is one (R3-L6): with the same name, or with another name
            after a view set on a project with a recovery file, they stay
            until `set_recovery_path` tells whether it is the same project
            (a rename keeps them) or another one (cleared there, also when
            that call binds no file). Without any recovery file the name
            decides here: another name clears them at once.
        """
        # Steps of an auto-repeated key still unwritten belong to the current project.
        self._checkpoint.flush()
        key = deepcopy((name, pinout, footprint, list(pad_ids) if pad_ids is not None else None))
        if not force and key == self._source_key:
            return
        # A new baseline is being loaded: `source_revision` tells the owner
        # that whatever it derived from `rows()` is to be recomputed.
        self._source_revision = getattr(self, '_source_revision', 0) + 1
        self.view.cancel_interaction()
        # INVARIANT (review 2026-10-27, D1; plan docs/canvas-clicktools-plan.md
        # C13): an armed click tool and its collected points belong to the
        # draft they were started on. A wire anchored to a pin of the OLD
        # project must never be committed into the NEW draft, so the tool is
        # abandoned here, as the footprint preview abandons its draw tool on a
        # project switch (`_cancel_footprint_drawing`).
        self._router.disarm()
        # Measures are NOT cleared here: a reload of the same geometry keeps
        # them and a changed geometry drops them through `_sync_measures`; the
        # project switch clears them (`MainWindow._apply_project_state`), as
        # the footprint preview does (plan docs/canvas-measure-plan.md D-M4).
        pending = self._pending_draft()
        carry = self._carry
        if pending is None and carry is not None and carry['kept']:
            # A kept draft not yet confirmed by `set_recovery_path` has no
            # file yet: it is still the pending draft of its project.
            pending = (carry['old_baseline'], carry['draft'])
        self._carry = None
        self._recovery_path = None
        self._recoverable = None
        self._recoverable_snapshot = None
        self._stale_recoverable = None
        self._recoverable_from_main = False
        self.recovery_button.defaultAction().setEnabled(False)
        self._update_discard_action()
        self._source_key = key
        self._error = ''
        # The previous layout belongs to this project only when it is the
        # same project. The name is only a NECESSARY condition: two projects
        # in different library roots share it. The identity is the recovery
        # file confirmed by the next `set_recovery_path`, so whatever is done
        # here on the strength of the name (frozen wires, carried draft) is
        # tentative and undone there when the path names another project.
        # Without any recovery file (no project folder yet) the name is all
        # the identity there is.
        same_project = bool(self._baseline) and str(name) == self._name
        self._unconfirmed_plain = None
        if not same_project:
            # Another component: whatever the editor held belongs elsewhere.
            if self._draft_owner is not None:
                # The view's owner with its id as last known (`_claim_project_id`
                # may have written it after the binding).
                self._pin_view_owner = (self._draft_owner, self._draft_owner_id)
            self._draft_owner = None
            self._renumbered_binding = None
            if self._pin_view_owner is not None and str(name):
                # The pin filter and the view sort were set on a project with
                # a recovery file, and a named component has one too: the
                # next `set_recovery_path` tells whether this is the same
                # project under a new name (a rename keeps the view) or
                # another one (R3-L6 of 2026-11-21).
                self._pin_view_pending = True
            else:
                # No recovery file to decide by: the name is all the
                # identity there is (C3-L3, 2026-11-21).
                self._reset_pin_view()
        self._name, self._footprint = str(name), str(footprint)
        self.footprint_label.setText(f"{self.tx('Footprint associato')}: {footprint}" if footprint else '')
        source = [deepcopy(row) for row in pinout if isinstance(row, dict)]
        # One normalisation of the identities at the entry point: every
        # later comparison (pads, duplicates, selection) uses the stripped text.
        for row in source:
            row['pin'] = str(row.get('pin', '')).strip()
        source_ids = [row['pin'] for row in source]
        if len(source_ids) != len(set(source_ids)):
            self._error = self.tx('Il pinout contiene numeri duplicati: verifica la corrispondenza.')
        if pad_ids is not None:
            ids = list(dict.fromkeys(str(value).strip() for value in pad_ids if str(value).strip()))
            by_id = {str(row.get('pin', '')): row for row in source}
            extra = [row for row in source if str(row.get('pin', '')) not in ids]
            source = [by_id.get(value, {'pin': value, 'name': ''}) for value in ids] + extra
            if extra:
                self._error = self.tx('Il pinout contiene pin assenti dal footprint: verifica la corrispondenza.')
        source.sort(key=pin_sort_key)
        for index, row in enumerate(source):
            row.setdefault('electrical_type', 'passive')
            if row['electrical_type'] not in ELECTRICAL_TYPES:
                row['electrical_type'] = 'passive'
                row['electrical_type_reviewed'] = False
                row.pop('electrical_type_evidence', None)
            # The editor's two-column rule, shared with the symbol generator
            # (`two_column_side`, review of H2, finding 8).
            row.setdefault('symbol_side', two_column_side(index, len(source)))
        # A stored graphic style KiCad does not have is put back to the plain
        # line in the rows the EDITOR works on, here, so that every step
        # below lays out a valid symbol. The applied baseline keeps the
        # value as it is stored (`_with_stored_styles`, where the baseline
        # is copied): the repair is then an unapplied edit like any other,
        # «Applica» is enabled and writing it removes the value for good.
        # Repaired before the baseline instead, the draft looked clean while
        # the project file still held the bad value, and the notice came
        # back at every opening with nothing to press (review 2026-11-19).
        stored_styles = self._repair_stored_styles(source)
        repaired = list(stored_styles)
        if repaired and (not same_project or repaired != self._style_repairs):
            self.log_message.emit(self._style_repair_notice(repaired))
        self._style_repairs = repaired
        # Legacy records (no `id`) get their stable id HERE, before the
        # baseline is copied, and the same id at every load
        # (`_assign_legacy_ids`), so an upstream change is not a graphics
        # conflict merely because random ids were drawn again: baseline and draft must agree on the ids, or an
        # untouched project would load dirty (Apply enabled, Export disabled)
        # and Cancel would regenerate the ids.
        self._assign_legacy_ids(source)
        graphics = self._graphics(source)
        plain = deepcopy(source) if same_project and graphics else None
        # Wires anchored to a pin the new pinout no longer has keep its last
        # position as a fixed point. Only the layout of the SAME project can
        # tell where that pin was; at the first load, or coming from another
        # project, nothing is frozen and the anchor falls back to its stored
        # x/y, refreshed at every commit (`refresh_wire_anchors`). The layout
        # is the APPLIED baseline's: the incoming rows derive from it, while
        # an unapplied draft may have moved the pin elsewhere.
        if same_project and graphics:
            from ..generators.symbol_glyphs import freeze_pin_anchors
            previous_ends = self._pin_ends_of(self._baseline)
            new_numbers = {str(row.get('pin', '')) for row in source}
            dropped = [number for number in previous_ends if number not in new_numbers]
            if dropped:
                for number in dropped:
                    freeze_pin_anchors(graphics, number, previous_ends)
                source = self._with_graphics(source, graphics)
        # Wires drawn before anchors existed: a free point that coincides
        # with a pin end or a terminal end was snapped there on purpose and
        # becomes anchored now, still before the baseline (not «modified»).
        if graphics:
            from ..generators.symbol_glyphs import adopt_coincident_anchors
            if adopt_coincident_anchors(graphics, self._pin_ends_of(source)):
                source = self._with_graphics(source, graphics)
            if plain is not None:
                # The same load without the tentative freeze, kept until
                # `set_recovery_path` confirms or refutes the project.
                plain_graphics = self._graphics(plain)
                if adopt_coincident_anchors(plain_graphics, self._pin_ends_of(plain)):
                    plain = self._with_graphics(plain, plain_graphics)
                self._unconfirmed_plain = plain if plain != source else None
        # Texts drawn before the bottom-left anchor (2026-10-14) take it now,
        # last, still before the baseline (not «modified»), where the editor
        # drew them; texts carry no terminal, so the wire steps above are
        # unaffected. The unmigrated rows are kept: a recovery file written
        # before the migration is bound to them (`_refresh_offer`).
        unmigrated = self._with_stored_styles(deepcopy(source), stored_styles)
        self._premigration_baseline = unmigrated if self._migrate_text_anchors(source) else None
        if self._unconfirmed_plain is not None:
            self._migrate_text_anchors(self._unconfirmed_plain)
        self._history = []
        self._history_index = -1
        self._selected_pin = None
        self._selected_pins = set()
        if not same_project:
            # Another component: its per-pin notes are logged afresh. A reload
            # of the SAME project keeps the notes the log already holds:
            # opening a project loads its rows twice, which logged every note
            # twice (2026-11-16); a note that really changes is new anyway
            # (`_normalization_notes` logs the notes that were not there).
            self.__dict__.pop('_logged_pin_notes', None)
            # The element selection is made of indices into the previous
            # project's `symbol_graphics`: kept, it would select (and let
            # Delete remove) whatever element of the new project has the
            # same index, without any click (audit L3, 2026-10-15).
            self._selected_graphic = None
            self._selected_graphics = set()
        # One graphics list for every row (review 2026-10-29, C1): the
        # baseline and the draft copied from it then copy in O(pins + elements).
        self._share_graphics(source)
        # The baseline is what is STORED: the rows of the editor with the
        # unknown graphic styles back in place, so the repaired draft below
        # differs from it and can be applied. Without a repair the two are
        # equal, as before. «Ripristina gli ultimi valori caricati» (restore
        # the last loaded values) goes back to the repaired rows.
        self._stored_styles = stored_styles
        self._baseline = self._with_stored_styles(deepcopy(source), stored_styles)
        self._original = deepcopy(source)
        self.title.setText(f"{self.tx('Simbolo')} · {self._name}" if name else self.tx('Simbolo'))
        # The detached pin window names the project too (another project, another title).
        self._retranslate_pin_table_window()
        if pending is None:
            self._populate(source)
            return
        old_baseline, draft = pending
        if not same_project:
            # Another component: its draft stays in its own recovery file,
            # still bound to its own (unchanged) baseline.
            self._populate(source)
            return
        # The draft was made on the REPAIRED rows (`_loaded_rows`) and the new
        # data is repaired too (`_repair_stored_styles` above): compared with
        # the stored baseline, the repair would read as the same field changed
        # on both sides and turn a style the user chose into a conflict.
        # `old_baseline` itself stays the stored rows: the carried draft is
        # bound to them (`set_recovery_path`).
        repaired_old = copy_rows(old_baseline)
        self._repair_stored_styles(repaired_old)
        rebased, conflicts = self._rebase_rows(repaired_old, draft, source)
        same_pins = [str(r.get('pin', '')) for r in draft] == [str(r.get('pin', '')) for r in source]
        # Each side may be valid alone and the merge not (two pins moved onto
        # one point, one by the draft and one by the new data): that is a
        # conflict too. A draft that was already invalid on its own (the user
        # is mid-edit) is carried as it is: the merge did not break it.
        broken = (same_pins and not conflicts and self._layout_fails(rebased)
                  and not self._layout_fails(draft))
        kept = not same_pins or conflicts or broken
        self._carry = {'old_baseline': old_baseline, 'draft': draft, 'kept': kept}
        if not kept:
            self._populate(rebased)
            if self._symbol is not None and not self._error:
                self.set_status(self.tx('Pinout aggiornato: le modifiche non applicate sono state riportate sui nuovi dati.'))
            return
        # The new data is shown as it is and the draft (its edits winning,
        # on the pins that still exist) waits for «Recupera bozza».
        self._populate(source)
        if rebased != source:
            self._stale_recoverable = rebased
            self._recoverable = deepcopy(rebased)
            self.recovery_button.defaultAction().setEnabled(True)
            self._update_discard_action()
        if broken:
            self.set_status(self.tx('Pinout aggiornato: la bozza non applicata, riportata sui nuovi dati, darebbe '
                                    'una disposizione non valida ed è conservata, usa Recupera bozza per riprenderla.'))
        elif same_pins:
            self.set_status(self.tx('Pinout aggiornato: la bozza non applicata modifica gli stessi dati ed è '
                                    'conservata, usa Recupera bozza per riprenderla.'))
        else:
            self.set_status(self.tx('Pinout aggiornato con pin diversi: la bozza non applicata è conservata, '
                                    'usa Recupera bozza per riprendere le modifiche dei pin rimasti.'))

    @staticmethod
    def _repair_stored_styles(rows):
        """Put an unknown stored pin graphic style back to the plain line, in place; return {pin: stored value}.

        Only the editor's intake does this (`set_data`, `recover_draft`):
        rows read from a project file or a recovery file may carry a value
        KiCad does not have (a hand-edited file, a file of another version),
        and left there it makes the whole symbol invalid with no way to
        repair it inside the program, since every pin edit needs a valid
        symbol. The generator stays strict (`normalize_pins` refuses the
        value). A key holding None is the default already and is left alone.
        The returned mapping (in row order) holds what each repaired pin
        had, so `set_data` can keep it in the applied baseline
        (`_with_stored_styles`): the repair is a pending edit, not a silent
        rewrite. The caller tells the user (`_style_repair_notice`).
        """
        repaired = {}
        for row in rows:
            style = row.get(PIN_GRAPHIC_STYLE_KEY)
            if style is None or (isinstance(style, str) and style in PIN_GRAPHIC_STYLES):
                continue
            # No key is the plain line, as `edit_pin` stores the default.
            repaired[str(row.get('pin', ''))] = row.pop(PIN_GRAPHIC_STYLE_KEY)
        return repaired

    @staticmethod
    def _with_stored_styles(rows, stored):
        """Put back, in place, the unknown graphic styles `_repair_stored_styles` took out of `rows`; return `rows`.

        `stored` is that function's {pin: value}. The result is the rows as
        the project stores them, which is what the applied baseline must
        be: «Applica» (apply) compares the draft with it, and a recovery
        file is bound to it.
        """
        for row in rows if stored else ():
            number = str(row.get('pin', ''))
            if number in stored:
                row[PIN_GRAPHIC_STYLE_KEY] = deepcopy(stored[number])
        return rows

    def _loaded_rows(self):
        """The applied baseline as the editor shows it: a copy with the unknown stored graphic styles repaired.

        What «Annulla» (cancel) goes back to. Equal to the baseline unless
        it holds a graphic style KiCad does not have, in which case the
        repair stays pending (`set_data`): going back to the bad value
        would leave an invalid symbol that no pin edit could repair.
        """
        rows = copy_rows(self._baseline)
        self._repair_stored_styles(rows)
        return rows

    def _style_repair_notice(self, pins):
        """The status and log line naming the pins whose unknown stored graphic style became the plain line."""
        return self.tx('Stile grafico sconosciuto nei dati salvati, riportato a «Linea» per i pin: {pins}. '
                       'Premi «Applica» per salvare la correzione.').format(pins=', '.join(pins))

    def error_text(self, exc):
        """@brief The message of a validation error in the interface language.

        @param exc Any exception; a `SymbolError` of the generators is
            translated through the catalogue, anything else shows `str(exc)`.
        @return Text for the status line or a dialog.
        """
        localized = getattr(exc, 'localized', None)
        if callable(localized):
            try:
                return str(localized(self.tx))
            except Exception:  # noqa: BLE001 - never hide the error behind a translation fault
                pass
        return str(exc)

    def _pending_draft(self):
        """(applied baseline, draft rows) when the editor holds unapplied edits of the USER, else None.

        A draft whose only difference from the baseline is the pending repair
        of an unknown stored graphic style (`set_data`, `_loaded_rows`) is no
        edit of the user's: a reload of the same rows (a project is loaded
        twice on opening) repairs them again by itself, so it is neither
        rebased nor kept for «Recupera bozza» (recover the draft), and the
        reload does not report a carried draft that nobody made.
        """
        if getattr(self, '_draft', None) is None or self.table.rowCount() != len(self._draft):
            return None
        draft = self.draft_rows()
        if draft == self._baseline or (self._stored_styles and draft == self._loaded_rows()):
            return None
        return deepcopy(self._baseline), draft

    @staticmethod
    def superseded_draft_path(path, stamp):
        """@brief The file of one superseded draft, beside the recovery file.

        @param path The recovery file (`set_recovery_path`).
        @param stamp Creation stamp, nanoseconds since the epoch, written with
            20 digits so that the names sort by age.
        @return `<stem>.superseded-<stamp><suffix>` in the same folder.
        """
        path = Path(path)
        return path.with_name(f'{path.stem}.superseded-{int(stamp):020d}{path.suffix}')

    @staticmethod
    def superseded_draft_paths(path):
        """@brief The superseded drafts kept beside a recovery file, newest first.

        @param path The recovery file (`set_recovery_path`).
        @return Existing snapshot files; [] when the folder cannot be read.
        @note Each file is a normal recovery file bound to the baseline the
            draft was made on (`symbol_draft.load_draft` reads it with that
            baseline) and also carries those baseline rows (`old_baseline`),
            so the draft can be carried onto any later baseline.
        """
        path = Path(path)
        prefix = f'{path.stem}.superseded-'
        try:
            found = [p for p in path.parent.iterdir()
                     if p.name.startswith(prefix) and p.name.endswith(path.suffix) and p.is_file()]
        except OSError:
            return []
        return sorted(found, key=lambda p: p.name, reverse=True)

    @staticmethod
    def _read_snapshot(file):
        """(old baseline rows, draft rows) of a superseded snapshot, None when unusable."""
        from ..services.symbol_draft import fingerprint
        try:
            if file.stat().st_size > _SNAPSHOT_MAX_BYTES:
                return None
            data = json.loads(file.read_text(encoding='utf-8'))
            old, rows = data.get('old_baseline'), data.get('rows')
            if data.get('version') != 1:
                return None
            for value in (old, rows):
                if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
                    return None
            if data.get('baseline') != fingerprint(old):
                return None
            if [str(r.get('pin')) for r in rows] != [str(r.get('pin')) for r in old]:
                return None
            return old, rows
        except (OSError, ValueError, AttributeError, TypeError):
            return None

    def _write_snapshot(self, path, old_baseline, draft, pads=None):
        """Persist a superseded draft beside `path`; return its file, or None when not written.

        `pads` are the footprint pads `old_baseline` and `draft` are numbered
        for, written with them when known (`_offerable_snapshot` renumbers a
        snapshot made for other pads before carrying it by number).
        An identical snapshot already on disk is reused instead of written
        again; a different one is never overwritten (one file per stamp).
        Beyond MAX_SUPERSEDED_DRAFTS the oldest files are removed, only after
        the new one is in place. The project folder is never created: when it
        no longer exists nothing is written and None is returned (audit L3,
        2026-10-15).
        """
        from ..fsutil import replace_file
        from ..services.symbol_draft import fingerprint
        old_baseline, draft = json.loads(json.dumps([old_baseline, draft], ensure_ascii=False))
        for existing in self.superseded_draft_paths(path):
            if self._read_snapshot(existing) == (old_baseline, draft):
                return existing
        data = {'version': 1, 'baseline': fingerprint(old_baseline), 'rows': draft, 'old_baseline': old_baseline}
        if pads is not None:
            from ..services.symbol_draft import pads_json
            data['pads'] = pads_json(pads)
        text = json.dumps(data, ensure_ascii=False)
        if not path.parent.is_dir():
            # The project folder is gone (renamed or deleted): it is never
            # recreated for a draft (audit L3, 2026-10-15), as with
            # `symbol_draft.save_draft` and the footprint drafts.
            self._draft_folder_missing(path.parent)
            return None
        try:
            stamp = time.time_ns()
            while self.superseded_draft_path(path, stamp).exists():
                stamp += 1
            target = self.superseded_draft_path(path, stamp)
            fd, temp = tempfile.mkstemp(prefix='.symbol-recovery-', suffix='.tmp', dir=path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                replace_file(temp, target)
            finally:
                Path(temp).unlink(missing_ok=True)
        except OSError:
            self.set_status(self.tx('Bozza non salvata: verifica lo spazio e i permessi della cartella.'))
            return None
        self._draft_folder_written()
        for stale in self.superseded_draft_paths(path)[MAX_SUPERSEDED_DRAFTS:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        if path == self._recovery_path:
            self._claim_project_id()
        return target

    def _offerable_snapshot(self, path, current=None):
        """(rows, file) of the newest snapshot that still changes something, else (None, None).

        A snapshot is offered when, carried onto the applied baseline, it
        differs from it and from `current` (the editor's draft: recovering
        what is already shown would change nothing).
        """
        for file in self.superseded_draft_paths(path):
            data = self._read_snapshot(file)
            if data is None:
                continue
            # A snapshot written before the bottom-left text anchor: both
            # sides migrated alike, so only real edits differ.
            for side in data:
                self._migrate_text_anchors(side)
            from ..services.symbol_draft import draft_pads
            forward = self._pad_renames_between(draft_pads(file), self._draft_pads)
            if forward is not None:
                # Made for pads renumbered since (open case of M7): renamed
                # before the rebase BY NUMBER, so each edit stays on its pad.
                renamed = (renumbered_symbol_rows(data[0], forward), renumbered_symbol_rows(data[1], forward))
                if None in renamed:
                    # Two of its rows would meet on one number: never carried
                    # onto the wrong pins; the file stays for an older offer.
                    continue
                data = renamed
            rows = self._rebase_rows(data[0], data[1], self._baseline)[0]
            if rows != self._baseline and rows != current:
                return rows, file
        return None, None

    @staticmethod
    def project_id_path(path):
        """@brief The file holding the project id, beside the recovery file.

        @param path The recovery file (`set_recovery_path`).
        @return `<stem>.project-id` in the same folder.
        @note The id is a random token written once, together with the
            first draft or superseded snapshot the editor writes in the
            folder (`_claim_project_id`): binding alone writes nothing, so it
            neither creates a folder nor touches the modification time of a
            project the user only opened. It is only needed to recognise a
            moved draft, and travels with the folder, so a project moved or
            renamed as a whole is still recognised (`_same_project`); two
            projects created separately never share it.
        """
        path = Path(path)
        return path.with_name(f'{path.stem}.project-id')

    @classmethod
    def _read_project_id(cls, path):
        """The project id stored beside `path`, or None when absent or unreadable."""
        try:
            file = cls.project_id_path(path)
            if not file.is_file() or file.stat().st_size > 256:
                return None
            text = file.read_text(encoding='utf-8').strip()
            return text if 16 <= len(text) <= 128 and text.isalnum() else None
        except (OSError, ValueError):
            return None

    @classmethod
    def _ensure_project_id(cls, path):
        """The project id beside `path`, written first when missing; None when it cannot be written.

        Called only after the editor wrote a draft or snapshot in the
        folder; the folder is never created here.
        """
        found = cls._read_project_id(path)
        if found is not None:
            return found
        import uuid
        token = uuid.uuid4().hex
        try:
            file = cls.project_id_path(path)
            if not file.parent.is_dir():
                return None
            # Exclusive create: two editors binding the same new folder keep one id.
            with open(file, 'x', encoding='utf-8') as stream:
                stream.write(token)
        except FileExistsError:
            return cls._read_project_id(path)
        except OSError:
            return None
        return token

    def _claim_project_id(self):
        """Write the bound project's id once the editor has written a file in its folder."""
        if (self._draft_owner_id is None and self._draft_owner is not None
                and self._draft_owner == self._recovery_path):
            self._draft_owner_id = self._ensure_project_id(self._draft_owner)

    def _same_project(self, path):
        """True when the recovery file `path` belongs to the project the editor content belongs to.

        Same recovery file: the same project. Otherwise the same project id
        (`project_id_path`) is the same project only when the previous
        location no longer holds that id: the folder was MOVED. When both
        locations hold it, the folder was copied and the two are different
        projects from now on, as two homonymous projects in different
        library roots (each has its own random id) always are.
        """
        owner = self._draft_owner
        if owner is None:
            return True
        return self._same_owner(path, owner, self._draft_owner_id)

    @classmethod
    def _same_owner(cls, path, owner, owner_id):
        """True when the recovery file `path` is the project of `owner` (its recovery file, bound with `owner_id`).

        The rule of `_same_project` for any recorded owner: the same file,
        or the same project id when the old location no longer holds it
        (the folder moved; both holding it is a copy, another project).
        """
        if path == owner:
            return True
        if owner_id is None or cls._read_project_id(path) != owner_id:
            return False
        return cls._read_project_id(owner) != owner_id

    def _relog_pin_notes(self):
        """Send to the log the per-pin notes of the current draft that it does not hold yet.

        Used when `set_recovery_path` finds that the project only shares the
        component name: `set_data` drew it with the other project's memo.
        A draft whose pins cannot be read logs nothing (its redraw shows the error).
        """
        try:
            rows = self.draft_rows()
            pins, body = symbol_inputs(rows)
            # The notes are read from laid-out pins, as the redraw does.
            if pins:
                layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
                self._normalization_notes(pins)
        except ValueError:
            return

    def _normalization_notes(self, pins):
        """@brief Notes of the silent pin normalisations, in the interface language.

        @param pins SymbolPin list that already passed `layout_symbol`.
        @return The translated status lines without duplicates: the per-pin
            space rewrites (a pin name whose spaces KiCad turns into «_»)
            folded into ONE summary line (`summarize_pin_notes`), every
            other note as it is; [] when nothing was rewritten.
        @note `layout_symbol` normalises the pins but discards the notes;
            asking `normalize_pins` again with a list is the only way to read
            them, and on pins that already validated it cannot raise.
        @note The per-pin lines go to the log through `log_message` when
            they APPEAR: a note is logged when it was not among the notes of
            the previous call (this runs at every redraw, a drag included,
            and at every load). The same rows loaded twice log nothing the
            second time; a rename logs its new note, and a name changed back
            logs its note again, since that is a change too (2026-11-16: the
            memo used to be cleared at every load, and opening a project
            loads the rows twice). A project switch starts afresh
            (`set_data`). The user asked for one line on the status, the
            detail in the registro (2026-11-13).
        """
        if not pins:
            return []
        notes = []
        normalize_pins(pins, notes)
        visible, detail = summarize_pin_notes(notes)
        lines = []
        for note in visible:
            text = note.localized(self.tx)
            if text not in lines:
                lines.append(text)
        previous = self.__dict__.get('_logged_pin_notes', set())
        current = []
        for note in detail:
            text = note.localized(self.tx)
            if text not in current:
                current.append(text)
        # Only what appeared since the previous call reaches the log.
        for text in current:
            if text not in previous:
                self.log_message.emit(text)
        self._logged_pin_notes = set(current)
        return lines

    def set_primary_pin_names(self, enabled: bool) -> None:
        """@brief Apply the «Solo nome principale» preference (only the primary name) and redraw.

        @param enabled True: the symbol pin is named by the text before «(»
            and the listed functions become KiCad alternates; False: the
            full pinout text is the pin name (`symbol_inputs`).
        @note The choice is process-wide (`set_primary_pin_names` of the
            generator), so the export, the component check and this canvas
            agree. A change bumps `source_revision`, so a text rendered from
            the applied rows under the other choice is not reused, and
            redraws the canvas (the names and the body width change); the
            draft rows themselves are untouched.
        """
        enabled = bool(enabled)
        if enabled == primary_pin_names_enabled():
            return
        set_primary_pin_names(enabled)
        self._source_revision = getattr(self, '_source_revision', 0) + 1
        self._changed()

    @staticmethod
    def primary_pin_names() -> bool:
        """@brief The current «Solo nome principale» choice (see `set_primary_pin_names`).

        @return True when symbol pins take the primary name plus alternates.
        """
        return primary_pin_names_enabled()

    @staticmethod
    def _layout_fails(rows):
        """True when `rows` carry pins whose symbol layout does not validate."""
        try:
            pins, body = symbol_inputs(rows)
            if pins:
                layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
        except ValueError:
            return True
        return False

    def _migrate_text_anchors(self, rows):
        """Give every legacy user text of `rows` its bottom-left anchor; return how many records changed.

        Every row carries the same list (often one shared object,
        `_share_graphics`; the migration is idempotent) and every copy is
        migrated with the same measure, so the rows keep agreeing. A
        malformed record is left as it is (the layout reports it).
        """
        from ..generators.symbol_glyphs import migrate_text_anchor
        changed = 0
        for row in rows:
            records = row.get('symbol_graphics') if isinstance(row, dict) else None
            if not isinstance(records, list):
                continue
            for record in records:
                try:
                    changed += bool(migrate_text_anchor(record, self.text_metrics))
                except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                    continue
        return changed

    @staticmethod
    def _assign_legacy_ids(rows):
        """Give every graphics record without an id one derived from its position and content.

        Legacy projects (saved before records had ids) otherwise draw new
        random ids at every load, and a draft made on one load would differ
        from the next load in `symbol_graphics` even when nothing changed.
        Every row carries the same list, so every row gets the same ids.
        """
        for row in rows:
            records = row.get('symbol_graphics') if isinstance(row, dict) else None
            if not isinstance(records, list):
                continue
            for index, record in enumerate(records):
                if isinstance(record, dict) and not (isinstance(record.get('id'), str) and record['id']):
                    content = json.dumps([index, {k: v for k, v in record.items() if k != 'id'}],
                                         sort_keys=True, ensure_ascii=False, default=str)
                    record['id'] = 'legacy' + hashlib.sha256(content.encode('utf-8')).hexdigest()[:26]

    @staticmethod
    def _pin_ends_of(rows):
        """Inner pin ends {number: (x, y)} of the layout of `rows`; {} when it does not validate."""
        from ..generators.symbol_glyphs import pin_inner_ends
        try:
            pins, body = symbol_inputs(rows)
            return pin_inner_ends(layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))) if pins else {}
        except ValueError:
            return {}

    @staticmethod
    def _rebase_rows(old_baseline, draft, new_baseline):
        """Carry the unapplied edits of `draft` (made on `old_baseline`) onto `new_baseline`.

        Three-way per field: a field the draft changed keeps the draft
        value, every other field takes the new baseline's. Per-pin fields
        are matched by pin number; a pin only in the new baseline keeps its
        new values and the edits of a pin that disappeared are dropped. The
        fields shared by every row (body, graphics, property positions) are
        merged once. Wires of the draft anchored to a dropped pin are frozen
        where the draft's layout had that pin.

        Returns (rows, conflicts): the draft value wins every field, and
        `conflicts` is True when some field was ALSO changed by the new
        baseline to a different value (the caller then must not apply the
        result silently).
        """
        missing = object()
        shared = ('symbol_body', 'symbol_graphics', PROPERTIES_KEY, PIN_NAMES_HIDDEN_KEY, 'symbol_composed',
                  SYMBOL_FIELDS_KEY)
        old_by = {str(row.get('pin', '')): row for row in old_baseline}
        draft_by = {str(row.get('pin', '')): row for row in draft}
        result = deepcopy(new_baseline)
        conflicts = False
        for row in result:
            number = str(row.get('pin', ''))
            before_row, after_row = old_by.get(number), draft_by.get(number)
            if before_row is None or after_row is None:
                continue
            for key in set(before_row) | set(after_row):
                before, after = before_row.get(key, missing), after_row.get(key, missing)
                if key in shared or before == after:
                    continue
                incoming = row.get(key, missing)
                conflicts = conflicts or (incoming != before and incoming != after)
                if after is missing:
                    row.pop(key, None)
                else:
                    row[key] = deepcopy(after)
        first_before = old_baseline[0] if old_baseline else {}
        first_after = draft[0] if draft else {}
        first_incoming = result[0] if result else {}
        for key in shared:
            before, after = first_before.get(key, missing), first_after.get(key, missing)
            if before == after:
                continue
            incoming = first_incoming.get(key, missing)
            conflicts = conflicts or (incoming != before and incoming != after)
            if key == 'symbol_graphics' and after is not missing:
                from ..generators.symbol_glyphs import freeze_pin_anchors
                after = deepcopy(after)
                ends = SymbolTab._pin_ends_of(draft)
                kept = {str(row.get('pin', '')) for row in result}
                for number in [n for n in ends if n not in kept]:
                    freeze_pin_anchors(after, number, ends)
            for row in result:
                if after is missing:
                    row.pop(key, None)
                else:
                    row[key] = deepcopy(after)
        return result, conflicts

    def _populate(self, rows):
        self._loading = True
        # Rows from a file or a recovered draft carry one graphics list per
        # row: shared here, so every later copy of the draft is cheap (C1).
        self._draft = self._share_graphics(copy_rows(rows))
        # Legacy records get their stable id here, in place, before the first
        # history entry is recorded: wire anchors name elements by id, and an
        # undo must never reach a draft whose ids differ.
        self._graphics(self._draft)
        numbers = [str(row.get('pin', '')) for row in rows]
        try:
            if numbers != self._table_numbers():
                # Other pins: the rows are built again. The same pins (undo,
                # redo, «Annulla», a layout command) keep their cells and
                # combos and only take the new values (`_write_pin_cells`):
                # a 200-pin table is not rebuilt for an undo step.
                self.table.setRowCount(0)
                self.table.setRowCount(len(rows))
                for index in range(len(rows)):
                    self._build_pin_row(index)
            for index, row in enumerate(rows):
                self._write_pin_cells(index, row)
        finally:
            self._loading = False
        self._changed()
        # The view sort is applied AFTER `_changed`: side, graphic style,
        # hidden flag, rail and stack are written by `_refresh_pin_cells`
        # inside it, so sorted before, those columns kept the order of the
        # replaced draft under a sort indicator that was still shown
        # (review 2026-11-21, C3-1). A plain edit does not come here
        # (`_commit_table_rows`) and never re-sorts.
        self._apply_pin_view()

    def _table_numbers(self):
        """The pin numbers the table's logical rows show, in row order."""
        return [self.table.item(index, COLUMN_NUMBER).text() if self.table.item(index, COLUMN_NUMBER) else None
                for index in range(self.table.rowCount())]

    def _build_pin_row(self, index):
        """Create the cells of table row `index`: read-only number, side and stack, the type combo, the hidden check."""
        read_only = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        for column in (COLUMN_NUMBER, COLUMN_SIDE, COLUMN_STACK):
            self.table.setItem(index, column, QTableWidgetItem())
            self.table.item(index, column).setFlags(read_only)
        for column in (COLUMN_NAME, COLUMN_STYLE, COLUMN_RAIL):
            self.table.setItem(index, column, QTableWidgetItem())
        hidden = QTableWidgetItem()
        hidden.setFlags(read_only | Qt.ItemFlag.ItemIsUserCheckable)
        hidden.setCheckState(Qt.CheckState.Unchecked)
        self.table.setItem(index, COLUMN_HIDDEN, hidden)
        types = QComboBox()
        for kind in ELECTRICAL_TYPES:
            types.addItem(self.tx(_TYPE_LABELS[kind]), kind)
            set_item_source(types, types.count() - 1, _TYPE_LABELS[kind])
        types.setToolTip(self.tx('Il tipo elettrico viene usato da KiCad per il controllo ERC.'))
        types.currentIndexChanged.connect(lambda value, i=index: self._type_changed(i))
        # Re-selecting the existing default is an explicit confirmation too.
        types.activated.connect(lambda value, i=index: self._type_changed(i))
        self.table.setCellWidget(index, COLUMN_TYPE, types)

    def _write_pin_cells(self, index, row):
        """Put the number, name and electrical type of `row` into table row `index`, without any handler reacting.

        Only a differing value is written, so a cell being typed in keeps its
        editor. These are the columns `draft_rows` reads back from the table.
        """
        writing, self._writing_cells = self._writing_cells, True
        try:
            for column, text in ((COLUMN_NUMBER, str(row.get('pin', ''))), (COLUMN_NAME, str(row.get('name', '')))):
                item = self.table.item(index, column)
                if item.text() != text:
                    item.setText(text)
            combo = self.table.cellWidget(index, COLUMN_TYPE)
            wanted = max(0, combo.findData(row.get('electrical_type', 'passive')))
            if combo.currentIndex() != wanted:
                blocked = combo.blockSignals(True)
                combo.setCurrentIndex(wanted)
                combo.blockSignals(blocked)
        finally:
            self._writing_cells = writing

    def _refresh_pin_cells(self, rows, symbol):
        """Show style, hidden flag, rail, side and stack of every pin, from the draft `rows` and its layout `symbol`.

        Called by every `_changed`: a canvas edit (a pin dragged, stacked,
        hidden from its dialog) shows in the table at once. Only differing
        cells are written; cost O(pins), no widget is created. The rail cell
        is editable only for a power pin (`POWER_PIN_TYPES`). Without a valid
        layout the side is unknown (empty) and the stacks are read from the
        rows (`row_stack_groups`).
        """
        if self.table.rowCount() != len(rows) or self._gesture_before is not None:
            # During a drag the cells wait for the drop, whose `_changed`
            # refreshes them once (a drag step must stay cheap).
            return
        if symbol is not None:
            sides ={placed.pin.number: pin_side(placed) for placed in symbol.pins}
            groups = [tuple(placed.pin.number for placed in group) for group in pin_stacks(symbol.pins)]
        else:
            sides = {}
            groups = row_stack_groups(rows) if any(row.get('symbol_position') or row.get('symbol_offset') is not None
                                                   for row in rows) else []
        stack_of = {number: group for group in groups for number in group}
        editable = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable
        fixed = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        # Each label translated once per refresh, not once per row.
        style_labels = {style: self.tx(source) for style, source in _STYLE_LABELS.items()}
        rail_labels = {rail: self.tx(source) for rail, source in _RAIL_LABELS.items()}
        side_labels = {side: self.tx(source) for side, source in _SIDE_LABELS.items()}
        stack_tip = self.tx(STACK_TOOLTIP_SOURCE)
        writing, self._writing_cells = self._writing_cells, True
        try:
            for index, row in enumerate(rows):
                number = str(row.get('pin', '')).strip()
                style = row.get(PIN_GRAPHIC_STYLE_KEY) or DEFAULT_PIN_GRAPHIC_STYLE
                rail = pin_rail_of(row) or ''
                power = row.get('electrical_type') in POWER_PIN_TYPES
                side = sides.get(number)
                group = stack_of.get(number, ())
                cells = ((COLUMN_STYLE, style_labels.get(style, str(style)), style),
                         (COLUMN_RAIL, rail_labels[rail] if power else '', rail),
                         (COLUMN_SIDE, side_labels[side] if side else '', side or ''),
                         (COLUMN_STACK, ', '.join(group), ' '.join(group)))
                for column, text, token in cells:
                    item = self.table.item(index, column)
                    if item.text() != text:
                        item.setText(text)
                    if item.data(Qt.ItemDataRole.UserRole) != token:
                        item.setData(Qt.ItemDataRole.UserRole, token)
                rail_item = self.table.item(index, COLUMN_RAIL)
                flags = editable if power else fixed
                if rail_item.flags() != flags:
                    rail_item.setFlags(flags)
                stack_item = self.table.item(index, COLUMN_STACK)
                tip = stack_tip.format(count=len(group), pins=', '.join(group)) if group else ''
                if stack_item.toolTip() != tip:
                    stack_item.setToolTip(tip)
                hidden = self.table.item(index, COLUMN_HIDDEN)
                state = Qt.CheckState.Checked if row.get('symbol_pin_hidden') else Qt.CheckState.Unchecked
                if hidden.checkState() != state:
                    hidden.setCheckState(state)
        finally:
            self._writing_cells = writing

    def _name_changed(self, item):
        """A cell of the pin table was edited by the user: the name, or a pin attribute (one undo step).

        The name goes to its row alone. The graphic style, the hidden flag
        and the rail go through `_pin_attribute_edited`, which applies them
        to every selected row when the edited row is part of a selection of
        several rows. Cells written by the program (`_writing_cells`) and
        the read-only columns are ignored.
        CONTRACT CHANGED 2026-11-19 (review finding 5): the name goes
        through `_commit_table_rows` like a paste, so a name that would make
        a legal pin stack illegal (the pins of a stack share one name, KLC
        S4.3) is refused with the stack's message, the cell shows the draft
        again and no undo step is recorded.
        """
        if self._loading or self._writing_cells:
            return
        column = item.column()
        if column == COLUMN_NAME:
            rows = copy_rows(self._draft)
            row = rows[item.row()]
            name = item.text().strip()
            if name == str(row.get('name', '')).strip():
                # Unchanged name (blanks only): refresh as before, no commit.
                self._changed()
                return
            # A reviewed role/source describes the previous function, not
            # just this terminal number. Keep the choice, revoke its proof.
            row['name'] = name
            row['electrical_type_reviewed'] = False
            row.pop('electrical_type_evidence', None)
            # Only a stacked pin can break a stack by its name: a lone pin's
            # rename skips the extra layout (a name edit stays cheap).
            stacked = bool(self.stack_members(str(row.get('pin', '')).strip()))
            if not self._commit_table_rows(rows, check_stacks=stacked):
                self._resync_pin_cells()
        elif column == COLUMN_HIDDEN:
            self._pin_attribute_edited(item.row(), hidden=item.checkState() == Qt.CheckState.Checked)
        elif column == COLUMN_STYLE:
            self._pin_attribute_edited(item.row(), graphic_style=item.data(Qt.ItemDataRole.UserRole))
        elif column == COLUMN_RAIL:
            self._pin_attribute_edited(item.row(), rail=item.data(Qt.ItemDataRole.UserRole) or '')

    def _type_changed(self, index):
        """The type combo of table row `index` was changed or confirmed: mark it reviewed, one undo step.

        A declared supply rail (`PIN_RAIL_KEY`) means something only for a
        power type: when the new type is not one of `POWER_PIN_TYPES` the
        rail goes with the same step. Left there, it could not be cleared
        any more (the rail field of the pin dialog is disabled for the other
        types) and would come back unseen if the pin became a supply again.
        Between two power types the rail is kept.
        CONTRACT CHANGED 2026-11-19 (pin grid): the type goes to every
        selected row when row `index` is part of a selection of several rows,
        and to every pin stacked with an edited pin (a stack has one type,
        KLC S4.3), in one step (`set_pin_attributes`).
        """
        if self._loading or self._writing_cells:
            return
        self._pin_attribute_edited(index, electrical_type=self.table.cellWidget(index, COLUMN_TYPE).currentData())

    def _pin_attribute_edited(self, index, **values):
        """Apply an attribute edited in table row `index` to that row, or to the whole selection it belongs to.

        The convention of spreadsheets and of KiCad's pin table: with several
        rows selected, a value set in one of them is set in all of them; a
        row outside the selection is edited alone. Rows hidden by the filter
        are left out. A refused edit puts the cells back.
        """
        selected = self._selected_table_rows()
        rows = selected if index in selected and len(selected) > 1 else [index]
        numbers = [self.table.item(row, COLUMN_NUMBER).text() for row in rows]
        if not self.set_pin_attributes(numbers, **values):
            self._resync_pin_cells()

    def _selected_table_rows(self):
        """Logical indices of the selected, visible rows of the pin table, in visual order."""
        header = self.table.verticalHeader()
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        return sorted((row for row in rows if not self.table.isRowHidden(row)), key=header.visualIndex)

    def _resync_pin_cells(self):
        """Show the draft again in every pin-table cell (after a refused edit)."""
        rows = copy_rows(self._draft)
        for index, row in enumerate(rows):
            if index < self.table.rowCount():
                self._write_pin_cells(index, row)
        self._refresh_pin_cells(self.draft_rows(), self._symbol)

    def set_pin_attributes(self, numbers, *, electrical_type=None, graphic_style=None, hidden=None, rail=None):
        """@brief Set the electrical type, graphic style, hidden flag or supply rail of several pins in ONE undo step.

        @param numbers Pin numbers (compared as text).
        @param electrical_type One of `ELECTRICAL_TYPES`, marked reviewed;
            None keeps. Given to every pin stacked with one of `numbers` too:
            the pins of a stack have one type (KLC S4.3).
        @param graphic_style One of `PIN_GRAPHIC_STYLES`; None keeps.
        @param hidden True hides, False shows; None keeps.
        @param rail One of `PIN_RAILS`, or '' to clear; None keeps. Set only
            on the pins whose (new) type is a power type; the others are
            left as they are.
        @return True when the draft holds the values (also when nothing
            changed); False for an unknown value, during a drag, or when the
            edit would break a pin stack (`PinStackError`, e.g. hiding the
            visible pin of a stack or showing a hidden one): then nothing is
            written and the stack's own message is on the status line.
        @note A type that stops being a power type clears the rail in the
            same step (`_type_changed`). A hidden flag set or cleared here is
            the user's own choice: the stack provenance keys go, as in
            `edit_pin`. Attributes are not layout: an automatic layout stays
            automatic.
        """
        if self._gesture_before is not None:
            return False
        if electrical_type is not None and electrical_type not in ELECTRICAL_TYPES:
            return False
        if graphic_style is not None and graphic_style not in PIN_GRAPHIC_STYLES:
            return False
        if rail is not None and rail != '' and rail not in PIN_RAILS:
            return False
        chosen = {str(number).strip() for number in numbers}
        if electrical_type is not None:
            chosen = self._with_stacks(chosen)
        rows = self.draft_rows()
        for row in rows:
            if str(row.get('pin', '')).strip() not in chosen:
                continue
            if electrical_type is not None:
                row['electrical_type'] = electrical_type
                row['electrical_type_reviewed'] = True
                row.pop('electrical_type_evidence', None)
                if electrical_type not in POWER_PIN_TYPES:
                    row.pop(PIN_RAIL_KEY, None)
            if graphic_style is not None:
                if graphic_style == DEFAULT_PIN_GRAPHIC_STYLE:
                    row.pop(PIN_GRAPHIC_STYLE_KEY, None)
                else:
                    row[PIN_GRAPHIC_STYLE_KEY] = graphic_style
            if hidden is not None and bool(row.get('symbol_pin_hidden')) != bool(hidden):
                if hidden:
                    row['symbol_pin_hidden'] = True
                else:
                    row.pop('symbol_pin_hidden', None)
                # The user's own choice from now on, no longer the stack's.
                row.pop(PIN_STACK_HIDDEN_KEY, None)
                row.pop(PIN_STACK_SHOWN_KEY, None)
            if rail is not None and row.get('electrical_type') in POWER_PIN_TYPES:
                if rail:
                    row[PIN_RAIL_KEY] = rail
                else:
                    row.pop(PIN_RAIL_KEY, None)
        return self._commit_table_rows(rows)

    @staticmethod
    def _stack_refused(rows):
        """The `PinStackError` the layout of `rows` raises, or None (a valid layout or another error)."""
        try:
            pins, body = symbol_inputs(rows)
            if pins:
                layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
        except PinStackError as exc:
            return exc
        except ValueError:
            return None
        return None

    def _commit_table_rows(self, rows, check_stacks=True):
        """Make `rows` (an edit of the pin table) the draft in one undo step, unless it breaks a pin stack.

        `check_stacks` False skips the stack check, for a caller that knows
        its edit touches no stacked pin (it saves one layout).

        An edit that makes a LEGAL stack illegal is refused with the
        layout's own message (`PinStackError`, recognised by its type): the
        stack is the user's, made with «Impila i pin selezionati». A draft
        already invalid for another reason (a name being fixed) is accepted
        as the name column always was: `_changed` says what is wrong.
        The state before the edit is `_draft` itself, not `draft_rows()`:
        a type combo the user just changed already shows the new type, and
        the draft is what it changes.
        A refusal's text is also kept in `_table_refusal` ('' otherwise),
        for the commands that report it to their caller (`set_pin_name`).
        """
        self._table_refusal = ''
        before = copy_rows(self._draft)
        if rows == before:
            return True
        refusal = self._stack_refused(rows) if check_stacks else None
        if refusal is not None and self._stack_refused(before) is None:
            self._table_refusal = self.error_text(refusal)
            self.status.setText(self._table_refusal)
            return False
        self._draft = self._share_graphics(copy_rows(rows))
        for index, row in enumerate(self._draft):
            self._write_pin_cells(index, row)
        self._changed()
        return True

    def _sort_clicked(self, column):
        """A header was clicked: sort the VIEW by that column, then reversed, then back to the row order."""
        if self._pin_sort is not None and self._pin_sort[0] == column:
            self._pin_sort = (column, True) if not self._pin_sort[1] else None
        else:
            self._pin_sort = (column, False)
        header = self.table.horizontalHeader()
        if self._pin_sort is None:
            header.setSortIndicatorShown(False)
        else:
            header.setSortIndicatorShown(True)
            header.setSortIndicator(column, Qt.SortOrder.DescendingOrder if self._pin_sort[1]
                                    else Qt.SortOrder.AscendingOrder)
        self._apply_pin_view()

    def sort_pin_table(self, column, descending=False):
        """@brief Sort the pin table's VIEW by a column; the draft keeps its row order.

        @param column A column index (`symbol_pin_table.COLUMN_*`), or None
            for the row order.
        @param descending True for the reverse order.
        @note Numbers and names sort naturally («A2» before «A10», «2»
            before «10»); the type, style, side and rail by their shown
            label; equal keys keep the row order. The sort is applied when
            asked and whenever the table is filled again (undo, a reload),
            not on every edit: a row being edited never jumps away.
        @note When the table is filled again the sort reads the cells after
            the layout-derived columns (side, style, hidden, rail, stack)
            were written (`_populate`, review 2026-11-21, C3-1).
        @note The sort and the filter text belong to the project they were
            set on: loading ANOTHER project clears both (`_reset_pin_view`,
            from `set_data` and `set_recovery_path`, review 2026-11-21,
            C3-L3); a reload of the same project keeps them.
        """
        self._pin_sort = None if column is None else (int(column), bool(descending))
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(column is not None)
        if column is not None:
            header.setSortIndicator(column, Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder)
        self._apply_pin_view()

    def _reset_pin_view(self):
        """Clear the pin filter text and the view sort: the table of ANOTHER project starts unfiltered, in row order.

        Kept, a filter typed for the previous project could hide every row
        of the new one with nothing on screen saying why, and a sort chosen
        there would reorder a table the user has not looked at yet (review
        2026-11-21, C3-L3). Called only when the project changes
        (`set_recovery_path` with another project's file, or `set_data`
        with another component when no recovery file can decide, R3-L6);
        a reload or a rename of the same project keeps both. The rows
        are not laid out here: the caller fills the table or applies the
        view next.
        """
        self._pin_sort = None
        self.table.horizontalHeader().setSortIndicatorShown(False)
        if self.pin_filter.text():
            # `textChanged` runs `_apply_pin_filter` on the table as it is;
            # the caller applies the view again on the new rows.
            self.pin_filter.clear()

    def pin_table_order(self):
        """@brief The pin numbers in the order the table shows them, filtered rows included.

        @return Pin numbers, top to bottom.
        """
        header = self.table.verticalHeader()
        return [self.table.item(header.logicalIndex(visual), COLUMN_NUMBER).text()
                for visual in range(self.table.rowCount())]

    def _pin_sort_key(self, index, column):
        """The sort key of table row `index` for `column` (see `sort_pin_table`)."""
        if column == COLUMN_TYPE:
            return (0, self.table.cellWidget(index, COLUMN_TYPE).currentText().casefold())
        item = self.table.item(index, column)
        if column == COLUMN_HIDDEN:
            return (0, item.checkState() == Qt.CheckState.Checked)
        text = item.text() if item is not None else ''
        if column in (COLUMN_NUMBER, COLUMN_NAME, COLUMN_STACK):
            return natural_key(text)
        # Empty labels (no side, no rail) after the others.
        return (1, '') if not text else (0, text.casefold())

    def _apply_pin_view(self):
        """Apply the view sort and the filter to the pin table; the logical rows never move."""
        header = self.table.verticalHeader()
        count = self.table.rowCount()
        order = list(range(count))
        if self._pin_sort is not None and count:
            column, descending = self._pin_sort
            keys = [self._pin_sort_key(index, column) for index in order]
            # Python's sort is stable also in reverse: equal keys keep the row order.
            order.sort(key=keys.__getitem__, reverse=descending)
        moves = [(visual, logical) for visual, logical in enumerate(order) if header.visualIndex(logical) != visual]
        if moves:
            # Each `moveSection` tells the table (`sectionMoved`), which lays
            # out its rows and cell widgets again: one row per move made a
            # 600-pin sort quadratic (0.4 s per click, review finding 9).
            # The moves are made with the header's signals blocked, then the
            # table lays out once.
            blocked = header.blockSignals(True)
            try:
                for visual, logical in moves:
                    current = header.visualIndex(logical)
                    if current != visual:
                        header.moveSection(current, visual)
            finally:
                header.blockSignals(blocked)
            self.table.updateGeometries()
            self.table.viewport().update()
        self._apply_pin_filter()

    def _apply_pin_filter(self, *_):
        """Hide the rows whose pin number and name both miss the filter text (case-insensitive)."""
        needle = self.pin_filter.text().strip().casefold()
        for index in range(self.table.rowCount()):
            number, name = self.table.item(index, COLUMN_NUMBER), self.table.item(index, COLUMN_NAME)
            shown = not needle or needle in number.text().casefold() or needle in name.text().casefold()
            if self.table.isRowHidden(index) == shown:
                self.table.setRowHidden(index, not shown)

    def _pin_records(self, indices):
        """The cells of table rows `indices` as copy and export write them: KiCad tokens, `yes`/`no`."""
        rows = self.draft_rows()
        stacks = {}
        for index in range(self.table.rowCount()):
            stacks[index] = self.table.item(index, COLUMN_STACK).data(Qt.ItemDataRole.UserRole) or ''
        records = []
        for index in indices:
            row = rows[index]
            power = row.get('electrical_type') in POWER_PIN_TYPES
            records.append((str(row.get('pin', '')), str(row.get('name', '')), row.get('electrical_type', 'passive'),
                            row.get(PIN_GRAPHIC_STYLE_KEY) or DEFAULT_PIN_GRAPHIC_STYLE,
                            self.table.item(index, COLUMN_SIDE).data(Qt.ItemDataRole.UserRole) or '',
                            'yes' if row.get('symbol_pin_hidden') else 'no',
                            (pin_rail_of(row) or RAIL_NONE_TOKEN) if power else '',
                            stacks[index]))
        return records

    def copy_pin_rows(self):
        """@brief Ctrl+C on the pin table: the selected rows (or the current one) as tab-separated text.

        @return The text put on the clipboard, '' when no row is selected.
            One line per pin in the order shown, the columns of the table
            (`symbol_pin_table.COLUMN_KEYS`) as KiCad tokens, no header: a
            spreadsheet takes it as it is, and pasted back it names its pins
            by the first column.
        @note The values themselves, without the formula apostrophe of the
            CSV export (`symbol_pin_table.clipboard_cell`, review H
            2026-11-19): «+5V» stays «+5V» in a text editor or in KiCad's
            pin grid. A cell with a `"` or a line break is CSV-quoted, as a
            spreadsheet writes it, and `paste_pin_rows` reads it back exactly.
        """
        rows = self._selected_table_rows()
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        if not rows:
            return ''
        text = records_text(self._pin_records(rows), delimiter='\t', header=False, escape=clipboard_cell)
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        return text

    def _paste_choices(self):
        """The accepted texts of the choice columns and of a header line (`symbol_pin_table.plan_paste`)."""
        rails = dict(_RAIL_LABELS)
        rails[RAIL_NONE_TOKEN] = RAIL_NONE_TOKEN
        choices = {'electrical_type': vocabulary(_TYPE_LABELS, self.tx),
                   'graphic_style': vocabulary(_STYLE_LABELS, self.tx),
                   'rail': vocabulary(rails, self.tx)}
        return choices, self._paste_header_names()

    def _paste_header_names(self):
        """{casefolded header word: column key} a header line of a paste or a CSV import may use.

        A header is recognised whatever language it was copied in (finding 4
        of the real run of 2026-11-20: «Pin\\tNome» was taken for data in the
        Italian interface): every column key (the tokens «Esporta CSV…»
        writes), the Italian source of every column title and of the
        column's own word (`HEADER_WORD_SOURCES`), the interface's
        translation of each, and their translations in the four catalogue
        languages (`i18n.DEFAULT_TRANSLATIONS`, read only). A word two
        columns would share keeps the first column in `COLUMN_KEYS` order.
        Whether a line IS a header stays `plan_paste`'s structural rule:
        every non-empty cell such a word, at least two columns named.
        """
        from ..services.i18n import DEFAULT_TRANSLATIONS
        accepted = vocabulary(dict(zip(COLUMN_KEYS, COLUMN_SOURCES)), self.tx)
        for key, title in zip(COLUMN_KEYS, COLUMN_SOURCES):
            for source in (title, *HEADER_WORD_SOURCES.get(key, ())):
                entry = DEFAULT_TRANSLATIONS.get(f'ui:{source}', {})
                for text in (source, self.tx(source), *entry.values()):
                    if isinstance(text, str) and text.strip():
                        # One spelling for what reads the same (apostrophes,
                        # NFC): the cell is compared in the same form.
                        accepted.setdefault(header_word(text), key)
        normalised = {}
        for word, key in accepted.items():
            # A word two columns would share keeps the first column, as before.
            normalised.setdefault(header_word(word), key)
        return normalised

    @staticmethod
    def _write_line_values(row, values):
        """Write the validated values of one pasted or imported line into `row`, as the grid's own edits do."""
        if 'name' in values and values['name'] != str(row.get('name', '')).strip():
            row['name'] = values['name']
            row['electrical_type_reviewed'] = False
            row.pop('electrical_type_evidence', None)
        if 'electrical_type' in values:
            SymbolTab._write_line_type(row, values['electrical_type'])
        if 'graphic_style' in values:
            if values['graphic_style'] == DEFAULT_PIN_GRAPHIC_STYLE:
                row.pop(PIN_GRAPHIC_STYLE_KEY, None)
            else:
                row[PIN_GRAPHIC_STYLE_KEY] = values['graphic_style']
        if 'hidden' in values and bool(row.get('symbol_pin_hidden')) != values['hidden']:
            if values['hidden']:
                row['symbol_pin_hidden'] = True
            else:
                row.pop('symbol_pin_hidden', None)
            row.pop(PIN_STACK_HIDDEN_KEY, None)
            row.pop(PIN_STACK_SHOWN_KEY, None)
        if 'rail' in values:
            if values['rail']:
                row[PIN_RAIL_KEY] = values['rail']
            else:
                row.pop(PIN_RAIL_KEY, None)

    @staticmethod
    def _write_line_type(row, kind):
        """Give `row` the electrical type `kind`, reviewed, as `set_pin_attributes` does (a non-power type drops the rail)."""
        row['electrical_type'] = kind
        row['electrical_type_reviewed'] = True
        row.pop('electrical_type_evidence', None)
        if kind not in POWER_PIN_TYPES:
            row.pop(PIN_RAIL_KEY, None)

    def _pin_lines_outcome(self, rows, plan):
        """The rows after the lines of `plan`, the pins they touched and the lines left out, each with its reason.

        @return (rows, touched pin numbers, [(line, reason text)] sorted by line).
        @note The grid's convention (`set_pin_attributes`): a type given to a
            stacked pin goes to its whole stack. Three kinds of line are left
            out, each named, the others applied:
            - a line giving a pin (or its stack) a type OTHER than the one
              an earlier line gave it (review F, 2026-11-19: the last one
              used to win silently); the first line keeps the pin;
            - a line making a legal stack illegal: lines on lone pins cannot
              break a stack and are kept; the lines on one stack are tried
              together (a stack renamed by one line per pin), and when that
              fails one by one in line order, each line kept only when the
              stack stays legal. A draft already invalid takes every line,
              as `_commit_table_rows` accepts it;
            - a line writing a supply rail on a pin that, once every kept
              line is applied, is not a power pin (review E, 2026-11-19:
              `plan_paste` checks the rail against the type before the
              paste, and a type pasted on a stack partner changed it after,
              so the outcome depended on the order of the lines). Judged on
              the final rows, the result is the same in any line order.
        """
        index_of = {str(row.get('pin', '')).strip(): index for index, row in enumerate(rows)}
        group_of = {}
        if self._symbol is not None:
            for group in pin_stacks(self._symbol.pins):
                members = tuple(placed.pin.number for placed in group)
                for number in members:
                    group_of[number] = members
        entries = []
        left_out = []
        # One electrical type per pin: the first line that types a pin (or
        # its stack, which takes the type as a whole) keeps it.
        typed = {}
        for entry in zip(plan.change_lines, plan.changes):
            line, (number, values) = entry
            kind = values.get('electrical_type')
            if kind is not None:
                reach = group_of.get(number, (number,))
                earlier = next((typed[pin] for pin in reach if pin in typed and typed[pin][1] != kind), None)
                if earlier is not None:
                    left_out.append((line, self.tx(TYPE_CONFLICT_LINE_SOURCE).format(
                        line=line, pin=number, first=earlier[0], first_type=self._type_label(earlier[1]),
                        type=self._type_label(kind))))
                    continue
                for pin in reach:
                    typed.setdefault(pin, (line, kind))
            entries.append(entry)
        while True:
            result, touched, dropped = self._settle_pin_lines(rows, entries, index_of, group_of)
            # A line the stack rule already left out is named once, there.
            stack_lines = {line for line, _pin, _refusal in dropped}
            orphaned = [entry for entry in entries if entry[0] not in stack_lines and entry[1][1].get('rail')
                        and result[index_of[entry[1][0]]].get('electrical_type') not in POWER_PIN_TYPES]
            if not orphaned:
                break
            # Leaving a rail line out changes no type: one more pass settles.
            for entry in orphaned:
                line, (number, values) = entry
                entries.remove(entry)
                left_out.append((line, self.tx(RAIL_LINE_REFUSED_SOURCE).format(
                    line=line, pin=number, rail=self.tx(_RAIL_LABELS.get(values['rail'], values['rail'])),
                    type=self._type_label(result[index_of[number]].get('electrical_type')))))
        left_out += [(line, self.tx(STACK_LINE_REFUSED_SOURCE).format(line=line, pin=pin,
                                                                       reason=self.error_text(refusal)))
                     for line, pin, refusal in dropped]
        left_out.sort(key=lambda item: item[0])
        return result, touched, left_out

    def _type_label(self, kind):
        """The electrical type `kind` as the type combo shows it, in the interface language."""
        return self.tx(_TYPE_LABELS.get(kind, str(kind)))

    def _settle_pin_lines(self, rows, entries, index_of, group_of):
        """(rows, touched, [(line, pin, PinStackError)]) of `entries` applied with the stack rule of `_pin_lines_outcome`."""

        def apply(target, entry, touched):
            _line, (number, values) = entry
            self._write_line_values(target[index_of[number]], values)
            touched.add(number)
            if 'electrical_type' in values:
                for partner in group_of.get(number, ()):
                    if partner != number and partner in index_of:
                        self._write_line_type(target[index_of[partner]], values['electrical_type'])
                        touched.add(partner)

        touched = set()
        result = copy_rows(rows)
        for entry in entries:
            apply(result, entry, touched)
        stacked = [entry for entry in entries if entry[1][0] in group_of]
        if not stacked or self._stack_refused(result) is None or self._stack_refused(rows) is not None:
            return result, touched, []
        touched = set()
        result = copy_rows(rows)
        for entry in entries:
            if entry[1][0] not in group_of:
                apply(result, entry, touched)
        by_group = {}
        for entry in stacked:
            by_group.setdefault(group_of[entry[1][0]], []).append(entry)
        dropped = []
        for group_entries in by_group.values():
            trial, trial_touched = copy_rows(result), set(touched)
            for entry in group_entries:
                apply(trial, entry, trial_touched)
            if self._stack_refused(trial) is None:
                result, touched = trial, trial_touched
                continue
            for entry in group_entries:
                trial, trial_touched = copy_rows(result), set(touched)
                apply(trial, entry, trial_touched)
                refusal = self._stack_refused(trial)
                if refusal is None:
                    result, touched = trial, trial_touched
                else:
                    dropped.append((entry[0], entry[1][0], refusal))
        dropped.sort(key=lambda item: item[0])
        return result, touched, dropped

    def _apply_pin_lines(self, lines, *, positional, notes=()):
        """Apply lines of cells to the pins (paste or CSV import): one undo step, the outcome on the status line.

        @param lines Lists of cell texts.
        @param positional True for a paste: lines that do not name their
            pins go to the selected rows (or the visible rows from the
            current one down), from the current column. False for an import:
            every headerless line names its pin in its first cell.
        @param notes Lines added under the outcome (e.g. the code page a CSV
            file was read with).
        @return True when something was written.
        @note CONTRACT CHANGED 2026-11-19 (review finding 4): a type pasted
            on a stacked pin goes to its whole stack, as in the grid; a line
            that would make a stack illegal is left out and named with the
            stack's message, the other lines are applied (it used to refuse
            the whole paste and lose the notes of the refused lines).
        """
        if self._gesture_before is not None:
            return False
        rows = self.draft_rows()
        numbers = [str(row.get('pin', '')).strip() for row in rows]
        targets = []
        start = COLUMN_NAME
        if positional:
            selected = self._selected_table_rows()
            if len(selected) > 1:
                targets = [numbers[index] for index in selected]
            else:
                current = selected[0] if selected else self.table.currentRow()
                if current >= 0:
                    header = self.table.verticalHeader()
                    targets = [numbers[header.logicalIndex(visual)]
                               for visual in range(header.visualIndex(current), self.table.rowCount())
                               if not self.table.isRowHidden(header.logicalIndex(visual))]
            # The column itself: `plan_paste` decides from it whether the
            # first cell is a pin number (a paste starting in the pin column).
            start = self.table.currentColumn()
        choices, headers = self._paste_choices()
        types = {number: row.get('electrical_type', 'passive') for number, row in zip(numbers, rows)}
        plan = plan_paste(lines, numbers, targets, start, choices, headers, types, require_pin=not positional)
        result, touched, dropped = self._pin_lines_outcome(rows, plan)
        sources = ((PASTE_APPLIED_SOURCE, PASTE_NOTHING_SOURCE, PASTE_REFUSED_SOURCE, PASTE_IGNORED_SOURCE)
                   if positional else
                   (IMPORT_APPLIED_SOURCE, IMPORT_NOTHING_SOURCE, IMPORT_REFUSED_SOURCE, IMPORT_IGNORED_SOURCE))
        applied_source, nothing_source, refused_source, ignored_source = sources
        # Every refused or left-out line, in line order whatever the reason.
        reasons = [(line, self.tx(refused_source).format(line=line, pin=pin or '?', text=text,
                                                          column=self.tx(column)))
                   for line, pin, column, text in plan.refused]
        details = [text for _line, text in sorted(reasons + dropped, key=lambda item: item[0])]
        if plan.ignored:
            if positional and not targets:
                ignored_source = PASTE_NO_TARGET_SOURCE
            details.append(self.tx(ignored_source).format(count=plan.ignored))
        if plan.duplicate_columns:
            # Never silent (review of 2026-11-20): a datasheet's «Function»
            # next to «Name» names the same column and was not used.
            details.append(self.tx(PASTE_DUPLICATE_COLUMN_SOURCE).format(
                columns=', '.join(f'«{column}»' for column in plan.duplicate_columns)))
        details += list(notes)
        done = bool(touched) and self._commit_table_rows(result)
        if touched and not done:
            # Not expected (only stack-legal lines are left): the refusal is
            # on the status line; the notes of the lines are kept under it.
            self._resync_pin_cells()
            self.set_status('\n'.join([self.status.text(), *details]))
            return False
        # «Nothing to paste» only when no line was named: a refused, left out
        # or unused line already says why nothing was written.
        head = (self.tx(applied_source).format(count=len(touched)) if touched
                else None if (plan.refused or dropped or plan.ignored) else self.tx(nothing_source))
        self.set_status('\n'.join(filter(None, [head, *details])))
        return done

    def paste_pin_rows(self, text=None):
        """@brief Ctrl+V on the pin table: tab-separated text from a spreadsheet into the draft, one undo step.

        @param text The text; None reads the clipboard.
        @return True when some value was written.
        @note The pins are found from the text's structure
            (`symbol_pin_table.plan_paste`): a header line maps the columns
            by name, in any of the four interface languages or as the CSV
            keys (`_paste_header_names`); lines pasted from the pin column (more than one cell)
            or in the full form Ctrl+C writes name their pins in the first
            cell; otherwise the lines, one column or more, fill the selected
            rows (or the visible rows from the current one down) in the
            order shown, from the current column. Types, styles and rails
            are accepted as KiCad tokens or as the labels the combos show; a
            line with an unknown value is refused and named on the status
            line, the others are applied. A type given to a stacked pin goes
            to its whole stack; a line that would make a stack illegal, a
            later line giving a pin or its stack another type, and a line
            writing a rail on a pin that ends up not being a power pin are
            left out and named (`_pin_lines_outcome`). An empty cell leaves
            the value; side and stack are never written.
        @note A line that is not CSV quoting (a quote left open or followed
            by text) and the lines after it are read literally, the ones
            before keep their CSV reading, and a note under the outcome
            names the line (`PASTE_READ_LITERALLY_SOURCE`, review
            2026-11-21, S3-F2).
        """
        if text is None:
            from PyQt6.QtWidgets import QApplication
            text = QApplication.clipboard().text()
        lines, literal_from = split_tsv_reading(text or '')
        notes = ([self.tx(PASTE_READ_LITERALLY_SOURCE).format(line=literal_from)]
                 if literal_from is not None and literal_from <= len(lines) else [])
        return self._apply_pin_lines(lines, positional=True, notes=notes)

    def export_pin_csv(self, path=None):
        """@brief «Esporta CSV…»: every pin row, in row order, to a CSV file with a header line.

        @param path Target file; None asks with a file dialog.
        @return The written path, or None (cancelled or failed; the reason on the status line).
        @note A cell a spreadsheet would run as a formula (a pin name
            starting with `=`, `+`, `-`, `@`…, e.g. read by the AI from an
            untrusted PDF) is written with a leading `'`
            (`symbol_pin_table.escape_cell`); «Importa CSV…» takes it off.
        @note Written atomically (`fsutil.atomic_write_bytes`: temporary file,
            fsync, replace): a write that fails (disk full, file locked by a
            spreadsheet) leaves an earlier file at `path` as it was (review I,
            2026-11-19; it used to be truncated).
        @note Written in UTF-8 WITH its byte-order mark, comma-separated
            (review 2026-11-21, C3-L1): without the mark Excel reads the
            file in the ANSI code page and every accented pin name comes out
            wrong; «Importa CSV…» takes the mark off. The comma is kept: it
            is the delimiter of the format (RFC 4180) every other reader
            expects, and the `sep=` line that would make Excel split on it
            makes Excel ignore the mark; the button's tooltip says how a
            spreadsheet that separates with «;» opens it in columns.
        """
        if path is None:
            from PyQt6.QtWidgets import QFileDialog
            # Over the window that holds the table (the detached one when it is).
            path, _filter = QFileDialog.getSaveFileName(self.table_panel.window(), self.tx(PIN_CSV_EXPORT_SOURCE),
                                                        f'{self._name or "pins"}.csv', 'CSV (*.csv)')
            if not path:
                return None
        text = records_text(self._pin_records(range(self.table.rowCount())), delimiter=',', header=True)
        from ..fsutil import atomic_write_bytes
        try:
            # `utf-8-sig`: the byte-order mark Excel needs to read UTF-8.
            atomic_write_bytes(path, text.encode('utf-8-sig'))
        except OSError as exc:
            self.set_status(self.tx(CSV_WRITE_FAILED_SOURCE).format(error=exc))
            return None
        self.set_status(self.tx(CSV_WRITTEN_SOURCE).format(path=path))
        return Path(path)

    def import_pin_csv(self, path=None):
        """@brief «Importa CSV…»: the values of a CSV file into the draft, one undo step.

        @param path Source file; None asks with a file dialog.
        @return True when some value was written.
        @note The same columns and validation as a paste (`paste_pin_rows`),
            but every line must name its pin: by a `pin` column of the header
            line (the form «Esporta CSV…» writes) or by a first column of pin
            numbers. A pin the symbol does not have is refused by line.
        @note Encoding: UTF-8 (with or without BOM, Excel's «CSV UTF-8»)
            first; otherwise the Windows ANSI code page of this machine, the
            one Excel's plain «CSV» is saved in
            (`symbol_pin_table.read_csv_file`), said under the outcome
            because a file saved on a machine with another code page would
            show wrong accented letters; bytes neither decodes are refused
            with the remedy «save as CSV UTF-8», and so is a UTF-8 file with
            a few bytes that do not decode (the line and byte of the first
            are named). A leading `'` that «Esporta CSV…» put before a
            formula-like cell is taken off.
        @note A file with a UTF-16 or UTF-32 mark (Excel's «Testo Unicode»,
            tab-separated, saved as .txt: the file dialog lists .txt files
            too, R3-L4 of 2026-11-21) is decoded by its mark; a record the CSV reader
            cannot parse is refused with its line and the «CSV UTF-8» remedy,
            never with the reader's English text (review 2026-11-21, C3-L2).
        """
        if path is None:
            from PyQt6.QtWidgets import QFileDialog
            # Over the window that holds the table (the detached one when it is).
            path, _filter = QFileDialog.getOpenFileName(self.table_panel.window(), self.tx(PIN_CSV_IMPORT_SOURCE),
                                                        '', self.tx(PIN_CSV_IMPORT_FILTER_SOURCE))
            if not path:
                return False
        try:
            lines, fallback = symbol_pin_table.read_csv_file(path)
        except CsvDamagedUtf8Error as exc:
            # UTF-8 with a few bad bytes: read in the code page, every correct
            # accented letter would turn into two wrong ones (review G).
            self.set_status(self.tx(CSV_DAMAGED_UTF8_SOURCE).format(line=exc.line, position=exc.position))
            return False
        except CsvEncodingError:
            self.set_status(self.tx(CSV_ENCODING_SOURCE))
            return False
        except CsvFormatError as exc:
            # Recognised by its type, worded here with the remedy: the
            # reader's own text is English (review 2026-11-21, C3-L2).
            # `read_csv_file` wraps every `csv.Error` into this one; a
            # quoting defect is named as such (S3-F3).
            source = CSV_MALFORMED_SOURCE if exc.quote else CSV_UNPARSABLE_RECORD_SOURCE
            self.set_status(self.tx(source).format(line=exc.line))
            return False
        except (OSError, csv.Error) as exc:
            self.set_status(self.tx(CSV_UNREADABLE_SOURCE).format(error=exc))
            return False
        notes = [self.tx(CSV_FALLBACK_SOURCE).format(encoding=fallback)] if fallback else []
        return self._apply_pin_lines(lines, positional=False, notes=notes)

    def symbol_fields(self):
        """@brief The user fields of the draft, as the «Campi» section shows them.

        @return A tuple of `SymbolField` (not validated: see `validate_symbol_fields`);
            for rows holding different or malformed lists, what can be read
            of the first carrying row's list (`readable_symbol_fields`).
        """
        return readable_symbol_fields(self._draft)[0]

    def set_symbol_fields(self, fields):
        """@brief Replace the user fields of the symbol in the draft: one undo step.

        @param fields Iterable of `SymbolField`, in the order they are written.
        @return True when the draft holds them (also when nothing changed);
            False during a drag, or for fields on a symbol without pins
            (there is no row to hold them; the «Campi» section is disabled
            then, `SymbolFieldsEditor.set_available`).
        @note Stored on every row (`SYMBOL_FIELDS_KEY`, like `symbol_body`);
            an empty list removes the key, so a symbol whose fields were all
            removed writes the file it wrote before. Names are NOT refused
            here: an empty, reserved or repeated name is kept so the user
            sees it, and `_changed` blocks «Applica» with the reason until
            it is fixed in the «Campi» section.
        """
        if self._gesture_before is not None:
            return False
        value = fields_to_rows_value(fields)
        rows = self.draft_rows()
        if value and not rows:
            return False
        for row in rows:
            if value:
                row[SYMBOL_FIELDS_KEY] = copy_rows(value)
            else:
                row.pop(SYMBOL_FIELDS_KEY, None)
        return self._commit_table_rows(rows)

    def set_recovery_path(self, path):
        """@brief Bind the editor to the recovery file of the current project and offer what it holds.

        @param path Recovery file of the project (`<project>/.symbol-draft.json`),
            or None to stop checkpointing.
        @note Project identity (`_same_project`): the recovery file, or the
            project id stored beside it (`project_id_path`) when the whole
            folder was moved; two projects may share the component name in
            different library roots and never mix. The owner calls this right
            after `set_data`, so whatever `set_data` did on the strength of
            the component name is settled here. Same project: a carried draft
            becomes durable (rebased: the recovery file is rewritten bound to
            the new baseline; kept: a superseded snapshot is written and
            offered) and wires frozen at the previous layout stay frozen.
            Another project: whatever the editor held beyond the applied data
            is dropped from the editor (it stays in its own project's
            recovery file), the wires are loaded as stored, nothing is written
            here. Then every recoverable draft is offered (`_refresh_offer`):
            the recovery file's own first, then the superseded snapshots,
            newest first.
        """
        path = Path(path) if path else None
        if path is None and self._pin_view_pending:
            # Another component name and no recovery file to tell it is the
            # same project: the view set on the previous one is dropped, as
            # `set_data` drops it without any recovery file (R3-L6).
            self._pin_view_pending = False
            self._pin_view_owner = None
            self._reset_pin_view()
            self._apply_pin_view()
        if path == self._recovery_path:
            return
        # Steps of an auto-repeated key still unwritten go to the file they belong to.
        self._checkpoint.flush()
        plain, self._unconfirmed_plain = self._unconfirmed_plain, None
        if path is None:
            self._recovery_path = None
            self._recoverable = None
            self._recoverable_snapshot = None
            self._recoverable_from_main = False
            self._renumbered_binding = None
            self.recovery_button.defaultAction().setEnabled(False)
            self._update_discard_action()
            return
        carry, self._carry = self._carry, None
        same = self._same_project(path)
        moved = same and self._draft_owner is not None and path != self._draft_owner
        if not same:
            self._recovery_path = None
            self._recoverable = None
            self._stale_recoverable = None
            self._renumbered_binding = None
            carry = None
            # Another project that only shares the component name: the notes
            # `set_data` kept on the strength of the name belong to the
            # other one, so this project's notes are logged afresh (review I,
            # 2026-11-16), by the redraw below or by `_relog_pin_notes`.
            self.__dict__.pop('_logged_pin_notes', None)
            # The filter and the sort `set_data` kept on the strength of the
            # shared name were set on the other project (C3-L3, 2026-11-21).
            self._reset_pin_view()
            self._apply_pin_view()
            if plain is not None:
                # The wires were frozen at ANOTHER project's pin positions:
                # load this project's data as it is stored.
                self._baseline = self._with_stored_styles(deepcopy(plain), self._stored_styles)
                self._original = deepcopy(plain)
            if self.has_pending_edits() or plain is not None:
                self._history = []
                self._history_index = -1
                # The applied rows as the editor shows them: a repair of an
                # unknown stored graphic style stays pending (`set_data`).
                self._populate(self._loaded_rows())
            self._relog_pin_notes()
        elif self._pin_view_pending and self._pin_view_owner is not None and not self._same_owner(
                path, *self._pin_view_owner):
            # `set_data` loaded another component name and left the view to
            # this file: it is not the project the filter and the sort were
            # set on (R3-L6 of 2026-11-21). The same project renamed (same
            # file, or its folder moved with its id) keeps them.
            self._reset_pin_view()
            self._apply_pin_view()
        self._pin_view_pending = False
        self._recovery_path = path
        # Another binding is another situation: a missing folder is told again.
        self._draft_folder_notice = False
        self._draft_owner = path
        # Read only: the id is written with the first draft (`_claim_project_id`).
        self._draft_owner_id = self._read_project_id(path)
        self._pin_view_owner = (path, self._draft_owner_id)
        self._recoverable = None
        self._recoverable_snapshot = None
        self._recoverable_from_main = False
        if carry is not None:
            if not carry['kept']:
                # Bound to the NEW baseline now: a restart finds it.
                self._checkpoint_draft()
                self._refresh_offer()
                return
            snapshot = self._write_snapshot(path, carry['old_baseline'], carry['draft'])
            self._claim_project_id()
            if self._stale_recoverable is not None:
                self._recoverable = deepcopy(self._stale_recoverable)
                self._recoverable_snapshot = snapshot
            self.recovery_button.defaultAction().setEnabled(self._recoverable is not None)
            self._update_discard_action()
            return
        if moved and self.has_pending_edits():
            # The same project in its new folder: the edits stay in the
            # editor and are checkpointed where the project is now.
            self._checkpoint_draft()
            self._refresh_offer()
            return
        kind = self._refresh_offer()
        if kind == 'main':
            self.set_status(self.tx('Bozza disponibile: usa Recupera bozza per riprenderla.'))
        elif kind == 'snapshot':
            self.set_status(self.tx('Bozza superata da un pinout successivo disponibile: usa Recupera bozza '
                                    'per riprenderla sui dati attuali.'))

    def _refresh_offer(self):
        """Offer the next recoverable draft of the bound project; return 'main', 'snapshot' or None.

        Order: the recovery file's draft (bound to the applied baseline,
        the most recent checkpoint; or to the rows before the text-anchor
        migration; or to the renamed baseline of the last `renumber_pins`,
        carried onto the applied one) when it differs from what the editor
        shows, else the newest superseded snapshot that still changes
        something. Without a recovery file nothing is read and None returned.
        """
        path = self._recovery_path
        self._recoverable = None
        self._recoverable_snapshot = None
        self._recoverable_from_main = False
        kind = None
        if path is not None:
            from ..services.symbol_draft import load_draft
            current = self.draft_rows() if getattr(self, '_draft', None) is not None else None
            main = None
            try:
                main = load_draft(path, self._baseline)
                legacy = self._premigration_baseline
                if main is None and legacy is not None:
                    # Saved before the texts took their bottom-left anchor:
                    # bound to the rows as stored, migrated like them.
                    main = load_draft(path, legacy)
                    if main is not None:
                        main = deepcopy(main)
                        self._migrate_text_anchors(main)
                        main = None if main == self._baseline else main
                binding = self._renumbered_binding
                if main is None and binding is not None and binding != self._baseline:
                    # Rebound by `renumber_pins` to the renamed rows, then a
                    # reload brought a baseline that differs from them: the
                    # draft's edits are carried onto it, as a snapshot's are.
                    renamed = load_draft(path, binding)
                    if renamed is not None:
                        main = self._rebase_rows(binding, renamed, self._baseline)[0]
                        main = None if main == self._baseline else main
                if main is None:
                    # A crash draft numbered for pads the footprint draft had
                    # renumbered, read by a NEW process whose rows carry
                    # other numbers (open case of M7, 2026-11-19).
                    main = self._crash_draft_for_other_pads(path)
            except OSError:
                self.set_status(self.tx('Impossibile leggere la bozza di recupero.'))
            if main is not None and main != current:
                self._recoverable, self._recoverable_from_main, kind = main, True, 'main'
            else:
                self._recoverable, self._recoverable_snapshot = self._offerable_snapshot(path, current)
                kind = 'snapshot' if self._recoverable is not None else None
        self.recovery_button.defaultAction().setEnabled(self._recoverable is not None)
        self._update_discard_action()
        return kind

    def _update_discard_action(self):
        """Enable «Scarta bozza» exactly when a draft is offered."""
        action = getattr(self, 'discard_draft_action', None)
        if action is not None:
            action.setEnabled(self._recoverable is not None)

    def recover_draft(self):
        """@brief Restore the offered draft as an editable, unapplied draft.

        @note Nothing is lost by recovering: unapplied edits the editor holds
            are first kept as a superseded snapshot (`superseded_draft_paths`)
            and stay offered; if that snapshot cannot be written the recovery
            is refused. A recovered snapshot is removed only once the recovery
            file holds the recovered draft, so a failed write never loses it.
            Without a recovery file the two drafts are swapped in memory.
            Whatever else is recoverable stays offered afterwards.
        """
        if self._recoverable is None:
            return
        rows = deepcopy(self._recoverable)
        snapshot = self._recoverable_snapshot
        pending = self._pending_draft()
        if pending is not None and pending[1] == rows:
            pending = None
        if pending is not None and self._recovery_path is not None:
            if self._write_snapshot(self._recovery_path, pending[0], pending[1],
                                    **self._pads_argument(self._draft_pads)) is None:
                return
        self._recoverable = None
        self._recoverable_snapshot = None
        self._recoverable_from_main = False
        self._stale_recoverable = None
        self.recovery_button.defaultAction().setEnabled(False)
        # A recovery file is stored data too: an unknown graphic style in it
        # is repaired and named like one of the project file (`set_data`).
        repaired = list(self._repair_stored_styles(rows))
        if repaired:
            self._style_repairs = sorted(set(self._style_repairs) | set(repaired),
                                         key=lambda pin: pin_sort_key({'pin': pin}))
            self.log_message.emit(self._style_repair_notice(repaired))
        self._populate(rows)
        if snapshot is not None and self._recovery_path is not None:
            from ..services.symbol_draft import load_draft
            try:
                if load_draft(self._recovery_path, self._baseline) == self.draft_rows():
                    snapshot.unlink(missing_ok=True)
            except OSError:
                pass
        if self._recovery_path is None:
            if pending is not None:
                self._recoverable = pending[1]
            self.recovery_button.defaultAction().setEnabled(self._recoverable is not None)
            self._update_discard_action()
        else:
            self._refresh_offer()
        if self._recoverable is not None:
            self.set_status(self.tx("Bozza recuperata; un'altra bozza resta disponibile con Recupera bozza."))

    def discard_draft(self):
        """@brief Explicitly discard the offered draft: the only way an offered draft goes away unrecovered.

        @return True when an offered draft was discarded. A superseded
            snapshot file is deleted; the recovery file is deleted only when
            it holds the offered draft and the editor has no unapplied edits
            of its own (they would be checkpointed there). The next
            recoverable draft, if any, is offered.
        """
        if self._recoverable is None:
            return False
        try:
            if self._recoverable_snapshot is not None:
                self._recoverable_snapshot.unlink(missing_ok=True)
            elif self._recoverable_from_main and self._recovery_path is not None \
                    and not self.has_pending_edits():
                self._recovery_path.unlink(missing_ok=True)
        except OSError:
            self.set_status(self.tx('Bozza non salvata: verifica lo spazio e i permessi della cartella.'))
            return False
        self._stale_recoverable = None
        self._recoverable = None
        self._recoverable_snapshot = None
        self._recoverable_from_main = False
        self._refresh_offer()
        self.set_status(self.tx('Bozza scartata.'))
        return True

    def _draft_folder_missing(self, folder):
        """Tell the user, once per situation, that crash recovery is off because `folder` is gone.

        The status line carries the notice at the first skipped write only:
        repeating it at every edit would hide the editor's own messages (an
        invalid pin name, for example). The flag is cleared by a successful
        write (`_draft_folder_written`) or by binding another recovery file
        (`set_recovery_path`), after which a missing folder is told again
        (review L9, 2026-10-15).
        """
        if self._draft_folder_notice:
            return
        self._draft_folder_notice = True
        _LOG.info('Symbol draft not written: project folder %s does not exist', folder)
        self.set_status(self.tx(DRAFT_FOLDER_MISSING))

    def _draft_folder_written(self):
        """A draft file was written again: withdraw the missing-folder notice if it is still shown."""
        if not self._draft_folder_notice:
            return
        self._draft_folder_notice = False
        if self.status.text() == self.tx(DRAFT_FOLDER_MISSING):
            self.set_status('')

    def _checkpoint_draft(self, rows=None, dirty=None):
        """Write the unapplied draft to the recovery file; never lose an offered draft doing so.

        `rows` is a private copy of the current draft and `dirty` whether it
        differs from the baseline, when the caller has them (`_changed`);
        otherwise both are read here.

        An offered draft that only the recovery file holds would be
        overwritten by the checkpoint: it is first kept as a superseded
        snapshot (bound to the applied baseline) and the offer is
        re-evaluated, so editing instead of pressing «Recupera bozza» never
        retires it; only `recover_draft` or `discard_draft` do.
        """
        if self._recovery_path is None or self._applying or self._gesture_before is not None:
            return
        # Part of an auto-repeated key: written when the repeat ends; a
        # write that goes on holds the whole draft, deferred steps included.
        if not self._checkpoint.request():
            return
        from ..services.symbol_draft import save_draft
        if rows is None:
            rows = self.draft_rows()
            dirty = rows != self._baseline
        try:
            if dirty:
                offered = self._recoverable is not None
                if not offered and self._stale_recoverable is None and self._checkpoint_unchanged(rows):
                    # The file already holds exactly these rows on this
                    # baseline (a cancelled drag restored them, review
                    # 2026-10-29, C5): no second write and fsync.
                    return
                if offered and self._recoverable_snapshot is None:
                    # Held by the recovery file (overwritten now) or only in
                    # memory: give it a file of its own first.
                    if self._write_snapshot(self._recovery_path, deepcopy(self._baseline),
                                            deepcopy(self._recoverable),
                                            **self._pads_argument(self._draft_pads)) is None:
                        return
                if not save_draft(self._recovery_path, self._baseline, rows,
                                  **self._pads_argument(self._draft_pads)):
                    # The project folder is gone (renamed or deleted): no
                    # ghost folder is created for the draft (audit L3,
                    # 2026-10-15); the edits stay in the editor.
                    self._draft_folder_missing(self._recovery_path.parent)
                    return
                self._draft_folder_written()
                self._remember_checkpoint(rows)
                self._claim_project_id()
                self._stale_recoverable = None
                if offered:
                    self._refresh_offer()
            elif self._recoverable is None:
                self._recovery_path.unlink(missing_ok=True)
        except OSError:
            self.set_status(self.tx('Bozza non salvata: verifica lo spazio e i permessi della cartella.'))

    def _file_signature(self):
        """(size, mtime in ns) of the recovery file, None when it cannot be read."""
        try:
            info = self._recovery_path.stat()
        except (OSError, AttributeError):
            return None
        return info.st_size, info.st_mtime_ns

    def _remember_checkpoint(self, rows):
        """Record what the recovery file was just written with (`_checkpoint_unchanged`)."""
        signature = self._file_signature()
        self._last_checkpoint = None if signature is None else (
            self._recovery_path, signature, self._baseline, rows, self._draft_pads)

    def _checkpoint_unchanged(self, rows):
        """True when the recovery file is still the one this tab last wrote, with these rows and baseline.

        The file's size and modification time must be the ones recorded
        right after the write: any other writer (a snapshot, another
        project's write, a deletion by Applica or «Scarta») changes them, and
        the checkpoint is then written again. A false negative only costs a
        write; a false positive would lose a draft, hence every field is
        compared.
        """
        memo = self._last_checkpoint
        if memo is None:
            return False
        path, signature, baseline, written, pads = memo
        # The pads the rows are numbered for are part of what the file holds:
        # told later (`set_draft_pads`), they are written with the next checkpoint.
        return (path == self._recovery_path and baseline == self._baseline and written == rows
                and pads == self._draft_pads and signature == self._file_signature())

    def _key_action(self, action):
        """@brief Run the handler of a key shortcut of the view; an auto-repeated key defers the draft write.

        @param action Callable doing the edit (nudge, rotate, undo, paste...).
        @note GUARANTEE (2026-10-17): holding an arrow (or any key of the
            view) used to write and fsync the recovery file on every repeat.
            Now only the steps of the repeat in progress are held back: the
            first, real press writes as before, every repeat updates the
            editor without writing, and the draft is written once when the
            repeat ends (real key release, focus leaving the view, view
            hidden, the tab closed with its window) or as soon as any other
            edit writes it (that write holds the whole draft). A crash in the
            middle of a held key loses at most the repeats of that key since
            its press; no other edit is ever deferred, because the deferral is
            scoped to the handler of the auto-repeated key event itself
            (`DeferredCheckpoint.run`, the runner of every view shortcut).
        """
        self._checkpoint.run(action)

    def review_issues(self):
        """@brief Report invalid geometry, missing names, unreviewed roles and overlapping labels.

        @return List of translated issue strings, empty when nothing is wrong.
        """
        return [item[1] for item in self.review_issue_items()]

    def review_issue_items(self):
        """@brief The findings of `review_issues` with their KIND.

        @return [(kind, translated text, pins)], kind one of «geometry»,
            «missing_name», «electrical_type», «hidden_power_pin»,
            «text_overlap»; `pins` the pin
            numbers concerned (empty for «geometry»). The component check
            drops the kinds it reports per row by kind, never by comparing
            translated texts, and folds the overlaps into one row by their
            pins (review 2026-11-14).
        @note «hidden_power_pin» (`symbol.lone_hidden_power_pins`): a supply
            pin that is hidden and not part of a stack is written as a
            hidden `power_in`/`power_out` pin nothing can be wired to. It is
            a WARNING with its remedy, never a refusal, and the type is not
            rewritten: a user may hide a pin on purpose («Pin nascosto»).
        """
        issues = []
        rows = self.draft_rows()
        if not rows or self._symbol is None or self._error:
            issues.append(('geometry', self.tx('Geometria o corrispondenza pin non valida.'), ()))
        for row in rows:
            number = str(row.get('pin', ''))
            if not str(row.get('name') or '').strip():
                issues.append(('missing_name', f"{self.tx('Nome mancante')}: {number}", (number,)))
            if self._type_unconfirmed(row):
                issues.append(('electrical_type', f"{self.tx('Tipo elettrico da verificare')}: {number}",
                               (number,)))
        for number in lone_hidden_power_pins(self._symbol) if self._symbol is not None else ():
            issues.append(('hidden_power_pin', self.tx(
                'Pin di alimentazione {pin} nascosto e non impilato: non si può collegare nello schema. '
                'Togli «Pin nascosto» nelle proprietà del pin (E) oppure impilalo su un pin visibile con lo '
                'stesso nome («Impila i pin selezionati» nel menu del pin).').format(pin=number), (number,)))
        overlaps = set()
        for index, (number, rect) in enumerate(self._text_bounds):
            for other, other_rect in self._text_bounds[index + 1:]:
                if number != other and rect.intersects(other_rect):
                    overlaps.add(tuple(sorted((number, other))))
        for first, second in sorted(overlaps):
            issues.append(('text_overlap', f"{self.tx('Testi sovrapposti')}: {first}, {second}",
                           (first, second)))
        return issues

    def show_review(self, exporting=False):
        """@brief Display symbol findings and return whether export may continue.

        @param exporting True when called before an export: no issues skip the
            dialog, and the user may choose «Esporta comunque».
        @return True when export may continue (no issues, or accepted by the user).
        """
        issues = self.review_issues()
        if exporting and not issues:
            return True
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tx('Controlla simbolo'))
        dialog.resize(520, 380)
        layout = QVBoxLayout(dialog)
        entries = QListWidget()
        entries.addItems(issues or [self.tx('Nessun problema rilevato.')])
        layout.addWidget(entries)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel if exporting else QDialogButtonBox.StandardButton.Close)
        if exporting:
            proceed = buttons.addButton(self.tx('Esporta comunque'), QDialogButtonBox.ButtonRole.AcceptRole)
            proceed.clicked.connect(dialog.accept)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tx('Annulla'))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()

    def confirm_export_review(self):
        """@brief Require acceptance of outstanding symbol findings before export.

        @return True when export may continue.
        """
        return self.show_review(exporting=True)

    def rows(self):
        """@brief Return independent applied rows for persistence/export.

        @return Deep copy of the applied baseline rows (list of dicts).
        """
        return deepcopy(self._baseline)

    def use_pin_type_suggestions(self, proposals):
        """@brief One undoable draft operation, preserving all pin and body geometry.

        @param proposals Iterable of dicts with 'pin', 'electrical_type',
            'source' and 'reason'; types outside ELECTRICAL_TYPES are ignored.
        """
        rows = self.draft_rows()
        by_number = {str(p['pin']): p for p in proposals}
        for row in rows:
            proposal = by_number.get(str(row['pin']))
            if proposal and proposal['electrical_type'] in ELECTRICAL_TYPES:
                row['electrical_type'] = proposal['electrical_type']
                row['electrical_type_reviewed'] = True
                row['electrical_type_evidence'] = {'source': proposal['source'], 'reason': proposal['reason']}
                # A declared rail does not outlive a power type (`_type_changed`).
                if row['electrical_type'] not in POWER_PIN_TYPES:
                    row.pop(PIN_RAIL_KEY, None)
        self._populate(rows)

    def set_functional_symbol(self, available: bool, active: bool) -> None:
        """@brief Show the state of the «Simbolo funzionale» toggle without emitting it.

        @param available True when the project's pins declare functions a
            functional symbol can be composed from (the button is enabled).
        @param active True when the composed symbol is in use.
        """
        action = self.functional_button.defaultAction()
        blocked = action.blockSignals(True)
        action.setEnabled(bool(available))
        action.setChecked(bool(available) and bool(active))
        action.blockSignals(blocked)

    def _functional_toggled(self, checked: bool) -> None:
        """Forward the user's toggle to the owner, who recomposes or strips the layout."""
        self.functional_symbol_toggled.emit(bool(checked))

    def _fill_glyph_combo(self):
        """Fill the palette selector from the catalogue, keeping the chosen entry."""
        from ..generators.symbol_glyphs import catalogue
        current = self.glyph_combo.currentData()
        blocked = self.glyph_combo.blockSignals(True)
        self.glyph_combo.clear()
        for glyph in catalogue():
            self.glyph_combo.addItem(self.tx(glyph.label), glyph.key)
        index = self.glyph_combo.findData(current)
        self.glyph_combo.setCurrentIndex(max(0, index))
        self.glyph_combo.blockSignals(blocked)

    def _fill_palette(self):
        """Rebuild the palette panel from the catalogue (language change)."""
        self.palette.rebuild()

    def palette_actions(self):
        """@brief The element actions of the palette, in order.

        @return List of QAction objects (see PalettePanel.actions).
        """
        return self.palette.actions()

    def _palette_chosen(self, key):
        """@brief A palette icon was clicked: choose that element and arm the placement."""
        index = self.glyph_combo.findData(key)
        if index >= 0:
            self.glyph_combo.setCurrentIndex(index)
        self._start_placing()

    def _graphics(self, rows=None):
        """The placed glyphs the draft carries (validated), [] when none or malformed."""
        from ..generators.symbol_glyphs import symbol_graphics
        notes = []
        try:
            graphics = symbol_graphics(self.draft_rows() if rows is None else rows, notes)
        except ValueError:
            return []
        # A record dropped or converted on load (an old collinear arc, second
        # review 2026-11-03) is said once, not at every redraw.
        reported = self.__dict__.setdefault("_reported_graphic_notes", set())
        for note in notes:
            text = str(note)
            if text not in reported:
                reported.add(text)
                self.set_status(text)
        return graphics

    def _property_texts(self):
        """The texts of Reference and Value as KiCad shows them (`property_texts`)."""
        return property_texts(self._reference, self._name)

    def _chosen_properties(self, rows):
        """The positions the rows carry (`symbol_property_positions`), {} when malformed."""
        try:
            return symbol_property_positions(rows)
        except ValueError:
            return {}

    def _property_positions(self, rows, symbol):
        """Bottom-left anchors of Reference and Value, mm: the rows' choice, else the file's defaults.

        Exactly the points `serialize_symbol` writes (`property_anchors`):
        centres (defaults, projects saved before 2026-10-16) are converted
        with the current texts, anchors are used as stored.
        """
        return property_anchors(symbol, self._property_texts(), self._chosen_properties(rows))

    @staticmethod
    def _with_properties(rows, positions):
        """Rows with `symbol_properties` set to the same mapping on every row (like `symbol_body`).

        `positions` are bottom-left anchors: the mapping is marked
        PROPERTY_ANCHOR_BOTTOM_LEFT, so they are never converted again.
        """
        rows = copy_rows(rows)
        mapping = {key: [round(x, 4), round(y, 4)] for key, (x, y) in positions.items()}
        mapping[PROPERTY_ANCHOR_FIELD] = PROPERTY_ANCHOR_BOTTOM_LEFT
        for row in rows:
            row[PROPERTIES_KEY] = copy_rows(mapping)
        return rows

    @staticmethod
    def _with_graphics(rows, graphics):
        """Rows with `symbol_graphics` set to the same list on every row (like `symbol_body`).

        One copy of `graphics` is made and every row references that very
        list object (review 2026-10-29, C1): the rows must agree anyway
        (`symbol_glyphs.symbol_graphics`), and `copy_rows` keeps the sharing,
        so later copies of the draft cost O(pins + elements). On disk each
        row still carries the list (JSON writes it per row), as before.
        """
        rows = copy_rows(_without_graphics(rows))
        shared = copy_rows(graphics)
        for row in rows:
            row['symbol_graphics'] = shared
        return rows

    @staticmethod
    def _share_graphics(rows):
        """Make every row of `rows` reference ONE `symbol_graphics` list when all rows hold equal lists.

        Rows read from a file or a draft (one list per row, the on-disk
        format) are normalised in place to the shared form `_with_graphics`
        produces, so that copying them is O(pins + elements). Rows whose
        lists differ (malformed: `symbol_graphics` reports them) are left
        untouched. Returns `rows`.
        """
        lists = [row['symbol_graphics'] for row in rows
                 if isinstance(row, dict) and isinstance(row.get('symbol_graphics'), list)]
        if len(lists) > 1 and all(entry is lists[0] or entry == lists[0] for entry in lists[1:]):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get('symbol_graphics'), list):
                    row['symbol_graphics'] = lists[0]
        return rows

    @property
    def theme(self):
        """@brief The colour table of the canvas in use (see CANVAS_THEMES).

        @return Dict mapping colour roles to hex colour strings.
        """
        return CANVAS_THEMES[self._theme_key]

    def set_kicad_colors(self, enabled):
        """@brief Draw the preview with KiCad's schematic colours (True) or the app's (False).

        @param enabled True for the KiCad scheme.
        @note Display only: the exported symbol keeps «fill background» and
            takes the colours of the schematic's own theme in KiCad. Emits
            `theme_changed` once the preview is redrawn.
        """
        self._theme_key = 'kicad' if enabled else 'dark'
        # Remembered in the bound configuration (no-op while restoring or unbound).
        self._save_setting(CONFIG_CANVAS_THEME, 'light' if enabled else 'dark')
        self.view.theme = self.theme
        self.view.setBackgroundBrush(QColor(self.theme['canvas']))
        self.view.viewport().update()
        action = self.theme_button.defaultAction()
        if action.isChecked() != bool(enabled):
            blocked = action.blockSignals(True)
            action.setChecked(bool(enabled))
            action.blockSignals(blocked)
        self._draw(self._symbol)
        self.theme_changed.emit()

    def _tool_chosen(self, key):
        """A palette tool click: the wire, one of the shape tools, or "" for Select.

        Select (or a click on the active drawing tool, which the grid turns
        into Select) disarms whatever click tool or glyph placing is armed.
        """
        if key == 'wire':
            self.start_wire()
        elif not key:
            self.select_tool()
        else:
            self.start_shape(key)

    def select_tool(self):
        """@brief Back to Select: disarm the armed click tool and cancel a glyph placing.

        @note Nothing armed: nothing changes (no redraw, no status change).
        """
        if self.view.placing:
            self.view.placing = False
            self._place_requested(None)
        if self._collector.armed:
            self._router.disarm()
        self._uncheck_tool_buttons()

    # ── Click tools: the tab is the host of the shared state machine ──────────

    #: The wire tool: open-ended, never persistent, no polygon close. A drag does not
    #: add a point (a polyline would get a second vertex per drag, plan decision C1).
    _WIRE_SPEC = ToolSpec('wire', drag_adds_release_point=False)

    @staticmethod
    def _shape_spec(key):
        """@brief The `ToolSpec` of a shape tool of SHAPE_TOOLS.

        @param key Tool key: line, rectangle, circle, arc, bezier or text.
        @return The spec: the click count of the tool (0 = open-ended line or
            polygon), a close rule for the open-ended tools (a click on the
            first point closes from four points, i.e. three vertices), at
            least three points for the polygon (plan D1, the footprint's
            spec), and persistence for every tool but the text (the text
            inserts through a dialog and is one-shot). A press-move-release
            drag adds the release point, so a drag draws a rectangle, a
            circle or a line like in the footprint preview (plan decision C1).
        """
        from ..generators.symbol_glyphs import shape_tool
        count = shape_tool(key)[3]
        return ToolSpec(key, count=count, close_after=4 if count == 0 else 0,
                        persistent=key != 'text', drag_adds_release_point=True,
                        min_points=3 if key == 'polygon' else 0)

    @property
    def _wire_points(self):
        """@brief The points of the wire being drawn, [] when no wire is armed.

        @return A copy of the collector's points: `[x, y]` (symbol mm) for a free grid
            point, `{"x", "y", "anchor"}` for a point attached to a pin end or terminal.
        """
        collector = getattr(self, '_collector', None)
        if collector is None or collector.spec is None or collector.spec.key != 'wire':
            return []
        return collector.points

    @property
    def _shape_points(self):
        """@brief The clicked points of the shape being drawn, `(x, y)` in symbol mm; [] when none.

        @return A copy of the collector's points.
        """
        collector = getattr(self, '_collector', None)
        if collector is None or collector.spec is None or collector.spec.key in ('wire', MEASURE_KEY):
            return []
        return collector.points

    @property
    def _shape_tool(self):
        """@brief Key of the armed shape tool (SHAPE_TOOLS), None for the wire or no tool.

        @return The tool key or None.
        """
        collector = getattr(self, '_collector', None)
        if collector is None or collector.spec is None or collector.spec.key in ('wire', MEASURE_KEY):
            return None
        return collector.spec.key

    def _uncheck_tool_buttons(self):
        """@brief Show every click tool (wire button, palette tools) as inactive."""
        from ..generators.symbol_glyphs import SHAPE_TOOLS
        self.wire_button.defaultAction().setChecked(False)
        self.palette.set_tool_checked('wire', False)
        if hasattr(self, 'measure_button'):
            self.measure_button.defaultAction().setChecked(False)
        for key, _label, _kind, _count in SHAPE_TOOLS:
            self.palette.set_tool_checked(key, False)
        self.palette.show_outside_tool(False)

    # ── Measuring tool (shared `canvas_measure`, plan docs/canvas-measure-plan.md) ──

    def toggle_measure(self):
        """@brief «Misura»: arm the measuring tool, or disarm it when armed.

        @return True when the tool is armed afterwards.
        @note Arming ends any armed wire, shape tool or glyph placing first
            (one armed tool at a time); the measures already shown stay.
        """
        if self._measure.armed:
            self._router.disarm()
        elif self._symbol is not None:
            self.view.placing = False
            self._arming = True
            try:
                self._router.arm(MEASURE_SPEC)
            finally:
                self._arming = False
        armed = self._measure.armed
        self.measure_button.defaultAction().setChecked(armed)
        return armed

    def clear_measures(self):
        """@brief «Cancella misure»: remove every measure (the tool stays as it is).

        @return True when there was something to clear.
        """
        return self._measure.clear()

    def _measures_changed(self, count):
        """Enable «Cancella misure» while measures exist."""
        button = getattr(self, 'clear_measures_button', None)
        if button is not None:
            button.defaultAction().setEnabled(count > 0)

    @staticmethod
    def _measure_targets(symbol):
        """@brief What the measuring tool snaps to in a laid-out symbol, in scene units.

        @param symbol The `SymbolLayout` drawn, or None.
        @return `SnapTargets`: every pin connection point (the OUTER end, where
            KiCad connects a wire; label = pin number) with a round hit area of
            PIN_MEASURE_HIT_MM, and the corners and edges of the body
            rectangle; empty without a symbol.
        """
        if symbol is None:
            return SnapTargets()
        s = SCENE_UNITS_PER_MM
        centres = tuple((float(p.x) * s, -float(p.y) * s, str(p.pin.number),
                         circle_polygon(float(p.x) * s, -float(p.y) * s, PIN_MEASURE_HIT_MM * s))
                        for p in symbol.pins)
        w, h = symbol.width * s / 2, symbol.height * s / 2
        corners, edges = SnapTargets.rectangle(-w, -h, w, h)
        return SnapTargets(centres=centres, corners=corners, edges=edges)

    def _sync_measures(self, symbol):
        """After a redraw: draw the measures again, or drop them when the geometry changed.

        An invalid draft (`symbol` None) keeps the measures (`MeasureTool.sync(None)`).
        The targets are rebuilt only when the pin positions or the body size
        changed: `_draw` runs on every edit, and the pin hit circles are not
        free for a large symbol.
        """
        measure = getattr(self, '_measure', None)
        if measure is None:
            return
        if symbol is None:
            measure.sync(None)
            return
        key = (symbol.width, symbol.height, tuple((p.pin.number, p.x, p.y) for p in symbol.pins))
        cached = getattr(self, '_measure_targets_cache', None)
        if cached is None or cached[0] != key:
            cached = self._measure_targets_cache = (key, self._measure_targets(symbol))
        measure.sync(cached[1])

    def start_wire(self):
        """@brief Arm the wire tool: every click adds a point until the wire is closed."""
        if self._symbol is None:
            self.wire_button.defaultAction().setChecked(False)
            return
        self.view.placing = False
        self._arming = True
        try:
            self._router.arm(self._WIRE_SPEC)
        finally:
            self._arming = False

    def tool_armed(self, spec):
        """@brief Host callback: a click tool was armed; show it as active and print its hint.

        @param spec The armed `ToolSpec` (`wire`, a shape tool or the measuring tool).
        """
        self._uncheck_tool_buttons()
        if spec.key == MEASURE_KEY:
            self.measure_button.defaultAction().setChecked(True)
            self.palette.show_outside_tool(True)
            # The next step, like the footprint's ruler (review P4).
            self.set_status(self.tx(step_hint(MEASURE_KEY, 0)))
        elif spec.key == 'wire':
            self.wire_button.defaultAction().setChecked(True)
            self.palette.set_tool_checked('wire', True)
            self.palette.show_outside_tool(True)
            self._show_step_hint(spec, [])
        else:
            self.palette.set_tool_checked(spec.key, True)
            self._show_step_hint(spec, [])

    def _show_step_hint(self, spec, points):
        """@brief Print the next step of the armed wire or shape tool on the status line (plan A4).

        @param spec The armed tool (not the measuring tool, which keeps its own text).
        @param points The points collected so far.
        @note The line may close on its first point once a click there would
            reach the close rule (`ToolSpec.close_after`), so its hint says so.
        """
        count = len(points)
        closable = bool(spec.close_after) and count + 1 >= spec.close_after
        self.set_status(self.tx(step_hint(spec.key, count, closable=closable)))

    def tool_disarmed(self, spec):
        """@brief Host callback: the tool ended and nothing replaced it; show every tool as inactive.

        @param spec The tool that ended; the measuring tool also drops its markers.
        """
        if spec.key == MEASURE_KEY:
            self._measure.disarmed()
        # No tool, no snapped kind (review S5): the next tool starts clean.
        self._last_snap = None
        self._uncheck_tool_buttons()
        self._clear_snap_marker()
        self._wire_cursor_item = None
        # A tool ended through the direct API (`finish_wire`) did not pass through a router
        # event, which is where the router unsets its cursor.
        viewport = self.view.viewport()
        if viewport.cursor().shape() == Qt.CursorShape.CrossCursor:
            viewport.unsetCursor()

    def tool_points_changed(self, spec, points):
        """@brief Host callback: the collected points changed (or the tool was armed); redraw the dots.

        @param spec The armed tool.
        @param points A copy of the collected points.
        @note A tool that stays armed after a commit or a refusal does not redraw
            here: `tool_finished` has just redrawn the scene (`_stay_redraw_done`).
            The measuring tool redraws only its own markers (no `_draw`).
        """
        if spec.key == MEASURE_KEY:
            self._measure.points_changed(points)
            # The next step after each point and after Backspace (review P4).
            self.set_status(self.tx(step_hint(MEASURE_KEY, len(points))))
            return
        if self._stay_redraw_done and not points:
            # The commit (or refusal) text stays on the status line: it is a result.
            self._stay_redraw_done = False
            return
        self._stay_redraw_done = False
        self._draw(self._symbol)
        if self._symbol is not None:
            # The next step after each collected point and after Backspace (contract 12).
            self._show_step_hint(spec, points)

    def tool_preview_changed(self, spec, points, preview):
        """@brief Host callback: the pointer moved to another point; reshape the rubber band IN PLACE.

        @param spec The armed tool.
        @param points A copy of the collected points.
        @param preview The points a click at the pointer would append; [] when none.
        @note No `_draw`: moving the pointer redraws nothing (a perf contract,
            tests/test_symbol_clicktool_parity.py).
        """
        if spec.key == MEASURE_KEY:
            self._measure.preview_changed(points, preview)
            return
        self._reshape_band(points, preview)
        if spec.key == 'wire':
            # The wire attaches to pin ends by its own rule and draws no typed
            # marker (review S5): only the object-snapping shape tools do.
            self._clear_snap_marker()
        else:
            self._show_snap_marker(preview)

    def _show_snap_marker(self, preview):
        """@brief Show the typed marker of the object the hovered point caught, or none (plan B4).

        @param preview The points a click at the pointer would append; [] clears the marker.
        @note The marker is drawn only when the last snap (`_last_snap`, set by
            `tool_snap_ex`) caught an object AT the previewed point; a grid or
            free point shows none. Items are found again by their tag, so a
            scene cleared by `_draw` leaves nothing dangling.
        """
        self._clear_snap_marker()
        last = self._last_snap
        if not preview or last is None or tuple(preview[-1]) != last[0]:
            return
        (x, y), kind = last
        # Built in Python (`make_snap_marker_items`): the wrappers report their
        # deletion when `_draw` clears the scene, so keeping them is safe.
        self._marker_items = make_snap_marker_items(kind, x * SCENE_UNITS_PER_MM, -y * SCENE_UNITS_PER_MM,
                                                    tag=SNAP_MARKER_TAG, scene=self.view.scene())
        self._marker_shown = (kind, x, y)

    def _clear_snap_marker(self):
        """@brief Remove the typed snap marker from the scene (disarm, leave, a new hover).

        @note O(1): the tab keeps its marker items instead of scanning the scene
            on every hover change (`remove_snap_markers` stays the fallback for
            a scene whose items were not tracked).
        """
        self._marker_shown = None
        items, self._marker_items = getattr(self, '_marker_items', []), []
        for item in items:
            if not sip.isdeleted(item) and item.scene() is not None:
                item.scene().removeItem(item)

    def snap_marker(self):
        """@brief The typed snap marker on the scene (tests and diagnostics).

        @return (kind, x mm, y mm) of the marker shown, or None when the scene
            holds no marker of this tab (removed, or cleared by a redraw).
        """
        from .canvas_snap_marker import SNAP_MARKER_ROLE
        shown = getattr(self, '_marker_shown', None)
        if shown is None or sip.isdeleted(self.view):
            return None
        present = any(item.data(SNAP_MARKER_ROLE) == SNAP_MARKER_TAG for item in self.view.scene().items())
        return shown if present else None

    def _reshape_band(self, points, preview):
        """@brief Set the rubber band path from the collected points and the preview.

        @param points Collected points of the armed tool.
        @param preview The points a click would append (the wire's corner included); [] for none.
        """
        item = self._wire_cursor_item
        collector = getattr(self, '_collector', None)
        if item is None or sip.isdeleted(item) or not points or collector is None or collector.spec is None:
            return
        if collector.spec.key == 'wire':
            # The band runs from the last wire point to the points a click would
            # append, with the same constraint as the click (corner included).
            from PyQt6.QtGui import QPainterPath
            lx, ly = self._xy(points[-1])
            path = QPainterPath(QPointF(lx * SCENE_UNITS_PER_MM, -ly * SCENE_UNITS_PER_MM))
            for x, y in map(self._xy, preview):
                path.lineTo(x * SCENE_UNITS_PER_MM, -y * SCENE_UNITS_PER_MM)
            item.setPath(path)
        else:
            item.setPath(self._outline_path(self._shape_outline(list(points) + list(preview)),
                                            SCENE_UNITS_PER_MM))

    def tool_snap(self, spec, point, free, points):
        """@brief Host callback: the points a click (or a hover) at a scene point would append.

        @param spec The armed tool.
        @param point Scene position (QPointF).
        @param free True for Shift: no object snap, no angle constraint, no wire corner.
        @param points Tuple of the points collected so far.
        @return As `tool_snap_ex` with the collector's current angle mode (the
            collector calls `tool_snap_ex` itself; this stays for the protocol).
        """
        return self.tool_snap_ex(spec, point, free, points, self._collector.angle_mode)

    def tool_snap_ex(self, spec, point, free, points, angle_mode):
        """@brief Host callback: the snapped point(s) a click or a hover would append, with the angle mode.

        @param spec The armed tool.
        @param point Scene position (QPointF).
        @param free True for Shift (plan A8): no object snap and no angle
            constraint; the drawing grid still applies when its snap is on.
            For the wire, Shift frees the segment from the orthogonal rule.
        @param points Tuple of the points collected so far.
        @param angle_mode One of `canvas_clicktools.ANGLE_MODES`; applied to the
            segment from the previous point of a line or polygon only.
        @return The wire's snapped point(s) (anchor, corner); for a shape one
            point: the object snapped within `OBJECT_SNAP_REACH_PX` when the
            toggle is on, else the angle-constrained, grid-rounded point;
            [] when the draft is invalid (nothing is drawn, so a point would be
            invisible) or when a wire point repeats the last one.
        @note Priority: an object within reach wins over the angle mode and the
            grid (the user aimed at it); then the angle mode; then the grid.
            The wire keeps its own orthogonal rule (deliberate difference §4).
        """
        # Reset first (review S5): a measure, a wire or an invalid draft snaps to
        # no typed hot point, so neither `tool_snap_kind` nor the marker may
        # report the kind of an earlier shape hover.
        self._last_snap = None
        if self._symbol is None:
            return []
        if spec.key == MEASURE_KEY:
            return self._measure.snap(point, free, points)
        x, y = point.x() / SCENE_UNITS_PER_MM, -point.y() / SCENE_UNITS_PER_MM
        if spec.key == 'wire':
            return self._next_wire_points(x, y, free, points)
        if not free and self._object_snap:
            hit = self._object_snap_at(x, y, points)
            if hit is not None:
                snapped = (round(hit.x, 4), round(hit.y, 4))
                self._last_snap = (snapped, hit.kind)
                return [snapped]
        if not free and points and spec.key in ANGLE_CONSTRAINED_TOOLS and angle_mode != ANGLE_FREE:
            return [self._constrained_point(points[-1], x, y, angle_mode)]
        return [self._grid_point(x, y)]

    def tool_snap_kind(self):
        """@brief Host callback: the kind of hot point the last `tool_snap_ex` snapped to.

        @return The object-snap kind ("pad", "endpoint", ...) of the last shape
            snap, or None for a grid, angle-constrained, free, wire or measure
            point. Lets the collector re-emit the preview when only the kind
            changed on the same point, so the marker is never stale (review M5).
        """
        last = self._last_snap
        return None if last is None else last[1]

    def _constrained_point(self, anchor, x, y, mode):
        """@brief The pointer constrained to the angle mode from `anchor`, then put on the grid along that ray.

        @param anchor (x, y) previous point, symbol mm.
        @param x Pointer X, symbol mm.
        @param y Pointer Y, symbol mm.
        @param mode 90 or 45 (`draw_constraints.AngleMode` value).
        @return (x, y) rounded to 0.0001 mm. The run along each axis is a whole
            number of grid steps (0.01 mm with the grid snap off), the same on
            both axes for a diagonal: the result stays exactly on the allowed
            ray, and on the grid whenever the anchor is.
        @note The ONE rule of both tabs (`draw_constraints.constrain_to_grid`,
            plan contract 13); only the step choice is this tab's.
        """
        step = self._grid_mm if self._snap else 0.01
        return tuple(constrain_to_grid((float(anchor[0]), float(anchor[1])), (x, y), mode, step, ndigits=4))

    def _object_snap_reach_mm(self):
        """@brief `OBJECT_SNAP_REACH_PX` converted to symbol mm at the current zoom (a UI reach)."""
        px_per_mm = abs(self.view.transform().m11()) * SCENE_UNITS_PER_MM
        return OBJECT_SNAP_REACH_PX / px_per_mm if px_per_mm > 0 else 0.0

    def _object_snap_at(self, x, y, points):
        """@brief The hot point under the pointer: the drawing's index, or a point of the tool being drawn.

        @param x Pointer X, symbol mm.
        @param y Pointer Y, symbol mm.
        @param points The points the armed tool collected (they close a polygon).
        @return An `object_snap.SnapResult`, or None when nothing is within reach.
        @note The ONE classifier of both tabs (`object_snap.snap_point`): the
            collected points but the last are endpoints competing by priority
            then distance (an exact tie goes to the drawing); the last one is
            the segment's anchor and never a candidate.
        """
        reach = self._object_snap_reach_mm()
        if reach <= 0:
            return None
        return object_snap.snap_point(self._snap_index(), [tuple(p) for p in points], x, y, reach)

    def _snap_index(self):
        """@brief The object-snap index of the current drawing, built once per drawing revision.

        @return An `object_snap.SnapIndex`. Rebuilt only when the draft or the
            layout object changed (every commit, undo and load replaces them),
            never per mouse move.
        """
        cached = self._snap_cache
        if cached is not None and cached[0] is self._draft and cached[1] is self._symbol:
            return cached[2]
        index = object_snap.SnapIndex(*self._snap_candidates())
        self._snap_cache = (self._draft, self._symbol, index)
        return index

    def _snap_candidates(self):
        """@brief Hot points and intersections of the drawn symbol, symbol mm (plan B3).

        @return (candidates, segments): pin outer and inner ends and element
            terminal ends (kind "pad", the connection points), the vertices,
            midpoints, corners, centres and quadrants of every drawn primitive
            (glyphs, shapes and wires), the body rectangle's corners, side
            midpoints and centre, then the intersections of all straight
            segments (pairwise, uncapped: `object_snap.intersections`).
            The segments list is empty: edge snapping (the foot of the
            perpendicular on any line) is left out on purpose, it would pull
            nearly every click near a stroke off the drawing grid.
        """
        from ..generators.symbol_glyphs import (TERMINAL_ENDS, is_wire, pin_inner_ends, placed_primitives,
                                                placed_terminals, terminal_end)
        symbol = self._symbol
        candidates = []
        segments = []
        if symbol is None:
            return candidates, segments
        inner = pin_inner_ends(symbol)
        for placed in symbol.pins:
            number = str(placed.pin.number)
            owner = ('pin', number)
            candidates += object_snap.points([(placed.x, placed.y)], object_snap.PAD, owner)
            if number in inner:
                candidates += object_snap.points([inner[number]], object_snap.PAD, owner)
        half_w, half_h = symbol.width / 2, symbol.height / 2
        candidates += object_snap.rectangle((-half_w, -half_h), (half_w, half_h), ('body',))
        segments_for_crossings = object_snap.rectangle_segments((-half_w, -half_h), (half_w, half_h), ('body',))
        graphics = self._graphics(self._draft)
        for index, instance in enumerate(graphics):
            owner = ('graphic', index)
            if not is_wire(instance):
                for terminal in placed_terminals(instance):
                    candidates += object_snap.points([terminal_end(terminal, end) for end in TERMINAL_ENDS],
                                                     object_snap.PAD, owner)
            for primitive in placed_primitives(instance, graphics, inner):
                pts = [(float(px), float(py)) for px, py in primitive.points]
                if primitive.kind == 'polyline' and len(pts) >= 2:
                    closed = len(pts) > 2 and pts[0] == pts[-1]
                    vertices = pts[:-1] if closed else pts
                    candidates += object_snap.polyline(vertices, closed, owner)
                    segments_for_crossings += object_snap.polyline_segments(vertices, closed, owner)
                elif primitive.kind == 'rectangle' and len(pts) == 2:
                    candidates += object_snap.rectangle(pts[0], pts[1], owner)
                    segments_for_crossings += object_snap.rectangle_segments(pts[0], pts[1], owner)
                elif primitive.kind == 'circle' and pts:
                    candidates += object_snap.circle(pts[0], primitive.radius, owner)
                elif primitive.kind == 'arc' and len(pts) == 3:
                    candidates += object_snap.arc(pts[0], pts[1], pts[2], owner)
                elif primitive.kind == 'bezier' and len(pts) == 4:
                    # The curve's own ends; the control points are not on the drawing.
                    candidates += object_snap.points([pts[0], pts[3]], object_snap.ENDPOINT, owner)
        candidates += object_snap.intersections(segments_for_crossings)
        return candidates, segments
    def tool_refused(self, spec, reason):
        """@brief Host callback: a click added nothing (a repeated point).

        @param spec The armed tool.
        @param reason `canvas_clicktools.REFUSED_COINCIDENT`.
        @note The refusal is reported on the status line (plan decision C3), except
            with an invalid draft, where nothing is drawn and every click is ignored.
        """
        if self._symbol is not None:
            status = self.tx('Punto coincidente con il precedente.')
            if spec.key == MEASURE_KEY:
                status += ' ' + self.tx('Scegli un altro punto da misurare.')
            self.set_status(status)

    def tool_finished(self, spec, points, commit):
        """@brief Host callback: the tool ended; commit the points as a wire or a shape, or abandon them.

        @param spec The tool that ended.
        @param points The collected points.
        @param commit False abandons the points.
        @return True when the shape tool stays armed (a persistent shape, or a shape
            that could not be made); False for the wire, the text and every abandon.
            The measuring tool stays armed after a measure (`MeasureTool.finished`).
        """
        if spec.key == MEASURE_KEY:
            return self._measure.finished(points, commit)
        self._wire_cursor_item = None
        self._finish_result = False
        if spec.key == 'wire':
            self._commit_wire(points, commit)
            return False
        return self._commit_shape(spec.key, points, commit)

    @staticmethod
    def _xy(point):
        """The (x, y) of a wire point, stored as `[x, y]` or `{"x", "y", "anchor"?}`."""
        if isinstance(point, dict):
            return (float(point.get('x', 0.0)), float(point.get('y', 0.0)))
        return (float(point[0]), float(point[1]))

    def _pin_ends(self):
        """`pin_inner_ends` of the current layout, {} without a symbol."""
        from ..generators.symbol_glyphs import pin_inner_ends
        return pin_inner_ends(self._symbol) if self._symbol is not None else {}

    def _wire_snap(self, x, y, graphics=None):
        """A wire point: anchored to the pin end or element terminal within the snap
        tolerance (`anchor_for_point`), else the free grid point `[x, y]`.

        @param graphics The records to anchor to; None reads the draft.
        """
        from ..generators.symbol_glyphs import anchor_for_point
        found = anchor_for_point(self._graphics() if graphics is None else graphics, self._pin_ends(), x, y)
        if found is not None:
            anchor, (px, py) = found
            return {'x': px, 'y': py, 'anchor': anchor}
        return [round(round(v / GRID_MM) * GRID_MM, 4) for v in (x, y)]

    def _exact_attachment(self, x, y, graphics):
        """A computed wire point (projection or corner): anchored when it falls
        EXACTLY on a pin end or terminal (tolerance 1e-6 mm, no snapping), so
        the element drags it afterwards; else the free `[x, y]`."""
        from ..generators.symbol_glyphs import anchor_for_point
        found = anchor_for_point(graphics, self._pin_ends(), x, y, tolerance=1e-6)
        if found is not None:
            anchor, (px, py) = found
            return {'x': px, 'y': py, 'anchor': anchor}
        return [round(x, 4), round(y, 4)]

    def _next_wire_points(self, x, y, free=False, points=None):
        """The point(s) a click at (x, y) appends to the wire being drawn.

        With the orthogonal constraint on (and Shift not held) the segment
        from the last point is horizontal or vertical: a free target is
        projected on the longer axis of its offset; an anchored target that is
        not on the same row/column gets a corner before it, so the attachment
        stays where the pin or terminal is. The corner is chosen so that the
        LAST segment enters the attachment along the pin's own axis: a
        horizontal pin or terminal (angle 0/180) is reached horizontally, a
        vertical one (90/270) vertically; when the direction is unknown the
        corner is horizontal-first. A projection or corner that lands exactly
        on a pin end or terminal is stored anchored (`_exact_attachment`).
        @param points The points collected so far; None reads the wire being drawn.
        @return [] when nothing changes (the target repeats the last point).
        """
        from ..generators.symbol_glyphs import anchor_direction
        graphics = self._graphics()
        point = self._wire_snap(float(x), float(y), graphics)
        points = self._wire_points if points is None else points
        if not points:
            return [point]
        lx, ly = self._xy(points[-1])
        px, py = self._xy(point)
        if self._wire_orthogonal and not free:
            dx, dy = px - lx, py - ly
            aligned = math.isclose(dx, 0.0, abs_tol=1e-6) or math.isclose(dy, 0.0, abs_tol=1e-6)
            if isinstance(point, dict):
                if not aligned:
                    direction = anchor_direction(point.get('anchor'), graphics, self._symbol)
                    corner = (lx, py) if direction in (0, 180) else (px, ly)
                    return [self._exact_attachment(corner[0], corner[1], graphics), point]
            elif not aligned:
                corner = (px, ly) if abs(dx) >= abs(dy) else (lx, py)
                point = self._exact_attachment(corner[0], corner[1], graphics)
                px, py = self._xy(point)
        if math.isclose(px, lx, abs_tol=1e-6) and math.isclose(py, ly, abs_tol=1e-6):
            return []
        return [point]

    def set_wire_orthogonal(self, enabled):
        """@brief Constrain new wire segments to horizontal/vertical (True) or draw them free.

        @param enabled The constraint state; the toolbar action follows it.
        """
        self._wire_orthogonal = bool(enabled)
        action = self.orthogonal_button.defaultAction()
        if action.isChecked() != self._wire_orthogonal:
            blocked = action.blockSignals(True)
            action.setChecked(self._wire_orthogonal)
            action.blockSignals(blocked)

    def add_wire_point(self, x, y, free=False):
        """@brief Add a point (symbol mm, Y up) to the wire being drawn, snapped; True when added.

        @param x Symbol X in mm.
        @param y Symbol Y in mm.
        @param free True (Shift held) lets the segment be diagonal even with
            the orthogonal constraint on.
        @return False when the draft is invalid (no symbol is drawn), when the wire
            tool is not armed, or when the point repeats the last one.
        @note A point within the snap tolerance of a pin's inner end or of an
            element terminal is stored anchored to it and follows it afterwards.
        """
        if self._symbol is None:
            # Invalid draft: nothing is drawn, so a point taken now would be
            # invisible; the wire keeps its points until the draft is valid.
            return False
        if self._collector.spec is None or self._collector.spec.key != 'wire':
            return False
        return self._collector.click(QPointF(x * SCENE_UNITS_PER_MM, -y * SCENE_UNITS_PER_MM), free=free)

    # ── Shape tools (user, 2026-10-12) ──────────────────────────────────────

    def start_shape(self, key):
        """@brief Arm a shape tool (SHAPE_TOOLS): clicks on the grid draw the shape.

        @param key Tool key: line, polygon, rectangle, circle, arc, bezier or text.
        @return True when the tool was armed (a symbol is loaded, key known).
        @note The line and the polygon are closed by the user (double click,
            Enter, right button, or a click on the first point from three
            vertices) like a wire; the other shapes close themselves at their
            last click. Shape points snap to the objects within reach when
            «Aggancia agli oggetti» is on (`tool_snap_ex`), else to the grid;
            the point is copied, never ANCHORED: shapes are drawings, not
            connections, so they do not follow a pin afterwards.
        """
        from ..generators.symbol_glyphs import shape_tool
        tool = shape_tool(key)
        if self._symbol is None or tool is None:
            self.palette.set_tool_checked(key, False)
            return False
        self.view.placing = False
        self._arming = True
        try:
            return self._router.arm(self._shape_spec(key))
        finally:
            self._arming = False

    def shape_tool(self):
        """@brief The key of the shape tool in use, None when none is armed.

        @return Shape tool key string, or None.
        """
        return self._shape_tool

    def _grid_point(self, x, y):
        """The drawing-grid point nearest to (x, y), symbol mm; 0.01 mm steps with snapping off."""
        step = self._grid_mm if self._snap else 0.01
        return tuple(round(round(v / step) * step, 4) for v in (x, y))

    def set_drawing_grid(self, step):
        """@brief Set the grid step (mm) of the drawing tools and shape handles.

        @param step One of DRAWING_GRIDS_MM; other values are ignored.
        """
        if step not in DRAWING_GRIDS_MM:
            return
        self._grid_mm = float(step)
        self.view.set_drawing_grid(self._grid_mm)
        if self.grid_combo.currentData() != step:
            self.grid_combo.setCurrentIndex(self.grid_combo.findData(step))

    def drawing_grid(self):
        """@brief The current drawing grid step in mm.

        @return Float grid step in mm (one of DRAWING_GRIDS_MM).
        """
        return self._grid_mm

    def set_snap(self, enabled):
        """@brief Turn the snapping of shape points to the drawing grid on or off.

        @param enabled True to snap shape points to the drawing grid.
        """
        self._snap = bool(enabled)
        action = self.snap_button.defaultAction()
        if action.isChecked() != self._snap:
            blocked = action.blockSignals(True)
            action.setChecked(self._snap)
            action.blockSignals(blocked)

    # ── Angle mode and object snap (plan A6, B3), saved per tab ─────────────

    def _angle_label(self, mode):
        """The toolbar label of an angle mode: «Libero» translated, the degrees as they are (no language)."""
        label = ANGLE_MODE_LABELS[mode]
        return self.tx(label) if mode == ANGLE_FREE else label

    def angle_mode(self):
        """@brief The angle mode of lines and polygons.

        @return One of `canvas_clicktools.ANGLE_MODES` ("free", "90", "45").
        """
        return self._router.angle_mode

    def set_angle_mode(self, mode):
        """@brief Set the angle mode from the toolbar control, the configuration or a script.

        @param mode One of `canvas_clicktools.ANGLE_MODES`; an unknown value is ignored.
        @return True when it changed. The router then calls `tool_angle_mode_changed`,
            which syncs the control and saves the configuration.
        """
        return self._router.set_angle_mode(mode)

    def tool_angle_mode_changed(self, mode):
        """@brief Host callback: the angle mode changed (Shift+Space, the control, the configuration).

        @param mode The new mode.
        @note The toolbar control follows silently (no feedback loop) and the
            mode is saved under `CONFIG_ANGLE_MODE` when settings are bound.
        """
        index = self.angle_combo.findData(mode)
        if index >= 0 and self.angle_combo.currentIndex() != index:
            blocked = self.angle_combo.blockSignals(True)
            self.angle_combo.setCurrentIndex(index)
            self.angle_combo.blockSignals(blocked)
        self._save_setting(CONFIG_ANGLE_MODE, str(mode))

    def object_snap(self):
        """@brief Whether shape points snap to the objects of the drawing.

        @return True when «Aggancia agli oggetti» is on.
        """
        return self._object_snap

    def set_object_snap(self, enabled):
        """@brief Turn the object snap of the shape tools on or off (toolbar toggle, configuration).

        @param enabled True to catch pin ends, terminals, vertices, centres and intersections.
        @note The toggle follows silently; the value is saved under
            `CONFIG_OBJECT_SNAP` when settings are bound. Turning it off
            drops a marker already shown at the next hover.
        """
        self._object_snap = bool(enabled)
        action = self.object_snap_button.defaultAction()
        if action.isChecked() != self._object_snap:
            blocked = action.blockSignals(True)
            action.setChecked(self._object_snap)
            action.blockSignals(blocked)
        if not self._object_snap:
            self._last_snap = None
            self._clear_snap_marker()
        self._save_setting(CONFIG_OBJECT_SNAP, self._object_snap)

    def bind_settings(self, config, save=None):
        """@brief Read and keep the drawing settings in the application configuration.

        @param config The window's live configuration dict (`app_config.load_config`).
        @param save Callable writing the configuration (the window's safe saver), or None.
        @note Reads `CONFIG_ANGLE_MODE` and `CONFIG_OBJECT_SNAP` (symbol-specific
            keys; invalid values keep the defaults) and applies them without
            saving back; later changes are written into `config` and `save()`
            is called. Until bound, the tab keeps its defaults (free, snap on).
        @note `CONFIG_CANVAS_THEME`: the bound tab starts with KiCad's light
            colours unless the configuration says exactly "dark" (user
            decision 2026-11-13); an unbound tab keeps the dark canvas.
        """
        self._settings, self._settings_save = config, save
        self._restoring_settings = True
        try:
            mode = config.get(CONFIG_ANGLE_MODE) if isinstance(config, dict) else None
            if mode in ANGLE_MODES:
                self.set_angle_mode(mode)
            snap = config.get(CONFIG_OBJECT_SNAP) if isinstance(config, dict) else None
            if isinstance(snap, bool):
                self.set_object_snap(snap)
            theme = config.get(CONFIG_CANVAS_THEME) if isinstance(config, dict) else None
            self.set_kicad_colors(theme != 'dark')
        finally:
            self._restoring_settings = False

    def _save_setting(self, key, value):
        """Write one drawing setting into the bound configuration and save it (no-op unbound or restoring)."""
        if self._settings is None or self._restoring_settings or not isinstance(self._settings, dict):
            return
        if self._settings.get(key) == value:
            return
        self._settings[key] = value
        if self._settings_save is not None:
            self._settings_save()

    def add_shape_point(self, x, y):
        """@brief Add a clicked point (symbol mm, Y up) to the shape being drawn.

        @param x Symbol X in mm.
        @param y Symbol Y in mm.
        @return True when the point was taken; False with no shape tool armed
            or when it repeats the previous point.
        @note When the tool needs a fixed number of points, the last one
            closes the shape (`finish_shape`).
        """
        if self._shape_tool is None or self._symbol is None:
            return False
        return self._collector.click(QPointF(x * SCENE_UNITS_PER_MM, -y * SCENE_UNITS_PER_MM))

    def _finish_tool(self, commit):
        """@brief End the armed click tool through the collector; True when a wire or a shape was added.

        @param commit False abandons the points.
        @return The outcome of `tool_finished`; False when nothing was armed (the status
            line is cleared and the scene redrawn, as an abandoned tool does).
        """
        self._finish_result = False
        if not self._collector.finish(commit):
            self._uncheck_tool_buttons()
            self._wire_cursor_item = None
            self.set_status('')
            self._redraw_idle()
            return False
        return self._finish_result

    def finish_shape(self, commit=True):
        """@brief Close the shape being drawn and insert it as a graphic element.

        @param commit False abandons the points.
        @return True when a shape was added; False when abandoned, when the
            points do not make the shape (see `shape_instance`), or when the
            geometry was refused.
        @note A tool drawn by points stays armed after a shape is inserted
            so several shapes can be drawn in a row (as in KiCad); Esc or
            another tool releases it, and the status line says so. A tool
            that inserts through a dialog (the text) is one-shot: it is
            released after the insertion, because while it is armed every
            click is a new element and the one just placed cannot be
            dragged (user, 2026-10-12).
        """
        return self._finish_tool(commit)

    def _commit_shape(self, key, points, commit):
        """@brief Insert the clicked points as a shape element (the body of `tool_finished` for a shape).

        @param key Shape tool key.
        @param points The clicked points.
        @param commit False abandons them.
        @return True when the tool stays armed.
        """
        from ..generators.symbol_glyphs import shape_instance
        if not commit or self._symbol is None:
            self.set_status('')
            if not self._arming:
                self._redraw_idle()
            return False
        one_shot = False
        if key == 'text':
            answer = self._text_prompt()
            if answer is None:
                return self._shape_kept()
            record = shape_instance(key, points, text=answer[0], size=answer[1])
            one_shot = True
            if record is None:
                self.set_status(self.tx('Testo non valido: serve una riga non vuota con dimensione maggiore di zero.'))
                return self._shape_kept()
        else:
            record = shape_instance(key, points)
        if record is None:
            self.set_status(self.tx('Forma non valida: i punti non la definiscono (serve un’estensione diversa da zero).'))
            return self._shape_kept()
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows) + [record]
        if not self._accept_geometry(self._with_graphics(rows, graphics)):
            return self._shape_kept()       # refused: redraw so the click dots do not linger
        self._finish_result = True
        if one_shot:
            self.set_status(self.tx(
                'Testo inserito: trascinalo dal corpo o dalla maniglia; «Modifica testo…» nel menu per cambiarlo.'))
        else:
            self.set_status(self.tx('Forma inserita.') + ' ' + self.tx(TOOL_HINTS[key]) + ' '
                            + self.tx('Esc per lasciare lo strumento.'))
        self._select_graphic(len(graphics) - 1)
        self._stay_redraw_done = not one_shot
        return not one_shot

    def _redraw_idle(self):
        """@brief Redraw the scene after a tool ended, unless the tab is being destroyed.

        @note A hidden or closing view cancels its armed tool (`hideEvent`); at
            destruction the tab's own widget is already gone and drawing would raise.
        """
        if not sip.isdeleted(self):
            self._draw(self._symbol)

    def _shape_kept(self):
        """@brief A shape that could not be made: redraw without its points and keep the tool armed.

        @return True (the tool stays armed with an empty point list).
        """
        self._draw(self._symbol)
        self._stay_redraw_done = True
        return True

    def _text_prompt(self, text='', size=1.27):
        """@brief Ask the user a text and its size; None when cancelled.

        @return (text, size in mm), or None.
        @note Tests replace this method to answer without a dialog.
        """
        dialog = TextDialog(self.tx, text, size, self)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            return dialog.values()
        finally:
            dialog.deleteLater()

    def edit_text(self, index):
        """@brief Open the text dialog on a text element and apply the answer.

        @param index Index of the text element in the draft graphics list.
        @return True when the element was changed.
        """
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return False
        primitives = graphics[index].get('primitives') or [{}]
        if primitives[0].get('kind') != 'text':
            return False
        answer = self._text_prompt(str(primitives[0].get('text', '')), float(primitives[0].get('size', 1.27)))
        if answer is None:
            return False
        if not self._edit_graphic(index, 'text', answer):
            self.set_status(self.tx('Testo non valido: serve una riga non vuota con dimensione maggiore di zero.'))
            return False
        return True

    def _shape_outline(self, points):
        """The points to draw, in symbol mm, for the shape tool in use through
        `points` (clicked, plus possibly the cursor): the partial shape when
        fewer points than needed are known."""
        from ..generators.symbol_glyphs import arc_points, bezier_points
        kind = self._shape_tool
        points = list(points)
        if len(points) < 2:
            return points
        if kind == 'rectangle':
            (x0, y0), (x1, y1) = points[:2]
            return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        if kind == 'circle':
            (cx, cy), (rx, ry) = points[:2]
            r = math.hypot(rx - cx, ry - cy)
            return [(cx + r * math.cos(2 * math.pi * i / 32), cy + r * math.sin(2 * math.pi * i / 32))
                    for i in range(33)]
        if kind == 'arc' and len(points) >= 3:
            start, end, mid = points[:3]
            return arc_points(start, mid, end)
        if kind == 'bezier' and len(points) >= 4:
            return bezier_points(*points[:4])
        if kind == 'polygon' and len(points) >= 3 and points[-1] != points[0]:
            # The polygon is always closed: the band shows the closing side too.
            return points + [points[0]]
        return points

    def finish_wire(self, commit=True):
        """@brief Close the wire being drawn: with two or more points it becomes a graphic element.

        @param commit False abandons the points.
        @return True when a wire was added.
        @note With a shape tool armed this closes the shape instead
            (`finish_shape`): one collector serves both.
        """
        return self._finish_tool(commit)

    def _commit_wire(self, points, commit):
        """@brief Insert the clicked points as a wire element (the body of `tool_finished` for the wire).

        @param points The wire points: `[x, y]` or anchored `{x, y, anchor}`.
        @param commit False abandons them.
        """
        if not commit or len(points) < 2 or self._symbol is None:
            self.set_status('')
            if not self._arming:
                self._redraw_idle()
            return
        from ..generators.symbol_glyphs import WIRE_KEY, new_instance_id
        rows = self._free_rows(self.draft_rows(), self._symbol)
        # `_free_rows` ran `symbol_graphics` on the rows: every element the
        # anchors name carries its id in the rows being committed.
        graphics = self._graphics(rows) + [{
            'id': new_instance_id(),
            'key': WIRE_KEY, 'label': 'Filo', 'source': 'wire', 'x': 0.0, 'y': 0.0,
            'rotation': 0, 'mirror': False,
            'primitives': [{'kind': 'polyline', 'points': [deepcopy(p) for p in points], 'radius': 0.0,
                            'fill': 'none', 'width': 0.254}],
            'terminals': []}]
        if not self._accept_geometry(self._with_graphics(rows, graphics)):
            if not self._arming:
                self._redraw_idle()         # refused: redraw so the click dots do not linger
            return
        self._finish_result = True
        self.set_status(self.tx('Filo inserito.'))
        self._select_graphic(len(graphics) - 1)

    def _start_placing(self):
        """@brief Arm the next click in the symbol to place the chosen glyph."""
        if self._symbol is None or self.glyph_combo.currentData() is None:
            return
        self.view.cancel_interaction()
        # One armed tool at a time (plan decision C11): a wire or shape tool would
        # otherwise win the press and the glyph would never be placed.
        self._router.disarm()
        self.view.placing = True
        # Glyph placing is a tool outside the «Disegno» grid (review S4).
        self.palette.show_outside_tool(True)
        self.view.setFocus()
        self.set_status(self.tx('Clicca nel simbolo dove posizionare l’elemento; Esc o tasto destro per annullare.'))

    def _place_requested(self, point):
        """@brief Place the chosen glyph at a scene point snapped to the grid; None cancels."""
        self.view.placing = False
        if hasattr(self, 'palette'):
            self.palette.release()
            collector = getattr(self, '_collector', None)
            if collector is None or not collector.armed:
                self.palette.show_outside_tool(False)
        if point is None or self._symbol is None:
            self.set_status('')
            return
        from ..generators.symbol_glyphs import catalogue, instance_from_glyph
        key = self.glyph_combo.currentData()
        glyph = next((g for g in catalogue() if g.key == key), None)
        if glyph is None:
            return
        instance = instance_from_glyph(glyph, 0.0, 0.0)
        instance['x'], instance['y'] = snap_glyph_origin(instance, point.x() / SCENE_UNITS_PER_MM,
                                                         -point.y() / SCENE_UNITS_PER_MM)
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows) + [instance]
        if self._accept_geometry(self._with_graphics(rows, graphics)):
            self._select_graphic(len(graphics) - 1)
            self.set_status(self.tx('Elemento inserito: trascinalo per spostarlo, tasto destro per ruotare, specchiare o eliminare; i pin trascinati sui suoi terminali vi si agganciano.'))

    def place_glyph(self, key, x, y, rotation=0, mirror=False):
        """@brief Place a catalogue glyph programmatically (tests and automation).

        @param key Catalogue key.
        @param x Wanted origin X in mm; snapped so that the glyph's first
            terminal lands on the pin grid (`snap_glyph_origin`).
        @param y Wanted origin Y in mm, Y up (snapped likewise).
        @param rotation Quarter turns in degrees.
        @param mirror Mirror about the vertical axis.
        @return True when placed.
        """
        from ..generators.symbol_glyphs import catalogue, instance_from_glyph
        glyph = next((g for g in catalogue() if g.key == key), None)
        if glyph is None or self._symbol is None:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        instance = instance_from_glyph(glyph, 0.0, 0.0, rotation, mirror)
        instance['x'], instance['y'] = snap_glyph_origin(instance, x, y)
        graphics = self._graphics(rows) + [instance]
        if not self._accept_geometry(self._with_graphics(rows, graphics)):
            return False
        self._select_graphic(len(graphics) - 1)
        return True

    def graphics(self):
        """@brief The placed glyph records of the current draft.

        @return List of graphic record dicts (glyphs, shapes and wires).
        """
        return self._graphics()

    @property
    def _selected_graphic(self):
        """@brief Index of the primary selected element in the rows' `symbol_graphics`, or None."""
        return self._element_selection.primary

    @_selected_graphic.setter
    def _selected_graphic(self, index):
        """Set the primary element directly (callers that restore a saved selection)."""
        self._element_selection.primary = index

    @property
    def _selected_graphics(self):
        """@brief Every selected element index (the primary normally included), for group operations."""
        return self._element_selection.members

    @_selected_graphics.setter
    def _selected_graphics(self, indices):
        """Replace the selected element set directly; the primary is left as it is."""
        self._element_selection.members = set(indices)

    def _select_graphic(self, index, additive=False):
        """@brief Select one element (the primary); `additive` keeps the others selected."""
        self._element_selection.select(index, additive)
        if index is not None:
            self._selected_pins = set()
            self._selected_pin = None
        self._draw(self._symbol)

    def clear_selection(self):
        """@brief Select nothing: no element and no pin.

        @note Run by a click on the empty canvas background and by an Escape
            with nothing else to cancel (user, 2026-10-18). With nothing
            selected it returns at once, without a redraw.
        """
        if not self._element_selection and not self._selected_pins and self._selected_pin is None:
            return
        self._element_selection.clear()
        if self._symbol is not None:
            self._select_pins(set())
        else:
            self._selected_pins = set()
            self._selected_pin = None

    def clear_clipboard(self):
        """@brief Empty the element clipboard (another project was opened or created)."""
        self._clipboard.clear()

    def selected_graphics(self):
        """@brief The indices of every selected element, ascending (the primary included).

        @return Sorted list of indices into the draft graphics list.
        """
        return self._selected_indices(len(self._graphics()))

    def _selected_indices(self, count):
        """The selected element indices below `count` (the number of elements), ascending."""
        return self._element_selection.indices(count)

    def _toggle_graphic(self, index):
        """Ctrl+click on an element: add it to or remove it from the selection."""
        selection = self._element_selection
        # Stale indices dropped first; the primary is then the highest, so a
        # removal leaves the highest remaining element primary.
        selection.set_many(self.selected_graphics())
        selection.toggle(index)
        if selection:
            self._selected_pins = set()
            self._selected_pin = None
        self._draw(self._symbol)

    def _edit_selected_graphics(self, operation, value=None):
        """@brief Apply rotate/mirror/delete/fill/style/width to every selected element.

        @param operation As `_edit_graphic`.
        @param value As `_edit_graphic`.
        @return True when at least one element changed and the edit was
            committed. Each element turns about its own origin (a group turn
            about a common centre would move glyph terminals off their pins).
        @note CONTRACT CHANGED (audit M4, 2026-10-15): the whole selection is
            ONE commit (one undo step, one recovery checkpoint); elements the
            operation does not apply to (a wire turned) are skipped, and a
            refused commit leaves every element as it was.
        """
        chosen = self.selected_graphics()
        if not chosen or self._symbol is None or not self._end_drag_for_command():
            return False
        # One row set for the whole gesture, committed once: one undo step
        # and one checkpoint, however many elements are selected (audit M4,
        # 2026-10-15: each element was its own commit, so one Delete on N
        # elements took N undo clicks, N disk writes and N of the 100
        # history slots). A refused commit changes nothing at all.
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        # Highest first for a deletion: lower indices stay valid meanwhile.
        order = reversed(chosen) if operation == 'delete' else chosen
        done = False
        for index in order:
            done = self._apply_graphic_edit(graphics, index, operation, value) or done
        if not done:
            return False
        kept = (self._selected_graphic, set(self._selected_graphics))
        if operation == 'delete':
            # Cleared before the commit redraws: the old indices would name
            # the elements that took the deleted ones' places.
            self._selected_graphic, self._selected_graphics = None, set()
        if not self._accept_geometry(self._with_graphics(rows, graphics)):
            # Refused: nothing changed, so the selection stays as it was
            # (review L10, 2026-10-15).
            self._selected_graphic, self._selected_graphics = kept
            self._draw(self._symbol)
            return False
        if operation == 'delete':
            self._select_graphic(None)
        else:
            self._selected_graphics = set(chosen)
            self._draw(self._symbol)
        return True

    # ── Clipboard (user, 2026-10-12) ────────────────────────────────────────

    def copy_selected(self):
        """@brief Copy the selected elements to the tab's clipboard.

        @return Number of elements copied; 0 leaves the clipboard as it was.
            A wire is copied with its anchors frozen: the copy is a drawing,
            not the same connection.
        @note With only pins selected nothing is copied and the status line
            says why (`_say_pins_keep_their_set`); Ctrl+D goes through here.
        """
        from ..generators.symbol_glyphs import detached_copy
        graphics = self._graphics()
        chosen = self.selected_graphics()
        if not chosen:
            # Pins alone selected: the key says why it copies nothing.
            self._say_pins_keep_their_set()
            return 0
        pin_ends = self._pin_ends()
        self._clipboard.copy([detached_copy(graphics[i], graphics, pin_ends) for i in chosen])
        self.set_status(self.tx('{count} elementi copiati.').format(count=len(chosen)))
        return len(chosen)

    def paste(self, offset=None):
        """@brief Paste the clipboard, moved by `offset` (default one pin grid step right and down).

        @param offset (dx, dy) in mm applied to every pasted element, on top of
            the offset accumulated by the previous committed pastes.
        @return True when something was pasted; the pasted elements become the selection.
        @note A refused paste (invalid geometry) does not move the next one.
        @note With an empty clipboard and only pins selected the status line
            says that pins are not copied from the keyboard
            (`_say_pins_keep_their_set`); a filled clipboard is pasted as
            before, whatever is selected.
        """
        if not self._clipboard:
            self._say_pins_keep_their_set()
            return False
        if self._symbol is None or not self._end_drag_for_command():
            return False
        step = (GRID_MM, -GRID_MM) if offset is None else (float(offset[0]), float(offset[1]))
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        first = len(graphics)
        graphics.extend(self._clipboard.paste_batch(step))
        if not self._accept_geometry(self._with_graphics(rows, graphics)):
            return False
        # The next paste lands one step further, as in KiCad.
        self._clipboard.advance(step)
        self._selected_graphics = set(range(first, len(graphics)))
        self._select_graphic(len(graphics) - 1, additive=True)
        self.set_status(self.tx('{count} elementi incollati.').format(count=len(graphics) - first))
        return True

    def duplicate_selected(self):
        """@brief Duplicate the selected elements one grid step away (Ctrl+D); True when done.

        @return True when the copies were placed, False when nothing was selected.
        """
        if self.selected_graphics() and self._symbol is not None and not self._end_drag_for_command():
            return False
        kept = self._clipboard.snapshot()
        if not self.copy_selected():
            return False
        done = self.paste()
        self._clipboard.restore(kept)
        return done

    def _edit_graphic(self, index, operation, value=None):
        """@brief Turn, mirror, move or delete one placed glyph; an unknown index does nothing.

        @return True when the draft was updated; False for an unknown index or
            operation, and for 'rotate'/'mirror' on a wire: its free vertices
            would turn about the wire's origin while the anchored ends stayed
            on their pins and terminals, destroying the shape.
        @note 'fill' (value: none/outline/background), 'style' (a KiCad stroke
            type) and 'width' (value: mm) restyle every primitive of the
            element (`set_primitive_style`); 'text' (value: (text, size mm),
            or the former (text, size mm, justify)) rewrites a text element
            (`set_text`; the justification of a bottom-left anchored text
            does not change).
        @note A committed 'delete' clears the WHOLE element selection: the
            remaining indices shift, so a kept member would silently select
            the element that takes its place (phase D, 2026-10-18). A refused
            delete leaves the selection as it was.
        """
        if self._symbol is None or self._gesture_before is not None:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        if not self._apply_graphic_edit(graphics, index, operation, value):
            return False
        if operation != 'delete':
            return self._accept_geometry(self._with_graphics(rows, graphics))
        selection = self._element_selection
        kept = (selection.primary, set(selection.members))
        # Cleared before the commit redraws: the old indices would name the
        # elements that took the deleted one's place.
        selection.clear()
        if self._accept_geometry(self._with_graphics(rows, graphics)):
            return True
        selection.primary, selection.members = kept
        self._draw(self._symbol)
        return False

    def _apply_graphic_edit(self, graphics, index, operation, value=None):
        """Apply one `_edit_graphic` operation to the records `graphics`, in place, without committing.

        @param graphics The element records being edited (one row set's copy).
        @param index Element index in `graphics`.
        @param operation As `_edit_graphic`.
        @param value As `_edit_graphic`.
        @return True when the records changed; False for an unknown index or
            operation, a refused style or text, or a wire turned or mirrored.
        @note Shared by the single-element edit and the selection edit, so a
            gesture on several elements is one commit (`_edit_selected_graphics`).
        """
        from ..generators.symbol_glyphs import is_shape, is_wire, set_primitive_style, set_text
        if index is None or not 0 <= index < len(graphics):
            return False
        instance = graphics[index]
        if operation in ('rotate', 'mirror') and is_wire(instance):
            return False
        if operation == 'rotate':
            instance['rotation'] = (int(instance.get('rotation', 0)) + int(value)) % 360
            # Turned about its origin, a glyph whose terminals are not a
            # whole pitch from it is moved back onto the terminal grid.
            if not is_shape(instance):
                instance['x'], instance['y'] = snap_glyph_origin(instance, instance['x'], instance['y'])
        elif operation == 'mirror':
            instance['mirror'] = not bool(instance.get('mirror', False))
            if not is_shape(instance):
                instance['x'], instance['y'] = snap_glyph_origin(instance, instance['x'], instance['y'])
        elif operation == 'move':
            instance['x'], instance['y'] = float(value[0]), float(value[1])
        elif operation == 'fill':
            if not set_primitive_style(instance, fill=value):
                return False
        elif operation == 'width':
            if not set_primitive_style(instance, width=value):
                return False
        elif operation == 'style':
            if not set_primitive_style(instance, style=value):
                return False
        elif operation == 'text':
            if not set_text(instance, *value):
                return False
        elif operation == 'delete':
            # Wires attached to the element keep their ends where they are.
            from ..generators.symbol_glyphs import freeze_wire_anchors
            freeze_wire_anchors(graphics, str(instance.get('id', '')), self._pin_ends())
            del graphics[index]
        else:
            return False
        return True

    def move_shape_point(self, index, position, x, y):
        """@brief Move one defining point of a shape (handle drag), snapped to the drawing grid.

        @param index Element index.
        @param position Handle index (`shape_handles`).
        @param x Symbol X in mm.
        @param y Symbol Y in mm.
        @return True when the draft was updated (also when nothing moved);
            False for a non-shape or a degenerate result.
        @note During a drag the edit is rebuilt from the gesture's starting
            rows, like every other gesture, so it is one undo step.
        """
        from ..generators.symbol_glyphs import is_shape, set_shape_point
        if self._symbol is None:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        rows = self._free_rows(source, symbol)
        graphics = self._graphics(rows)
        if not 0 <= index < len(graphics) or not is_shape(graphics[index]):
            return False
        sx, sy = self._grid_point(float(x), float(y))
        if not set_shape_point(graphics[index], position, sx, sy):
            return False
        return self._accept_geometry(self._with_graphics(rows, graphics))

    def set_element_geometry(self, index, x, y, rotation=None, mirror=None,
                             width=None, height=None, radius=None):
        """@brief Set the placement of an element and, for a shape, its size, as one edit.

        @param index Element index.
        @param x Origin X in mm: a typed value, taken as is for a shape
            (rounded to 0.0001 mm); for a glyph snapped so that its first
            terminal lands on the pin grid (`snap_glyph_origin`, after the
            new rotation and mirror), for a wire snapped on the pin grid.
            When x, y, rotation and mirror all equal the current values of
            a glyph or wire, nothing is changed nor snapped (True returned).
        @param y Origin Y in mm.
        @param rotation 0/90/180/270, None keeps (ignored for wires).
        @param mirror True/False, None keeps (ignored for wires).
        @param width Bounding width of a shape, mm; None keeps.
        @param height Bounding height of a shape, mm; None keeps.
        @param radius Radius of a circle shape, mm; None keeps.
        @return True when the draft was updated.
        """
        from ..generators.symbol_glyphs import is_shape, is_wire, scale_shape
        if self._symbol is None or self._gesture_before is not None:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        if index is None or not 0 <= index < len(graphics):
            return False
        instance = graphics[index]
        if not is_shape(instance):
            # Half of the dialog's last shown decimal (3 decimals): a value
            # shown and returned unchanged is the same place.
            same_place = all(math.isclose(float(v), float(instance.get(k, 0.0)), abs_tol=5e-4)
                             for v, k in ((x, 'x'), (y, 'y')))
            same_turn = is_wire(instance) or (
                (rotation is None or int(rotation) % 360 == int(instance.get('rotation', 0)) % 360)
                and (mirror is None or bool(mirror) == bool(instance.get('mirror', False))))
            if same_place and same_turn:
                # Confirming the dialog unchanged is not a placement: an
                # older glyph (origin on the grid) is not re-snapped.
                return True
        if is_shape(instance):
            instance['x'], instance['y'] = round(float(x), 4), round(float(y), 4)
            if any(v is not None for v in (width, height, radius)) \
                    and not scale_shape(instance, width=width, height=height, radius=radius):
                return False
        if not is_wire(instance):
            if rotation is not None:
                if int(rotation) % 90:
                    return False
                instance['rotation'] = int(rotation) % 360
            if mirror is not None:
                instance['mirror'] = bool(mirror)
        if not is_shape(instance):
            # After the turn: the reference terminal depends on it.
            instance['x'], instance['y'] = snap_glyph_origin(instance, x, y)
        return self._accept_geometry(self._with_graphics(rows, graphics))

    def _edit_element_properties(self, index):
        """Dialog with X, Y, rotation, mirror and, for a shape, its size."""
        from ..generators.symbol_glyphs import is_shape, is_wire, instance_bounds
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return
        instance = graphics[index]
        shape, wire = is_shape(instance), is_wire(instance)
        kind = (instance.get('primitives') or [{}])[0].get('kind', '')
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tx('Proprietà elemento…').rstrip('…'))
        form = QFormLayout(dialog)
        fields = {}
        for key, caption, value in [('x', 'X (mm)', instance.get('x', 0.0)), ('y', 'Y (mm)', instance.get('y', 0.0))]:
            field = QDoubleSpinBox()
            field.setDecimals(3)
            field.setRange(-998.22, 998.22)
            field.setSingleStep(self._grid_mm if shape else GRID_MM)
            field.setValue(float(value))
            form.addRow(caption, field)
            fields[key] = field
        rotation = QComboBox()
        for angle in (0, 90, 180, 270):
            rotation.addItem(str(angle) + '\u00b0', angle)
        rotation.setCurrentIndex(rotation.findData(int(instance.get('rotation', 0)) % 360))
        rotation.setEnabled(not wire)
        form.addRow(self.tx('Rotazione'), rotation)
        mirror = QCheckBox()
        mirror.setChecked(bool(instance.get('mirror', False)))
        mirror.setEnabled(not wire)
        form.addRow(self.tx('Specchia'), mirror)
        if shape and kind == 'circle':
            field = QDoubleSpinBox()
            field.setDecimals(3)
            field.setRange(0.01, 500)
            field.setSingleStep(self._grid_mm)
            field.setValue(float((instance.get('primitives') or [{}])[0].get('radius', 0.0)))
            form.addRow(self.tx('Raggio (mm)'), field)
            fields['radius'] = field
        elif shape and kind != 'text':
            # Sizes are those of the shape's own frame (before its turn and
            # mirror): what `scale_shape` changes.
            bounds = instance_bounds(dict(instance, rotation=0, mirror=False)) or (0, 0, 0, 0)
            for key, caption, value in [('width', 'Larghezza (mm)', bounds[2] - bounds[0]),
                                        ('height', 'Altezza (mm)', bounds[3] - bounds[1])]:
                field = QDoubleSpinBox()
                field.setDecimals(3)
                field.setRange(0.0, 1000)
                field.setSingleStep(self._grid_mm)
                field.setValue(float(value))
                field.setEnabled(value > 0)
                form.addRow(self.tx(caption), field)
                fields[key] = field
        message = QLabel('')
        message.setWordWrap(True)
        form.addRow(message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tx('Annulla'))

        def accept():
            sizes = {key: fields[key].value() for key in ('width', 'height', 'radius')
                     if key in fields and fields[key].isEnabled()}
            # Only a changed size is applied: a bounds value typed back
            # unchanged must not rescale the shape by rounding.
            if 'width' in sizes and 'height' in sizes:
                bounds = instance_bounds(dict(instance, rotation=0, mirror=False)) or (0, 0, 0, 0)
                if abs(sizes['width'] - (bounds[2] - bounds[0])) < 1e-6:
                    sizes.pop('width')
                if abs(sizes['height'] - (bounds[3] - bounds[1])) < 1e-6:
                    sizes.pop('height')
            if self.set_element_geometry(index, fields['x'].value(), fields['y'].value(),
                                         rotation.currentData(), mirror.isChecked(), **sizes):
                dialog.accept()
            else:
                message.setText(self.tx('Valori non validi: dimensioni maggiori di zero e rotazione a passi di 90 gradi.'))
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    # ── Live «Proprietà» panel (plan C3, shared `canvas_properties`) ─────────

    def edit_properties(self):
        """@brief «E» (KiCad's properties key): edit the selection, else the hovered element.

        @return True when something was offered for editing.
        @note With selected elements the first editable field of the
            «Proprietà» panel takes the focus; with a selected pin its dialog
            opens (pins keep their own editing); with nothing selected the
            element under the pointer opens the «Proprietà elemento…» dialog.
        @note When E has something to edit, a drag in progress is cancelled
            first (`_end_drag_for_command`, review 2026-11-16, R5-2): E
            pressed with the button still down opened a dialog over the
            running drag, which refused every edit with a reason that did
            not apply, and the drag survived the dialog. The fields then
            describe the rows the drag started from. With nothing to edit
            the drag is left alone, as every edit command does (C3).
        """
        hovered = None
        if not self.selected_graphics() and self._selected_pin is None:
            hovered = self._hovered_graphic()
            if hovered is None:
                return False
        if not self._end_drag_for_command():
            return False
        if self.selected_graphics():
            for key in self.properties_panel.field_keys():
                widget = self.properties_panel.field_widget(key)
                if widget is not None and widget.isEnabled() and widget.focusPolicy() != Qt.FocusPolicy.NoFocus:
                    widget.setFocus(Qt.FocusReason.ShortcutFocusReason)
                    return True
            return False
        if self._selected_pin is not None:
            self._edit_selected_pin()
            return True
        # The element found under the pointer BEFORE the cancel: a cancelled
        # drag puts it back where it began, away from the pointer.
        index = hovered if hovered is not None else self._hovered_graphic()
        if index is None:
            return False
        self._edit_element_properties(index)
        return True

    def _hovered_graphic(self):
        """The index of the element a press under the pointer would take (its drag target), None when none.

        The pointer is the view's shared `PointerTracker`, as the footprint
        preview's `drawing_under_pointer`: a SCREEN point mapped through the
        viewport's CURRENT geometry (or the platform cursor after a real
        move), and the pick runs against the CURRENT camera, so after an
        auto-fit or a programmatic zoom without a mouse move the answer is
        what lies under the cursor now (review 2026-11-09, points 1 and 3).
        Kept as a scene point before, E opened the element the fit had moved
        away from the cursor. A wheel zoom anchored under the mouse keeps the
        same scene point there, so it still answers the same.
        """
        point = self.view.pointer_viewport_point()
        if point is None:
            return None
        # The element a press there would take (`_SymbolView.press_target`:
        # same precedence and margin); a handle stands for its element.
        target = self.view.press_target(point)
        if target and target[0] in ('graphic', 'vertex', 'shape_point'):
            return target[1]
        return None

    def _properties_fields(self, rows):
        """@brief The fields of the «Proprietà» panel for the current selection.

        @param rows A private copy of the draft (the redraw's).
        @return (subject, specs, title): subject names what the fields edit
            (('element', index), ('elements', indices), ('pins', numbers) or
            ('none',)); specs is a list of `FieldSpec`; title the bold heading.
        @note One element: X, Y (step = drawing grid for a shape, pin grid
            otherwise), then for a styleable element (not a wire, not a lone
            text) the stroke width, fill and line style, the radius of a
            circle, the width and height of a rectangle, the text and size of
            a text. Several elements: stroke width, fill and line style, each
            «(vari)» when they differ, shown only when every selected element
            is styleable. Pins: number and name, read-only.
        """
        from ..generators.symbol_glyphs import instance_bounds, is_shape
        chosen = []
        if self._element_selection:
            # From the redraw's rows: `selected_graphics()` would copy the draft again (perf P2).
            graphics = self._graphics(rows)
            chosen = self._selected_indices(len(graphics))
        if chosen:
            records = [graphics[i] for i in chosen]
            styleable = all(self._styleable(r) for r in records)
            specs = []
            if len(chosen) == 1:
                record = records[0]
                shape = is_shape(record)
                step = self._grid_mm if shape else GRID_MM
                specs += [FieldSpec('x', 'X (mm)', 'float', float(record.get('x', 0.0)), minimum=-998.22,
                                    maximum=998.22, step=step, decimals=3),
                          FieldSpec('y', 'Y (mm)', 'float', float(record.get('y', 0.0)), minimum=-998.22,
                                    maximum=998.22, step=step, decimals=3)]
            if styleable:
                specs += self._style_fields(records)
            if len(chosen) == 1:
                record = records[0]
                first = (record.get('primitives') or [{}])[0]
                kind = first.get('kind', '')
                if is_shape(record) and kind == 'circle':
                    specs.append(FieldSpec('radius', self.tx('Raggio (mm)'), 'float', float(first.get('radius', 0.0)),
                                           minimum=0.01, maximum=500.0, step=self._grid_mm, decimals=3))
                elif is_shape(record) and kind == 'rectangle':
                    bounds = instance_bounds(dict(record, rotation=0, mirror=False)) or (0, 0, 0, 0)
                    specs += [FieldSpec('size_w', self.tx('Larghezza (mm)'), 'float', bounds[2] - bounds[0],
                                        minimum=0.01, maximum=1000.0, step=self._grid_mm, decimals=3),
                              FieldSpec('size_h', self.tx('Altezza (mm)'), 'float', bounds[3] - bounds[1],
                                        minimum=0.01, maximum=1000.0, step=self._grid_mm, decimals=3)]
                elif kind == 'text' and len(record.get('primitives') or []) == 1:
                    specs += [FieldSpec('text', self.tx('Testo'), 'text', str(first.get('text', ''))),
                              FieldSpec('text_size', self.tx('Dimensione'), 'float', float(first.get('size', 1.27)),
                                        minimum=0.1, maximum=25.4, step=0.127, decimals=3, suffix=' mm')]
                title = self.tx(str(records[0].get('label', '')))
                return ('element', chosen[0]), specs, title
            if not specs:
                specs = [FieldSpec('count', self.tx('Elementi'), 'readonly', len(chosen))]
            return ('elements', tuple(chosen)), specs, self.tx('{count} elementi').format(count=len(chosen))
        pins = sorted(self._selection_ids(), key=pin_sort_key) if self._symbol is not None else []
        if pins:
            if len(pins) == 1:
                row = next((r for r in rows if str(r.get('pin')) == str(pins[0])), {})
                specs = [FieldSpec('pin', self.tx('Pin'), 'readonly', str(pins[0])),
                         FieldSpec('name', self.tx('Funzione'), 'readonly', str(row.get('name', '')))]
            else:
                specs = [FieldSpec('pins', self.tx('Pin'), 'readonly', ', '.join(map(str, pins)))]
            return ('pins', tuple(pins)), specs, ''
        return ('none',), [], ''

    @staticmethod
    def _styleable(record):
        """Whether the element menu offers stroke, fill and line style for a record (not a wire nor a lone text)."""
        from ..generators.symbol_glyphs import is_wire
        primitives = record.get('primitives') or [{}]
        lone_text = primitives[0].get('kind') == 'text' and len(primitives) == 1
        return not is_wire(record) and not lone_text

    def _style_fields(self, records):
        """Stroke width, fill and line style over EVERY primitive of the records, mixed when they differ.

        A commit restyles every primitive of every record (`set_primitive_style`),
        so the panel reads them all (review S7): a glyph whose second
        primitive differs from its first shows «(vari)», not the first value.
        """
        primitives = [p for r in records for p in (r.get('primitives') or [{}]) if isinstance(p, dict)] or [{}]
        widths = {round(float(p.get('width', 0.0) or 0.0), 4) for p in primitives}
        fills = {str(p.get('fill', 'none')) for p in primitives}
        styles = {str(p.get('style', 'default')) for p in primitives}
        return [
            FieldSpec('width', self.tx('Spessore del tratto in mm'), 'float', next(iter(widths)) if len(widths) == 1 else None,
                      mixed=len(widths) > 1, minimum=0.0, maximum=5.0, step=0.0254, decimals=4,
                      tooltip=self.tx('Spessore del tratto in mm (0 = predefinito di KiCad)')),
            FieldSpec('fill', self.tx('Riempimento'), 'choice', next(iter(fills)) if len(fills) == 1 else None,
                      mixed=len(fills) > 1, choices=tuple((mode, self.tx(label)) for mode, label in FILL_LABELS)),
            FieldSpec('style', self.tx('Tipo di linea'), 'choice', next(iter(styles)) if len(styles) == 1 else None,
                      mixed=len(styles) > 1, choices=tuple((mode, self.tx(label)) for mode, label in STYLE_LABELS)),
        ]

    def _refresh_properties(self, rows):
        """@brief Show the selection in the «Proprietà» panel; never commits (contract 11).

        @param rows A private copy of the draft (the redraw's).
        @note Called by `_draw`, the one place every selection change and
            every committed edit pass through. Skipped during a drag (the
            panel catches up at its end, which redraws).
        """
        panel = getattr(self, 'properties_panel', None)
        if panel is None or self._gesture_before is not None:
            return
        subject, specs, title = self._properties_fields(rows)
        self._properties_subject = subject
        if specs:
            panel.set_fields(specs, title, subject=subject)
        else:
            panel.set_empty(self.tx(EMPTY_TEXT))

    def _property_committed(self, key, value):
        """@brief A field of the «Proprietà» panel was edited: one commit, one undo step.

        @param key Field key (see `_properties_fields`).
        @param value The new value.
        @note Goes through the setters the menus and the dialog use:
            `set_element_geometry` for position and sizes, `_edit_graphic`
            for a text, `_edit_selected_graphics` for stroke, fill and style
            (one commit for the whole selection). A refused value redraws,
            which puts the stored value back in the panel.
        """
        subject = self._properties_subject
        done = False
        if subject[0] == 'element':
            index = subject[1]
            graphics = self._graphics()
            if not 0 <= index < len(graphics):
                return
            record = graphics[index]
            x, y = float(record.get('x', 0.0)), float(record.get('y', 0.0))
            first = (record.get('primitives') or [{}])[0]
            if key == 'x':
                done = self.set_element_geometry(index, float(value), y)
            elif key == 'y':
                done = self.set_element_geometry(index, x, float(value))
            elif key == 'radius':
                done = self.set_element_geometry(index, x, y, radius=float(value))
            elif key == 'size_w':
                done = self.set_element_geometry(index, x, y, width=float(value))
            elif key == 'size_h':
                done = self.set_element_geometry(index, x, y, height=float(value))
            elif key in ('text', 'text_size'):
                text = str(value) if key == 'text' else str(first.get('text', ''))
                size = float(value) if key == 'text_size' else float(first.get('size', 1.27))
                done = self._edit_graphic(index, 'text', (text, size))
                if not done:
                    self.set_status(self.tx('Testo non valido: serve una riga non vuota con dimensione maggiore di zero.'))
        if subject[0] in ('element', 'elements') and key in ('width', 'fill', 'style'):
            done = self._edit_selected_graphics(key, float(value) if key == 'width' else value)
        if not done:
            self._draw(self._symbol)

    def move_wire_vertex(self, index, position, x, y):
        """@brief Move one vertex of a wire: anchored within the snap tolerance of a pin end or
        element terminal, else free on the grid.

        @param index Index of the wire in the draft's graphics.
        @param position Index of the vertex in the wire's polyline.
        @param x Target symbol X in mm.
        @param y Target symbol Y in mm (Y up).
        @return True when the draft was updated (also when nothing changed).
        @note Inside a drag gesture the edit is rebuilt from the gesture's
            starting rows, so the drop point alone decides the result; a free
            vertex is stored in the wire's own frame (its x/y/rotation/mirror).
        """
        from ..generators.symbol_glyphs import is_wire
        if self._symbol is None:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        rows = self._free_rows(source, symbol)
        graphics = self._graphics(rows)
        if not 0 <= index < len(graphics) or not is_wire(graphics[index]):
            return False
        wire = graphics[index]
        points = (wire.get('primitives') or [{}])[0].get('points', [])
        if not 0 <= position < len(points):
            return False
        point = self._wire_snap(float(x), float(y), graphics)
        if isinstance(point, list):
            point = list(self._wire_local(wire, *point))
        else:
            # The anchored point's fallback, like a free vertex, lives in the
            # wire's own frame (`refresh_wire_anchors` keeps it there).
            point['x'], point['y'] = self._wire_local(wire, point['x'], point['y'])
        if points[position] == point:
            return self._restore_gesture_source(source)
        points[position] = point
        return self._accept_geometry(self._with_graphics(rows, graphics))

    @staticmethod
    def _wire_local(wire, x, y):
        """The wire-frame coordinates of an absolute point: the inverse of the
        move/rotate/mirror `placed_primitives` applies to a free point
        (`symbol_glyphs.wire_local_point`)."""
        from ..generators.symbol_glyphs import wire_local_point
        return wire_local_point(wire, x, y)

    def fit_body_to_graphic(self, index):
        """@brief Resize the body to the outline the library symbol had, when it had one.

        @param index Index of the glyph in the draft graphics list.
        @return True when the body was resized (or already matched); False when
            the index is invalid, the glyph has no body hint, or the geometry
            was rejected.
        """
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return False
        from ..generators.symbol_glyphs import catalogue
        glyph = next((g for g in catalogue() if g.key == graphics[index].get('key')), None)
        if glyph is None or glyph.body_hint is None:
            return False
        width, height = glyph.body_hint
        if int(graphics[index].get('rotation', 0)) % 180:
            width, height = height, width
        return self.resize_body(width, height)

    def _delete_selected_graphic(self):
        """Delete: remove the selected elements; with only pins selected, say why nothing happens."""
        if self._selected_graphic is not None:
            self._edit_selected_graphics('delete')
        else:
            self._say_pins_keep_their_set()

    def _say_pins_keep_their_set(self):
        """Tell on the status line that Delete, copy, duplicate and paste do not act on pins; True when said.

        Said only when pins are selected and no element is: the key would
        otherwise do nothing without a word, while R, Maiusc+R (Shift+R) and
        the arrows act on the same selection (parity with the footprint
        preview, which says the same for pads). With nothing selected the
        key stays quiet, and a selection holding elements is acted on as
        before. Every claim of the text is the code's: `edit_properties`
        opens the pin dialog on E, `_nudge_selected` moves the selected
        pins with the arrows, `rotate_pin` turns them on R and Shift+R.
        """
        if not self._selection_ids() or self.selected_graphics():
            return False
        self.set_status(self.tx(
            'I pin non si eliminano, duplicano o copiano da tastiera. Il loro insieme viene dai pad del '
            'footprint: E apre il pin, le frecce spostano i pin selezionati, R e Maiusc+R li ruotano.'))
        return True

    def _graphic_context_menu(self, index, global_pos):
        """@brief Right-click menu of a placed element: turn, mirror, delete, clipboard, properties, style.

        The menu is built and shown by the shared `canvas_menus` module (same
        words, icons and order as the footprint preview); the chosen key is
        dispatched by `_run_graphic_menu_key`.
        @param index Index of the right-clicked element in the draft graphics.
        @param global_pos Screen position (QPoint) of the menu.
        @note A right click on a member of the selection keeps the whole
            selection (the menu then acts on every selected element, as the
            pin menu does); on any other element that element becomes the
            selection. An unknown index then opens nothing.
        @note The clicked symbol point is read before the selection redraw:
            that redraw may refit or scroll the view, and the screen position
            would then name another point of the symbol.
        """
        click = self._symbol_point_at_global(global_pos)
        self._select_graphic(index, additive=index in self.selected_graphics())
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return
        group = self.selected_graphics()
        several = len(group) > 1 and index in group
        title = (self.tx('{count} elementi selezionati').format(count=len(group)) if several
                 else self.tx(str(graphics[index].get('label', ''))))
        # The point under the menu decides the vertex entries of a line or polygon
        # (plan docs/footprint-back-anchor-vertices-zones-plan.md, F3).
        picked = None if several else self.vertex_pick(index, *click)
        menu, keys = canvas_menus.build_element_menu(
            self, title, self._graphic_menu_entries(graphics[index], several, picked))
        chosen = canvas_menus.exec_element_menu(menu, keys, global_pos)
        if chosen is not None:
            self._run_graphic_menu_key(chosen, index, several, picked)

    def _symbol_point_at_global(self, global_pos):
        """The symbol point (mm, Y up) under a screen position of the view (`canvas_menus.scene_point_mm`)."""
        return canvas_menus.scene_point_mm(self.view, global_pos, SCENE_UNITS_PER_MM, -1.0)

    def _vertex_pick_reach_mm(self, stroke_width_mm=0.0):
        """@brief `canvas_menus.VERTEX_PICK_PX` converted to symbol mm at the current zoom, plus half the stroke.

        @param stroke_width_mm Stroke width of the picked shape, mm (KiCad's
            0 = default width adds nothing, as in `EDA_SHAPE::hitTest`).
        @return Reach in mm through the shared `canvas_menus.pick_reach_mm`.
        """
        return canvas_menus.pick_reach_mm(self.view.transform().m11(), SCENE_UNITS_PER_MM,
                                          stroke_width_mm=stroke_width_mm)

    def vertex_pick(self, index, x, y, reach=None):
        """@brief What a right click at (x, y) hits on a line or polygon element: a vertex, a segment or nothing.

        @param index Element index in the draft graphics.
        @param x Symbol X of the click, mm.
        @param y Symbol Y of the click, mm (Y up).
        @param reach Total pick reach in mm; None converts `canvas_menus.VERTEX_PICK_PX`
            with the current zoom (the same screen reach as the footprint
            preview) and adds half the shape's stroke width, as KiCad's
            `EDA_SHAPE::hitTest` does.
        @return A `vertex_edit.Pick` (vertex index among the distinct vertices,
            or segment index with the projected point); None when the element
            is not a line or polygon shape (`vertex_edit_shape`) or the click
            is off its outline.
        """
        from ..core.vertex_edit import pick
        from ..generators.symbol_glyphs import vertex_edit_shape
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return None
        shape = vertex_edit_shape(graphics[index])
        if shape is None:
            return None
        vertices, closed = shape
        if reach is None:
            primitive = (graphics[index].get('primitives') or [{}])[0]
            reach = self._vertex_pick_reach_mm(primitive.get('width', 0.0))
        return pick(vertices, (float(x), float(y)), closed, float(reach))

    def add_vertex(self, index, segment, x, y):
        """@brief Insert a vertex on a segment of a line or polygon element: one undo step.

        @param index Element index.
        @param segment Segment index (`vertex_edit.Pick.index` of a segment
            pick); a polygon's closing side is the last segment.
        @param x Symbol X of the point on the segment, mm (the projection of
            the click); snapped to the drawing grid as a handle drag is.
        @param y Symbol Y, mm (Y up).
        @return True when the draft was updated; False (with the reason in
            the status line) when the element is not a line/polygon, the
            segment is unknown, or the snapped point lands on an end of its
            segment; always False during a drag.
        """
        from ..core.vertex_edit import VertexEditRefused
        from ..generators.symbol_glyphs import insert_shape_vertex
        if self._symbol is None or self._gesture_before is not None:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        if not 0 <= index < len(graphics):
            return False
        sx, sy = self._grid_point(float(x), float(y))
        try:
            insert_shape_vertex(graphics[index], segment, sx, sy)
        except VertexEditRefused as refused:
            self.set_status(self.tx(canvas_menus.vertex_refusal_text(refused.reason)))
            return False
        return self._accept_geometry(self._with_graphics(rows, graphics))

    def remove_vertex(self, index, position):
        """@brief Remove one vertex of a line or polygon element: one undo step.

        @param index Element index.
        @param position Vertex index among the distinct vertices (a polygon's
            closing repeat is not a vertex of its own).
        @return True when the draft was updated; False (with the reason in the
            status line) when a line would keep fewer than 2 vertices, a
            polygon fewer than 3 or no area, the element is not a
            line/polygon or the vertex is unknown; the draft is then unchanged.
        """
        from ..core.vertex_edit import VertexEditRefused
        from ..generators.symbol_glyphs import remove_shape_vertex
        if self._symbol is None or self._gesture_before is not None:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        graphics = self._graphics(rows)
        if not 0 <= index < len(graphics):
            return False
        try:
            remove_shape_vertex(graphics[index], position)
        except VertexEditRefused as refused:
            self.set_status(self.tx(canvas_menus.vertex_refusal_text(refused.reason)))
            return False
        return self._accept_geometry(self._with_graphics(rows, graphics))

    def _property_context_menu(self, key, global_pos):
        """@brief Right-click menu of a property text (Reference/Value): «Posizione predefinita».

        Same entry, words and enabled rule as the footprint preview's text
        menu (`_footprint_text_context_menu`, plan docs/canvas-menus-plan.md
        C-M6): the entry is greyed out while the property already follows
        its default; choosing it is one undo step (`reset_property`).
        @param key One of `PROPERTY_KEYS`; anything else opens nothing.
        @param global_pos Screen position (QPoint) of the menu.
        @note Built and shown through `canvas_menus`, which schedules the
            menu for deletion whatever happens (no QMenu kept alive).
        """
        if self._symbol is None or key not in PROPERTY_KEYS:
            return
        entries = [canvas_menus.MenuEntry(
            'default_position', self.tx('Posizione predefinita'),
            enabled=key in self._chosen_properties(self.draft_rows()))]
        # No title line, as the footprint's text menu.
        menu, keys = canvas_menus.build_element_menu(self, '', entries)
        chosen = canvas_menus.exec_element_menu(menu, keys, global_pos)
        if chosen == 'default_position':
            self.reset_property(key)

    def reset_property(self, key):
        """@brief Put a property text (Reference or Value) back onto its default position.

        @param key One of `PROPERTY_KEYS`.
        @return True when the draft was updated; False when there is no symbol, a
            drag is in progress, the key is unknown or the property already
            follows its default.
        @note The inverse of `move_property`: the key is removed from the rows'
            `symbol_properties` mapping, so the property follows
            `default_property_positions` again (e.g. it clears a top pin added
            later); the other property keeps its own choice. One history entry.
        """
        if self._symbol is None or self._gesture_before is not None or key not in PROPERTY_KEYS:
            return False
        rows = self.draft_rows()
        stored = self._chosen_properties(rows)
        if key not in stored:
            return False
        anchors = self._property_positions(rows, self._symbol)
        chosen = {name: anchors[name] for name in stored if name != key}
        return self._accept_geometry(self._with_properties(rows, chosen))

    def _graphic_menu_entries(self, record, several, picked=None):
        """@brief Entries of the element menu, in display order (title excluded).

        @param record The right-clicked element.
        @param several True for the menu of a multi-selection (it stops after «Duplica»).
        @param picked `vertex_pick` of the click, or None: on a single line or
            polygon shape the vertex entries follow «Duplica», «Aggiungi vertice»
            enabled on a segment and «Rimuovi vertice» on a vertex.
        @return List of `canvas_menus.MenuEntry`.
        @note Decision C-M1 (2026-10-18): «Specchia» is greyed out on a single
            element made of one text, whose origin is its anchor: KiCad never
            mirrors the glyphs, so the mirror had no visible effect. A
            multi-selection keeps it, since it acts on the other elements.
        """
        from ..generators.symbol_glyphs import catalogue, is_wire
        tx = self.tx
        wire = is_wire(record)
        primitives = record.get('primitives') or [{}]
        is_text = primitives[0].get('kind') == 'text'
        entries = []
        # A wire is reshaped by dragging its vertices: turning or mirroring it
        # would detach its shape from the anchored ends (see `_edit_graphic`).
        if several or not wire:
            lone_text = is_text and len(primitives) == 1
            entries += canvas_menus.rotate_entries(tx)
            entries.append(canvas_menus.mirror_entry(tx, enabled=several or not lone_text))
        entries += [canvas_menus.delete_entry(tx, 'Elimina elemento'),
                    canvas_menus.copy_entry(tx), canvas_menus.duplicate_entry(tx)]
        if several:
            return entries
        from ..generators.symbol_glyphs import vertex_edit_shape
        if vertex_edit_shape(record) is not None:
            entries += canvas_menus.vertex_entries(tx, picked)
        entries.append(canvas_menus.properties_entry(tx))
        if is_text:
            entries.append(MenuEntry('edit_text', tx('Modifica testo…'), separator_before=True))
        elif not wire:
            # Stroke width, fill (the three KiCad fill modes) and stroke type
            # for shapes and glyphs (user, 2026-10-12: properties of the drawn
            # shapes). A wire is a connection: it keeps the menu of deletion only.
            current_fill = str(primitives[0].get('fill', 'none'))
            current_style = str(primitives[0].get('style', 'default'))
            entries += [
                MenuEntry('', tx('Riempimento'), separator_before=True, children=tuple(
                    MenuEntry(f'fill:{mode}', tx(label), checkable=True, checked=mode == current_fill)
                    for mode, label in FILL_LABELS)),
                MenuEntry('', tx('Tipo di linea'), children=tuple(
                    MenuEntry(f'style:{mode}', tx(label), checkable=True, checked=mode == current_style)
                    for mode, label in STYLE_LABELS)),
                MenuEntry('stroke_width', tx('Spessore del tratto…')),
            ]
        glyph = None if wire else next((g for g in catalogue() if g.key == record.get('key')), None)
        if glyph is not None and glyph.body_hint is not None:
            entries.append(MenuEntry('fit_body', tx('Adatta il rettangolo del corpo all’elemento')))
        return entries

    def _run_graphic_menu_key(self, key, index, several, picked=None):
        """@brief Run the operation of a chosen element-menu entry.

        @param key Key returned by `canvas_menus.exec_element_menu`.
        @param index Index of the right-clicked element.
        @param several True when the menu acted on a multi-selection.
        @param picked The `vertex_pick` the menu was built with (vertex entries only).
        """
        transforms = {canvas_menus.ROTATE_CCW: ('rotate', 90), canvas_menus.ROTATE_CW: ('rotate', -90),
                      canvas_menus.MIRROR: ('mirror', None), canvas_menus.DELETE: ('delete', None)}
        if key in transforms:
            operation, value = transforms[key]
            if several:
                self._edit_selected_graphics(operation, value)
            else:
                self._edit_graphic(index, operation, value)
        elif key == canvas_menus.COPY:
            self.copy_selected()
        elif key == canvas_menus.DUPLICATE:
            self.duplicate_selected()
        elif key == canvas_menus.PROPERTIES:
            self._edit_element_properties(index)
        elif key == canvas_menus.ADD_VERTEX and picked is not None:
            self.add_vertex(index, picked.index, *picked.point)
        elif key == canvas_menus.REMOVE_VERTEX and picked is not None:
            self.remove_vertex(index, picked.index)
        elif key == 'edit_text':
            self.edit_text(index)
        elif key.startswith('fill:'):
            self._edit_graphic(index, 'fill', key.split(':', 1)[1])
        elif key.startswith('style:'):
            self._edit_graphic(index, 'style', key.split(':', 1)[1])
        elif key == 'stroke_width':
            self._ask_stroke_width(index)
        elif key == 'fit_body':
            self.fit_body_to_graphic(index)

    def _ask_stroke_width(self, index):
        """Ask the stroke width in mm for one element and apply it (0 = KiCad default)."""
        from PyQt6.QtWidgets import QInputDialog
        graphics = self._graphics()
        if not 0 <= index < len(graphics):
            return
        primitives = graphics[index].get('primitives') or [{}]
        current = float(primitives[0].get('width', 0.0) or 0.0)
        value, accepted = QInputDialog.getDouble(
            self, self.tx('Spessore del tratto…'), self.tx('Spessore del tratto in mm (0 = predefinito di KiCad)'),
            current, 0.0, 5.0, 3)
        if accepted:
            self._edit_graphic(index, 'width', value)

    def retranslate(self):
        """@brief Refresh dynamic labels without losing unapplied edits."""
        if hasattr(self, 'glyph_combo'):
            self._fill_glyph_combo()
        if hasattr(self, 'palette'):
            self._fill_palette()
        self.title.setText(f"{self.tx('Simbolo')} · {self._name}" if self._name else self.tx('Simbolo'))
        self.footprint_label.setText(f"{self.tx('Footprint associato')}: {self._footprint}" if self._footprint else '')
        for button, source in self._icon_buttons:
            hint = button.property('shortcut_hint')
            tooltip = self.tx(source) + (f' ({hint})' if hint else '')
            button.defaultAction().setText(self.tx(source))
            button.defaultAction().setToolTip(tooltip)
            button.setToolTip(tooltip)
            button.setAccessibleName(self.tx(source))
        self.view.setToolTip(self.tx('Sinistro sullo spazio vuoto: sposta la vista. Rotella: zoom sul cursore. Adatta: mostra tutto.'))
        for index in range(self.angle_combo.count()):
            self.angle_combo.setItemText(index, self._angle_label(self.angle_combo.itemData(index)))
        self.angle_combo.setToolTip(self.tx('Angolo di linee e poligoni: libero, 90° o 45° '
                                            '(Maiusc+Spazio cambia modo mentre disegni, Maiusc tenuto libera il punto)'))
        self.properties_title.setTitle(self.tx('Proprietà'))
        # Mixed fields in the new language; `_changed` below refreshes the labels and choices.
        self.properties_panel.set_mixed_placeholder(self.tx(MIXED_PLACEHOLDER))
        for action in self.align_button.defaultAction().menu().actions():
            action.setText(self.tx(action.data()))
        for action in self.recovery_button.menu().actions():
            action.setText(self.tx(action.data()))
        self.table.setHorizontalHeaderLabels([self.tx(source) for source in COLUMN_SOURCES])
        self.table.setToolTip(self.tx(PIN_TABLE_TOOLTIP_SOURCE))
        self.pin_filter.setPlaceholderText(self.tx(PIN_FILTER_SOURCE))
        self._retranslate_pin_table_window()
        self.import_csv_button.setText(self.tx(PIN_CSV_IMPORT_SOURCE))
        self.export_csv_button.setText(self.tx(PIN_CSV_EXPORT_SOURCE))
        self.export_csv_button.setToolTip(self.tx(PIN_CSV_EXPORT_TOOLTIP_SOURCE))
        self.fields_editor.retranslate()
        # The labels of style, rail and side are written again by `_changed`
        # below: every cell compares its text, so the new language shows.
        for row in range(self.table.rowCount()):
            combo = self.table.cellWidget(row, 2)
            for index in range(combo.count()):
                combo.setItemText(index, self.tx(_TYPE_LABELS[combo.itemData(index)]))
        self._changed()

    def absent_pins(self, rows=None):
        """@brief Pins of the draft that the footprint has no electrical pad for.

        @param rows Draft rows to judge; None reads `draft_rows()`.
        @return Their numbers in draft order; [] when every row has a pad or
            when no pad list was given (`set_data` without `pad_ids`).
        """
        if self._source_key is None or self._source_key[3] is None:
            return []
        ids = {str(value).strip() for value in self._source_key[3]}
        rows = self.draft_rows() if rows is None else rows
        return [str(row.get('pin', '')).strip() for row in rows
                if str(row.get('pin', '')).strip() not in ids]

    def remove_absent_pins(self):
        """@brief «Rimuovi i pin assenti dal footprint»: drop those rows from the draft.

        @note A draft edit like any other (undo works, «Applica» confirms it,
            «Annulla» brings the rows back): the applied pinout and the
            .kicad_sym change only on «Applica». Wires anchored to a removed
            pin keep their last point, as for any pin that disappears
            (`set_data`). The duplicate-number error, if any, is kept.
        """
        absent = set(self.absent_pins())
        if not absent:
            return
        rows = [row for row in self.draft_rows() if str(row.get('pin', '')).strip() not in absent]
        # A pin hidden under a removed pin's stack would stay alone and
        # invisible, and a stack whose visible pin was removed would have
        # none left: shown again (`rows_without_orphan_stack_flags`).
        rows = rows_without_orphan_stack_flags(rows, rows)
        numbers = [str(row.get('pin', '')).strip() for row in rows]
        self._error = (self.tx('Il pinout contiene numeri duplicati: verifica la corrispondenza.')
                       if len(numbers) != len(set(numbers)) else '')
        self._populate(rows)
        self.set_status(self.tx('Pin assenti dal footprint tolti dalla bozza ({pins}): premi Applica '
                                'per confermare.').format(pins=', '.join(sorted(absent, key=lambda pin: pin_sort_key({'pin': pin})))))

    def draft_rows(self):
        """@brief Copy draft metadata and merge table names and electrical types.

        @return Deep copy of the draft rows with the table's names and electrical types merged in.
        """
        result = copy_rows(self._draft)
        for index, row in enumerate(result):
            row['name'] = self.table.item(index, 1).text().strip()
            row['electrical_type'] = self.table.cellWidget(index, 2).currentData()
        return result

    def has_pending_edits(self):
        """@brief Compare editable rows with the applied baseline.

        @return True when the draft differs from the applied baseline.
        """
        return self.draft_rows() != self._baseline

    def can_apply(self):
        """@brief Tell whether «Applica» would publish the edits now.

        @return True when there are pending edits and they are valid (the same
            state that enables the «Applica» button).
        """
        return self.apply_button.defaultAction().isEnabled()

    def discard_edits(self):
        """@brief Drop the unapplied edits and show the applied symbol again, as «Annulla» does.

        @note The draft stays recoverable as before: discarding only reloads
            the applied baseline into the editor.
        @note This is the OWNER's discard (leaving the project, a generation
            that replaces the draft): afterwards `has_pending_edits()` is
            False whatever the draft held. A pending repair of an unknown
            stored graphic style (`set_data`) is dropped with the rest, so
            the editor then shows the stored rows, invalid, and its status
            line names «Ripristina gli ultimi valori caricati» (restore the
            last loaded values), which brings the repaired rows back. The
            tab's own «Annulla» button keeps that repair (`_cancel_edits`).
        """
        self._populate(self._baseline)

    def _cancel_edits(self):
        """«Annulla»: drop the unapplied edits but keep the pending repair of an unknown stored graphic style.

        The user stays in the editor, so going back to the stored value
        would leave an invalid symbol; the rows shown are the loaded ones
        (`_loaded_rows`), equal to the baseline when nothing was repaired.
        """
        self._populate(self._loaded_rows())

    def footprint(self):
        """@brief Return the associated footprint library identifier.

        @return Footprint library identifier string (may be empty).
        """
        return self._footprint

    def source_revision(self) -> int:
        """@brief A counter that grows every time `set_data` loads a changed baseline, or `apply` applies one.

        @return The revision; two equal values mean `rows()` (the applied
            rows) are unchanged, so a text rendered from them can be reused
            (review pass 3: the KiCad gate renders the applied symbol on
            every refresh and must not pay a deep comparison each time).
        """
        return getattr(self, '_source_revision', 0)

    def rename_project(self, name, footprint, recovery_path):
        """@brief Follow a rename of the SAME project: new name, footprint link and recovery file.

        @param name The project (component) name after the rename.
        @param footprint The footprint identifier after the rename («Library:Name»).
        @param recovery_path The recovery file in the renamed folder, or None.
        @note Audit 2026-10-15, item 9. `set_data` treats a different name as
            another baseline, so a pending draft survived a rename only as an
            offer («Recupera bozza») and lost its undo history. A rename is the
            same project with the same rows: only the identity changes here;
            the draft, the history and the applied baseline stay as they are,
            and a pending draft is checkpointed at the new recovery file (the
            folder, with the project id, moved with the rename).
        """
        self._name, self._footprint = str(name), str(footprint)
        if self._source_key is not None:
            _old_name, pinout, _old_footprint, pad_ids = self._source_key
            self._source_key = deepcopy((self._name, pinout, self._footprint, pad_ids))
        path = Path(recovery_path) if recovery_path else None
        self._recovery_path = path
        self._draft_owner = path
        self._draft_owner_id = self._read_project_id(path) if path is not None else None
        # The same project: the pin filter and the view sort stay, bound to
        # the renamed recovery file (R3-L6 of 2026-11-21).
        self._pin_view_owner = (path, self._draft_owner_id) if path is not None else None
        self._pin_view_pending = False
        self.title.setText(f"{self.tx('Simbolo')} · {self._name}" if self._name
                           else self.tx('Simbolo'))
        self._retranslate_pin_table_window()
        self.footprint_label.setText(
            f"{self.tx('Footprint associato')}: {self._footprint}" if self._footprint else '')
        if self._symbol is not None:
            self._draw(self._symbol)      # the Value text shows the name
        if self.has_pending_edits():
            self._checkpoint_draft()

    def has_recoverable_draft(self) -> bool:
        """@brief Whether the editor holds a draft that is not shown: offered by «Recupera bozza» or carried by `set_data`.

        @return True while «Recupera bozza» (recover the draft) is offered
            (a recovery file, a superseded snapshot or an in-memory draft) or
            a draft carried by `set_data` waits for `set_recovery_path`;
            False otherwise. Unapplied edits SHOWN in the editor are
            `has_pending_edits`.
        @note The window renumbers the pins (`renumber_pins`) when either is
            true, so a draft waiting to be recovered follows renumbered pads
            like the shown one (review A, 2026-11-19).
        """
        return self._recoverable is not None or self._carry is not None

    def set_draft_pads(self, pads) -> None:
        """@brief Tell the editor which footprint pads the rows it is about to be given are numbered for.

        @param pads (number, copper identity) of every electrical pad
            (`MainWindow._electrical_pad_keys`), or None when unknown.
        @note Called by the owner BEFORE `set_data`. Steps of an
            auto-repeated key still unwritten are written first with the pads
            they were made for. From then on every recovery file and snapshot
            the editor writes carries these pads (`symbol_draft.save_draft`),
            so a new process can tell a crash draft numbered for other pads
            and renumber it (`_crash_draft_for_other_pads`).
        """
        self._checkpoint.flush()
        self._draft_pads = self._normalised_pads(pads)

    def draft_pads(self):
        """@brief The pads the editor's rows are numbered for, as last told.

        @return A list of (number, identity) pairs, or None when unknown.
        """
        return None if self._draft_pads is None else list(self._draft_pads)

    @staticmethod
    def _pads_argument(pads) -> dict:
        """{'pads': pads} for a draft write when the pads are known, else {}: an unknown numbering writes as before."""
        return {} if pads is None else {'pads': pads}

    @staticmethod
    def _normalised_pads(pads):
        """Pad keys as (number text, hashable identity) pairs, the stored form; None stays None."""
        if pads is None:
            return None
        from ..services.symbol_draft import pads_from_json, pads_json
        try:
            # Through the JSON form: what is compared is what a file holds.
            return pads_from_json(json.loads(json.dumps(pads_json(list(pads)))))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _pad_renames_between(before, after):
        """{old: new} numbers from pads `before` to pads `after`, or None when the pads cannot be followed.

        Structural (`core.pad_numbering.pad_renames`: the same copper at the
        same place under another number). None when nothing is renamed, the
        pads are unknown, or the two directions do not invert each other
        (a partial renumbering of a shared number): then nothing is guessed.
        """
        from ..core.pad_numbering import pad_renames
        if before is None or after is None or before == after:
            return None
        try:
            forward = pad_renames(before, after)
            back = pad_renames(after, before)
        except (TypeError, ValueError):
            return None
        if not forward or {new: old for old, new in forward.items()} != back:
            return None
        return forward

    def _crash_draft_for_other_pads(self, path):
        """The recovery file's draft renumbered for the pads the editor's rows are numbered for now, or None.

        The open case of review M7 (2026-11-19): the footprint draft
        renumbered pads (a swap 1 <-> 2), the symbol rows followed and were
        checkpointed, the program crashed. The new process loads the rows
        numbered for the APPLIED pads (the footprint draft is only offered),
        so the file's baseline fingerprint does not match and the draft was
        never offered -- the next checkpoint then overwrote it. The file
        records the pads its rows were numbered for (`save_draft(pads=)`):
        the current baseline renamed back to those numbers must match the
        stored fingerprint exactly, which proves the draft was made on these
        very rows; its rows are then renamed forward, as `renumber_pins`
        renames an offered draft (`renumbered_symbol_rows`), and the file is
        rewritten in the new numbering (atomic; on failure it stays readable
        with its pads). None when the file holds no pads, they are the
        current ones, they cannot be followed, or nothing matches.
        """
        from ..services.symbol_draft import draft_pads, load_draft, save_draft
        forward = self._pad_renames_between(draft_pads(path), self._draft_pads)
        if forward is None:
            return None
        back = {new: old for old, new in forward.items()}
        old_baseline = renumbered_symbol_rows(self._baseline, back)
        if old_baseline is None:
            return None
        # `set_data` keeps its rows in pin order: the baseline of the old
        # numbering was stored in ITS pin order.
        old_baseline.sort(key=pin_sort_key)
        rows = load_draft(path, old_baseline)
        if rows is None:
            return None
        renamed = renumbered_symbol_rows(rows, forward)
        if renamed is None:
            return None
        renamed.sort(key=pin_sort_key)
        if renamed == self._baseline:
            return None
        try:
            save_draft(path, self._baseline, renamed, **self._pads_argument(self._draft_pads))
        except OSError:
            # The file still holds the draft in its own numbering with its
            # pads: the next binding finds it again the same way.
            pass
        return renamed

    def renumber_pins(self, mapping, pads=None) -> bool:
        """@brief Give pins new numbers everywhere the editor keeps rows, all at once: the pads they stand for were renumbered.

        @param mapping {old number: new number} (`core.pad_numbering.pad_renames`
            of the pads the rows were numbered for against the pads they are
            numbered for now). Texts are stripped; an entry whose two sides
            are equal is ignored.
        @param pads (number, copper identity) of the pads the rows are
            numbered for AFTER the renumbering, or None to keep the pads
            last told (`set_draft_pads`). Written with the renamed offered
            draft and every later checkpoint.
        @return True when the editor now carries the new numbers (also for an
            empty mapping); False when nothing was changed: an empty or
            non-text number in `mapping`, a drag that cannot be ended, a
            rename that would put two rows of the applied baseline, the
            draft, the loaded rows or a recoverable draft on one number
            (`renumbered_symbol_rows`), or an offered draft that could not be
            kept on disk in the new numbering (`_keep_offer_renamed`; the
            status line says why).
        @note All at once, so a swap 1 <-> 2 stays a swap: the applied
            baseline, the draft, the loaded rows («Ripristina gli ultimi
            valori caricati»), every undo/redo step, the offered recoverable
            draft and a draft carried by `set_data`, the source key (its pad
            numbers judge the absent pins), the selection, the pins whose
            stored graphic style was repaired, and the wire points anchored to
            a pin. A per-pin edit of the draft (type, style, side) therefore
            stays on the pad it was made for, and `set_data` called next with
            rows numbered for the new pads rebases by number onto the right
            pins. An undo/redo step that cannot be renamed (it held a row,
            since removed, on a number now taken) ends the history there:
            undo stops at the last step that still means the same pins, and
            the status line says how many steps were dropped (review C,
            2026-11-19).
        @note Not a selection either: the selected pins keep their selection
            under the new numbers, `pins_selection_changed` is NOT emitted
            and the cross-probe stays where it is (review R2 of 2026-11-19,
            L2); a takeover by another view still waits for the user's next
            selection here (`probe_taken_elsewhere`). The probe rings asked
            by another view (`set_probe_pins`) are renamed with the same map
            (review R3, M2), so they stay on the same pins; the owner keeps
            its probe in the numbering it was made in and sends the rings
            again in the new numbering (`MainWindow._probe_numbers_for`,
            review of M12).
        @note Not an edit: no undo step is recorded and `has_pending_edits`
            keeps its value. `source_revision` grows (the applied rows,
            `rows()`, carry other numbers); `_populate` emits
            `export_enabled_changed` and, on a flip only,
            `draft_pending_changed`. The recovery file is rewritten bound to
            the renamed baseline. An OFFERED draft (`has_recoverable_draft`)
            is renamed too, also when the editor holds no edit of its own
            (review A, 2026-11-19: the window called this only for pending
            edits, and the reload that followed dropped the offer, so the
            next checkpoint overwrote it): the recovery file that offers it
            is rewritten in place with its binding renamed, and
            `_refresh_offer` tries that renamed binding before dropping the
            offer; an offered snapshot is rewritten in the new numbering
            (`_keep_offer_renamed`). Older superseded snapshots that are not
            offered keep their own numbering.
        """
        renames = {}
        for old, new in dict(mapping or {}).items():
            if not isinstance(old, (str, int)) or not isinstance(new, (str, int)) \
                    or isinstance(old, bool) or isinstance(new, bool):
                return False
            old, new = str(old).strip(), str(new).strip()
            if not old or not new:
                return False
            if old != new:
                renames[old] = new
        new_pads = self._draft_pads if pads is None else self._normalised_pads(pads)
        if not renames:
            self._draft_pads = new_pads
            return True
        if self._gesture_before is not None and not self._end_drag_for_command():
            return False
        # A click tool's points may be anchored to a pin by its number.
        self._router.disarm()
        # Steps of an auto-repeated key still unwritten belong to the old numbering.
        self._checkpoint.flush()

        def renamed(rows):
            """`renumbered_symbol_rows` of stored rows; None stays None."""
            return None if rows is None else renumbered_symbol_rows(rows, renames)

        draft = renamed(self.draft_rows())
        baseline = renamed(self._baseline)
        original = renamed(self._original)
        recoverable = renamed(self._recoverable)
        stale = renamed(self._stale_recoverable)
        carry = None
        if self._carry is not None:
            carry = dict(self._carry, old_baseline=renamed(self._carry['old_baseline']),
                         draft=renamed(self._carry['draft']))
        required = [(draft, True), (baseline, True), (original, True),
                    (recoverable, self._recoverable is not None),
                    (stale, self._stale_recoverable is not None)]
        if carry is not None:
            required += [(carry['old_baseline'], True), (carry['draft'], True)]
        if any(rows is None and needed for rows, needed in required):
            return False
        # The history keeps the steps that can be renamed around the current
        # one; a step that cannot ends it on that side.
        history = []
        start = 0
        for position, step in enumerate(self._history):
            moved = renamed(step)
            if moved is not None:
                history.append(moved)
                continue
            if position <= self._history_index:
                history, start = [], position + 1
            else:
                break
        index = self._history_index - start if 0 <= self._history_index - start < len(history) else -1
        cut = len(self._history) - len(history)
        # The offered draft's file is bound to the OLD numbering: it is kept
        # in the new one BEFORE anything changes, or nothing changes (an
        # offered draft is never left where a later checkpoint or binding
        # would lose it).
        kept = self._keep_offer_renamed(baseline, recoverable, new_pads)
        if kept is None:
            return False
        # Committed together, nothing above has changed the editor.
        self._draft_pads = new_pads
        self._baseline, self._original = baseline, original
        self._recoverable, self._stale_recoverable, self._carry = recoverable, stale, carry
        self._recoverable_snapshot, self._recoverable_from_main, binding = kept
        self._renumbered_binding = binding if binding is not None else renamed(self._renumbered_binding)
        self._history, self._history_index = history, index
        self._premigration_baseline = renamed(self._premigration_baseline)
        self._unconfirmed_plain = renamed(self._unconfirmed_plain)
        self._stored_styles = {renames.get(pin, pin): value for pin, value in self._stored_styles.items()}
        self._style_repairs = [renames.get(pin, pin) for pin in self._style_repairs]
        if self._source_key is not None:
            name, pinout, footprint, pad_ids = self._source_key
            moved = renamed(pinout)
            self._source_key = deepcopy((name, pinout if moved is None else moved, footprint,
                                         None if pad_ids is None else
                                         [renames.get(str(value).strip(), value) for value in pad_ids]))
        selected = {renames.get(pin, pin) for pin in self._selection_ids()}
        primary = renames.get(self._selected_pin, self._selected_pin)
        self._accepted_layout = None
        # The applied rows now carry other numbers: what the owner rendered
        # from `rows()` is to be recomputed.
        self._source_revision = getattr(self, '_source_revision', 0) + 1
        self._selected_pin, self._selected_pins = None, set()
        # The pins the owner was last told about are the same pins under
        # their new numbers: renamed with the selection, and nothing is told
        # while the editor is rebuilt, so a renumbering never announces a
        # selection change nor takes the cross-probe (review R2 of
        # 2026-11-19, L2: the redraws below told [] then the renamed pins).
        announced = frozenset(renames.get(pin, pin) for pin in self._announced_selection)
        # The probe rings another view asked for are the same pins under
        # their new numbers too (review R3, M2): renamed with the selection,
        # quietly, and drawn by the rebuild below.
        self._probe_numbers = frozenset(renames.get(pin, pin) for pin in self._probe_numbers)
        self._selection_untold += 1
        try:
            # Not an edit: the current history step is already the renamed draft.
            self._replaying = True
            try:
                self._populate(draft)
            finally:
                self._replaying = False
            if self._history_index < 0:
                self._record(self.draft_rows())
            self.undo_button.defaultAction().setEnabled(self._history_index > 0)
            self.redo_button.defaultAction().setEnabled(self._history_index + 1 < len(self._history))
            if selected:
                self._select_pins(selected, primary, by_user=False)
        finally:
            self._selection_untold -= 1
            self._announced_selection = announced
        if cut:
            # The user is told why «Annulla» (undo) no longer goes as far back (review C).
            self.set_status('\n'.join(filter(None, [self.status.text(),
                                                    self.tx(RENUMBER_HISTORY_SOURCE).format(count=cut)])))
        return True

    def _keep_offer_renamed(self, baseline, recoverable, pads=None):
        """Keep the offered draft on disk in the new numbering before `renumber_pins` commits it.

        `baseline` and `recoverable` are the renamed applied rows and the
        renamed offered draft; `pads` the pads they are numbered for (written
        with them, None when unknown). Returns (snapshot file or None, offered from
        the recovery file, binding) for the state to commit, or None when
        the draft could not be kept: the renumbering is then refused and
        nothing is changed (the write's own status line says why).
        `binding` is the renamed baseline the recovery file is now bound to,
        remembered for `_refresh_offer`, else None.
        - Nothing offered, or no recovery file (the offer lives in memory
          only): nothing to write, the current state is returned.
        - Offered from the recovery file: the file is rewritten in place,
          atomically, with the same draft and its binding renamed
          (`symbol_draft.save_draft`), so «Recupera bozza» finds it with the
          renamed baseline, and `_refresh_offer` finds it again after a
          reload whose baseline differs (`_renumbered_binding`). When that
          write fails the draft is kept as a superseded snapshot instead.
        - Offered from a superseded snapshot or from memory: a snapshot in
          the new numbering is written and the old snapshot file removed
          after it (left, it would be carried onto the new pins BY NUMBER).
        """
        path = self._recovery_path
        if self._recoverable is None or path is None:
            return self._recoverable_snapshot, self._recoverable_from_main, None
        if self._recoverable_from_main and self._recoverable_snapshot is None:
            from ..services.symbol_draft import save_draft
            try:
                if save_draft(path, baseline, recoverable, **self._pads_argument(pads)):
                    return None, True, copy_rows(baseline)
            except OSError:
                # Atomic: the file still holds the draft in the old numbering;
                # the snapshot below keeps it in the new one.
                pass
        old_file = self._recoverable_snapshot
        snapshot = self._write_snapshot(path, deepcopy(baseline), deepcopy(recoverable), **self._pads_argument(pads))
        if snapshot is None:
            return None
        if old_file is not None and old_file != snapshot:
            try:
                old_file.unlink(missing_ok=True)
            except OSError:
                pass
        return snapshot, False, None

    def set_reference(self, prefix):
        """@brief Set the designator prefix drawn as the Reference text («U?»).

        @param prefix Letters of the designator; blank falls back to «U».
        @note Only the drawing changes: the prefix itself lives in the
            project metadata and reaches the file through `SymbolMetadata`.
        """
        prefix = str(prefix or '').strip() or 'U'
        if prefix != self._reference:
            self._reference = prefix
            if self._symbol is not None:
                self._draw(self._symbol)

    def set_error(self, message):
        """@brief Record a blocking error and refresh editor action states.

        @param message Error text; converted to str and kept until cleared.
        """
        self._error = str(message)
        self._changed()

    def set_status(self, message):
        """@brief Show a nonblocking export result without changing draft validity.

        @param message Status text shown in the status label.
        """
        self.status.setText(str(message))

    def apply(self):
        """@brief Publish valid draft rows for persistence while retaining a rollback baseline."""
        if not self.apply_button.isEnabled():
            return
        self._applying = True
        self._apply_previous_baseline = deepcopy(self._baseline)
        self._baseline = self.draft_rows()
        self._source_revision = getattr(self, '_source_revision', 0) + 1
        self._changed()
        self.edits_applied.emit(self.rows())
        self._applying = False
        self._checkpoint_draft()

    def reject_apply(self, message):
        """@brief Keep the editable draft and its history when persistence fails.

        @param message Status text explaining why the apply was rejected.
        """
        self._applying = False
        self._baseline = deepcopy(self._apply_previous_baseline)
        self._source_revision = getattr(self, '_source_revision', 0) + 1
        self._changed()
        self.set_status(message)

    def accept_apply(self):
        """@brief Synchronize the saved source without throwing away undo history."""
        if self._source_key is not None:
            name, _, footprint, pad_ids = self._source_key
            self._source_key = deepcopy((name, self._baseline, footprint, pad_ids))
        # The repaired rows are now the stored ones: the notice of an
        # unknown stored graphic style has nothing left to name.
        self._style_repairs = []
        self._stored_styles = {}

    def _changed(self, *_):
        if self._loading:
            return
        rows = self.draft_rows()
        dirty = rows != self._baseline
        valid = bool(rows) and not self._error
        accepted, self._accepted_layout = self._accepted_layout, None
        try:
            pins, body = symbol_inputs(rows)
            # Hidden pin names: no growth for meeting names (the layout's rule).
            names_hidden = symbol_pin_names_hidden(rows)
            # `_accept_geometry` already laid out these very inputs: the
            # comparison is on the data, so any difference lays out again.
            symbol = (accepted[2] if accepted is not None and accepted[:2] == (pins, body)
                      and accepted[3:] == (names_hidden,)
                      else layout_symbol(pins, body, names_hidden=names_hidden) if pins else None)
        except ValueError as exc:
            valid = False
            symbol = None
            self.status.setText(self.error_text(exc))
        else:
            status = (self.tx('Nessun pin disponibile: carica o analizza un progetto.') if not rows else self.tx('Modifiche non applicate.') if dirty else self.tx('Simbolo pronto per la verifica e l’esportazione.'))
            # Non-blocking notes of the pin normalisation (a pin name whose
            # spaces become «_», as KiCad rewrites it on load): the exported
            # symbol carries the rewritten name, so the user is told here,
            # on the same status line as the other non-blocking messages,
            # once per note (follow-up of review 2026-10-27, G2).
            notes = self._normalization_notes(pins)
            self.status.setText('\n'.join([status, *notes]) if notes else status)
        if self._error:
            self.status.setText(self._error)
        # The user fields («Campi») are checked like the writer checks them
        # (`validate_symbol_fields`): a wrong name blocks «Applica» with its
        # reason, while the symbol stays drawn (a field is not geometry).
        # Stored lists that differ between rows, or that no editor wrote,
        # are shown as far as they can be read (the first carrying row's
        # list) and block «Applica» with a line that says what the section
        # shows and how to settle it; nothing is discarded until the user
        # edits the section (review finding 6, 2026-11-19).
        fields, field_problem, field_pin = readable_symbol_fields(rows)
        field_text = None
        if field_problem is not None:
            field_text = (self.tx(FIELDS_INCONSISTENT_SOURCE).format(pin=field_pin)
                          if field_problem == FIELDS_INCONSISTENT else self.tx(FIELDS_MALFORMED_SOURCE))
        else:
            try:
                validate_symbol_fields(fields)
            except ValueError as exc:
                field_text = self.error_text(exc)
        if field_text is not None:
            valid = False
            self.status.setText('\n'.join(filter(None, [self.status.text(), field_text])))
        unrepaired = [str(row.get('pin', '')) for row in rows if row.get(PIN_GRAPHIC_STYLE_KEY) is not None
                      and row.get(PIN_GRAPHIC_STYLE_KEY) not in PIN_GRAPHIC_STYLES]
        if unrepaired:
            # The draft itself holds the unknown style (the owner dropped the
            # pending repair with the other edits, `discard_edits`): the
            # symbol is invalid, and the line names the command that brings
            # the repaired rows back, enabled in exactly this state.
            self.status.setText('\n'.join([self.status.text(), self.tx(
                'Stile grafico sconosciuto nei dati salvati per i pin: {pins}. Usa «Ripristina gli ultimi valori '
                'caricati» per riportarlo a «Linea», poi premi «Applica».').format(pins=', '.join(unrepaired))]))
        elif self._style_repairs and dirty:
            # An unknown stored graphic style was put back to the plain line
            # at load and the repair is not applied yet: said under whatever
            # the status holds (also an error), composed here so a language
            # change words it again. Once applied the draft equals the
            # baseline and the line goes; a refused apply brings it back.
            self.status.setText('\n'.join([self.status.text(), self._style_repair_notice(self._style_repairs)]))
        self.absent_pins_button.defaultAction().setEnabled(bool(self.absent_pins(rows)))
        self.apply_button.defaultAction().setEnabled(valid and dirty)
        # «Annulla» (cancel) goes back to the loaded rows, which keep the
        # pending repair of an unknown stored style (`_loaded_rows`): with
        # nothing else to drop it is disabled, never a button that does nothing.
        self.cancel_button.defaultAction().setEnabled(
            dirty and (not self._stored_styles or rows != self._loaded_rows()))
        self.reset_button.defaultAction().setEnabled(bool(rows) and rows != self._original)
        export_enabled = valid and not dirty
        self.export_button.defaultAction().setEnabled(export_enabled)
        self.export_enabled_changed.emit(export_enabled)
        self._symbol = symbol
        if not self._replaying and self._gesture_before is None:
            self._record(rows)
        self.undo_button.defaultAction().setEnabled(self._history_index > 0)
        self.redo_button.defaultAction().setEnabled(self._history_index + 1 < len(self._history))
        self.layout_reset_button.defaultAction().setEnabled(bool(rows))
        self._refresh_arrange_action(rows, symbol)
        # The table columns the draft and the layout decide (style, hidden,
        # rail, side, stack) and the «Campi» section follow every change,
        # writing only what differs.
        self._refresh_pin_cells(rows, symbol)
        # Fields are stored on the pin rows: without a pin there is nowhere
        # to keep them, so the section says why it is disabled (finding 7).
        self.fields_editor.set_available(bool(rows))
        self.fields_editor.set_fields(fields)
        # `rows` is this call's own copy of the draft (nothing above changes
        # it): the redraw reuses it instead of copying the draft again, and
        # the checkpoint the comparison already made.
        self._draw(symbol, rows)
        self._checkpoint_draft(rows, dirty)
        # Told last, on a flip only: a drag step or one more edit of a draft
        # already pending costs one comparison of two booleans.
        if dirty != self._draft_pending:
            self._draft_pending = dirty
            self.draft_pending_changed.emit(dirty)

    def _record(self, rows):
        if self._history_index >= 0 and self._history[self._history_index] == rows:
            return
        del self._history[self._history_index + 1:]
        self._history.append(copy_rows(rows))
        self._history = self._history[-100:]
        self._history_index = len(self._history) - 1

    def _end_drag_for_command(self):
        """@brief Cancel the drag in progress, once, before an edit command acts; tell whether the command may go on.

        @return True when no drag runs any more (none was running, or the
            controller cancelled it); False when a drag state is left that
            the controller does not own, and the command must not act.
        @note Decision C3 of the review of 2026-10-29, the same in both tabs:
            an edit command (undo/redo, Delete, duplicate, paste, nudge,
            rotate) pressed while the mouse drags cancels the drag through
            the gesture controller (`gesture_end(commit=False)`: the drag's
            initial rows come back) and then applies to those rows. Before,
            the symbol ignored the command while the footprint preview
            cancelled and applied it.
        """
        if self._gesture_before is not None:
            self._gestures.cancel()
        return self._gesture_before is None

    def _restore_history(self, index):
        """Replace the draft with history snapshot `index` (undo/redo); the element selection and any armed click tool are dropped.

        A drag in progress is cancelled first, once, when there is a snapshot
        to go to (review 2026-10-29, C3, as the footprint preview does).
        """
        if self._gesture_before is not None and not (
                0 <= index < len(self._history) and self._end_drag_for_command()):
            return
        # The points a click tool collected were snapped and anchored on the
        # draft being replaced (a pin end, an element terminal): the tool is
        # abandoned, as the footprint preview does on Ctrl+Z / Ctrl+Y, even
        # when there is nothing to undo (review 2026-10-27, D1; plan
        # docs/canvas-clicktools-plan.md C13).
        self._router.disarm()
        if not 0 <= index < len(self._history):
            return
        self._history_index = index
        # The element selection is made of indices into the replaced list:
        # kept, it would select whatever element now has the same index
        # (phase D, 2026-10-18; the footprint preview clears it too).
        self._element_selection.clear()
        self._replaying = True
        try:
            self._populate(self._history[index])
        finally:
            self._replaying = False

    def undo(self):
        """@brief Restore the preceding draft snapshot from local edit history."""
        self._restore_history(self._history_index - 1)

    def redo(self):
        """@brief Restore the next draft snapshot from local edit history."""
        self._restore_history(self._history_index + 1)

    def reset_layout(self):
        """@brief Restore two-column placement while preserving pin identities and roles.

        @note A click tool armed on the old layout is abandoned first: its
            points were anchored to pins that are about to move (review
            2026-10-27, D1; plan docs/canvas-clicktools-plan.md C13).
        @note Only the LAYOUT is reset: body size, pin sides, offsets,
            positions, angles, pin lengths and property positions. The
            declared per-pin attributes (`symbol.SYMBOL_PIN_ATTRIBUTE_KEYS`: graphic
            style, hidden flag, text size) are kept, and so are the drawn
            elements and the shared display keys. The pin length goes with
            the layout: a length that suited a free position can put the
            connection point of a side pin off the 2.54 mm grid, and the
            reset would give an invalid symbol.
        @note A pin stack is a matter of positions, so the reset separates
            it: the pins the STACK had hidden are shown again (their hidden
            flag existed only because they were stacked,
            `symbol.PIN_STACK_HIDDEN_KEY`), instead of being left as lone
            invisible pins on the two columns. A pin the user had hidden,
            before stacking it or outside any stack, keeps its flag.
        @note This works on a draft that does not lay out too, the state in
            which the stack refusals name this command (one pin of a stack
            renamed in the table, for example): which pins the stack had
            hidden is read from the rows, never from the drawn layout.
        """
        self._router.disarm()
        before = self.draft_rows()
        rows = copy_rows(before)
        for index, row in enumerate(rows):
            for key in LAYOUT_ROW_KEYS:
                row.pop(key, None)
            row['symbol_side'] = two_column_side(index, len(rows))
        self._populate(rows_without_orphan_stack_flags(before, rows))

    @staticmethod
    def _type_unconfirmed(row):
        """Whether nobody confirmed the electrical type of a pin row.

        The one rule of the review («Tipo elettrico da verificare», type to
        verify) and of «Disponi per funzione» (arrange by function): a proof
        explicitly revoked (`electrical_type_reviewed` False: a default put
        in place of an unknown type, a pin renamed afterwards), or a
        `passive`/`unspecified` type nobody confirmed, which is what a pin
        gets when nothing was declared for it.
        """
        return (row.get('electrical_type_reviewed') is False or
                row.get('electrical_type', 'passive') in ('passive', 'unspecified')
                and not row.get('electrical_type_reviewed'))

    def arrange_refusal(self):
        """@brief Why «Disponi per funzione» cannot act now.

        @return '' when the command is available, else the translated reason,
            shown as the tooltip of the disabled button: no pins, a draft
            that does not lay out, a composed functional symbol
            (`symbol_composed`: its layout is the drawing of coil and
            contacts, which the «Simbolo funzionale» toggle switches off),
            or no pin the command could place because no type is confirmed
            (`_arrangeable_pins`), with the remedy.
        """
        return self._arrange_refusal(self.draft_rows(), self._symbol)

    def _arrange_refusal(self, rows, symbol):
        """The reason of `arrange_refusal` for the given rows and their layout (None: they do not lay out)."""
        if not rows:
            return self.tx('Disponi per funzione: nessun pin da disporre, carica o analizza un progetto.')
        if any(row.get('symbol_composed') for row in rows):
            return self.tx('Disponi per funzione non vale per il simbolo funzionale (bobina e contatti): '
                           'spegni «Simbolo funzionale» per disporre i pin nel riquadro.')
        if symbol is None:
            return self.tx('Disponi per funzione: il simbolo non è valido, correggi prima l’errore '
                           'indicato sotto il disegno.')
        if not self._arrangeable_pins(rows, symbol):
            # Finding 7 of the real run of 2026-11-20: with every type
            # unconfirmed the command only packed the pins again on the
            # sides they stood on, recorded an undo step and said «Pin
            # disposti per funzione» (pins arranged by function).
            return self.tx(ARRANGE_UNCONFIRMED_SOURCE)
        return ''

    def _arrangeable_pins(self, rows, symbol):
        """The pins «Disponi per funzione» could place by their type: the pin standing for each stack, type confirmed.

        `arrange_by_function` classifies the visible pin of a stack (the
        first one when all are hidden) and moves the others with it, and it
        keeps on its side every pin listed as unconfirmed
        (`_type_unconfirmed`): when no standing pin is confirmed, no pin
        can be placed by its function, whatever the types say.
        """
        unconfirmed = {str(row.get('pin', '')) for row in rows if self._type_unconfirmed(row)}
        followers = set()
        for group in pin_stacks(symbol.pins):
            holder = next((placed for placed in group if not placed.pin.hidden), group[0])
            followers.update(placed.pin.number for placed in group if placed is not holder)
        return [placed.pin.number for placed in symbol.pins
                if placed.pin.number not in followers and placed.pin.number not in unconfirmed]

    def _refresh_arrange_action(self, rows, symbol):
        """Enable «Disponi per funzione» or disable it with the reason as its tooltip (`arrange_refusal`)."""
        # Called by `_changed` with the layout it just computed, before
        # `self._symbol` is replaced; composed here so a language change
        # words the tooltip again.
        reason = self._arrange_refusal(rows, symbol)
        tooltip = reason or self.tx(ARRANGE_SOURCE)
        self.arrange_button.defaultAction().setEnabled(not reason)
        self.arrange_button.defaultAction().setToolTip(tooltip)
        self.arrange_button.setToolTip(tooltip)

    def arrange_by_function(self):
        """@brief «Disponi per funzione»: place the pins by their declared electrical type (KLC S4.2), as one undo step.

        @return True when the draft was arranged (also when it already was);
            False when the command is not available (`arrange_refusal`, its
            reason put on the status line, no undo step) or the arranged
            pins do not lay out (the draft is left as it was and the status
            line says why).
        @note The placement is `symbol.arrange_by_function`'s: inputs left,
            outputs right, supplies with a declared rail at the top
            (positive) or the bottom (ground, negative), bidirectional pins
            where they balance the sides, everything whose type does not
            say a side kept on its side. Only declared attributes are read,
            never a pin name. Every declared per-pin attribute, every drawn
            element and the stacks are kept; positions, angles, offsets, pin
            lengths and the Reference/Value positions are computed again.
        @note The status line counts what the command could not place by
            function and says where to declare it: power pins without a
            rail («Polarità alimentazione» in the pin dialog) and pins whose
            type nobody confirmed (the «Tipo elettrico» column). It also
            counts the pin texts that still overlap in the arranged symbol
            (`review_issue_items`), with the way to clear them.
        """
        refusal = self.arrange_refusal()
        if refusal:
            # Nothing is changed and no undo step is recorded; the reason the
            # disabled button shows as its tooltip goes on the status line too.
            self.set_status(refusal)
            return False
        if not self._end_drag_for_command():
            return False
        self._router.disarm()
        rows = self.draft_rows()
        try:
            result = arrange_by_function(rows, self._symbol, {
                str(row.get('pin', '')) for row in rows if self._type_unconfirmed(row)})
        except ValueError as exc:
            self.set_status(self.error_text(exc))
            return False
        self._populate(result.rows)
        notes = [self.tx('Pin disposti per funzione.')]
        if result.power_without_rail:
            notes.append(self.tx(
                '{count} pin di alimentazione senza polarità dichiarata sono rimasti su un lato: dichiara '
                '«Polarità alimentazione» nelle proprietà del pin (E) e ripeti il comando.').format(
                    count=len(result.power_without_rail)))
        if result.unconfirmed:
            notes.append(self.tx(
                '{count} pin hanno il tipo non confermato: restano sul loro lato. Conferma il tipo nella '
                'colonna «Tipo elettrico» della tabella dei pin e ripeti il comando.').format(
                    count=len(result.unconfirmed)))
        # The body is sized from the name lengths (`layout_symbol`), an
        # estimate of the drawn texts: whatever still overlaps in the drawn
        # symbol is said here, never hidden behind the success line.
        overlapping = sum(1 for kind, _text, _pins in self.review_issue_items() if kind == 'text_overlap')
        if overlapping:
            notes.append(self.tx(
                '{count} coppie di testi dei pin si sovrappongono ancora: allarga il corpo trascinando una '
                'maniglia del riquadro, oppure sposta i pin.').format(count=overlapping))
        self.set_status('\n'.join(notes))
        return True

    def _selection_ids(self):
        if self._selected_pin in self._selected_pins:
            return self._selected_pins.copy()
        return {self._selected_pin} if self._selected_pin is not None else set()

    def _select_pins(self, numbers, primary=None, by_user=True):
        """Select the pins `numbers` (stacks whole) and redraw; `primary` is the pin the dialogs act on.

        `by_user` False marks a program action that only restores a selection
        (`renumber_pins`): it leaves the pending retell of a probe takeover
        (`probe_taken_elsewhere`) for the user's next selection.
        """
        if self._symbol is None:
            return
        valid = {p.pin.number for p in self._symbol.pins}
        # A stack is selected as a whole: one picture on the canvas, and a
        # move of part of it would leave an illegal coincidence behind.
        self._selected_pins = self._with_stacks(set(numbers) & valid)
        if by_user:
            self._consume_retell()
        if self._selected_pins:
            self._selected_graphic = None
            self._selected_graphics = set()
        self._selected_pin = primary if primary in self._selected_pins else next(
            (p.pin.number for p in self._symbol.pins if p.pin.number in self._selected_pins), None)
        self._syncing_selection = True
        try:
            self.table.clearSelection()
            for index, row in enumerate(self._draft):
                if str(row['pin']) in self._selected_pins:
                    self.table.selectionModel().select(self.table.model().index(index, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        finally:
            self._syncing_selection = False
        self._draw(self._symbol)

    def _toggle_selection(self, number):
        chosen = self._selection_ids()
        # A stack toggles as a whole, like it is selected (`_select_pins`).
        stack = set(self.stack_members(number)) or {number}
        if number in chosen:
            chosen -= stack
        else:
            chosen |= stack
        self._select_pins(chosen, number)

    def stack_members(self, number):
        """@brief The pins stacked with a pin (KLC S4.3: one connection point, one visible pin).

        @param number Pin number.
        @return The numbers of every pin at that pin's connection point, the
            pin itself included, in row order; [] when the pin stands alone,
            is unknown, or there is no valid symbol.
        """
        if self._symbol is None:
            return []
        for group in pin_stacks(self._symbol.pins):
            if any(placed.pin.number == str(number) for placed in group):
                return [placed.pin.number for placed in group]
        return []

    def _with_stacks(self, numbers):
        """`numbers` (a set of pin numbers) plus every pin stacked with one of them."""
        if self._symbol is not None and numbers:
            for group in pin_stacks(self._symbol.pins):
                stacked = {placed.pin.number for placed in group}
                if stacked & numbers:
                    numbers = numbers | stacked
        return numbers

    def stack_refusal(self, numbers=None):
        """@brief Why the given pins cannot be stacked by «Impila i pin selezionati».

        @param numbers Pin numbers; None reads the pin selection.
        @return '' when they can form a legal stack (KLC S4.3), else a reason
            code: `count` (fewer than two pins, or no valid symbol),
            `stacked` (they are one stack already), `names` (different pin
            names), `types` (different electrical types) or `no_connect`
            (a not-connected pin is never stacked).
        @note The names compared are the ones the symbol writes
            (`symbol_inputs`); their equality is KLC's definition of a
            stack, not a reading of what a name means. The command asks for
            EQUAL declared types: the file then writes the hidden pins of a
            supply or output stack `passive` by itself (`stack_written_types`).
        """
        numbers = self._selection_ids() if numbers is None else {str(number) for number in numbers}
        pins = [] if self._symbol is None else [p for p in self._symbol.pins if p.pin.number in numbers]
        if len(pins) < 2:
            return 'count'
        if len({(p.x, p.y) for p in pins}) == 1:
            return 'stacked'
        # The rule itself, asked for the stack the command would make: the
        # first pin visible, the others hidden, one angle and length.
        return pin_stack_problem((p.pin.name, p.pin.electrical_type, bool(index), None, None)
                                 for index, p in enumerate(pins)) or (
            'types' if len({p.pin.electrical_type for p in pins}) > 1 else '')

    def _confirm_stack_net(self, numbers):
        """Ask before stacking pins that are not power pins; True when the stack may be made.

        A stack is one connection point, so the schematic joins its pins in
        one net. For supply pins (declared `power_in`/`power_out`, KLC S4.3's
        own case) that is the intent and nothing is asked. Any other pins
        that share a name are not necessarily one net: the two terminals of
        a coil may both be named «Coil» (finding 8 of the real run of
        2026-11-20), and stacking them would short the coil. The question
        names the pins and says they become one net; «No» (the default)
        stacks nothing. Decided on the DECLARED electrical type only, never
        on the pin name, and only on a type somebody CONFIRMED
        (`_type_unconfirmed`, review of 2026-11-20: a power type guessed by
        the AI, or revoked by a rename, skipped the question and shorted a
        coil).
        """
        wanted = {str(number) for number in numbers}
        types = {p.pin.electrical_type for p in self._symbol.pins if p.pin.number in wanted}
        rows = [row for row in self.draft_rows() if str(row.get('pin', '')) in wanted]
        confirmed = bool(rows) and not any(self._type_unconfirmed(row) for row in rows)
        if types and types <= set(POWER_PIN_TYPES) and confirmed:
            return True
        from PyQt6.QtWidgets import QMessageBox
        answer = QMessageBox.question(
            self, self.tx(STACK_CONFIRM_TITLE_SOURCE), self.tx(STACK_CONFIRM_SOURCE).format(pins=', '.join(numbers)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def stack_pins(self, numbers=None, anchor=None):
        """@brief «Impila i pin selezionati»: put the pins on one connection point as a KLC S4.3 stack, one undo step.

        @param numbers Pin numbers to stack; None reads the pin selection.
        @param anchor The pin whose position, angle and length the stack
            takes and which stays visible; None (or a pin outside
            `numbers`) is the active pin of the selection, else the first
            visible pin in row order, else the first pin. A HIDDEN pin is
            the anchor only when every pin to stack is hidden: otherwise
            the first visible pin in row order takes its place, so that a
            pin the user hid on purpose is not shown by the stack.
        @return True when the draft holds the stack; False when the pins
            cannot form one (`stack_refusal`), during a refused drag, when
            the user declines the confirmation, or when the layout refuses
            the result (nothing is changed).
        @note Pins that are not power pins are stacked only after a
            confirmation that names them and says they become one net
            (`_confirm_stack_net`): equal names (KLC S4.3) do not prove one
            net. Declined, nothing changes, no undo step is recorded, and
            the status line says the pins stay apart. Supply stacks (GND,
            VCC: declared `power_in`/`power_out`) are made without asking.
        @note Every pin stays a pin of its own with its own number, one per
            footprint pad: only its position, angle, length and hidden flag
            change. The pin table keeps every row and its declared type.
        @note Every hidden flag the stack changes is recorded, so that
            «Separa i pin impilati» (separate) gives each pin back the
            visibility it had: a visible pin hidden under the anchor gets
            `PIN_STACK_HIDDEN_KEY`; a user-hidden anchor (every pin hidden)
            is shown and gets `PIN_STACK_SHOWN_KEY`; a pin the stack had
            shown before and now hides is hidden again without a mark.
        """
        if self._symbol is None or not self._end_drag_for_command():
            return False
        numbers = self._selection_ids() if numbers is None else {str(number) for number in numbers}
        if self.stack_refusal(numbers):
            return False
        placed = {p.pin.number: p for p in self._symbol.pins if p.pin.number in numbers}
        if not self._confirm_stack_net(list(placed)):
            self.set_status(self.tx(STACK_CANCELLED_SOURCE).format(pins=', '.join(placed)))
            return False
        visible = [number for number, item in placed.items() if not item.pin.hidden]
        anchor = str(anchor) if anchor is not None else self._selected_pin
        # A hidden pin (the user's «Pin nascosto», or one under another
        # stack) stands for the stack only when no visible pin can.
        if anchor not in placed or (placed[anchor].pin.hidden and visible):
            anchor = visible[0] if visible else next(iter(placed))
        target = placed[anchor]
        rows = self._free_rows(self.draft_rows(), self._symbol)
        length = next(row.get('symbol_pin_length') for row in rows if str(row['pin']) == anchor)
        for row in rows:
            number = str(row['pin'])
            if number not in placed:
                continue
            row['symbol_position'] = [target.x, target.y]
            row['symbol_angle'] = target.angle
            if length is None:
                row.pop('symbol_pin_length', None)
            else:
                row['symbol_pin_length'] = length
            if number == anchor:
                if row.get('symbol_pin_hidden') and not row.get(PIN_STACK_HIDDEN_KEY):
                    # Hidden by the user and shown only to stand for the
                    # stack: separating the stack hides it again.
                    row[PIN_STACK_SHOWN_KEY] = True
                row.pop('symbol_pin_hidden', None)
                row.pop(PIN_STACK_HIDDEN_KEY, None)
            elif row.pop(PIN_STACK_SHOWN_KEY, None):
                # Shown by an earlier stack while the user had hidden it:
                # hidden again, as the user's own choice (no stack mark).
                row['symbol_pin_hidden'] = True
            elif not row.get('symbol_pin_hidden'):
                # Hidden BY the stack, and recorded as such: separating the
                # stack shows this pin again. A pin the user had already
                # hidden gets no mark and stays hidden afterwards.
                row['symbol_pin_hidden'] = True
                row[PIN_STACK_HIDDEN_KEY] = True
        if not self._accept_geometry(rows, stacking=True):
            return False
        status = self.tx('Pin impilati sul pin {pin}: {pins}. Resta visibile solo il pin {pin}; '
                         '«Separa i pin impilati» li rimette uno accanto all’altro.').format(
                             pin=anchor, pins=', '.join(placed))
        if not visible:
            # Every pin was hidden on purpose: say which one the stack shows
            # and that separating gives it back its hidden flag.
            status += ' ' + self.tx('Il pin {pin} era nascosto: è visibile perché una pila ne mostra uno, e '
                                    '«Separa i pin impilati» lo nasconde di nuovo.').format(pin=anchor)
        self.set_status(status)
        return True

    def unstack_pins(self, number=None):
        """@brief «Separa i pin impilati»: put the pins of a stack side by side and show them, one undo step.

        @param number A pin of the stack; None reads the active pin.
        @return True when the draft holds the separated pins; False when the
            pin is not stacked, during a refused drag, or when the layout
            refuses the result (nothing is changed).
        @note The visible pin stays where it is. The others take the free
            grid points nearest to it along the body edge the stack stands
            on (below it first on a left/right edge, right of it first on a
            top/bottom one), points beside the body edge before points
            beyond its ends. The pins the stack had hidden are shown again;
            a pin the user had hidden before stacking it stays hidden and
            the status line names it, the visible pin included when the
            stack had shown it only to stand for the stack
            (`PIN_STACK_SHOWN_KEY`). The body is not resized:
            when a pin lands beyond the end of the edge the status line
            says so and names the handles that enlarge the body.
        """
        if self._symbol is None or not self._end_drag_for_command():
            return False
        number = self._selected_pin if number is None else str(number)
        members = self.stack_members(number)
        if len(members) < 2:
            return False
        symbol = self._symbol
        placed = {p.pin.number: p for p in symbol.pins}
        holder = next((n for n in members if not placed[n].pin.hidden), members[0])
        base = placed[holder]
        # A pin pointing left or right stands on a vertical edge: its
        # neighbours are above and below. Otherwise left and right.
        along_y = base.angle in (0, 180)
        half = (symbol.height if along_y else symbol.width) / 2
        taken = {(p.x, p.y) for p in symbol.pins}
        candidates = []
        for step in range(1, len(symbol.pins) + len(members) + 1):
            for sign in ((-1, 1) if along_y else (1, -1)):
                delta = sign * step * GRID_MM
                point = (base.x, round(base.y + delta, 4)) if along_y else (round(base.x + delta, 4), base.y)
                if point not in taken:
                    beyond = abs(point[1] if along_y else point[0]) >= half - 1e-7
                    candidates.append((beyond, step, len(candidates), point))
        candidates.sort()
        others = [n for n in members if n != holder]
        chosen = dict(zip(others, candidates))
        rows = self._free_rows(self.draft_rows(), symbol)
        for row in rows:
            pin = str(row['pin'])
            if pin in chosen:
                row['symbol_position'] = list(chosen[pin][3])
        # The pins the stack had hidden are shown again; a pin the user had
        # hidden before stacking it keeps its flag (`PIN_STACK_HIDDEN_KEY`).
        rows = rows_without_orphan_stack_flags(rows, rows)
        if not self._accept_geometry(rows):
            return False
        concealed = [str(row['pin']) for row in rows if str(row['pin']) in members and row.get('symbol_pin_hidden')]
        if concealed:
            status = self.tx('Pin separati: {pins}. Restano nascosti, come prima di impilarli: {hidden}.').format(
                pins=', '.join(members), hidden=', '.join(concealed))
        else:
            status = self.tx('Pin separati e resi visibili: {pins}.').format(pins=', '.join(members))
        if any(entry[0] for entry in chosen.values()):
            status += ' ' + self.tx('Alcuni sono oltre il bordo del corpo: allarga il corpo trascinando una '
                                    'maniglia del riquadro, oppure sposta i pin.')
        self.set_status(status)
        return True

    def _select_region(self, rect, additive):
        if self._symbol is None:
            return
        chosen = self._selection_ids() if additive else set()
        chosen.update(p.pin.number for p in self._symbol.pins if rect.contains(
            p.x * SCENE_UNITS_PER_MM, -p.y * SCENE_UNITS_PER_MM))
        # Elements whose whole bounds lie in the band are selected too
        # (user, 2026-10-12: multi-selection of drawings), after the pins:
        # a band with pins selects pins, as before.
        from ..generators.symbol_glyphs import instance_bounds
        graphics = self._graphics()
        pin_ends = self._pin_ends()
        elements = set(self.selected_graphics()) if additive else set()
        for index, instance in enumerate(graphics):
            bounds = instance_bounds(instance, graphics, pin_ends)
            if bounds is None:
                continue
            x0, y0, x1, y1 = bounds
            # Edge-by-edge test: a horizontal or vertical line and a text have
            # a flat box, which `QRectF.contains` would always refuse.
            if encloses(rect, (x0 * SCENE_UNITS_PER_MM, -y1 * SCENE_UNITS_PER_MM,
                               x1 * SCENE_UNITS_PER_MM, -y0 * SCENE_UNITS_PER_MM)):
                elements.add(index)
        if chosen:
            self._select_pins(chosen)
            return
        # `elements` already holds the current selection when additive.
        self._element_selection.set_many(elements)
        if elements or not additive:
            # INVARIANT (plan docs/canvas-selection-plan.md §2, review
            # 2026-10-27 D5): a plain band is a new selection, so the pins
            # are dropped whether the band chose elements (a later band with
            # Ctrl held then adds elements instead of reselecting the pins)
            # or nothing at all (an empty band clears, as the footprint
            # preview and KiCad do). Only an additive band keeps them.
            self._selected_pins = set()
            self._selected_pin = None
            self._syncing_selection = True
            try:
                self.table.clearSelection()
            finally:
                self._syncing_selection = False
        self._draw(self._symbol)

    def _table_selection(self):
        if self._loading or self._gesture_before is not None or self._syncing_selection:
            return
        numbers = {self.table.item(item.row(), 0).text() for item in self.table.selectedItems()}
        current = self.table.currentRow()
        # A stack is selected as a whole from the table too, as on the
        # canvas (`_select_pins`): the row of one stacked pin stands for the
        # stack in every command that acts on the selection. The rows the
        # user highlighted are left as they are.
        numbers = self._with_stacks(numbers)
        self._selected_pins = numbers
        self._consume_retell()
        candidate = self.table.item(current, 0).text() if current >= 0 else None
        self._selected_pin = candidate if candidate in numbers else next(iter(sorted(numbers)), None)
        self._draw(self._symbol)

    def _set_body_locked(self, locked):
        self.view.cancel_interaction()
        self._body_locked = bool(locked)
        self._draw(self._symbol)

    @staticmethod
    def _outline_path(points, scale):
        """A scene path through `points` (symbol mm, Y up); empty for no points."""
        from PyQt6.QtGui import QPainterPath
        path = QPainterPath()
        points = list(points)
        if not points:
            return path
        path.moveTo(points[0][0] * scale, -points[0][1] * scale)
        for x, y in points[1:]:
            path.lineTo(x * scale, -y * scale)
        return path

    def _on_pointer_left(self):
        """The pointer left the drawing: nothing is hovered until it comes back."""
        self._pointer_inside = False
        self._update_handle_visibility(None)

    def _on_camera_changed(self):
        """A zoom or fit moved the scene under a still pointer: readout and hover follow the pointer NOW.

        Before, the readout kept the scene point of the last move and the
        hover handles stayed revealed around it (review 2026-11-09, points 4
        and 5), so a handle no longer under the cursor could take E. With the
        pointer outside the view (or no move seen yet) the line keeps the last
        point, as when the pointer leaves.

        ONE rule with the footprint preview (coordinator decision, VER5 C,
        docs/canvas-hit-plan.md): the point, the handles, the tool preview and
        the reach cursor follow only in an IDLE view (`_SymbolView.is_idle`);
        with a tool armed, a placement, a pan, a drag or a band their next
        real move does it, and the line is only rewritten with the last point
        (its scale-dependent precision). CONTRACT CHANGED: before, the symbol
        refreshed all of them in every state.
        """
        if not self.view.is_idle():
            self._update_readout(None)
            return
        self._update_readout(self.view.pointer_scene_point())
        self.view.refresh_reach()

    def _update_readout(self, point=None):
        if point is not None:
            self._cursor_position = point
            self._pointer_inside = True
            self._update_handle_visibility(point)
            # The tool being drawn follows the cursor (rubber band, `tool_preview_changed`).
            self._router.hover_at(point)
        cursor = self._cursor_position
        # The pointer line shared with the footprint preview (`canvas_origin`).
        value = readout_text(None if cursor is None else (cursor.x() / 10, -cursor.y() / 10),
                             self.view.transform().m11())
        chosen = self._selection_ids()
        if self._symbol is not None:
            pin = next((p for p in self._symbol.pins if p.pin.number == self._selected_pin), None)
            if pin:
                value += f'  |  Pin {pin.pin.number}: X {pin.x:.2f}  Y {pin.y:.2f} mm  {pin.angle}\u00b0'
            value += f'  |  {len(chosen)} pin'
        self.readout.setText(value)

    def _transform_selected(self, operation, values=()):
        if self._symbol is None:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        try:
            rows = transform_selection(self._free_rows(source, symbol), self._selection_ids(),
                                       self._selected_pin, operation, values)
        except PinStackError as exc:
            # Recognised by type. Pins brought onto one point they did not
            # share before (the selection dropped onto other pins) are the
            # plain overlap the user did not mean as a stack; an existing
            # stack made illegal gets the layout's own words (which pins,
            # what differs). A stack moves as one item here
            # (`transform_selection`), so the second case is a safeguard.
            self.set_status(self.tx('Operazione annullata: pin sovrapposti o selezione insufficiente.')
                            if self._coincidence_is_new(exc.pins) else self.error_text(exc))
            return False
        except ValueError:
            self.set_status(self.tx('Operazione annullata: pin sovrapposti o selezione insufficiente.'))
            return False
        if rows == self._free_rows(source, symbol):
            return self._restore_gesture_source(source)
        return self._accept_geometry(rows)

    def _begin_gesture(self, target, point):
        """@brief Programmatic press (tests, automation): begin a drag through the controller.

        @param target Drag target tuple, as the pressed item's `data(0)`.
        @param point Scene position of the press.
        @return True when the drag began (see `GestureController.press`).
        """
        return self._gestures.press(target, point)

    def _move_gesture(self, target, point):
        """@brief Programmatic move (tests, automation): one move of the running drag.

        @param target Ignored: the controller knows its target.
        @param point Scene position of the pointer.
        @return True when a drag was running.
        """
        return self._gestures.move(point)

    def _end_gesture(self, commit):
        """@brief Programmatic end (tests, automation): drop or cancel the running drag.

        @param commit True drops at the last moved point (at the press point
            when nothing moved), False cancels.
        @return True when a drag was running.
        """
        if not commit:
            return self._gestures.cancel()
        last = self._gestures.last_point
        return self._gestures.release(last if last is not None else self._gestures.start_point)

    @property
    def _gesture_live(self):
        """@brief The (item, origin) pairs a live property drag moves (tests/test_kept_scene_items.py).

        @return The controller's live list; empty outside a live drag.
        """
        return self._gestures.live_items

    @property
    def _handle_groups(self):
        """@brief The hover handle groups (items, base rect, ring, owner) of the drawn scene.

        @return `HoverGroups.groups` of the view.
        """
        return self._hover.groups

    @staticmethod
    def _hover_owner(target):
        """The hover group a drag target keeps revealed: the body ring, the element's handles, the property's square."""
        return ('body',) if target[0] == 'resize' else \
            ('graphic', target[1]) if target[0] in ('graphic', 'shape_point', 'vertex') else \
            ('property', target[1]) if target[0] == 'property' else None

    def gesture_begin(self, target, point):
        """@brief Host of `GestureController`: snapshot the rows, select the target and choose the drag policy.

        @param target Drag target tuple: ('pin', number), ('graphic', index),
            ('vertex', index, position), ('shape_point', index, position),
            ('property', key) or ('resize', hx, hy).
        @param point Scene position of the press.
        @return A live `DragPlan` for a property (its text and anchor square
            follow the pointer, committed once on the drop), a stepped one
            for everything else (every move is snapped and committed by
            `gesture_step`); None, refusing the press, without a symbol.
        @note The dragged owner (`_gesture_owner`) is set before the
            selection redraw, so that redraw already keeps its handles
            revealed (`_update_handle_visibility`).
        """
        if self._symbol is None:
            return None
        target = tuple(target)
        self._gesture_before = self.draft_rows()
        self._gesture_press_draft = self._draft
        self._gesture_target = target
        self._gesture_owner = self._hover_owner(target)
        self._gesture_layout = self._symbol
        self._gesture_start = QPointF(point)
        self._gesture_scene_rect = self.view.scene().sceneRect()
        live = []
        if target[0] == 'pin':
            chosen = self._selection_ids()
            if target[1] not in chosen:
                chosen = {target[1]}
            self._select_pins(chosen, target[1])
        elif target[0] == 'graphic':
            graphics = self._graphics(self._gesture_before)
            index = target[1]
            self._gesture_graphic_origin = ((graphics[index]['x'], graphics[index]['y'])
                                            if 0 <= index < len(graphics) else None)
            if index not in self.selected_graphics():
                self._select_graphic(index)
            else:
                self._select_graphic(index, additive=True)
            # Every selected element moves with the dragged one.
            self._gesture_group_origins = {i: (graphics[i]['x'], graphics[i]['y'])
                                           for i in self.selected_graphics() if 0 <= i < len(graphics)}
        elif target[0] == 'vertex':
            self._select_graphic(target[1])
        elif target[0] == 'shape_point':
            self._select_graphic(target[1])
        elif target[0] == 'property':
            self._gesture_property_origin = self._property_positions(
                self._gesture_before, self._gesture_layout).get(target[1])
            # The text and its anchor square follow the pointer live
            # (the controller moves them) from where the last redraw put them.
            live = [(item, QPointF(item.pos())) for item in self._property_items.get(target[1], ())]
            return DragPlan('live', live_items=live)
        return DragPlan('stepped')

    def _editable_rows(self, rows, symbol):
        rows = copy_rows(rows)
        positions = {p.pin.number: p for p in symbol.pins}
        for row in rows:
            p = positions[str(row['pin'])]
            row['symbol_offset'] = p.y if p.pin.side in ('left', 'right') else p.x
            row['symbol_body'] = [symbol.width, symbol.height]
        return rows

    def _gesture_step_repeats(self, kind, rows):
        """@brief Tell whether a drag step would commit exactly what the previous step committed.

        @param kind 'accept' for `_accept_geometry`, 'restore' for
            `_restore_gesture_source`: the same rows give the same draft only
            through the same path.
        @param rows Rows the step is about to commit, before any change.
        @return True only while a drag runs, when the previous step of THIS
            drag took the same path with equal rows and the draft is still the
            object that step produced, with the status line it left (a
            refused step in between wrote another one, which only the full
            path replaces).
        @note A drag sends one step per mouse move, and most moves stay on the
            same grid node: before, each of them rebuilt the layout and redrew
            the whole scene (about 40 ms with 80 pins) to show the same
            picture. The key is the data itself, so any real change (another
            node, another target, an edit of the draft between two steps)
            still goes through the full path. The memo is the controller's
            (`StepMemo`): it runs only between the press and the finish.
        """
        return self._gestures.memo.repeats(kind, rows, token=(Identity(self._draft), self.status.text()))

    def _remember_gesture_step(self, kind, rows):
        """Record what a drag step committed, for `_gesture_step_repeats`; nothing outside a drag."""
        self._gestures.memo.remember(kind, rows, token=(Identity(self._draft), self.status.text()))

    def _restore_gesture_source(self, source):
        """@brief Make the draft equal to `source` (a step that lands where the drag began).

        @param source Rows the operation starts from (the drag's initial rows,
            or the current draft outside a drag).
        @return True, like the geometry operations that call it.
        @note A repeated identical step of the same drag is skipped
            (`_gesture_step_repeats`): the draft and the picture already show it.
        @note A step of a drag that has committed nothing yet is skipped too
            (review 2026-10-29, C1): the draft is still the one the press
            found, so a click, or a move that stays on the press node, neither
            lays out nor redraws the symbol again.
        """
        if self._gesture_before is not None and not self._gesture_committed():
            return True
        if self._gesture_step_repeats('restore', source):
            return True
        key = copy_rows(source) if self._gesture_before is not None else None
        self._draft = copy_rows(source)
        self._changed()
        self._remember_gesture_step('restore', key)
        return True

    def _gesture_committed(self):
        """True when a step of the running drag replaced the draft the press found."""
        return self._draft is not self._gesture_press_draft

    def _joined_pins(self, layout):
        """The pins a new layout puts on one connection point that did not share one before; () when none.

        Compared with the layout the operation started from (the drag's
        initial one, else the drawn one): a group of coinciding pins is new
        unless it is, or is part of, a stack that layout already had. With
        no layout to compare with nothing is reported.
        """
        for group in pin_stacks(layout.pins):
            numbers = tuple(placed.pin.number for placed in group)
            if self._coincidence_is_new(numbers):
                return numbers
        return ()

    def _coincidence_is_new(self, numbers):
        """Whether pins `numbers`, sharing one connection point in a new layout, did not share one before.

        The reference is the layout the operation started from (the drag's
        initial one, else the drawn one): the group is new unless it is, or
        is part of, a stack that layout already had. Without a layout to
        compare with the answer is False (nothing can be called new).
        """
        reference = self._gesture_layout if self._gesture_before is not None else self._symbol
        if reference is None:
            return False
        numbers = {str(number) for number in numbers}
        return not any(numbers <= {placed.pin.number for placed in group} for group in pin_stacks(reference.pins))

    def _joined_text(self, numbers):
        """The refusal of an edit that would bring pins `numbers` onto one connection point, naming the stack command."""
        return self.tx('Operazione annullata: i pin {pins} finirebbero sullo stesso punto di connessione. Sposta il '
                       'pin altrove; una pila si crea solo con «Impila i pin selezionati» nel menu del pin.').format(
                           pins=', '.join(numbers))

    def _accept_geometry(self, rows, *, stacking=False):
        """Validate `rows` and make them the draft, one undo step; False with the reason on the status line.

        INVARIANT of the pin stacks (review 2026-11-19): a stack is made
        only by «Impila i pin selezionati» (`stack_pins`, the one caller
        passing `stacking=True`). Any other geometry edit whose result puts
        pins on one connection point that did not share one before is
        refused here, in the one place every such edit goes through, even
        when the coincidence would be a legal stack: moving, aligning or
        dropping a hidden pin onto a visible pin of the same name used to be
        accepted in silence as a stack nobody asked for. The layout refuses
        a coincidence that is not a legal stack (`PinStackError`, recognised
        by its type, never by its text): when the coincidence is new the
        refusal is the same «would land on one point» text, the user did
        not ask for a stack; when an EXISTING stack (or the stack being
        made) became illegal, the layout's own text says which condition
        broke (a hidden member shown, a member renamed...), instead of the
        generic grid message.
        """
        if self._gesture_step_repeats('accept', rows):
            return True
        key = copy_rows(rows) if self._gesture_before is not None else None
        try:
            pins, body = symbol_inputs(rows)
            names_hidden = symbol_pin_names_hidden(rows)
            layout = layout_symbol(pins, body, names_hidden=names_hidden)
        except PinStackError as exc:
            new = not stacking and self._coincidence_is_new(exc.pins)
            self.status.setText(self._joined_text(exc.pins) if new else self.error_text(exc))
            return False
        except ValueError:
            self.status.setText(self.tx('Posizione non valida: verifica griglia e punti di connessione.'))
            return False
        joined = () if stacking else self._joined_pins(layout)
        if joined:
            self.status.setText(self._joined_text(joined))
            return False
        # Every committed draft carries, in each anchored wire point, the
        # position the anchor resolves to against the geometry just accepted:
        # the fallback a reload without that pin or element will use.
        graphics = self._graphics(rows)
        if graphics:
            from ..generators.symbol_glyphs import pin_inner_ends, refresh_wire_anchors
            refresh_wire_anchors(graphics, pin_inner_ends(layout))
            rows = self._with_graphics(rows, graphics)
        # Geometry changes do not rebuild the table or interrupt its editor.
        self._draft = copy_rows(rows)
        # The layout just validated is the one `_changed` would compute again
        # for these rows: handed over, used only if its inputs are equal.
        self._accepted_layout = (pins, body, layout, names_hidden)
        self._changed()
        self._remember_gesture_step('accept', key)
        return True

    def move_pin(self, number, side, offset, *, swap=False):
        """@brief Snap a pin to a body side and offset, optionally swapping an occupied position.

        @param number Pin number (compared as a string).
        @param side Body side name the pin is attached to.
        @param offset Position along that side, mm; snapped to the 2.54 mm pin grid.
        @param swap True to exchange places with a pin already at the target position.
        @return True when the draft was updated (or already there); False when there
            is no symbol, the pin is unknown, or the geometry was rejected.
        """
        if self._symbol is None:
            return False
        # Rebuild each drag preview from its starting state, so crossing occupied
        # rows does not shuffle every pin encountered along the mouse trajectory.
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        layout = self._gesture_layout if self._gesture_before is not None else self._symbol
        rows = self._editable_rows(source, layout)
        row = next((r for r in rows if str(r['pin']) == str(number)), None)
        if row is None:
            return False
        snapped = round(round(offset / GRID_MM) * GRID_MM, 4)
        if side == row['symbol_side'] and math.isclose(snapped, row['symbol_offset'], abs_tol=1e-7):
            return self._restore_gesture_source(source)
        # A stack is one item on both ends, as in `place_pin`: the pins
        # stacked with this one go with it, and every pin on the target slot
        # (one pin or a whole stack) takes their place when swapping.
        moved = self._stack_of(layout, number)
        origin = (row['symbol_side'], row['symbol_offset'])
        for other in rows:
            if str(other['pin']) in moved:
                other['symbol_side'], other['symbol_offset'] = side, snapped
            elif swap and other['symbol_side'] == side and math.isclose(other['symbol_offset'], snapped,
                                                                        abs_tol=1e-7):
                other['symbol_side'], other['symbol_offset'] = origin
        return self._accept_geometry(rows)

    def _free_rows(self, rows, symbol):
        graphics = self._graphics(rows)
        if graphics:
            from ..generators.symbol_glyphs import pin_inner_ends, refresh_wire_anchors
            refresh_wire_anchors(graphics, pin_inner_ends(symbol))
        rows = copy_rows(_without_graphics(rows))
        # One list shared by every row, as `_with_graphics` (review 2026-10-29, C1).
        shared = copy_rows(graphics)
        for row, placed in zip(rows, symbol.pins):
            row['symbol_position'] = [placed.x, placed.y]
            row['symbol_angle'] = placed.angle
            row['symbol_body'] = [symbol.width, symbol.height]
            row['symbol_graphics'] = shared
        return rows

    def place_pin(self, number, x, y):
        """@brief Place a pin at snapped free coordinates and swap any occupied terminal.

        @param number Pin number (compared as a string).
        @param x Target X, mm in symbol coordinates; snapped to the 2.54 mm pin grid
            or to a nearby glyph terminal.
        @param y Target Y, mm in symbol coordinates (y up); snapped likewise.
        @return True when the draft was updated (or already there); False when there
            is no symbol, the pin is unknown, or the geometry was rejected.
        """
        if self._symbol is None:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        rows = self._free_rows(source, symbol)
        row = next((r for r in rows if str(r['pin']) == str(number)), None)
        if row is None:
            return False
        position = [round(round(v / GRID_MM) * GRID_MM, 4) for v in (x, y)]
        # A pin dropped on a glyph terminal takes the terminal's place and
        # direction (the pin position KiCad's own symbol used).
        from ..generators.symbol_glyphs import snap_to_terminal
        terminal = snap_to_terminal(self._graphics(rows), x, y)
        angle = row.get('symbol_angle')
        if terminal is not None:
            position = [round(terminal.x, 4), round(terminal.y, 4)]
            angle = terminal.angle
        if position == row['symbol_position'] and angle == row.get('symbol_angle'):
            return self._restore_gesture_source(source)
        # A stack is one item on both ends of the move: the pin goes with
        # every pin stacked with it, and whatever stands on the target (a
        # pin or a whole stack) takes their place. Moving one member alone
        # left the others behind as lone hidden pins (review 2026-11-19).
        moved = self._stack_of(symbol, number)
        origin = row['symbol_position'][:]
        for other in rows:
            if str(other['pin']) in moved:
                other['symbol_position'] = position[:]
                if terminal is not None:
                    other['symbol_angle'] = angle
            elif other['symbol_position'] == position:
                other['symbol_position'] = origin[:]
        return self._accept_geometry(rows)

    @staticmethod
    def _stack_of(symbol, number):
        """The numbers of the pins sharing the connection point of pin `number` in `symbol`, the pin included."""
        number = str(number)
        for group in pin_stacks(symbol.pins):
            if any(placed.pin.number == number for placed in group):
                return {placed.pin.number for placed in group}
        return {number}

    def move_property(self, key, x, y):
        """@brief Put the bottom-left anchor of a visible property (Reference or Value) at a point, snapped to the pin grid.

        @param key One of `PROPERTY_KEYS`.
        @param x Target x of the anchor, mm in symbol coordinates.
        @param y Target y of the anchor, mm in symbol coordinates (y up).
        @return True when the draft was updated (or already there), False on an unknown key.
        @note The anchor is the bottom-left corner of the text (user,
            2026-10-16, like the drawn texts): that corner snaps to the grid
            and the text grows right and up from it. The stored mapping is
            marked PROPERTY_ANCHOR_BOTTOM_LEFT; a key the rows held as a
            legacy centre is converted to its anchor in the same write, so
            it stays where KiCad drew it and is never converted twice.
        @note Only the moved key is written on every row (`symbol_properties`)
            and reaches the file through `symbol_property_positions`; the
            other property keeps its own choice when it has one and otherwise
            stays absent, so it keeps following `default_property_positions`
            (e.g. it still clears a top pin added later). Writing its default
            too would freeze it there for good (review M3, 2026-10-15).
        @note Moving a property that has no choice back onto the grid point
            of its current default anchor writes nothing: the property keeps
            following the default (whose converted anchor is generally off
            the grid). A drag that ends where it began must not pin the text.
        @note Projects saved before 2026-10-15 may hold BOTH keys although the
            user moved only one (the old code persisted the other's default).
            They cannot be told apart from an explicit choice of both, so
            they are left as they are.
        """
        if self._symbol is None or key not in PROPERTY_KEYS:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        def snap(point):
            return tuple(round(round(v / GRID_MM) * GRID_MM, 4) for v in point)
        snapped = snap((x, y))
        # A malformed mapping is not a choice: it is replaced by the moved key
        # alone (the editor already draws defaults for it).
        stored = self._chosen_properties(source)
        anchors = self._property_positions(source, symbol)
        chosen = {name: anchors[name] for name in stored}
        # A property without a choice sits at its (converted, generally off
        # grid) default anchor: a drag that snaps back to the grid point of
        # that anchor is no move and must not pin the text.
        unchanged = chosen.get(key) == snapped or (key not in chosen and snap(anchors[key]) == snapped)
        if unchanged:
            return self._restore_gesture_source(source)
        chosen[key] = snapped
        return self._accept_geometry(self._with_properties(source, chosen))

    def rotate_pin(self, number, degrees):
        """@brief Rotate a pin or selected group in grid-preserving quarter turns.

        @param number Pin number; when it belongs to a multi-pin selection the whole group turns.
        @param degrees Rotation in degrees (multiples of 90), added modulo 360.
        @return True when the draft was updated; False when there is no symbol,
            the pin is unknown, or the geometry was rejected.
        @note A drag in progress is cancelled first (`_end_drag_for_command`).
        """
        if self._symbol is None or number is None or not self._end_drag_for_command():
            return False
        if number in self._selection_ids() and len(self._selection_ids()) > 1:
            return self._transform_selected('rotate', (degrees,))
        rows = self._free_rows(self.draft_rows(), self._symbol)
        row = next((r for r in rows if str(r['pin']) == str(number)), None)
        if row is None:
            return False
        # The pins stacked with it turn with it: one connection point, one angle.
        turned = self._stack_of(self._symbol, number)
        for other in rows:
            if str(other['pin']) in turned:
                other['symbol_angle'] = (other['symbol_angle'] + degrees) % 360
        return self._accept_geometry(rows)

    def _nudge_selected(self, dx, dy):
        if self._symbol is None or self._selected_pin is None or not self._end_drag_for_command():
            return
        pin = next((p for p in self._symbol.pins if p.pin.number == self._selected_pin), None)
        if pin is not None and len(self._selection_ids()) > 1:
            self._transform_selected('move', (dx * GRID_MM, dy * GRID_MM))
        elif pin is not None:
            self.place_pin(pin.pin.number, pin.x + dx * GRID_MM, pin.y + dy * GRID_MM)

    def set_pin_geometry(self, number, x, y, angle):
        """@brief Validate and apply a terminal position and orientation as one edit.

        @param number Pin number.
        @param x Terminal X, mm (snapped to the 2.54 mm pin grid).
        @param y Terminal Y, mm (snapped to the 2.54 mm pin grid).
        @param angle Orientation in degrees (0, 90, 180 or 270).
        @return True when the draft was updated or already held the values;
            False without a valid symbol, for an unknown pin, during a drag,
            or when the layout refuses the position.
        @note Same contract as `edit_pin`, of which it is the geometry part.
        """
        return self.edit_pin(number, position=(x, y), angle=angle)

    def set_pin_properties(self, number, length=None, text_size=None, hidden=None, graphic_style=None,
                           rail=None):
        """@brief Set the length, text size, visibility, graphic style and supply rail of one pin as one edit.

        @param number Pin number.
        @param length Pin length in mm (multiple of 1.27 up to 12.7); None keeps.
        @param text_size Font size of name and number, mm (0.5 to 5.08); None keeps.
        @param hidden True hides the pin in the schematic; None keeps.
        @param graphic_style KiCad pin graphic style (`PIN_GRAPHIC_STYLES`); None keeps.
        @param rail Declared supply rail (`symbol.PIN_RAILS`), '' clears; None keeps.
        @return True when the draft was updated (also when nothing changed);
            False when the layout refuses the values (a side-placed pin whose
            outer end would leave the 2.54 mm grid, for example).
        @note CONTRACT CHANGED (audit M3, 2026-10-15): values equal to the
            current ones commit nothing (`edit_pin`); before, the call always
            committed, dirtying the draft and turning an automatic layout
            into a free one.
        """
        return self.edit_pin(number, length=length, text_size=text_size, hidden=hidden,
                             graphic_style=graphic_style, rail=rail)

    def edit_pin(self, number, position=None, angle=None, length=None, text_size=None, hidden=None,
                 graphic_style=None, rail=None):
        """@brief Apply position, orientation, length, text size, visibility, graphic style and supply rail of one pin atomically.

        @param number Pin number.
        @param position (x, y) of the terminal in mm, snapped to the 2.54 mm
            pin grid; None keeps it.
        @param angle Orientation in degrees (0, 90, 180 or 270); None keeps it.
        @param length Pin length in mm (multiple of 1.27 up to 12.7); None keeps it.
        @param text_size Font size of name and number, mm (0.5 to 5.08); None keeps it.
        @param hidden True hides the pin in the schematic, False shows it; None keeps it.
        @param graphic_style KiCad pin graphic style, one of
            `PIN_GRAPHIC_STYLES` (`line`, `inverted`, `clock`...); None keeps
            it. The default `line` is stored as no key at all, like the
            default length.
        @param rail Declared supply rail of a power pin, one of
            `symbol.PIN_RAILS` (`positive`, `ground`, `negative`), or '' to
            clear it; None keeps it. A declared attribute read only by
            «Disponi per funzione» (arrange by function); it is stored
            whatever the pin's type and used only for power types.
        @return True when the draft was updated or already held every value;
            False without a valid symbol, for an unknown pin, during a drag,
            when the layout refuses the combined values, or for a graphic
            style KiCad does not have or an unknown rail (nothing is written).
        @note A new position, angle or length of a pin that is part of a
            stack is given to every pin of the stack: they share one
            connection point by definition.
        @note One row set carries every field and is validated and committed
            once (`_accept_geometry`): one undo step and one checkpoint, and
            on refusal the draft is left exactly as it was. The «Proprietà
            pin…» dialog used to commit the properties, then the geometry:
            a refused position left the properties in the draft (audit M2,
            2026-10-15).
        @note Values equal to the current ones commit nothing, so the draft
            stays clean and an automatic layout stays automatic: the free
            layout (`_free_rows`) is only adopted when something changes
            (audit M3, 2026-10-15). Positions are compared after snapping,
            with a 1e-6 mm tolerance against the computed layout.
        """
        from ..generators.symbol import PIN_GRID_MM, TEXT_SIZE
        if self._symbol is None or self._gesture_before is not None:
            return False
        # An unknown style is refused before the draft is touched: committed,
        # it would make the whole symbol invalid (`normalize_pins`).
        if graphic_style is not None and graphic_style not in PIN_GRAPHIC_STYLES:
            return False
        # Same for the rail: '' clears it, anything else must be a known one.
        if rail is not None and rail != '' and rail not in PIN_RAILS:
            return False
        rows = self._free_rows(self.draft_rows(), self._symbol)
        row = next((r for r in rows if str(r['pin']) == str(number)), None)
        if row is None:
            return False
        before = deepcopy(row)
        if graphic_style is not None:
            if graphic_style == DEFAULT_PIN_GRAPHIC_STYLE:
                row.pop(PIN_GRAPHIC_STYLE_KEY, None)
            else:
                row[PIN_GRAPHIC_STYLE_KEY] = graphic_style
        if position is not None:
            snapped = [round(round(float(v) / GRID_MM) * GRID_MM, 4) for v in position]
            # The free layout copies the computed coordinates, which may carry
            # float noise: an unmoved pin is not a change.
            if not all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(snapped, row['symbol_position'])):
                row['symbol_position'] = snapped
        if angle is not None:
            row['symbol_angle'] = int(angle) % 360
        if length is not None:
            if math.isclose(float(length), PIN_GRID_MM, abs_tol=1e-7):
                row.pop('symbol_pin_length', None)
            else:
                row['symbol_pin_length'] = round(float(length), 4)
        if text_size is not None:
            if math.isclose(float(text_size), TEXT_SIZE, abs_tol=1e-7):
                row.pop('symbol_pin_text_size', None)
            else:
                row['symbol_pin_text_size'] = round(float(text_size), 4)
        if hidden is not None:
            if hidden:
                row['symbol_pin_hidden'] = True
            else:
                row.pop('symbol_pin_hidden', None)
            if bool(row.get('symbol_pin_hidden')) != bool(before.get('symbol_pin_hidden')):
                # The user's own choice from now on, no longer the stack's.
                row.pop(PIN_STACK_HIDDEN_KEY, None)
                row.pop(PIN_STACK_SHOWN_KEY, None)
        if rail is not None:
            if rail in PIN_RAILS:
                row[PIN_RAIL_KEY] = rail
            else:
                row.pop(PIN_RAIL_KEY, None)
        if row == before:
            return True
        # The pins stacked with this one share its connection point by
        # definition: a new position, angle or length is theirs too, or the
        # edit would leave an illegal coincidence (or a lone hidden pin).
        geometry = ('symbol_position', 'symbol_angle', 'symbol_pin_length')
        if any(row.get(key) != before.get(key) for key in geometry):
            stacked = set(self.stack_members(number)) - {str(number)}
            for other in rows:
                if str(other['pin']) in stacked:
                    for key in geometry:
                        if key in row:
                            other[key] = deepcopy(row[key])
                        else:
                            other.pop(key, None)
        return self._accept_geometry(rows)

    def _edit_selected_pin(self):
        if self._symbol is None:
            return
        pin = next((p for p in self._symbol.pins if p.pin.number == self._selected_pin), None)
        if pin is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{self.tx('Pin')} {pin.pin.number} ({pin.pin.name})")
        form = QFormLayout(dialog)
        coordinates = []
        for caption, value in [('X (mm)', pin.x), ('Y (mm)', pin.y)]:
            field = QDoubleSpinBox()
            field.setDecimals(2)
            field.setRange(-998.22, 998.22)
            field.setSingleStep(GRID_MM)
            field.setValue(value)
            form.addRow(caption, field)
            coordinates.append(field)
        orientation = QComboBox()
        for angle in (0, 90, 180, 270):
            orientation.addItem(str(angle) + '\u00b0', angle)
        orientation.setCurrentIndex(orientation.findData(pin.angle))
        form.addRow(self.tx('Orientamento'), orientation)
        # Length, text size and visibility (user, 2026-10-12): the KiCad pin
        # properties the KLC checks (2.54 mm, 1.27 mm, visible power pins).
        from ..generators.symbol import PIN_LENGTH_STEP_MM, PIN_LENGTH_MAX_MM, PIN_TEXT_SIZE_RANGE_MM
        from ..generators.symbol import pin_length_of, pin_text_size_of
        length = QComboBox()
        steps = int(round(PIN_LENGTH_MAX_MM / PIN_LENGTH_STEP_MM))
        for i in range(1, steps + 1):
            value = round(i * PIN_LENGTH_STEP_MM, 4)
            length.addItem(f'{value:g} mm', value)
        length.setCurrentIndex(max(0, length.findData(round(pin_length_of(pin.pin, self._symbol.pin_length), 4))))
        form.addRow(self.tx('Lunghezza'), length)
        text_size = QDoubleSpinBox()
        text_size.setDecimals(3)
        text_size.setRange(*PIN_TEXT_SIZE_RANGE_MM)
        text_size.setSingleStep(0.127)
        text_size.setSuffix(' mm')
        text_size.setValue(pin_text_size_of(pin.pin))
        form.addRow(self.tx('Dimensione testi'), text_size)
        hidden = QCheckBox()
        hidden.setChecked(bool(pin.pin.hidden))
        form.addRow(self.tx('Pin nascosto'), hidden)
        # The pin graphic style of KiCad (bubble, clock wedge, low-level
        # flags, non-logic cross): a declared attribute the user chooses,
        # never guessed from the pin name.
        graphic_style = QComboBox()
        graphic_style.setObjectName('pin_graphic_style')
        for style in PIN_GRAPHIC_STYLES:
            graphic_style.addItem(self.tx(_STYLE_LABELS[style]), style)
        graphic_style.setCurrentIndex(max(0, graphic_style.findData(pin_graphic_style_of(pin.pin))))
        form.addRow(self.tx('Stile grafico'), graphic_style)
        # The supply rail of a power pin: declared here, because neither the
        # electrical type nor the name says whether a supply is the positive
        # rail or the ground. Read only by «Disponi per funzione» (arrange
        # by function). For another type it means nothing: the field is
        # disabled and says which types it is for.
        rail = QComboBox()
        rail.setObjectName('pin_rail')
        for value, source in _RAIL_LABELS.items():
            rail.addItem(self.tx(source), value)
        stored_row = next((row for row in self._draft if str(row.get('pin', '')) == pin.pin.number), {})
        rail.setCurrentIndex(max(0, rail.findData(pin_rail_of(stored_row) or '')))
        is_power = pin.pin.electrical_type in POWER_PIN_TYPES
        rail.setEnabled(is_power)
        rail.setToolTip(self.tx(
            'Dice a «Disponi per funzione» dove mettere il pin: positiva in alto, massa e negativa in basso. '
            'Non viene scritta nel file KiCad.') if is_power else self.tx(
            'Vale solo per i pin di alimentazione: scegli prima «Ingresso alimentazione» o «Uscita '
            'alimentazione» nella colonna «Tipo elettrico» della tabella dei pin.'))
        form.addRow(self.tx('Polarità alimentazione'), rail)
        message = QLabel(self.tx('Le coordinate si agganciano alla griglia da 2.54 mm.'))
        message.setWordWrap(True)
        form.addRow(message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tx('Annulla'))
        # The values shown at opening: a field left as it was is not an edit
        # (a length shown from the symbol default must not be frozen on the pin).
        shown = {'position': (coordinates[0].value(), coordinates[1].value()),
                 'angle': orientation.currentData(), 'length': length.currentData(),
                 'text_size': text_size.value(), 'hidden': hidden.isChecked(),
                 'graphic_style': graphic_style.currentData(), 'rail': rail.currentData()}

        def accept():
            chosen = {'position': (coordinates[0].value(), coordinates[1].value()),
                      'angle': orientation.currentData(), 'length': length.currentData(),
                      'text_size': text_size.value(), 'hidden': hidden.isChecked(),
                      'graphic_style': graphic_style.currentData(), 'rail': rail.currentData()}
            changed = {key: value for key, value in chosen.items() if value != shown[key]}
            # One atomic edit (`edit_pin`): either every changed field is
            # committed as one undo step, or nothing is and the dialog stays
            # open with the reason. Nothing changed: no commit at all.
            if not changed or self.edit_pin(pin.pin.number, **changed):
                dialog.accept()
            else:
                message.setText(self.tx('Posizione non valida: verifica griglia e punti di connessione.'))
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _stack_menu_actions(self, parent, number):
        """The two pin-stack entries of the pin menu for the pin under the pointer, enabled or with the reason.

        Returns [«Impila i pin selezionati», «Separa i pin impilati»] as
        `QAction`s owned by `parent`: the first acts on the pin selection
        with `number` as the pin that stays visible, the second on the
        stack `number` belongs to. A disabled entry says why in its tooltip.
        """
        stack = QAction(self.tx('Impila i pin selezionati'), parent)
        refusal = self.stack_refusal()
        stack.setEnabled(not refusal)
        stack.setToolTip(self.tx(_STACK_REFUSAL_SOURCES[refusal]) if refusal else self.tx(
            'Porta i pin selezionati sul punto di connessione di questo pin e ne lascia visibile uno solo '
            '(pila di pin, KLC S4.3): ogni pin resta un pin con il suo numero.'))
        stack.triggered.connect(lambda checked=False: self.stack_pins(anchor=number))
        unstack = QAction(self.tx('Separa i pin impilati'), parent)
        stacked = len(self.stack_members(number)) > 1
        unstack.setEnabled(stacked)
        unstack.setToolTip(self.tx('Rimette i pin della pila uno accanto all’altro e li mostra tutti.') if stacked
                           else self.tx('Questo pin non è impilato con altri.'))
        unstack.triggered.connect(lambda checked=False: self.unstack_pins(number))
        return [stack, unstack]

    def _pin_context_menu(self, number, global_pos):
        chosen = self._selection_ids()
        self._select_pins(chosen if number in chosen else {number}, number)
        menu = QMenu(self)
        title = menu.addAction(f"{self.tx('Pin')} {number}")
        title.setEnabled(False)
        menu.addSeparator()
        menu.setToolTipsVisible(True)
        for asset, value, label, degrees in [
            ('rotate-ccw.svg', '+90\u00b0', 'Ruota di 90 gradi (antiorario)', 90),
            ('rotate-cw.svg', '-90\u00b0', 'Ruota di 90 gradi (orario)', -90),
            ('rotate-180.svg', '180\u00b0', 'Ruota di 180 gradi', 180),
            ('rotate-minus-180.svg', '-180\u00b0', 'Ruota di -180 gradi', -180),
        ]:
            action = menu.addAction(QIcon(str(Path(__file__).parent / 'assets' / asset)), value)
            action.setIconVisibleInMenu(True)
            action.setToolTip(self.tx(label))
            action.triggered.connect(lambda checked=False, d=degrees: self.rotate_pin(number, d))
        menu.addSeparator()
        for action in self._stack_menu_actions(menu, number):
            menu.addAction(action)
        menu.addSeparator()
        properties = menu.addAction(QIcon(str(Path(__file__).parent / 'assets' / 'sliders.svg')),
                                    self.tx('Proprietà pin…'))
        properties.setIconVisibleInMenu(True)
        properties.setToolTip(self.tx('Posizione, orientamento, lunghezza, dimensione dei testi e visibilità del pin'))
        properties.triggered.connect(lambda checked=False: self._edit_selected_pin())
        try:
            menu.exec(global_pos)
        finally:
            menu.deleteLater()

    def resize_body(self, width, height):
        """@brief Resize the unlocked body on the grid while preserving free pin positions.

        @param width Wanted body width, mm; rounded to an even multiple of the 2.54 mm
            pin grid, at least 4 grid units.
        @param height Wanted body height, mm; rounded likewise.
        @return True when the draft was updated (or already that size); False when
            there is no symbol, the body is locked, or the geometry was rejected.
        """
        if self._symbol is None or self._body_locked:
            return False
        source = self._gesture_before if self._gesture_before is not None else self.draft_rows()
        symbol = self._gesture_layout if self._gesture_before is not None else self._symbol
        body = [round(max(4 * GRID_MM, round(v / (2 * GRID_MM)) * 2 * GRID_MM), 4)
                for v in (width, height)]
        if all(math.isclose(value, original, abs_tol=1e-7)
               for value, original in zip(body, (symbol.width, symbol.height))):
            return self._restore_gesture_source(source)
        rows = self._free_rows(source, symbol)
        for row in rows:
            row['symbol_body'] = body[:]
        return self._accept_geometry(rows)

    def gesture_step(self, target, point):
        """@brief Host of `GestureController`: snap and commit one step of a stepped drag (every move and the drop point).

        @param target The target of the running drag.
        @param point Scene position of the pointer.
        @note Each step is rebuilt from the rows the drag started from
            (`_gesture_before`), so the drop point alone decides the result
            and the whole drag is one undo step; an identical step is skipped
            (`_gesture_step_repeats`).
        """
        if self._gesture_before is None:
            return
        symbol = self._gesture_layout
        if target[0] == 'graphic':
            # Dragging a record translates its placement (x, y). For a glyph
            # that moves the whole drawing. For a wire the semantics are:
            # MOVE when no point is anchored (every vertex translates, the
            # wire keeps its shape); STRETCH when at least one end is anchored
            # (free vertices translate, anchored ends stay on their pin or
            # terminal, since a resolved anchor is absolute). Detaching an end
            # is a deliberate act: drag its vertex handle away instead.
            origin = getattr(self, '_gesture_graphic_origin', None)
            if origin is None:
                return
            from ..generators.symbol_glyphs import is_shape
            delta = point - self._gesture_start
            rows = self._free_rows(self._gesture_before, symbol)
            graphics = self._graphics(rows)
            origins = getattr(self, '_gesture_group_origins', None) or {target[1]: origin}
            # Every member moves by the same delta. Shapes alone: the DELTA
            # is snapped on the drawing grid, so an odd-sized shape keeps its
            # corners on it. As soon as a glyph or a wire moves along, the
            # reference member's resulting ABSOLUTE position is snapped on
            # the pin grid (the leader, or the first glyph or wire when a
            # shape leads): its terminals meet the pins again even when it
            # had been left off the grid, and the others follow by the same
            # delta.
            # Each member then lands on ITS own grid (S5/S7, 2026-10-14):
            # a glyph by its reference terminal on the pin grid
            # (`snap_glyph_origin`), a wire by a whole number of pin steps,
            # a shape by a whole number of drawing-grid steps. With every
            # member already on its grid the three deltas are equal (the
            # drawing steps divide 2.54 mm) and the group moves rigidly; a
            # member left off its grid is pulled back onto it instead of
            # dragging the others off theirs.
            from ..generators.symbol_glyphs import is_wire
            raw = (delta.x() / SCENE_UNITS_PER_MM, -delta.y() / SCENE_UNITS_PER_MM)
            members = [index for index in origins if 0 <= index < len(graphics)]
            pinned = [index for index in members if not is_shape(graphics[index])]
            step = self._grid_mm if self._snap else 0.01
            if members and not pinned:
                dx, dy = (round(round(v / step) * step, 4) for v in raw)
                pin_delta = shape_delta = (dx, dy)
                reference = None
            else:
                reference = target[1] if target[1] in pinned else (pinned[0] if pinned else target[1])
                rx, ry = origins.get(reference, origin)
                sx, sy = snap_glyph_origin(graphics[reference], rx + raw[0], ry + raw[1])
                dx, dy = sx - rx, sy - ry
                pin_delta = tuple(round(round(v / GRID_MM) * GRID_MM, 4) for v in (dx, dy))
                shape_delta = tuple(round(round(v / step) * step, 4) for v in (dx, dy))
            unmoved = True
            for index, (ox, oy) in origins.items():
                if not 0 <= index < len(graphics):
                    continue
                record = graphics[index]
                if is_shape(record):
                    x, y = ox + shape_delta[0], oy + shape_delta[1]
                elif is_wire(record) and index != reference:
                    # A wire follows by whole pin steps: its anchored ends
                    # stay on their pins and terminals anyway.
                    x, y = ox + pin_delta[0], oy + pin_delta[1]
                else:
                    x, y = snap_glyph_origin(record, ox + dx, oy + dy)
                record['x'], record['y'] = round(x, 4), round(y, 4)
                unmoved = unmoved and (record['x'], record['y']) == (ox, oy)
            if unmoved:
                # Every member lands where it started (a click, or a move
                # back onto the press node): the drag's initial rows, as for
                # a pin (review 2026-10-29, C1); nothing is laid out or
                # redrawn while no step has committed anything.
                self._restore_gesture_source(self._gesture_before)
                return
            self._accept_geometry(self._with_graphics(rows, graphics))
            return
        if target[0] == 'vertex':
            self.move_wire_vertex(target[1], target[2], point.x() / SCENE_UNITS_PER_MM, -point.y() / SCENE_UNITS_PER_MM)
            return
        if target[0] == 'shape_point':
            self.move_shape_point(target[1], target[2], point.x() / SCENE_UNITS_PER_MM, -point.y() / SCENE_UNITS_PER_MM)
            return
        if target[0] == 'property':
            # GUARANTEE (user, 2026-10-17: «il trascinamento di REF** in
            # Anteprima Footprint è molto smooth», the footprint text drag is
            # very smooth, the symbol's was not): a property drag is a LIVE
            # plan (`gesture_begin`): the controller moves the drawn text
            # and its anchor square with the pointer and never steps here;
            # the draft and the scene are untouched until the drop, which
            # `gesture_end` commits once through `move_property`.
            return
        if target[0] == 'pin':
            placed = next(p for p in symbol.pins if p.pin.number == target[1])
            delta = point - self._gesture_start
            if len(self._selection_ids()) > 1:
                self._transform_selected('move', (delta.x()/SCENE_UNITS_PER_MM, -delta.y()/SCENE_UNITS_PER_MM))
            else:
                self.place_pin(target[1], placed.x + delta.x() / SCENE_UNITS_PER_MM,
                               placed.y - delta.y() / SCENE_UNITS_PER_MM)
        else:
            horizontal, vertical = target[1], target[2]
            x, y = point.x() / SCENE_UNITS_PER_MM, -point.y() / SCENE_UNITS_PER_MM
            self.resize_body(2 * abs(x) if horizontal else symbol.width,
                             2 * abs(y) if vertical else symbol.height)

    def gesture_end(self, target, last, commit):
        """@brief Host of `GestureController`: the drag is over; commit its result once, or restore the rows it started from.

        @param target The target of the drag that ended.
        @param last Scene position of the last move (the drop point), None
            when the pointer never moved.
        @param commit True on a drop, False on a cancel (Escape, the view
            hidden, the body locked, `set_data`).
        @note Called with the controller already idle; the tab's own drag
            state is cleared first, so the commit's redraw sees no drag. A
            property drag moved only the scene items, so the draft is still
            the drag's initial rows: the drop point is committed here through
            `move_property`, outside the drag, which writes the draft, the
            history entry and the recovery checkpoint once, as a single step
            to that point would have. A cancelled drag restores the initial
            rows through `_restore_gesture_source` (one redraw, no pin table
            rebuild, review 2026-10-29 C5), which puts the items back.
        @note A drag that committed nothing (a click, a move that never left
            the press node) ends without `_changed`: no layout, no redraw,
            no history entry, no recovery write (review 2026-10-29, C1).
        """
        before = self._gesture_before
        origin = getattr(self, '_gesture_property_origin', None)
        committed = self._gesture_committed()
        self._gesture_before = None
        self._gesture_target = None
        self._gesture_owner = None
        self._gesture_press_draft = None
        if before is None:
            return
        live = target is not None and target[0] == 'property'
        # A live drag whose pointer came back exactly to the press moved nothing.
        moved = last is not None and last != self._gesture_start
        if commit and live and moved and origin is not None:
            delta = last - self._gesture_start
            if not self.move_property(target[1], origin[0] + delta.x() / SCENE_UNITS_PER_MM,
                                      origin[1] - delta.y() / SCENE_UNITS_PER_MM):
                self._changed()
        elif not committed:
            # Nothing was committed (a click, a drag that never left its
            # press node, a cancelled property drag): the draft and the
            # history are what the press found, and the press already drew
            # the selection (review 2026-10-29, C1 and C5). A live property
            # drag that moved its text is redrawn once to put the text back;
            # otherwise only what belongs to the drag is settled.
            if live and moved:
                self._draw(self._symbol)
            else:
                self._settle_after_gesture()
        elif not commit:
            # A cancel restores the drag's initial rows through the geometry
            # path: no pin table rebuild (the drag never touched the names
            # and types the table holds), one redraw, and no recovery write
            # when the restored rows are the ones last written
            # (review 2026-10-29, C5).
            self._restore_gesture_source(before)
        else:
            self._changed()

    def _settle_after_gesture(self):
        """Reset what a drag that changed nothing leaves behind, without a redraw.

        The redraw `_changed` would make is skipped, so the scene rect frozen
        at the press (`_gesture_scene_rect`) is released and the handles the
        drag kept revealed follow the pointer rule again, as that redraw would.
        """
        if self._symbol is not None:
            scene = self.view.scene()
            # Measures are an overlay: they never frame the symbol (plan docs/canvas-measure-plan.md D-M5).
            scene.setSceneRect(bounds_without_measures(scene).adjusted(-35, -35, 35, 35))
        self._update_handle_visibility(self._cursor_position)

    def _draw_graphics(self, scene, scale, rows=None):
        """Draw every placed glyph (primitives and terminals), tagged for selection and dragging.

        `rows` is the draft the caller already copied (`draft_rows` when None).
        """
        from PyQt6.QtGui import QPainterPath
        from ..generators.symbol_glyphs import placed_primitives, placed_terminals, primitive_outline
        from ..generators.symbol_glyphs import elements_by_id, is_wire, is_shape, shape_handles
        graphics = self._graphics(rows)
        # Resolved once per draw and shared by every wire.
        pin_ends = self._pin_ends()
        by_id = elements_by_id(graphics)
        chosen = set(self._selected_indices(len(graphics)))
        for index, instance in enumerate(graphics):
            selected = index in chosen
            element_handles = []
            theme = self.theme
            base_pen = QPen(QColor(theme['selected']) if selected else QColor(theme['graphic']), 2.2 if selected else 1.3)
            items = []
            # Anchored wire points are resolved against the current elements
            # and pins: a moved element or pin drags its wires along.
            primitives = placed_primitives(instance, graphics=graphics, pin_ends=pin_ends, by_id=by_id)
            # Drawn shapes and wires answer on their outline; glyphs inside too.
            outline_only = is_shape(instance) or is_wire(instance)
            if selected and is_wire(instance) and primitives:
                # Vertices of the selected wire: small squares to drag on
                # the grid, onto a terminal/pin (anchors) or away (frees).
                for position, (x, y) in enumerate(primitives[0].points):
                    square = self._add_handle(scene, x * scale, -y * scale, element_handles)
                    square.setData(0, ('vertex', index, position))
                    square.setCursor(Qt.CursorShape.CrossCursor)
                    square.setToolTip(self.tx('Vertice del filo: trascinalo; su un pin o un terminale si aggancia.'))
            if selected and is_shape(instance) and len(chosen) == 1:
                # Defining points of the selected shape (user, 2026-10-12):
                # corners, centre and rim, arc and curve points, text anchor.
                for position, (x, y) in enumerate(shape_handles(instance)):
                    square = self._add_handle(scene, x * scale, -y * scale, element_handles)
                    square.setData(0, ('shape_point', index, position))
                    square.setCursor(Qt.CursorShape.CrossCursor)
                    square.setToolTip(self.tx('Punto della forma: trascinalo sulla griglia del disegno.'))
            for p in primitives:
                pen = QPen(base_pen)
                pen.setStyle(PEN_STYLES.get(p.style, Qt.PenStyle.SolidLine))
                # Lines, arcs, curves, circles and rectangles are `canvas_hit`
                # outline items: a shape drawn with a shape tool and a wire are
                # hit on the stroke, inside only when filled (the fills drawn
                # opaque below), as KiCad's EDA_SHAPE::hitTest (H1,
                # 2026-11-09); the footprint preview builds its drawings from
                # the same classes. A library glyph (resistor, capacitor, a
                # KiCad library symbol...) is a placed SYMBOL, not a drawn
                # shape: it keeps the hit it always had, its body inside too
                # (coordinator decision, 2026-11-09: KiCad selects a symbol by
                # its body), so `interior` is declared for every primitive of it.
                filled = p.fill in ('outline', 'background') or not outline_only
                if p.kind == 'text':
                    items.append(self._draw_text_primitive(scene, scale, p, selected))
                elif p.kind in ('polyline', 'arc', 'bezier'):
                    points = primitive_outline(p)
                    path = QPainterPath()
                    path.moveTo(points[0][0] * scale, -points[0][1] * scale)
                    for x, y in points[1:]:
                        path.lineTo(x * scale, -y * scale)
                    brush = QColor(theme['graphic']) if p.fill == 'outline' else QColor(theme['graphic_fill']) if p.fill == 'background' else QColor(0, 0, 0, 0)
                    items.append(self._add_outline_item(scene, OutlinePathItem(path), pen, brush, filled))
                elif p.kind == 'circle':
                    (cx, cy), r = p.points[0], p.radius * scale
                    brush = QColor(theme['graphic']) if p.fill == 'outline' else QColor(theme['graphic_fill']) if p.fill == 'background' else QColor(0, 0, 0, 0)
                    items.append(self._add_outline_item(
                        scene, OutlineEllipseItem(cx * scale - r, -cy * scale - r, 2 * r, 2 * r), pen, brush, filled))
                elif p.kind == 'rectangle':
                    (x0, y0), (x1, y1) = p.points
                    left, top = min(x0, x1) * scale, -max(y0, y1) * scale
                    brush = QColor(theme['graphic']) if p.fill == 'outline' else QColor(theme['graphic_fill']) if p.fill == 'background' else QColor(0, 0, 0, 0)
                    items.append(self._add_outline_item(
                        scene, OutlineRectItem(left, top, abs(x1 - x0) * scale, abs(y1 - y0) * scale), pen, brush, filled))
            occupied = {(round(p.x, 4), round(p.y, 4)) for p in (self._symbol.pins if self._symbol else ())}
            for terminal in placed_terminals(instance):
                if (round(terminal.x, 4), round(terminal.y, 4)) not in occupied:
                    # The terminal is the OUTER end of the pin to come: until a
                    # pin sits there, a dotted guide shows the pin's place
                    # between the dot and the drawing (user, 2026-10-10).
                    vx, vy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[terminal.angle % 360]
                    guide = QPen(QColor(theme['terminal']), 1.0, Qt.PenStyle.DotLine)
                    scene.addLine(terminal.x * scale, -terminal.y * scale,
                                  (terminal.x + vx * terminal.length) * scale,
                                  -(terminal.y + vy * terminal.length) * scale, guide)
                dot = scene.addEllipse(terminal.x * scale - 3, -terminal.y * scale - 3, 6, 6,
                                       QPen(QColor(theme['terminal']), 1.0), QColor(0, 0, 0, 0))
                dot.setToolTip(self.tx('Terminale dell’elemento: trascina qui un pin per agganciarlo.')
                               + (f' ({terminal.name or terminal.number})' if terminal.name or terminal.number else ''))
                dot.setZValue(5)
            hint = self.tx('Filo: trascinalo per spostarlo; se ha estremi agganciati si spostano solo i vertici liberi.') \
                if is_wire(instance) else self.tx(str(instance.get('label', '')))
            for item in items:
                item.setData(0, ('graphic', index))
                item.setCursor(Qt.CursorShape.SizeAllCursor)
                item.setToolTip(hint)
            if element_handles:
                # The area that reveals the handles: the selected element and
                # its handle points; the margin (screen pixels) is added when
                # the pointer is tested (user, 2026-10-12: discreet handles).
                area = QRectF()
                for item in items:
                    area = area.united(item.sceneBoundingRect())
                for handle in element_handles:
                    area = area.united(QRectF(handle.pos(), handle.pos()))
                self._hover.add(element_handles, area, False, ('graphic', index))
                self._update_handle_visibility(self._cursor_position)

    @staticmethod
    def _add_outline_item(scene, item, pen, brush, filled):
        """@brief Put a `canvas_hit` outline item of a drawn element on the scene.

        @param scene Scene to draw in.
        @param item A Python-built `OutlinePathItem`, `OutlineEllipseItem` or `OutlineRectItem`.
        @param pen The element's pen.
        @param brush Its fill (transparent for an unfilled element).
        @param filled True when the element is filled: its inside is part of the hit.
        @return The item, now on the scene (`_add_kept_item`: Python-built).
        """
        from PyQt6.QtGui import QBrush
        item.setPen(pen)
        item.setBrush(QBrush(brush))
        item.set_interior_hit(filled)
        return _add_kept_item(scene, item)

    def _add_handle(self, scene, sx, sy, group):
        """@brief A draggable handle square at a scene point, hidden until the pointer comes near.

        @param scene Scene to draw in.
        @param sx Scene X of the handle centre.
        @param sy Scene Y of the handle centre.
        @param group List collecting the handles that share one reveal area
            (registered in `_handle_groups` by the caller).
        @return The rect item; the caller sets its `data(0)` target.
        @note Discreet by request (user, 2026-10-12): small, with a
            translucent fill, and visible only while the pointer is inside
            the group's area or a drag is in progress
            (`_update_handle_visibility`).
        """
        from PyQt6.QtGui import QBrush
        from PyQt6.QtWidgets import QGraphicsItem, QGraphicsRectItem
        theme = self.theme
        fill = QColor(theme['handle'])
        fill.setAlpha(150)
        half = HANDLE_SIZE_PX / 2
        # Kept in `_handle_groups` after the call: built in Python, see `_add_kept_item`.
        square = _add_kept_item(scene, QGraphicsRectItem(-half, -half, HANDLE_SIZE_PX, HANDLE_SIZE_PX))
        square.setPen(QPen(QColor(theme['selected']), 1.0))
        square.setBrush(QBrush(fill))
        square.setPos(sx, sy)
        # Constant screen size at any zoom (the rect is in device pixels
        # about the item position).
        square.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        square.setZValue(12)
        square.setCursor(Qt.CursorShape.CrossCursor)
        square.setVisible(False)
        group.append(square)
        return square

    @staticmethod
    def _add_rubber_band(scene, path, pen):
        """@brief Add the unfilled path that follows the cursor while wiring or drawing a shape.

        @param scene Scene of the symbol view.
        @param path Initial path, scene units.
        @param pen Dashed pen of the tool.
        @return The path item, kept in `_wire_cursor_item` and reshaped by `_update_readout`.
        @note Built in Python because the tab keeps it (see `_add_kept_item`).
        """
        from PyQt6.QtGui import QBrush
        from PyQt6.QtWidgets import QGraphicsPathItem
        item = _add_kept_item(scene, QGraphicsPathItem(path))
        item.setPen(pen)
        item.setBrush(QBrush(QColor(0, 0, 0, 0)))
        return item

    def _update_handle_visibility(self, point):
        """@brief Show the handles of the selected element while the pointer is in its area.

        @param point Scene position of the pointer; None hides the handles.
        @note Each group of `_handle_groups` is (items, base rect, ring, owner):
            the reveal area is the base rect grown by `HANDLE_HOVER_MARGIN`
            screen pixels (divided by the view scale, so the margin is the
            same on screen at any zoom); with `ring` the rect shrunk by the
            same margin does not count: the body covers the whole symbol, so
            its handles show only near its outline. While a gesture drags a
            target of the group, its handles stay visible wherever the
            pointer is (a handle hidden under the pointer that drags it
            would be absurd); the other groups follow the pointer rule
            (`HoverGroups.apply`, shared with the footprint preview).
        """
        if not self._pointer_inside:
            point = None
        self._hover.apply(point, self._gesture_owner)

    def _legacy_text_font(self, size):
        """The font symbol texts were drawn with before 2026-10-14: em (pixel size) = `size` mm.

        Kept only as the measure of the one-off anchor migration
        (`text_metrics`): it is what the user saw when the old texts were placed.
        """
        font = QFont(self.font())
        font.setPixelSize(max(1, int(round(size * SCENE_UNITS_PER_MM))))
        return font

    @staticmethod
    def _text_baseline(text, font):
        """Distance, item units, from the top of a QGraphicsSimpleTextItem to its baseline.

        The item lays its single line out with QTextLayout from y = 0, so the
        baseline is that line's ascent (fallback fonts included); computed
        and cached by `kicad_text_item.text_baseline_px`.
        """
        return text_baseline_px(text, font)

    def text_metrics(self, text, size):
        """@brief LEGACY width, line height and baseline depth of a symbol text (font em = size).

        @param text The text (one line).
        @param size Font size in mm.
        @return (width, height, ascent) in mm: the bounding width and height of
            the item the editor drew before 2026-10-14 and the distance from
            its top to the baseline.
        @note The measure `symbol_glyphs.migrate_text_anchor` uses: the old
            texts must keep the corner the user SAW, drawn with this metric,
            even though texts are now drawn at KiCad's size
            (`drawn_text_metrics`). Do not change it to the new metric.
        """
        from PyQt6.QtWidgets import QGraphicsSimpleTextItem
        font = self._legacy_text_font(size)
        item = QGraphicsSimpleTextItem(text)
        item.setFont(font)
        bounds = item.boundingRect()
        scale = SCENE_UNITS_PER_MM
        return bounds.width() / scale, bounds.height() / scale, self._text_baseline(text, font) / scale

    #: Pixel size of the reference font texts are laid out with; the item is
    #: then scaled (`_kicad_text_font`). Shared with the footprint preview
    #: (`kicad_text_item.REFERENCE_PX`).
    _TEXT_REFERENCE_PX = REFERENCE_PX

    def _kicad_text_font(self, size):
        """(font, scale) that draw a symbol text at KiCad's size: capitals `size` mm tall.

        KiCad's text size is the glyph (cap) height (user decision,
        2026-10-14, shared with the footprint tab); the editor font's em is
        not, so the text is laid out at `_TEXT_REFERENCE_PX` and the item
        scaled by size / measured cap height (`kicad_text_item.cap_height_px`,
        the outline of «H»).
        """
        font = reference_font(self.font())
        return font, size * SCENE_UNITS_PER_MM / cap_height_px(font)

    def drawn_text_metrics(self, text, size):
        """@brief Width, line height, baseline depth and cap height of a symbol text as drawn now.

        @param text The text (one line).
        @param size KiCad text size in mm (= cap height).
        @return (width, height, ascent, cap) in mm, at KiCad's size
            (`_kicad_text_font`): cap equals `size` by construction; the
            width is KiCad's summed advance cells
            (`core.kicad_text.kicad_advance_width`), since the item is
            stretched to it (`kicad_text_item`).
        @note CONTRACT CHANGED 2026-10-16 (user, «ok procedi»): the width
            was the editor font's own (0.73-1.13 of KiCad's); it is now
            KiCad's for every text.
        @note `text` is a drawn text as written in the file: it is measured
            as KiCad shows it, unescaped (`kicad_unescape`, 2026-10-17), the
            same string `_draw_text_primitive` draws.
        """
        text = kicad_unescape(text)
        from PyQt6.QtWidgets import QGraphicsSimpleTextItem
        from ..core.kicad_text import kicad_advance_width
        font, factor = self._kicad_text_font(size)
        item = QGraphicsSimpleTextItem(text)
        item.setFont(font)
        bounds = item.boundingRect()
        unit = factor / SCENE_UNITS_PER_MM
        width = kicad_advance_width(text, size) if bounds.width() > 0 else 0.0
        return (width, bounds.height() * unit, text_baseline_px(text, font) * unit, size)

    def _draw_text_primitive(self, scene, scale, p, selected):
        """A text primitive as a scene item: capitals `p.size` mm tall (KiCad's
        size), turned by `p.angle`, placed about its anchor point; returns the item.

        Library glyph texts are drawn by this same function, at KiCad's size;
        the placement is `_kicad_text_item`'s. The text is drawn as KiCad
        shows it, unescaped (`kicad_unescape`: «{slash}» is «/»), unlike the
        pin names and numbers, which KiCad shows as written.
        """
        theme = self.theme
        (x, y), = p.points
        return self._kicad_text_item(
            scene, kicad_unescape(p.text), p.size, x * scale, -y * scale, p.angle % 180 == 90, p.justify, p.vjustify,
            QColor(theme['selected']) if selected else QColor(theme['graphic']))

    def _kicad_text_item(self, scene, text, size, x, y, vertical, justify, vjustify, color):
        """A text as KiCad draws it, added to `scene`: size, width and place of KiCad's stroke text.

        Built by the helper shared with the footprint preview
        (`kicad_text_item.kicad_text_item`, user 2026-10-16: KiCad's width,
        text by text, same UX in both tabs): capitals `size` mm tall, the
        layout stretched to KiCad's advance cells, cells and baseline where
        KiCad lays them out from the anchor (x, y) for `justify`
        (left/center/right) and `vjustify` (bottom/center/top), with the
        schematic default pen every symbol text is written with. A
        bottom-left text therefore grows right and up from its anchor, its
        baseline 0.125 x size above it as in KiCad; `vertical` (turned 90
        degrees) reads up the page. Shared by the drawn texts, the glyph
        texts, the Reference/Value properties and the pin names and numbers
        (user, 2026-10-15: every text at the size the file gives it).
        """
        item = kicad_text_item(text, size, x, y, base_font=self.font(), mm_to_px=SCENE_UNITS_PER_MM,
                               thickness=SCHEMATIC_DEFAULT_PEN_MM, justify=justify, vjustify=vjustify,
                               vertical=vertical, colour=color)
        scene.addItem(item)
        return item

    def _forget_scene_items(self):
        """Drop every reference the tab keeps to an item of the symbol scene.

        Called right after `scene.clear()`, which deletes the items. The kept
        references are the resize handles with their hover areas
        (`_handle_groups`), the rubber band of the wire or shape being drawn
        (`_wire_cursor_item`), the Reference and Value texts with their
        anchor squares (`_property_items`, moved live by a property drag) and
        the text areas of the pins (`_text_bounds`, plain rectangles, reset
        with the drawing they describe). A new kept attribute must be reset
        here too; tests/test_kept_scene_items.py checks that no attribute of
        the tab still refers to a deleted item.
        """
        self._hover.clear()
        self._text_bounds = []
        self._wire_cursor_item = None
        self._property_items = {}
        # The cross-probe rings (item 17) are top-level items of the scene
        # just cleared: drawn again by the end of `_draw`.
        self._probe_items = []
        self._gestures.forget_items()
        measure = getattr(self, '_measure', None)
        if measure is not None:
            measure.forget_items()

    def _clear_scene(self, scene, keep=()):
        """Remove every top-level item of `scene` except the kept ones in `keep` (pin roots, body).

        With nothing to keep the whole scene is cleared (and the caches of
        kept items with it); otherwise only the other top-level items are removed, which
        deletes them and their children like `scene.clear()` does (each
        removed wrapper is the only owner left, so Qt frees the item when the
        list goes away).
        """
        if not keep:
            scene.clear()
            self._pin_items = {}
            self._body_item = None
            return
        kept = {id(root) for root in keep}
        doomed = [item for item in scene.items() if item.parentItem() is None and id(item) not in kept]
        for item in doomed:
            scene.removeItem(item)

    @staticmethod
    def _pin_picture_key(placed, pin_length, selected, style, stack=None):
        """@brief Everything `_draw_pin` reads for one pin: equal key, equal picture.

        @param placed The positioned pin of the layout.
        @param pin_length The symbol's default pin length, mm.
        @param selected Whether the pin is drawn selected.
        @param style The colours and font (`_pin_style`).
        @param stack The pin's place in a stack (`_stack_marks_of`): None for
            a pin alone at its position, the numbers of the whole stack for
            its visible pin, () for a pin concealed under it.
        @return A hashable tuple: number, name, drawn position and angle,
            resolved length, text size, hidden flag, selection, style
            (colours and font), the pin's KiCad graphic style, whose
            marks are part of the picture, and `stack`.
        @note The placed pin object itself is not the key: the first
            geometry edit turns an automatic layout into a free one, writing
            every pin's position and angle into its row (`_editable_rows`),
            which changed the `SymbolPin` of all 900 pins while their
            pictures stayed the same (2026-10-17: a first nudge rebuilt
            every pin instead of the two that moved).
        """
        from ..generators.symbol import pin_length_of, pin_text_size_of
        pin = placed.pin
        return (pin.number, pin.name, placed.x, placed.y, placed.angle,
                pin_length_of(pin, pin_length), pin_text_size_of(pin), pin.hidden, selected, style,
                pin_graphic_style_of(pin), stack)

    @staticmethod
    def _stack_marks_of(symbol):
        """How each stacked pin of `symbol` is drawn: {number: stack numbers} for the visible pin, {number: ()} for the others.

        A stack is ONE picture in the editor: its visible pin, with the
        count beside the number. The pins concealed under it are not drawn
        (their name and number would be printed over the visible ones), so
        they map to an empty tuple; a pin alone at its position is absent.
        Editor decoration only: nothing of this reaches the file, where
        each pin of the stack is a pin of its own.
        """
        marks = {}
        for group in pin_stacks(symbol.pins):
            holder = next((placed for placed in group if not placed.pin.hidden), group[0])
            for placed in group:
                marks[placed.pin.number] = tuple(p.pin.number for p in group) if placed is holder else ()
        return marks

    def _pin_drawn_selected(self, number, chosen):
        """Whether the picture of pin `number` is drawn selected: the pin, or any pin of the stack it shows, is chosen."""
        return bool(chosen & set(self._stack_marks.get(number) or (number,)))

    def _pin_style(self):
        """Everything outside the pin itself that changes how a pin is drawn: colours, base font, hidden names, language.

        The last item is the translated template of the stack tooltip
        (`_draw_pin`): a kept pin item carries the tooltip composed when it
        was drawn, so the wording must be part of the key or a language
        change would leave the old language on the pins that did not change.
        """
        theme = self.theme
        return (theme['pin'], theme['selected'], theme['pin_name'], theme['pin_number'], self.font().key(),
                self._names_hidden, self.tx(STACK_TOOLTIP_SOURCE))

    def _draw_pin(self, scene, placed, pin_length, selected):
        """Draw one pin (line, graphic style marks, end circle, grab line, number and name) under a root item of its own.

        Returns (root, text areas): the root is a contentless item every
        pin item is a child of, so the pin can be kept or removed as a
        whole; the text areas are (number, scene rect) pairs for
        `_text_bounds`. Every item is built with its Python constructor
        because the tab keeps the root (see `_add_kept_item`).

        The pin's entry of `_stack_marks` (`_stack_marks_of`, refreshed by
        `_draw` before any pin is drawn) says how a stacked pin looks: the
        visible pin of
        a stack shows «number ×count» instead of its number and lists the
        stacked pins in its tooltip; a pin concealed under it gets an empty
        root (nothing to draw, nothing to pick: the visible pin stands for
        the whole stack).
        """
        from PyQt6.QtGui import QPainterPath
        from PyQt6.QtWidgets import QGraphicsEllipseItem, QGraphicsItem, QGraphicsLineItem, QGraphicsPathItem
        from ..generators.symbol import PIN_NAME_OFFSET, pin_length_of, pin_text_size_of
        theme = self.theme
        scale = SCENE_UNITS_PER_MM
        root = _add_kept_item(scene, QGraphicsPathItem())
        root.setPen(QPen(Qt.PenStyle.NoPen))
        root.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
        pin = placed.pin
        target = ('pin', pin.number)
        bounds = []
        stack = self._stack_marks.get(pin.number)
        if stack is not None and not stack:
            return root, bounds
        # The number text and the tooltip of a stack: the count beside the
        # visible pin's number, every stacked number in the tooltip.
        number_text = f'{pin.number} ×{len(stack)}' if stack else pin.number
        tooltip = self.tx(STACK_TOOLTIP_SOURCE).format(
            count=len(stack), pins=', '.join(stack)) if stack else pin.number

        def tag(item):
            item.setData(0, target)
            item.setCursor(Qt.CursorShape.SizeAllCursor)
            item.setToolTip(tooltip)
            return item

        def label(value, x, y, size, align='left', vjustify='center', small=False, rotate=False):
            # Capitals `size` mm tall, as KiCad draws the text (`_kicad_text_item`).
            item = kicad_text_item(value, size, x, y, base_font=self.font(), mm_to_px=scale,
                                   thickness=SCHEMATIC_DEFAULT_PEN_MM, justify=align, vjustify=vjustify,
                                   vertical=rotate,
                                   colour=QColor(theme['pin_number']) if small else QColor(theme['pin_name']))
            item.setParentItem(root)
            tag(item)
            bounds.append((pin.number, item.sceneBoundingRect()))
            return item

        x, y = placed.x * scale, -placed.y * scale
        vx, vy = {0: (1, 0), 180: (-1, 0), 270: (0, 1), 90: (0, -1)}[placed.angle]
        length = pin_length_of(pin, pin_length)
        end_x, end_y = x + vx * length * scale, y + vy * length * scale
        pin_pen = QPen(QColor(theme['selected']) if selected else QColor(theme['pin']), 2.8 if selected else 1.3)
        if pin.hidden:
            # A hidden pin is drawn dotted: present in the symbol, invisible in the schematic.
            pin_pen.setStyle(Qt.PenStyle.DotLine)
        text_size = pin_text_size_of(pin)
        # The marks of the pin's graphic style, as KiCad draws them
        # (`pin_style_marks`, symbol coordinates with y up: the scene's y is
        # the opposite). The bubble and the outside wedge stand where the
        # line would reach the body, so the visible line stops short of them.
        shortening, marks = pin_style_marks(pin_graphic_style_of(pin), (end_x / scale, -end_y / scale),
                                            (-vx, vy))
        line = QGraphicsLineItem(x, y, end_x - vx * shortening * scale, end_y - vy * shortening * scale, root)
        line.setPen(pin_pen)
        tag(line)
        for mark in marks:
            if mark[0] == 'circle':
                (cx, cy), radius = mark[1], mark[2] * scale
                item = QGraphicsEllipseItem(cx * scale - radius, -cy * scale - radius, 2 * radius, 2 * radius, root)
            else:
                path = QPainterPath()
                points = [QPointF(px * scale, -py * scale) for px, py in mark[1]]
                path.moveTo(points[0])
                for point in points[1:]:
                    path.lineTo(point)
                item = QGraphicsPathItem(path, root)
            item.setPen(pin_pen)
            # Marked as style marks so a test (or a reader of the scene) can
            # tell them from the pin line and the end circle.
            item.setData(1, 'pin_style_mark')
            tag(item)
        circle = QGraphicsEllipseItem(x - 3, y - 3, 6, 6, root)
        circle.setPen(pin_pen)
        tag(circle)
        # Broad transparent target makes thin pin lines easy to grab.
        hit = QGraphicsLineItem(x, y, end_x, end_y, root)
        hit.setPen(QPen(QColor(0, 0, 0, 0), 12))
        tag(hit)
        # As KiCad places them with the names inside the body: the number
        # over the middle of the pin (left of it on a vertical pin),
        # bottom-justified at PIN_NUMBER_GAP_MM from the line, so its
        # baseline is KiCad's (`kicad_pin_number_baseline`); the
        # name vertically centred on the line, PIN_NAME_OFFSET past the
        # inner end (both drawn by `kicad_text_item`).
        gap = PIN_NUMBER_GAP_MM * scale
        offset = PIN_NAME_OFFSET * scale
        # Hidden names (`symbol_pin_names_hidden`, KiCad's relay form): the
        # number is drawn, the name is not, exactly as KiCad shows the symbol.
        if vx:
            number_item = label(number_text, (x + end_x) / 2, y - gap, text_size, 'center', 'bottom', True)
            if not self._names_hidden:
                label(pin.name or '~', end_x + vx * offset, y, text_size, 'left' if vx > 0 else 'right')
        else:
            number_item = label(number_text, x - gap, (y + end_y) / 2, text_size, 'center', 'bottom', True, True)
            if not self._names_hidden:
                label(pin.name or '~', x, end_y + vy * offset, text_size, 'right' if vy > 0 else 'left',
                      rotate=True)
        if stack:
            # Marked so a test (or a reader of the scene) finds the stack
            # decoration and the text it shows.
            number_item.setData(1, 'pin_stack_mark')
            number_item.setData(2, number_text)
        return root, bounds

    def _draw_pins(self, scene, symbol, keys):
        """@brief Bring the drawn pins up to `symbol`: rebuild only the pins whose key changed.

        @param scene The symbol scene, already cleared of everything but the
            roots of the pins whose key is unchanged (`_clear_scene`).
        @param symbol Layout to draw.
        @param keys {pin number: key} computed by `_draw` for this layout.
        @note The key is everything a pin's picture depends on
            (`_pin_picture_key`): number, name, drawn position and angle,
            resolved length, text size, hidden flag, the selection, the
            style (`_pin_style`) and the pin's KiCad graphic style, never
            the placed pin object, whose row
            data can change without the picture. Equal key, equal picture: a drag that moves
            one pin, a name edit or a type change rebuilds one pin instead of
            all of them (2026-10-17: 80 pins cost about 18 ms per redraw,
            900 pins about 200 ms). Each pin lives under a root whose z
            value is 1 plus its row fraction, so the stacking is the full
            redraw's (body and elements below, pins in row order, element
            terminals and handles above) whatever was rebuilt.
        """
        previous = self._pin_items
        current = {}
        count = len(symbol.pins)
        chosen = self._selection_ids()
        self._text_bounds = []
        for index, placed in enumerate(symbol.pins):
            number = placed.pin.number
            key = keys[number]
            entry = previous.get(number)
            if entry is None or entry[0] != key:
                root, bounds = self._draw_pin(scene, placed, symbol.pin_length,
                                              self._pin_drawn_selected(number, chosen))
                entry = (key, root, bounds)
            entry[1].setZValue(1 + index / (count + 1))
            current[number] = entry
            self._text_bounds.extend(entry[2])
        self._pin_items = current

    def _draw(self, symbol, rows=None):
        """Redraw the scene for `symbol`; `rows` is a private copy of the draft (`draft_rows` when None).

        Every selection change ends here (`_select_pins`, undo, delete...),
        so this is where a changed pin selection is told
        (`pins_selection_changed`, item 17), once the scene is complete. A
        selection of the user's own takes over a cross-probe highlight: the
        probe rings go (`_probe_numbers` emptied) before the redraw.
        Inside a program action that only renames the selection
        (`_selection_untold`, `renumber_pins`) nothing is told and the probe
        stays: no announcement without a user action (review R2, L2).
        """
        selection = frozenset(self._selection_ids())
        told = selection != self._announced_selection and not getattr(self, '_selection_untold', 0)
        if told:
            self._announced_selection = selection
            if selection:
                self._probe_numbers = frozenset()
        try:
            self._draw_scene(symbol, rows)
        finally:
            if told:
                self.pins_selection_changed.emit(
                    sorted(selection, key=lambda pin: pin_sort_key({'pin': pin})))

    def _draw_scene(self, symbol, rows=None):
        """The body of `_draw`: clear what changed and draw the scene for `symbol`."""
        self.properties_button.defaultAction().setEnabled(symbol is not None and any(
            p.pin.number == self._selected_pin for p in symbol.pins))
        # One copy of the draft serves the whole redraw (hidden names here,
        # properties and elements below): each `draft_rows` deep-copies
        # every row, and a redraw must read it ONCE (perf test P2).
        if rows is None:
            rows = self.draft_rows()
        self._names_hidden = symbol_pin_names_hidden(rows)
        # The live «Proprietà» follow every selection change and committed edit (plan C3).
        self._refresh_properties(rows)
        self.align_button.defaultAction().setEnabled(len(self._selection_ids()) >= 2)
        self._update_readout()
        scene = self.view.scene()
        # The pins whose picture would not change keep their items
        # (`_draw_pins`); everything else is removed and drawn again.
        keys = {}
        # How the stacked pins are drawn (`_stack_marks_of`), read by the
        # keys here and by `_draw_pins`; empty without a symbol or a stack.
        self._stack_marks = {} if symbol is None else self._stack_marks_of(symbol)
        if symbol is not None:
            style = self._pin_style()
            chosen = self._selection_ids()
            keys = {p.pin.number: self._pin_picture_key(p, symbol.pin_length,
                                                        self._pin_drawn_selected(p.pin.number, chosen), style,
                                                        self._stack_marks.get(p.pin.number))
                    for p in symbol.pins}
        kept = [entry[1] for number, entry in self._pin_items.items() if keys.get(number) == entry[0]]
        # The body outline too: it covers most of the view, and drawing it
        # again repaints the whole grid under it.
        body_key = None if symbol is None else (symbol.width, symbol.height, self.theme['outline'],
                                                 self.theme['body_fill'])
        if self._body_item is not None and self._body_item[0] == body_key:
            kept.append(self._body_item[1])
        else:
            self._body_item = None
        self._clear_scene(scene, kept)
        # Every reference to an item of the scene just cleared is dropped
        # HERE, before any early return: the items are deleted, and a kept
        # wrapper would raise RuntimeError at its next use (audit M1,
        # 2026-10-15: an invalid draft returned below with the wire rubber
        # band still referenced, and every mouse move crashed on setPath).
        self._forget_scene_items()
        self.dimensions.setText('' if symbol is None else f'{symbol.width:.2f} \u00d7 {symbol.height:.2f} mm')
        if symbol is None:
            # An invalid draft (e.g. a pin name with a control character):
            # nothing is drawn. A wire or shape tool in progress stays armed
            # with its clicked points, and clicks are ignored meanwhile
            # (`add_wire_point`, `add_shape_point`); the redraw of a valid
            # draft brings the rubber band back, so fixing the name lets the
            # user finish the wire instead of starting it again.
            self._sync_measures(None)
            return
        scale = SCENE_UNITS_PER_MM
        theme = self.theme
        pen = QPen(QColor(theme['outline']), 1.3)
        text_color = QColor(theme['pin_name'])
        width, height = symbol.width * scale, symbol.height * scale
        if self._body_item is None:
            # Built in Python: the tab keeps it (see `_add_kept_item`). Kept
            # or new, it lies below everything else (z 0, added before the
            # elements; the pins are above at z >= 1).
            from PyQt6.QtWidgets import QGraphicsRectItem
            body = _add_kept_item(scene, QGraphicsRectItem(-width / 2, -height / 2, width, height))
            body.setPen(pen)
            body.setBrush(QColor(theme['body_fill']))
            self._body_item = (body_key, body)
        self._draw_graphics(scene, scale, rows)
        if self._wire_points:
            from PyQt6.QtGui import QPainterPath
            wire_pen = QPen(QColor(theme['wire']), 1.6, Qt.PenStyle.DashLine)
            points = [self._xy(p) for p in self._wire_points]
            for (x0, y0), (x1, y1) in zip(points, points[1:]):
                scene.addLine(x0 * scale, -y0 * scale, x1 * scale, -y1 * scale, wire_pen)
            for x, y in points:
                scene.addEllipse(x * scale - 2.5, -y * scale - 2.5, 5, 5, wire_pen, QColor(theme['wire']))
            last = points[-1]
            self._wire_cursor_item = self._add_rubber_band(
                scene, QPainterPath(QPointF(last[0] * scale, -last[1] * scale)), wire_pen)
        elif self._shape_points:
            # The clicked points of the shape and, from the cursor, the
            # shape they would make (`_update_readout`).
            from PyQt6.QtGui import QPainterPath
            shape_pen = QPen(QColor(theme['wire']), 1.6, Qt.PenStyle.DashLine)
            for x, y in self._shape_points:
                scene.addEllipse(x * scale - 2.5, -y * scale - 2.5, 5, 5, shape_pen, QColor(theme['wire']))
            self._wire_cursor_item = self._add_rubber_band(
                scene, self._outline_path(self._shape_outline(self._shape_points), scale), shape_pen)
        if self._wire_cursor_item is not None and self._collector.preview:
            # A redraw while the pointer rests keeps the band on the cursor: the
            # preview is not emitted again until it changes.
            self._reshape_band(self._collector.points, self._collector.preview)

        def tag(item, target):
            item.setData(0, target)
            item.setCursor(Qt.CursorShape.SizeAllCursor)
            return item

        def label(value, x, y, size, align='left', vjustify='center', target=None):
            # Capitals `size` mm tall, as KiCad draws the text (`_kicad_text_item`).
            item = self._kicad_text_item(scene, value, size, x, y, False, align, vjustify, text_color)
            if target:
                tag(item, target)
            return item

        from ..generators.symbol import TEXT_SIZE
        # Reference and Value where the file puts them (user, 2026-10-13):
        # the editor shows what KiCad will show, and both can be dragged.
        positions = self._property_positions(rows, symbol)
        texts = self._property_texts()
        hints = {'Reference': self.tx('Riferimento (U?): trascinalo dove deve stare nello schema.'),
                 'Value': self.tx('Nome del simbolo (Value): trascinalo dove deve stare nello schema.')}
        for key in PROPERTY_KEYS:
            px, py = positions[key]
            # The generator writes the properties at TEXT_SIZE, anchored at
            # their bottom-left corner like the drawn texts (user,
            # 2026-10-16): the text grows right and up from the anchor,
            # whose square is the same handle the drawn texts show.
            item = label(texts[key], px * scale, -py * scale, TEXT_SIZE, 'left', 'bottom',
                         target=('property', key))
            item.setToolTip(hints[key])
            anchor_handles = []
            square = self._add_handle(scene, px * scale, -py * scale, anchor_handles)
            square.setData(0, ('property', key))
            square.setToolTip(hints[key])
            area = item.sceneBoundingRect().united(QRectF(square.pos(), square.pos()))
            self._hover.add(anchor_handles, area, False, ('property', key))
            # Both built in Python (`kicad_text_item`, `_add_handle`): the
            # tab keeps them for the live drag (see `_add_kept_item`).
            self._property_items[key] = (item, square)
            if self._gesture_target == ('property', key):
                # A redraw during the drag (a rename or a selection from the
                # keyboard: the viewport holds the mouse) rebuilt the items
                # where the drag began; the live move goes on with the new
                # ones, resumed at the last pointer position, so the text
                # neither freezes nor jumps at the drop (review, 2026-10-17).
                self._gestures.rebind_live_items((item, square))
        # The visible user fields («Campi») where the file puts them
        # (`custom_field_positions`, centred texts): the editor shows what
        # KiCad will show. Not draggable; an invalid list draws nothing
        # (the status line says why).
        try:
            fields = validate_symbol_fields(symbol_fields(rows))
        except ValueError:
            fields = ()
        if any(field.visible for field in fields):
            chosen = self._chosen_properties(rows)
            anchors = {key: positions[key] for key in chosen if key in positions}
            for field, (fx, fy) in zip(fields, custom_field_positions(symbol, fields, anchors)):
                if field.visible and field.value:
                    label(kicad_unescape(field.value), fx * scale, -fy * scale, TEXT_SIZE, 'center', 'center')
        self._update_handle_visibility(self._cursor_position)
        self._draw_pins(scene, symbol, keys)
        handles = [] if self._body_locked else [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)]
        body_handles = []
        for hx, hy in handles:
            x, y = hx * width / 2, hy * height / 2
            item = tag(self._add_handle(scene, x, y, body_handles), ('resize', hx, hy))
            item.setCursor(Qt.CursorShape.SizeHorCursor if not hy else Qt.CursorShape.SizeVerCursor if not hx else
                           Qt.CursorShape.SizeFDiagCursor if hx == hy else Qt.CursorShape.SizeBDiagCursor)
        if body_handles:
            # The body covers the whole symbol: its handles are revealed in a
            # ring around the outline (same margin inside and outside), not
            # anywhere over the body (user, 2026-10-12).
            body = QRectF(-width / 2, -height / 2, width, height)
            self._hover.add(body_handles, body, True, ('body',))
            self._update_handle_visibility(self._cursor_position)
        if self._gesture_before is not None:
            scene.setSceneRect(self._gesture_scene_rect)
        else:
            scene.setSceneRect(bounds_without_measures(scene).adjusted(-35, -35, 35, 35))
        if self.view.auto_fit:
            self.view.fit()
        # After the scene rect and the fit: measures are an overlay, they never frame.
        self._sync_measures(symbol)
        # Last, outside the scene rect and the fit: the cross-probe rings are
        # a view state, they must never move the camera (item 17).
        self._draw_probe_rings(scene, symbol)

    # ── Cross-probing (item 17): pins highlighted for another view's selection ──

    #: Radius, mm, of the ring drawn around a probed pin's connection point:
    #: half the 2.54 mm pin grid, so neighbouring rings never merge.
    PROBE_RING_RADIUS_MM = 1.27

    def _draw_probe_rings(self, scene, symbol):
        """Draw one ring around the connection point of each probed pin of `symbol` (no-op without probe)."""
        from PyQt6.QtWidgets import QGraphicsEllipseItem
        from .canvas_probe import CROSS_PROBE_COLOR, PROBE_ITEM_ROLE
        # The REQUESTED numbers against the symbol being drawn: a pin that
        # appeared since the request gets its ring now (probe 6).
        if not self._probe_numbers or symbol is None:
            return
        scale = SCENE_UNITS_PER_MM
        radius = self.PROBE_RING_RADIUS_MM * scale
        pen = QPen(QColor(CROSS_PROBE_COLOR), 2.5)
        pen.setCosmetic(True)
        for placed in symbol.pins:
            if placed.pin.number not in self._probe_numbers:
                continue
            x, y = placed.x * scale, -placed.y * scale
            ring = QGraphicsEllipseItem(x - radius, y - radius, 2 * radius, 2 * radius)
            ring.setPen(pen)
            # Above the pins (z >= 1) and never a pick target: a click goes
            # through to the pin under it.
            ring.setZValue(50)
            ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            ring.setAcceptHoverEvents(False)
            ring.setData(PROBE_ITEM_ROLE, placed.pin.number)
            scene.addItem(ring)
            self._probe_items.append(ring)

    def set_probe_pins(self, numbers):
        """@brief Highlight the pins with these numbers because another view selected their counterparts.

        @param numbers Pin numbers (text, as end to end: «A1», «1»); empty
            or None removes the highlight.
        @return (found, missing): the requested numbers that are pins of the
            DRAWN symbol and those that are not, each in natural order; None
            while no symbol is drawn (an invalid draft): nothing is ringed and
            nothing can be called missing. A missing number gets no ring: a
            wrong pin is never highlighted in its place.
        @note A VIEW state (item 17): the draft, the undo history, the
            recovery file and every file stay as they are; the pin selection
            is not touched either (a selection made here takes over and drops
            the highlight, `_draw`). An unchanged request draws nothing.
        @note CONTRACT CHANGED 2026-11-19 (review of W5b, probe 6): the
            REQUESTED numbers are kept, and the rings are decided at every
            draw from the drawn symbol (`_probe_split`): a pin that appears
            later (a reload, an undo, a draft made valid again) gets its ring,
            and an invalid draft answers None instead of «found». Before, only
            the pins of the draft found at the request were kept.
        @note A non-empty request means another view took the cross-probe
            over (review of W5b, probe 4): it runs `probe_taken_elsewhere`, so
            re-selecting here the pin already selected takes the probe back.
            The owner needs no second call; an empty request (the probe
            dropped, or this editor's own probe) changes nothing of that.
        """
        wanted = frozenset(str(number).strip() for number in numbers or () if str(number).strip())
        if wanted:
            self.probe_taken_elsewhere()
        if wanted != self._probe_numbers:
            self._probe_numbers = wanted
            if self._symbol is not None:
                self._draw(self._symbol)
        return self._probe_split()

    def _probe_split(self):
        """(found, missing) of the requested probe numbers against the drawn symbol, natural order; None without one."""
        if self._symbol is None:
            return None
        drawn = {placed.pin.number for placed in self._symbol.pins}
        order = lambda pin: pin_sort_key({'pin': pin})  # noqa: E731 - one sort key for both lists
        return (sorted(self._probe_numbers & drawn, key=order),
                sorted(self._probe_numbers - drawn, key=order))

    def probed_pins(self):
        """@brief The pins ringed by the probe now: the requested numbers that are pins of the drawn symbol.

        @return Pin numbers in natural order; [] while no symbol is drawn.
        """
        split = self._probe_split()
        return [] if split is None else split[0]

    def probe_taken_elsewhere(self):
        """@brief Another view took the cross-probe over: the next pin selection made here is told again.

        @note Review of W5b, probe 4: the editor tells a selection only when
            it differs from the one last told (`_draw`), so after a pad
            selection took the probe over, selecting the SAME pin again said
            nothing and the probe stayed the footprint's. `set_probe_pins`
            calls this for every non-empty request (a probe of another view
            replaced this editor's); an owner may call it too. The next
            selection the user makes here (`_select_pins`, the pin grid) is
            then told even when equal. Only a selection command consumes it:
            a redraw (the probe rings themselves) never tells, so the probe
            is not taken back without a user action.
        """
        self._retell_selection = True

    def _consume_retell(self):
        """A selection command runs: after `probe_taken_elsewhere`, a non-empty selection is told even when unchanged."""
        if not self._retell_selection:
            return
        self._retell_selection = False
        if self._selected_pins:
            # Nothing told yet since the takeover: `_draw` tells the selection.
            self._announced_selection = frozenset()

    def pin_numbers(self):
        """@brief The pin numbers of the draft, in row order.

        @return Stripped numbers as text.
        """
        return [str(row.get('pin', '')).strip() for row in self._draft]

    def selected_pin_numbers(self):
        """@brief The selected pins (natural order).

        @return Pin numbers; [] without a selection.
        """
        return sorted(self._selection_ids(), key=lambda pin: pin_sort_key({'pin': pin}))

    # ── Commands the pin/pad table (item 19) hands its edits to ──────────────

    def _table_row_of(self, number):
        """The logical row of the pin table that shows pin `number`, or None."""
        number = str(number).strip()
        for index, row in enumerate(self._draft):
            if str(row.get('pin', '')).strip() == number:
                return index
        return None

    def set_pin_name(self, number, name):
        """@brief Rename a pin through its cell of the pin table, the path a typed name takes.

        @param number Pin number.
        @param name New name.
        @return '' when the draft holds the name (also when it was already
            the pin's name); otherwise why it does not, in the interface
            language: no pin has that number, or the stack rule refused the
            rename (the pins of a stack share one name, KLC S4.3) -- the same
            text the status line shows.
        @note One writer: the cell edit runs `_name_changed`, so the undo
            step, the revoked type proof and the stack rule are the table's.
        @note CONTRACT CHANGED 2026-11-19 (review of W5b, table 6): it
            returned True whenever the pin existed, so a rename the stack
            rule refused gave the pin/pad table no feedback at all.
        """
        index = self._table_row_of(number)
        if index is None:
            return self._no_pin_text(number)
        self._table_refusal = ''
        self.table.item(index, COLUMN_NAME).setText(str(name))
        return self._table_refusal

    def set_pin_type(self, number, kind):
        """@brief Set the electrical type of ONE pin (and of the pins stacked with it) as a user choice.

        @param number Pin number.
        @param kind An `ELECTRICAL_TYPES` value.
        @return '' when the draft holds the type; otherwise why it does not,
            in the interface language (no pin has that number, a drag is in
            progress, or the stack rule refused the edit).
        @throws ValueError for a `kind` that is not an electrical type (a
            caller's error: the choices come from `electrical_type_choices`).
        @note One writer: `set_pin_attributes([number], ...)`, the command
            the pin grid's type combo ends in (one undo step, the confirmed
            type, the rail dropped for a non-power type, the type extended to
            the stack, KLC S4.3).
        @note CONTRACT CHANGED 2026-11-19 (review of W5b, table 1): it went
            through the combo of the pin grid, whose handler gives the type to
            every row of the grid's SELECTION when the edited row is part of
            it: a type chosen for pin 2 in the pin/pad table landed on every
            pin selected in the editor. The pin/pad table names ONE pin.
        """
        if kind not in ELECTRICAL_TYPES:
            raise ValueError(f'unknown electrical type: {kind!r}')
        if self._table_row_of(number) is None:
            return self._no_pin_text(number)
        self._table_refusal = ''
        if self.set_pin_attributes([str(number).strip()], electrical_type=kind):
            return ''
        if not self._table_refusal:
            # The only other refusal of `set_pin_attributes` for a known
            # type: a drag in progress (unreachable from a modal dialog).
            self._table_refusal = self.tx('Modifica non applicata: termina prima il trascinamento in corso '
                                          'nel simbolo.')
        # No cell was written: the grid still shows the draft.
        return self._table_refusal

    def _no_pin_text(self, number):
        """The refusal of a pin command for a number no pin of the draft has, in the interface language."""
        return self.tx('Nessun pin del simbolo ha il numero {number}.').format(number=str(number).strip())

    def electrical_type_choices(self):
        """@brief The electrical types of the pin table, as (translated label, type).

        @return One pair per `ELECTRICAL_TYPES` value, in the table's order.
        """
        return [(self.tx(_TYPE_LABELS[kind]), kind) for kind in ELECTRICAL_TYPES]

    def open_pin_dialog(self, number):
        """@brief Open the pin dialog («Posizione e orientamento del pin») of a pin.

        @param number Pin number.
        @return True when the pin is laid out and its dialog was opened.
        @note The pin becomes the selection first, the dialog's own subject:
            the dialog and its undo step are the toolbar button's.
        """
        number = str(number).strip()
        if self._symbol is None or not any(p.pin.number == number for p in self._symbol.pins):
            return False
        self._select_pins({number}, number)
        self._edit_selected_pin()
        return True

    # ── Step names of the undo history (item 20) ────────────────────────────

    def undo_step_name(self):
        """@brief Name of the step «Annulla» would undo, from the two snapshots around it.

        @return (Italian template, values) (`edit_history.symbol_step_name`),
            or None when there is nothing to undo.
        """
        from .edit_history import symbol_step_name
        index = self._history_index
        if index <= 0 or index >= len(self._history):
            return None
        before, after = self._history[index - 1], self._history[index]
        return (self._stack_step_name(before, after)
                or symbol_step_name(before, after, self._step_placements, self._step_body)
                or ('modifica simbolo', {}))

    #: Row keys a stack or a separation writes on the pins it does NOT stack:
    #: the first geometry edit of an automatic layout stores every pin's
    #: drawn place (`_free_rows`), which moves none of them.
    _STACK_STEP_LAYOUT_KEYS = frozenset({'symbol_position', 'symbol_offset', 'symbol_side', 'symbol_angle',
                                         'symbol_pin_length', 'symbol_body', 'symbol_graphics'})

    def _stack_step_name(self, before, after):
        """(template, values) «impila pin …» / «separa pin …» when the step only made or undid a pin stack, else None.

        Structural, like every step name (`edit_history`): the stacks are
        read from the two snapshots (`row_stack_groups`). The step is a stack
        when exactly new groups appeared, a separation when exactly groups
        vanished, and every OTHER pin is drawn where it was with no key
        changed but the layout keys the command stores for it; anything else
        is left to `edit_history.symbol_step_name`. Anchored wire points are
        refreshed at every commit (`symbol_graphics`), which follows the
        pins and is no edit of its own. D4 of 2026-11-20: a stack was named
        «modifica pin …», the generic name of a change of position, angle,
        length and hidden flag together.

        CONTRACT CHANGED (review of H1, 2026-11-20, finding 7): the name lists
        only the pins that entered or left a stack (one pin dragged out of a
        stack of three is «separa pin 1», not «1, 2, 3»); every member only
        when no pin changed its state (two stacks merged or split). A step
        that DROPS a layout key of a pin outside the stack is never a stack:
        the stack commands store the layout of every pin (`_free_rows`) and
        remove none of theirs, while «Ripristina disposizione» (restore the
        layout) removes them all and keeps its own name even when the points
        stay put.

        CONTRACT CHANGED (review of H2, 2026-11-20, finding 6): a MEMBER of the
        stack may lose a layout key (a pin with a length of its own takes the
        stack's), and the step is still named as a stack; the test of removed
        keys ran before the members were skipped and named it «modifica pin».
        """
        from .edit_history import numbers_text
        try:
            old_groups = {frozenset(group) for group in row_stack_groups(before)}
            new_groups = {frozenset(group) for group in row_stack_groups(after)}
        except (ValueError, TypeError, KeyError):
            return None
        made, undone = new_groups - old_groups, old_groups - new_groups
        # A stack grown by one more pin replaces its old group by a larger one.
        if made and all(any(old <= new for new in made) for old in undone):
            stacking, members = True, set().union(*made)
        elif undone and all(any(new <= old for old in undone) for new in made):
            stacking, members = False, set().union(*undone)
        else:
            return None
        old_places, new_places = self._step_placements(before), self._step_placements(after)
        if old_places is None or new_places is None or set(old_places) != set(new_places):
            return None
        if any(new_places[number] != place for number, place in old_places.items() if number not in members):
            return None
        old_rows = {str(row.get('pin', '')).strip(): row for row in before}
        new_rows = {str(row.get('pin', '')).strip(): row for row in after}
        for number, old in old_rows.items():
            new = new_rows.get(number)
            if new is None:
                return None
            if number in members:
                # A member may lose a layout key of its own (its pin length
                # goes when it joins the stack's points): that is the stack.
                continue
            if any(key in old and key not in new for key in self._STACK_STEP_LAYOUT_KEYS):
                # A layout key removed from a pin OUTSIDE the stack: a reset
                # of the layout, never a stack (review of H2, finding 6).
                return None
            changed = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
            if changed - self._STACK_STEP_LAYOUT_KEYS:
                return None
        # The pins that entered or left a stack; all members when none did
        # (two stacks merged into one, or one split in two).
        stacked_before = set().union(*old_groups) if old_groups else set()
        stacked_after = set().union(*new_groups) if new_groups else set()
        moved = {number for number in members if (number in stacked_before) != (number in stacked_after)}
        return (('impila pin {pins}' if stacking else 'separa pin {pins}'),
                {'pins': numbers_text(moved or members)})

    @staticmethod
    def _step_placements(rows):
        """{pin number: (x, y, angle)} of `rows` laid out, None when they do not lay out (the step names judge moves on it)."""
        try:
            pins, body = symbol_inputs(rows)
            if not pins:
                return None
            layout = layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
        except (ValueError, TypeError, KeyError):
            return None
        return {placed.pin.number: (round(placed.x, 4), round(placed.y, 4), placed.angle) for placed in layout.pins}

    @staticmethod
    def _step_body(rows):
        """(width, height) mm of the body `rows` lay out to, None when they do not lay out (`symbol_step_name`'s `body_of`).

        The first geometry edit of an automatic layout writes the body it
        drew into `symbol_body`: compared on the drawn size, that write is
        no body change (review 2026-11-21, C3-A1: placing the first drawn
        element was named «modifica simbolo»).
        """
        try:
            pins, body = symbol_inputs(rows)
            if not pins:
                return None
            layout = layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(rows))
        except (ValueError, TypeError, KeyError):
            return None
        return round(layout.width, 4), round(layout.height, 4)

    def redo_step_name(self):
        """@brief Name of the step «Ripeti» would redo.

        @return (Italian template, values), or None when there is nothing to redo.
        """
        from .edit_history import symbol_step_name
        index = self._history_index
        if index < 0 or index + 1 >= len(self._history):
            return None
        before, after = self._history[index], self._history[index + 1]
        return (self._stack_step_name(before, after)
                or symbol_step_name(before, after, self._step_placements, self._step_body)
                or ('modifica simbolo', {}))

    def can_undo(self):
        """@brief Whether «Annulla» has a step to undo.

        @return True when the history holds an earlier snapshot.
        """
        return self._history_index > 0

    def can_redo(self):
        """@brief Whether «Ripeti» has a step to redo.

        @return True when the history holds a later snapshot.
        """
        return 0 <= self._history_index < len(self._history) - 1
