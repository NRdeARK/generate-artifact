"""Lays out the clickable map on the current page: boxes on a grid, right-angle arrows between them. No text, no I/O."""

BOX_W, BOX_H, GAP_X, GAP_Y, MARGIN = 176, 60, 134, 64, 8
PORT = 16  # how far from the middle of a side an arrow that turns up or down leaves or arrives


def box(cell):
    col, row = cell
    return MARGIN + col * (BOX_W + GAP_X), MARGIN + row * (BOX_H + GAP_Y)


def size(cells):
    right, bottom = max(box(c)[0] for c in cells), max(box(c)[1] for c in cells)
    return right + BOX_W + MARGIN, bottom + BOX_H + MARGIN


def route(start, end, taken, turns, nth=0):
    """Points of the arrow from cell to cell, or None when every way runs through another box.
    `taken` is the set of used cells; `turns` collects vertical runs so two of them never lie on top of each other;
    `nth` separates several arrows between the same two boxes."""
    (c1, r1), (c2, r2) = start, end
    (x1, y1), (x2, y2) = box(start), box(end)
    shift = (0, PORT, -PORT)[nth % 3]
    if c1 == c2:
        step = 1 if r2 > r1 else -1
        if any((c1, r) in taken for r in range(r1 + step, r2, step)):
            return None
        x = x1 + BOX_W / 2 + shift
        return [(x, y1 + (BOX_H if step > 0 else 0)), (x, y2 + (0 if step > 0 else BOX_H))]
    step = 1 if c2 > c1 else -1
    between = range(c1 + step, c2, step)
    left, right = x1 + (BOX_W if step > 0 else 0), x2 + (0 if step > 0 else BOX_W)
    middle1, middle2 = y1 + BOX_H / 2, y2 + BOX_H / 2
    if r1 == r2:
        return None if any((c, r1) in taken for c in between) else [(left, middle1 + shift), (right, middle1 + shift)]
    down = 1 if r2 > r1 else -1
    out, into = middle1 + down * PORT, middle2 - down * PORT
    if not any((c, r2) in taken for c in between):
        lane = left + step * GAP_X / 2
    elif not any((c, r1) in taken for c in between):
        lane = right - step * GAP_X / 2
    else:
        return None
    low, high = min(out, into), max(out, into)
    for offset in (0, 18, -18, 36, -36):
        x = lane + offset
        if not any(abs(x - other) < 14 and low < bottom and top < high for other, top, bottom in turns):
            break
    turns.append((x, low, high))
    return [(left, out), (x, out), (x, into), (right, into)]


def label_spot(points):
    """The middle of the longest straight run: where the arrow's label covers the least."""
    a, b = max(zip(points, points[1:]), key=lambda ab: abs(ab[0][0] - ab[1][0]) + abs(ab[0][1] - ab[1][1]))
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def layout(cells, links):
    """cells = {part id: (col, row)}, links = [(link id, from, to)].
    Returns ({link id: points}, [ids of links that cannot be drawn])."""
    taken, turns, pairs, routes, blocked = set(cells.values()), [], {}, {}, []
    for ident, start, end in links:
        pair = frozenset((start, end))
        points = route(cells[start], cells[end], taken, turns, pairs.get(pair, 0))
        pairs[pair] = pairs.get(pair, 0) + 1
        if points:
            routes[ident] = points
        else:
            blocked.append(ident)
    return routes, blocked
