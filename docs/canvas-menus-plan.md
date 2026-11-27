# Shared element menu, clipboard and transforms — plan (phase C)

User request, 2026-10-18: the right-click menu on a footprint drawing
(Duplica, Layer, Modifica testo / Spessore, Elimina) is poorer than the one on
a symbol element (title, Ruota ±90°, Specchia, Elimina, Copia, Duplica,
Proprietà elemento…, Modifica testo / style entries). Align them, and «devi
usare le librerie comuni» (you must use the shared libraries, the ones made
yesterday): the menu is built by ONE shared module, as gestures, camera,
grid and click tools already are.

## 1. What exists today

| | Symbol editor (`symbol_tab.py`) | Footprint preview (`main_window.py`) |
|---|---|---|
| Builder | `_graphic_context_menu(index, global_pos)` | `_footprint_drawing_context_menu(index)` |
| Title | disabled label (element label, or «N elementi selezionati») | none |
| Rotate ±90 | yes (not on a single wire) | **no** |
| Mirror | yes (not on a single wire) | **no** |
| Delete | «Elimina elemento» | «Elimina disegno» |
| Copy / paste | «Copia (Ctrl+C)», Ctrl+V; next paste one grid step further | **no** |
| Duplicate | «Duplica (Ctrl+D)» | «Duplica (Ctrl+D)» |
| Properties | «Proprietà elemento…» (X, Y, rotation, mirror, size) | **no** |
| Layer | n/a | submenu with colour swatches, checkable |
| Text | «Modifica testo…» | «Modifica testo…» |
| Style | width / fill / stroke type entries | «Spessore del tratto…» |
| Icons | `assets/rotate-ccw.svg`, `rotate-cw.svg`, `format-painter.svg`, `delete.svg` | none |

Data models differ and STAY different:
- Symbol element: `{x, y, rotation, mirror, primitives}`; shapes have their
  origin at the centre of their bounds, so rotate/mirror act about the shape;
  a text's origin is its bottom-left anchor; rotation of a text is taken
  modulo 180 (horizontal or vertical, `symbol_glyphs.placed_primitives`); a
  mirror of a text only moves its anchor, which is its origin: no visible
  effect (KiCad never mirrors text glyphs).
- Footprint drawing: `{kind, layer, width, points (absolute mm, Y down)[,
  text, size, anchor]}`; no rotation or mirror field.

## 2. Target behaviour (both tabs)

Menu order, built by the shared module from a list of entries:

1. Title (disabled): the element's label / drawing kind name, or the selection count.
2. Ruota di 90 gradi (antiorario) — icon rotate-ccw
3. Ruota di 90 gradi (orario) — icon rotate-cw
4. Specchia — icon format-painter
5. Elimina elemento / Elimina disegno — icon delete (labels stay per tab: existing translations)
6. Copia (Ctrl+C)
7. Duplica (Ctrl+D)
8. Tab-specific entries: footprint «Layer ▸» submenu (as today).
9. Proprietà elemento…
10. separator, then Modifica testo… (text) or the style entries (symbol) /
    «Spessore del tratto…» (footprint).

Footprint semantics, mirroring the symbol's:
- **Rotate a shape**: every point turns ±90° about the centre of the
  drawing's bounding box (line: all vertices; rectangle: both corners, still
  axis aligned; circle: centre and rim point; arc: start, mid, end). Screen
  sense: Y grows DOWN, so «antiorario» (counter-clockwise ON SCREEN) maps
  (x, y) → (cx + (y − cy), cy − (x − cx)).
- **Rotate a text**: the anchor stays; a new optional field `angle` ∈ {0, 90}
  (modulo 180, as the symbol's text) toggles; written as `(at x y 90)` on the
  `fp_text`; drawn rotated in the preview about the anchor (90 = reading
  bottom-to-top, KiCad's convention). Records without `angle` are angle 0 and
  are written byte-identical to today.
- **Mirror a shape**: left-right about the bounding-box centre X (arc order
  start/mid/end is kept: the mirrored three points define the mirrored arc).
- **Mirror a text**: no visible effect, exactly as in the symbol (decision
  C-M1 below).
- **Copy / paste**: Ctrl+C copies the selected drawing(s), Ctrl+V pastes them
  one drawing-grid step right and down, each further paste one step further
  (as the symbol); the pasted drawings become the selection. Duplicate =
  copy + paste keeping the clipboard (as the symbol).
- **Properties**: dialog with layer, stroke width; for a shape the position
  of its bounding-box centre X/Y and its size (rectangle width/height,
  circle radius); for a text the anchor X/Y, the text, its size and the
  angle (0/90). One undo step per accepted dialog; unchanged values change
  nothing.
- Every edit is one `_apply_footprint_drawings` commit (one undo step, one
  recovery checkpoint), refused geometry changes nothing.

## 3. Shared code (the "librerie comuni")

### 3.1 `kicadgen/gui/canvas_menus.py` (Qt-only, no model imports)

- `MenuEntry` (frozen dataclass): `key: str`, `label: str` (already
  translated by the caller), `icon: str | None` (asset file name under
  `kicadgen/gui/assets`), `enabled: bool = True`, `separator_before: bool =
  False`, `tooltip: str = ""`, `checkable: bool = False`, `checked: bool =
  False`, `children: tuple[MenuEntry, ...] = ()` (a submenu when non-empty),
  `icon_object: QIcon | None = None` (a ready icon, e.g. a layer swatch).
- `STANDARD_ENTRIES` helpers: `rotate_entries(tx)`, `mirror_entry(tx)`,
  `delete_entry(tx, label)`, `copy_entry(tx)`, `duplicate_entry(tx)`,
  `properties_entry(tx)` returning `MenuEntry` with the shared keys
  `rotate_ccw`, `rotate_cw`, `mirror`, `delete`, `copy`, `duplicate`,
  `properties` and the shared icons — so both tabs show the same words, icons
  and order.
- `build_element_menu(parent, title, entries) -> (QMenu, dict[QAction, str])`:
  disabled title + separator, tooltips visible, icons visible in menu, one
  action per entry (submenus recursively), map action → key.
- `exec_element_menu(menu, global_pos) -> str | None`: exec, return the
  chosen key (None when dismissed), `deleteLater` the menu in a `finally`.
- `ElementClipboard`: holds deep copies of records and a cumulative paste
  offset; `copy(records)`, `bool(clipboard)`, `paste_batch(step) -> list`
  (records translated by the accumulated offset, via a caller-supplied
  `translate(record, dx, dy) -> record` given at construction), `advance()`
  after a successful paste, `snapshot()/restore()` for Duplicate (which must
  keep the previous clipboard). No model knowledge.

### 3.2 `kicadgen/core/drawing_transform.py` (pure, no Qt)

- `bounds_centre(points) -> (cx, cy)`.
- `rotate_points_90(points, centre, counter_clockwise_on_screen: bool) ->
  list` (Y down convention documented; results rounded to 1e-4 mm).
- `mirror_points_x(points, centre_x) -> list`.

The symbol keeps its own `x/y/rotation/mirror` model; it uses the shared
menu, entries and clipboard; the footprint uses the shared menu, entries,
clipboard and transforms.

## 4. Decisions to confirm at commit (positive and negative test each)

- C-M1: «Specchia» on a TEXT is shown DISABLED in both tabs (it has never had
  a visible effect in the symbol; offering a no-op is misleading). Symbol
  behaviour change: the entry greys out for a single text; a multi-selection
  keeps it (it acts on the other elements).
- C-M2: footprint text angle limited to 0/90 like the symbol's text (KiCad's
  "keep upright" shows 180/270 as 0/90 anyway).
  Amended 2026-10-18 (user: «fixa tutto»): a saved angle that is any other
  multiple of 90 (180, 270, -90, a hand-edited file) is normalised modulo 180
  instead of dropping the whole text; 45, strings, bools and NaN still drop it.
- C-M5 (user, 2026-10-18): a right click on a member of the symbol selection
  keeps the whole selection (the «N elementi selezionati» menu is reachable
  from the canvas), as the pin menu does; on any other element that element
  becomes the selection.
- C-M3: footprint gets Ctrl+C / Ctrl+V with the symbol's paste offset rule.
- C-M4: the footprint menu gets a title line (kind name: «Linea»,
  «Rettangolo», «Cerchio», «Arco», «Testo» — existing translation keys of the
  palette when present).
- C-M6 (review 2026-10-27, D3): the footprint's Reference/Value texts had a
  context menu with «Posizione predefinita» (`_footprint_text_context_menu`);
  the symbol's property texts had none, so a moved property could not be put
  back from the canvas. Same menu in the symbol: `_SymbolView.contextMenuEvent`
  emits `property_context_requested(key, global_pos)` for a `('property',
  key)` item (text or anchor square); `SymbolTab._property_context_menu`
  builds it through `canvas_menus` (no title, as the footprint; the entry is
  greyed out while the property follows its default; the menu is released by
  `exec_element_menu`) and `SymbolTab.reset_property(key)` removes the key
  from `symbol_properties` in one history entry, the other property keeping
  its choice. Tests in `tests/test_review_1027_canvas.py`; negative: a right
  click on the empty canvas opens nothing.
- C-M7 (footprint editor items 8-9, 2026-11-19): a right click on a PACKAGE
  pad opens an element menu built by `canvas_menus` (it opened the pad dialog
  at once): «Proprietà elemento…», the two turns, «Duplica (Ctrl+D)»,
  «Copia (Ctrl+C)», «Elimina pad», then «Crea serie…» (one pad only) and
  «Rinumera pad…»; on a member of a multi-selection it acts on every selected
  pad, as the drawings' menu. The clipboard is the same `ElementClipboard`:
  its records are drawing dicts or copied pads (`_PadClip`), a paste takes
  both in one undo step and gives pasted pads new free numbers. Deliberate
  difference, which stays: the symbol editor has no counterpart, because its
  pins ARE the footprint pads (they are added, deleted and renumbered in the
  footprint, and the symbol follows: a renumbered pad carries its pin, a
  deleted one shows as an absent pin). Pin-header and castellated pads, and
  the lands of a part on a strip header, keep their own dialog: they are
  generated from parameters and every pad command says so. Tests:
  `tests/test_footprint_pad_commands.py`.
- C-M8 (item 6, 2026-11-19; written after the review of W5b, table 8): the
  live «Proprietà» panel is a collapsible group in both tabs (the shared
  `CollapsibleGroupBox` and `canvas_properties.PropertiesPanel`), but it
  STARTS OPEN in the symbol editor (`SymbolTab.properties_title`,
  `expanded=True`) and CLOSED in the footprint preview
  (`MainWindow.fp_properties_group`, `expanded=False`). Deliberate
  difference, which stays: the footprint column holds four groups that
  compete for the same 250 px column (Layer, Disegno, Proprietà, Controlli,
  plus IPC-7351), and the user decided on 2026-11-13 that they all start
  closed, «Controlli» opening by itself when it lists findings; the symbol
  column holds only the element palette above «Proprietà» (and «Campi»
  under it), and its properties were always visible before item 6 made them
  a group, so opening them closed would hide the selection's only live
  editor for no room gained. The STEP tab's body «Proprietà» starts open for
  the same reason. Tests: `tests/test_tab_chrome_uniform.py`.
- C-M9 (item 17 cross-probe, 2026-11-19; review of W5b, probes 8 and 10):
  the highlight of a cross-probe is drawn by THREE drawers, one per view,
  and their shapes differ on purpose: the symbol editor rings the pin's
  connection POINT (`SymbolTab._draw_probe_rings`, a circle of half the
  2.54 mm grid, so neighbouring rings never merge), the footprint preview
  outlines the pad's copper AREA (`MainWindow._draw_footprint_probe`, a
  rounded rectangle `PROBE_PAD_MARGIN_MM` outside the pad, turned with it),
  the STEP viewer boxes the terminal's VOLUME (`Preview3DVtk.
  _draw_probe_outlines`). A pin is a point, a pad an area, a terminal a
  solid: one shape cannot frame all three. What is shared, and must stay
  so, is the contract of the item: `CROSS_PROBE_COLOR`, a cosmetic 2.5 px
  pen, `PROBE_ITEM_ROLE` carrying the number, no mouse button and no hover
  (never a pick target), redrawn from the probe the window holds after each
  redraw, and never framed: the symbol's scene rect skips the role in
  `canvas_measure.bounds_without_measures` (a no-op drag no longer grows the
  scene by the rings, `tests/test_probe_fixes_1119.py`) and the footprint's
  `_preview_framing_rect` skips the probe items. NOTE FOR UNIFICATION, not
  done: the two Qt drawers repeat the item set-up (pen, z, role, no button,
  no hover); a shared `canvas_*` helper that styles a probe item from a
  path would remove the copy without merging the shapes. Decided by M10b
  (2026-11-19): a footprint outline belongs to the copper it frames, so it
  carries the «pads» `LAYER_ROLE` and hides with «Pad (rame)» (drawn hidden
  while that layer is off); unlike the measures, which are the user's
  annotations and stay on every layer. The symbol has no layer panel.
  Re-selecting the selected pin after a pad took the probe over (probe 4)
  is told again on the symbol side: a non-empty `SymbolTab.set_probe_pins`
  (another view's probe) arms `probe_taken_elsewhere`, consumed by the next
  selection command. The footprint side is the same design: the symbol
  taking the probe arms `MainWindow._fp_probe_yielded`, consumed by the next
  pad selection COMMAND (click, Ctrl+click, rubber band, check row,
  `_footprint_selection_by_user`), never by a restyle or a redraw, so a
  redraw cannot steal the probe back. Tests of probes 4 (symbol side), 6,
  7 and 8: `tests/test_probe_fixes_1119.py`; probes 1-5, 8 (footprint
  side), 9 and 10: `tests/test_probe_window_1119.py`.
  Review R2 of 2026-11-19 (L6): the role and the colour are owned by
  `kicadgen/gui/canvas_probe.py` (`PROBE_ITEM_ROLE`, `CROSS_PROBE_COLOR`,
  `is_probe_item`), re-exported by `footprint_view` for its older importers;
  `canvas_measure.bounds_without_measures` is THE framing rule of both
  canvases (a null rectangle means nothing to frame, never a fall-back to
  `itemsBoundingRect`); the window's `_preview_framing_rect` is to call it
  instead of its own loop (window side of the same finding). A pad renumbering (`SymbolTab.renumber_pins`) renames the
  selection AND what was last told, so it announces nothing and never takes
  the probe (L2). The STEP viewer answers a terminal the user hid in
  `hidden`, never in `found` (M1). Tests: `tests/test_review_r2_s11_1119.py`.

## 5. Method

1. Parity tests of the CURRENT symbol menu (entries, order, enabled state,
   icons, the action each key triggers, multi-selection variant) and of the
   current footprint menu, before touching code.
2. Shared modules with unit tests (`tests/test_canvas_menus.py`,
   `tests/test_drawing_transform.py`).
3. Adoption: symbol (agent S), footprint (agent F: core schema/writer,
   preview drawing of rotated text, menu, clipboard, properties).
4. New translations: every new visible string in all four languages of the
   SQLite catalogue (`data/`), as the other phases.
5. Read-only adversarial review, full suite in two halves, commit only with
   the user's OK.
