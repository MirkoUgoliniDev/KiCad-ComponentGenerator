"""@brief Grid-safe batch transforms; callers validate all pins before accepting a batch."""
from copy import deepcopy
from .symbol import PIN_GRID_MM, layout_symbol, symbol_inputs, symbol_pin_names_hidden


def _point(row):
    """The connection point of a free row as a hashable pair, mm rounded like the layout does."""
    x, y = row['symbol_position']
    return round(float(x), 4), round(float(y), 4)


def transform_selection(rows, numbers, primary, operation, values=()):
    """@brief Return an atomic grid-aligned transform of selected pins.

    @param rows Project pin rows in FREE form (every row carries
        `symbol_position` and `symbol_angle`); never modified (a deep copy is
        transformed).
    @param numbers Pin numbers (strings) of the selection.
    @param primary Pin number of the anchor pin; the first selected pin when
        it is not among the selection.
    @param operation One of "move", "rotate", "align_x", "align_y",
        "distribute_x", "distribute_y".
    @param values Operation values: (dx, dy) in mm for move, snapped to the
        grid; (degrees,) for rotate, a multiple of 90; unused otherwise.
    @return The transformed copy of `rows`, or the untouched copy when the
        selection is empty.
    @throws ValueError When the rotation is not a multiple of 90 degrees, a
        distribution has fewer than three items, or the operation is unknown.
    @throws SymbolError When the result does not lay out (`layout_symbol`),
        so a batch is never accepted half-valid.
    @note A pin stack (KLC S4.3: pins sharing one connection point) is ONE
        item of every operation: selecting one of its pins transforms them
        all, and a distribution counts and spaces the stack as a single
        item. Its pins therefore stay on one point with one angle, whatever
        the selection held; a part of a stack is never moved alone.
    """
    result = deepcopy(rows)
    picked = {_point(r) for r in result if str(r['pin']) in numbers}
    # Every pin standing on the point of a selected pin: the whole stack.
    chosen = [r for r in result if _point(r) in picked]
    if not chosen:
        return result
    anchor = next((r for r in chosen if str(r['pin']) == primary), chosen[0])
    ax, ay = anchor['symbol_position']
    if operation == 'move':
        dx, dy = [round(v / PIN_GRID_MM) * PIN_GRID_MM for v in values]
        for row in chosen:
            x, y = row['symbol_position']
            row['symbol_position'] = [round(x + dx, 4), round(y + dy, 4)]
    elif operation == 'rotate':
        degrees = values[0]
        if degrees % 90:
            raise ValueError('Rotation must be a multiple of 90 degrees')
        for row in chosen:
            x, y = row['symbol_position']
            dx, dy = x - ax, y - ay
            for _ in range((degrees // 90) % 4):
                dx, dy = -dy, dx
            row['symbol_position'] = [round(ax + dx, 4), round(ay + dy, 4)]
            row['symbol_angle'] = (row['symbol_angle'] + degrees) % 360
    elif operation in ('align_x', 'align_y'):
        axis = 0 if operation == 'align_x' else 1
        for row in chosen:
            row['symbol_position'][axis] = anchor['symbol_position'][axis]
    elif operation in ('distribute_x', 'distribute_y'):
        # The items distributed are the connection points, not the rows:
        # the pins of a stack share one and take the same new coordinate.
        items: dict = {}
        for row in chosen:
            items.setdefault(_point(row), []).append(row)
        if len(items) < 3:
            raise ValueError('At least three pins are required')
        axis = 0 if operation == 'distribute_x' else 1
        ordered = sorted(items.items(), key=lambda item: item[0][axis])
        start, end = ordered[0][0][axis], ordered[-1][0][axis]
        step = max(1, round((end - start) / PIN_GRID_MM / (len(ordered) - 1))) * PIN_GRID_MM
        for index, (_at, members) in enumerate(ordered):
            for row in members:
                row['symbol_position'][axis] = round(start + index * step, 4)
    else:
        raise ValueError('Unknown transform')
    pins, body = symbol_inputs(result)
    # The same layout the editor and the writer compute: hidden pin names
    # take no room in an automatic body, so a batch is judged on the body
    # the symbol really gets (`symbol_pin_names_hidden`).
    layout_symbol(pins, body, names_hidden=symbol_pin_names_hidden(result))
    return result
