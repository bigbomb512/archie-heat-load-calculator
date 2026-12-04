"""One pass over a vector plan page: the enclosed areas, each named by the room name printed inside it.

The walls are closed at doorways and the enclosed areas found (room_outline.enclosed_rooms), floor under a printed
name that no area holds is added (unenclosed_named_floor), and each area takes the name printed in it. An area with
two or more names is divided among them (split_open_plan). Nothing here asks the AI: what the pass can't settle is
returned as unnamed areas, ambiguous areas and unplaced names, for one leftover question.

Plan: docs/superpowers/plans/2026-11-30-one-pass-room-outlines.md (Task 1). On 29-30 Nov 2026 every outline failure
found came from drawing steps overwriting each other, not from reading the lines; this pass is deterministic, so the
same page gives the same rooms whichever model chose the wall styles.
"""

from collections import namedtuple
import re

from shapely.geometry import Point

from ai import room_outline

PageRoom = namedtuple("PageRoom", "name polygon source")            # source: "label", "split" or "open_floor"
# set_aside: [(reason, polygon)], unnamed areas that obviously aren't rooms ("stair", "lift", "void", "duct" or "small").
PageResult = namedtuple("PageResult", "rooms unnamed ambiguous unplaced set_aside", defaults=([],))

# The room names a house plan prints, each with the spellings and abbreviations seen on plans. A text line is a room
# name only when the whole line is one of these (or two of them side by side, "STAIR HOME OFFICE"), with an optional
# room number; notes that mention a room ("CHILLED CELLAR STORAGE", "OUTDOOR DINING") and fittings ("SHOWER") aren't.
HOUSE_ROOM_NAMES = (
    ("Bedroom", "bedroom", "bed", "br", "bdrm"), ("Master Bedroom", "master bedroom", "master", "main bedroom"),
    ("Guest Bedroom", "guest bedroom", "guest"), ("Nursery", "nursery"),
    ("Ensuite", "ensuite", "ens", "en suite"), ("Bathroom", "bathroom", "bath"), ("WC", "wc", "toilet", "w.c."),
    ("Powder Room", "powder room", "powder", "pdr"), ("Laundry", "laundry", "ldry", "l'dry", "lndry"),
    ("Kitchen", "kitchen", "kit"), ("Pantry", "pantry", "ptry", "pty", "butlers pantry", "butler's pantry"),
    ("Scullery", "scullery"), ("Dining", "dining", "dining room", "meals"), ("Living", "living", "living room"),
    ("Lounge", "lounge", "lounge room"), ("Family", "family", "family room"), ("Rumpus", "rumpus", "rumpus room"),
    ("Games Room", "games room", "games"), ("Media", "media", "media room"), ("Home Theatre", "home theatre",
    "theatre", "home theater", "cinema"), ("Study", "study"), ("Study Nook", "study nook"), ("Office", "office"),
    ("Home Office", "home office"), ("Library", "library"), ("Sitting", "sitting", "sitting room"),
    ("Retreat", "retreat"), ("Gym", "gym"), ("Cellar", "cellar"), ("Wine Cellar", "wine cellar"),
    ("Storage", "storage", "store", "store room"), ("Linen", "linen"), ("WIR", "wir", "walk in robe", "walk-in robe"),
    ("Robe", "robe"), ("Entry", "entry", "entrance"), ("Foyer", "foyer"), ("Hall", "hall", "hallway"),
    ("Corridor", "corridor"), ("Gallery", "gallery"), ("Mud Room", "mud room", "mudroom"), ("Garage", "garage"),
    ("Workshop", "workshop"), ("Sunroom", "sunroom", "sun room"), ("Playroom", "playroom", "play room"),
    ("Alfresco", "alfresco"), ("Balcony", "balcony"), ("Terrace", "terrace"), ("Courtyard", "courtyard"),
    ("Patio", "patio"), ("Porch", "porch"), ("Verandah", "verandah", "veranda"), ("Deck", "deck"),
)
# Words printed in floor that isn't a room: an unnamed area holding one is set aside, not asked about.
NON_ROOM_WORDS = (("stair", "stair", "stairs", "stairwell"), ("lift", "lift", "lift shaft", "elevator"),
                  ("void", "void", "void above", "void over"), ("stair", "up", "dn", "down"),
                  ("duct", "duct", "riser", "shaft"))
NON_ROOM_MAX_M2 = 2.0   # an unnamed area smaller than this is a cupboard, duct or wall gap

_PHRASES = {}
for _display, *_spellings in HOUSE_ROOM_NAMES:
    for _spelling in _spellings:
        _PHRASES[re.sub(r"[^a-z0-9]", "", _spelling)] = ("room", _display, tuple(_spelling.replace("-", " ").split()))
for _word, *_spellings in NON_ROOM_WORDS:
    for _spelling in _spellings:
        _PHRASES[re.sub(r"[^a-z0-9]", "", _spelling)] = ("marker", _word, tuple(_spelling.split()))
_WORD_PHRASES = sorted({(kind, display, words) for kind, display, words in _PHRASES.values()},
                       key=lambda row: -len(row[2]))


def _compact(text):
    return re.sub(r"[^a-z0-9]", "", str(text).casefold())


def _read_line(text):
    """[(kind, name, start, end)] for one text line, start/end its character share (0-1); [] unless the whole line is
    room names and non-room words. Glyph runs ("BE D R OOM 2", "L I F T") are read as one word."""
    text = re.sub(r"\s+", " ", str(text)).strip(" .,:;/")
    number = ""
    match = re.fullmatch(r"(.*?)\s*\b(\d{1,2})", text)
    if match and match.group(1):
        text, number = match.group(1).strip(), match.group(2)
        number = "" if number.startswith("0") else number
    whole = _PHRASES.get(_compact(text))
    if whole:
        kind, name, _words = whole
        return [(kind, f"{name} {number}" if number and kind == "room" else name, 0.0, 1.0)]
    if number:
        return []
    words = [_compact(word) for word in text.split()]
    found, index = [], 0
    while index < len(words):
        hit = next(((kind, name, len(spelled)) for kind, name, spelled in _WORD_PHRASES
                    if tuple(words[index:index + len(spelled)]) == tuple(_compact(word) for word in spelled)), None)
        if hit is None:
            return []
        found.append((hit[0], hit[1], index, index + hit[2]))
        index += hit[2]
    if len(found) < 2:
        return []
    lengths = [len(word) + 1 for word in text.split()]
    total = float(sum(lengths))
    share = lambda count: sum(lengths[:count]) / total
    return [(kind, name, share(start), share(end)) for kind, name, start, end in found]


def printed_labels(spatial_page, scale=1.0):
    """([(room name, (x, y))], [(non-room word, (x, y))]) printed on a plan page, read from its text layer alone
    (spatial_ocr.json's standalone_text_items), in page-image pixels: no AI reading decides which names exist, so the
    same page gives the same names whichever model read it. Text in the title block is left out."""
    from ai import room_inference
    items = (spatial_page or {}).get("standalone_text_items") or []
    if not items:
        return [], []
    in_title = room_inference.title_block_test(spatial_page, items)
    labels, markers = [], []
    for text, bbox in room_inference._text_item_lines(items):
        if in_title({"bbox": bbox}):
            continue
        y = (bbox[1] + bbox[3]) / 2.0 * scale
        for kind, name, start, end in _read_line(text):
            x = (bbox[0] + (bbox[2] - bbox[0]) * (start + end) / 2.0) * scale
            (labels if kind == "room" else markers).append((name, (round(x, 2), round(y, 2))))
    return sorted(labels), sorted(markers)


def _set_aside_reason(area, markers, mm_per_px):
    """Why an unnamed area obviously isn't a room, or None."""
    word = next((word for word, point in markers if area.contains(Point(point))), None)
    if word:
        return word
    return "small" if room_outline.area_m2(area, mm_per_px) < NON_ROOM_MAX_M2 else None


def _spot(polygon):
    point = polygon.representative_point() if polygon.is_empty else polygon.centroid
    return (round(point.y, 1), round(point.x, 1))


def _owners(areas, labels, mm_per_px):
    """{area index: [(name, point)]} and the names no area holds: a name belongs to the smallest area containing it,
    else to the nearest within OPEN_PLAN_LABEL_REACH_MM."""
    reach = room_outline.OPEN_PLAN_LABEL_REACH_MM / mm_per_px
    owned, unplaced = {}, []
    for name, point in sorted(labels, key=lambda row: (str(row[0]), tuple(row[1]))):
        spot = Point(point)
        inside = [index for index, area in enumerate(areas) if area.contains(spot)]
        if inside:
            owner = min(inside, key=lambda index: areas[index].area)
        else:
            near = sorted((area.distance(spot), index) for index, area in enumerate(areas))
            owner = near[0][1] if near and near[0][0] <= reach else None
        if owner is None:
            unplaced.append(name)
        else:
            owned.setdefault(owner, []).append((name, tuple(point)))
    return owned, unplaced


def _numbered(rooms):
    """A name printed in two or more areas is numbered " (1)", " (2)" top to bottom, then left to right, as
    _number_repeated_house_bedrooms numbers the bedrooms of a plan that prints no numbers."""
    groups = {}
    for room in rooms:
        groups.setdefault(room.name.casefold(), []).append(room)
    result = []
    for group in groups.values():
        if len(group) == 1:
            result.extend(group)
            continue
        for number, room in enumerate(sorted(group, key=lambda row: _spot(row.polygon)), start=1):
            result.append(room._replace(name=f"{room.name} ({number})"))
    return result


def page_walls(objects, wall_style_ids, viewport, mm_per_px):
    """(walls, segments) for trace_page: the chosen wall pens plus walls found by their shape (two parallel faces a
    wall's thickness apart), always. _p0_walls_areas adds the paired walls only when the pens enclose fewer areas than
    the plan has names; on the Turramurra ground floor they enclose 15 areas for 15 names, but the main rooms (Media,
    Entry, Study, Living, Dining, Sitting) sat 3-7 m from any of them; with paired walls 12 of 15 names are placed
    (Gate 1, 2026-12-01). segments are the drawn straight lines an open-plan cut may follow, as _split_open_plan_areas
    gathers them."""
    from shapely.ops import unary_union
    pens = room_outline.wall_geometry(objects, wall_style_ids or [], viewport, mm_per_px=mm_per_px)
    paired = room_outline.paired_wall_geometry(objects, viewport, mm_per_px)
    parts = [geometry for geometry in (pens, paired) if geometry is not None and not geometry.is_empty]
    walls = unary_union(parts) if parts else None
    segments = room_outline._straight_segments(objects, mm_per_px, room_outline.PAIRED_WALL_MIN_RUN_MM,
                                               room_outline.hatch_styles(objects))
    if walls is not None:
        segments += [tuple(line.coords) for line in room_outline.wall_face_segments(walls, mm_per_px)]
    return walls, segments


def trace_page(walls, viewport, mm_per_px, labels, segments, markers=()):
    """The page's rooms from its walls and printed room names.

    walls: the wall geometry in page-image pixels (room_outline.wall_geometry, plus paired walls); viewport: the plan's
    (x0, y0, x1, y1) in the same pixels; labels: [(room name, (x, y))] as _p0_label_points gives them; segments: the
    drawn lines an open-plan cut may follow (room_outline.split_open_plan); markers: [(non-room word, (x, y))] as
    printed_labels gives them. Returns a PageResult; the same input
    always gives the same result, in the same order."""
    labels = [(str(name), tuple(point)) for name, point in labels or [] if str(name).strip()]
    if walls is None or walls.is_empty:
        return PageResult([], [], [], sorted(name for name, _point in labels))
    areas = room_outline.enclosed_rooms(walls, viewport, mm_per_px)
    found = len(areas)
    areas += room_outline.unenclosed_named_floor(walls, areas, labels, viewport, mm_per_px)
    owned, unplaced = _owners(areas, labels, mm_per_px)
    rooms, unnamed, ambiguous = [], [], []
    for index, area in enumerate(areas):
        names = room_outline.labels_in_area(area, owned.get(index, []), mm_per_px)
        if not names:
            unnamed.append(area)
        elif len(names) == 1:
            rooms.append(PageRoom(names[0][0], area, "label" if index < found else "open_floor"))
        else:
            pieces = room_outline.split_open_plan(area, sorted(names), segments, mm_per_px)
            named = {name for name, _piece in pieces if name}
            if len(pieces) < 2 or named != {name for name, _point in names}:
                # Names too close to cut between, or a name the cuts left without floor: the area isn't guessed.
                ambiguous.append((sorted(name for name, _point in names), area))
                continue
            for name, piece in pieces:
                (rooms.append(PageRoom(name, piece, "split")) if name else unnamed.append(piece))
    rooms = sorted(_numbered(rooms), key=lambda room: (room.name, _spot(room.polygon)))
    set_aside, asked = [], []
    for area in unnamed:
        reason = _set_aside_reason(area, markers or [], mm_per_px)
        (set_aside.append((reason, area)) if reason else asked.append(area))
    return PageResult(rooms, sorted(asked, key=_spot), sorted(ambiguous, key=lambda row: _spot(row[1])), sorted(unplaced),
                      sorted(set_aside, key=lambda row: _spot(row[1])))
