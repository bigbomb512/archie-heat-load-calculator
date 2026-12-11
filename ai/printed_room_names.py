"""A house plan's room names, read from the drawing's text layer with a fixed list of house room words.

The AI page reading decides which names the naming steps look for, so they changed with the model: on Mosman's lower
ground floor the luna runs missed GYM, HOME THEATRE and WINE CELLAR, all printed in its text layer, and the shared
text-layer parser (room_inference._spatial_label_items, also used for shops) drops GYM, HOME THEATRE, COURTYARD, L'DRY
and PTRY (Gate 1, PR #68, 2026-12-01 and 2026-12-04). This reader is used on houses only.
"""

import re

# The room names a house plan prints, each with the spellings and abbreviations seen on plans. A text line is a room
# name only when the whole line is one of these (or two of them side by side, "STAIR HOME OFFICE"), with an optional
# room number; notes that mention a room ("CHILLED CELLAR STORAGE", "OUTDOOR DINING") and fittings ("SHOWER") aren't.
HOUSE_ROOM_NAMES = (
    ("Bedroom", "bedroom", "bed", "br", "bdrm"), ("Master Bedroom", "master bedroom", "master bed", "main bedroom", "main bed",
    "master"),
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
# Words printed in floor that isn't a room, read only so a line such as "STAIR HOME OFFICE" gives its room name.
NON_ROOM_WORDS = (("stair", "stair", "stairs", "stairwell"), ("lift", "lift", "lift shaft", "elevator"),
                  ("void", "void", "void above", "void over"), ("stair", "up", "dn", "down"),
                  ("duct", "duct", "riser", "shaft"))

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
    text = re.sub(r"\s+", " ", str(text)).strip(" .,:;")
    if text.endswith("/"):
        return []          # "GARAGE /" is the first line of a note, continued on the next (Turramurra first floor)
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


def house_room_labels(spatial_page, scale=1.0):
    """[(room name, (x, y))] printed on a house plan page, read from its text layer alone (spatial_ocr.json's
    standalone_text_items), in page-image pixels (text-layer units x scale): no AI reading decides which names exist,
    so the same page gives the same names whichever model read it. Text in the title block is left out."""
    from ai import room_inference
    items = (spatial_page or {}).get("standalone_text_items") or []
    if not items:
        return []
    in_title = room_inference.title_block_test(spatial_page, items)
    labels = []
    for text, bbox in room_inference._text_item_lines(items):
        if in_title({"bbox": bbox}):
            continue
        y = (bbox[1] + bbox[3]) / 2.0 * scale
        for kind, name, start, end in _read_line(text):
            if kind == "room":
                x = (bbox[0] + (bbox[2] - bbox[0]) * (start + end) / 2.0) * scale
                labels.append((name, (round(x, 2), round(y, 2))))
    return sorted(labels)
