"""The room-by-room comparison sheet: one CSV row per cooled room with Archie's inputs and own-peak figures, and blank
columns for an engineer's own figures, so the two calculations can be set side by side (inputs first, then loads).

Built from the job report's details (contractor_report.engineer_room_details): no new load estimates.
"""
import csv
import io

from backend.contractor_report import GROUPS, GROUP_OF

FILENAME = "room_comparison.csv"
INPUT_COLUMNS = ["Level", "Room", "Area m²", "Ceiling height mm", "People", "Lighting W/m²", "Equipment W",
                 "External wall m²", "Roof exposed", "Glass by facing m²"]
LOAD_COLUMNS = ["Peak", "Archie total kW", "Sensible kW", "Latent kW", "W/m²"] + [f"{label} kW" for _key, label, _m, _c in GROUPS]
ENGINEER_COLUMNS = ["Engineer area m²", "Area difference %", "Engineer total kW", "Load difference %", "Engineer notes"]
COLUMNS = INPUT_COLUMNS + LOAD_COLUMNS + ENGINEER_COLUMNS


def _letter(index):
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _text(value):
    """Text that a spreadsheet would read as a formula is kept as text."""
    value = "" if value is None else str(value)
    return "'" + value if value[:1] in {"=", "+", "-", "@", "\t", "\r"} else value


def _number(value, digits):
    try:
        return "" if value is None or isinstance(value, bool) else f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return ""


def _difference(line, archie, engineer):
    a, e = _letter(COLUMNS.index(archie)), _letter(COLUMNS.index(engineer))
    return f'=IF({e}{line}="","",ROUND(({a}{line}-{e}{line})/{e}{line}*100,1))'


def _groups_at_peak(room):
    hour = (room.get("peak") or {}).get("hour")
    row = next((item for item in room.get("hours") or [] if item.get("hour") == hour), {})
    totals = {}
    for name, value in (row.get("components") or {}).items():
        group = GROUP_OF.get(name)
        if group and isinstance(value, dict) and value.get("total_kw") is not None:
            totals[group] = totals.get(group, 0.0) + float(value["total_kw"])
    return [_number(totals.get(key), 2) for key, _label, _m, _c in GROUPS]


def sheet(details):
    out = io.StringIO()
    write = csv.writer(out, lineterminator="\n").writerow
    write(["Room-by-room comparison", _text(details.get("name") or "")])
    write(["Building peak", f"{_number(details.get('total_kw'), 2)} kW",
           f"{details.get('peak_month') or ''} {details.get('peak_hour')}:00" if details.get("peak_hour") not in (None, "") else ""])
    write(["Room figures are each room's own worst hour; they don't add up to the building peak."])
    write(["Fill in the engineer columns. Compare the inputs (area, glass, walls) before reading a load difference as an error."])
    write([])
    write(COLUMNS)
    rooms = sorted(details.get("engineer_rooms") or [], key=lambda room: (str(room.get("level") or ""), str(room.get("name") or "")))
    for line, room in enumerate(rooms, start=7):
        peak = room.get("peak") or {}
        area, total = room.get("area_m2"), peak.get("design_total_kw")
        facings = sorted((room.get("glass_by_facing_m2") or {}).items(), key=lambda item: (item[0] == "not recorded", item[0]))
        glass = "; ".join(f"{'facing not recorded' if facing == 'not recorded' else facing} {_number(value, 1)}"
                          for facing, value in facings)
        density = _number(float(total) * 1000 / float(area), 0) if area and total is not None else ""
        hour = peak.get("hour")
        write([_text(room.get("level")), _text(room.get("name")), _number(area, 1), _number(room.get("height_mm"), 0),
               _number(room.get("people"), 0), _number(room.get("lighting_w_m2"), 1), _number(room.get("equipment_w"), 0),
               _number(room.get("external_wall_m2"), 1), "Yes" if room.get("roof_exposed") else "No", _text(glass),
               f"{_text(room.get('month') or '')} {int(hour):02d}:00" if isinstance(hour, (int, float)) else "",
               _number(total, 2), _number(peak.get("sensible_kw"), 2), _number(peak.get("latent_kw"), 2), density,
               *_groups_at_peak(room),
               "", _difference(line, "Area m²", "Engineer area m²"), "", _difference(line, "Archie total kW", "Engineer total kW"), ""])
    write([])
    write(["Not cooled in Archie", _text("; ".join(details.get("not_cooled") or [])) or "none"])
    return out.getvalue()


def write(path, details):
    """Saved with a byte-order mark so Excel reads m² and °C correctly."""
    path.write_text(sheet(details), encoding="utf-8-sig")
    return path
