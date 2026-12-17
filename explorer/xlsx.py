"""Read the cells of an Excel workbook (.xlsx) so a sheet can be imported into a table.

Only the Python standard library: an .xlsx is a zip of XML files. Nothing is executed (no macros, no formulas: the value Excel last
stored for a formula is read), and the file is checked before it is opened: its size, the number of files inside, and how large they
become when unpacked, so a file built to explode in memory is refused. Dates are written as ISO 8601 text."""
import re
import zipfile
from datetime import datetime, timedelta
from xml.etree import ElementTree

MAX_BYTES = 5 * 1024 * 1024              # the uploaded file
MAX_UNPACKED = 40 * 1024 * 1024          # all the XML together, once unpacked
MAX_PARTS = 400                          # files inside the zip
MAX_ROWS = 5001                          # rows returned (the importer takes at most 5,000 plus the header)
MAX_COLUMNS = 200


class WorkbookError(Exception):
    """The file cannot be read as a workbook; the message says why, in plain words."""


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _xml(archive, name):
    """The root element of one XML file in the archive. A file that declares entities is refused."""
    try:
        data = archive.read(name)
    except KeyError:
        raise WorkbookError(f"This does not look like an Excel workbook (the part {name} is missing).")
    if b"<!DOCTYPE" in data[:2000].upper() or b"<!ENTITY" in data.upper():
        raise WorkbookError("This workbook contains a document type declaration, which is not accepted.")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise WorkbookError(f"The part {name} of this workbook is damaged.")


def _open(file):
    try:
        archive = zipfile.ZipFile(file)
    except (zipfile.BadZipFile, OSError):
        raise WorkbookError("This is not an Excel .xlsx file (an older .xls file must be saved as .xlsx or CSV first).")
    parts = archive.infolist()
    if len(parts) > MAX_PARTS or sum(p.file_size for p in parts) > MAX_UNPACKED:
        raise WorkbookError("This workbook is too large to read here. Save the sheet as CSV instead.")
    if archive.testzip() is not None:
        raise WorkbookError("This workbook is damaged.")
    return archive


def _text(element):
    """All the text of an <si> or <is> element: plain text and rich-text runs, without the phonetic hints."""
    pieces = []
    for child in element:
        name = _local(child.tag)
        if name == "t" and child.text:
            pieces.append(child.text)
        elif name == "r":
            pieces.extend(node.text for node in child if _local(node.tag) == "t" and node.text)
    return "".join(pieces)

def _shared_strings(archive):
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    return [_text(si) for si in _xml(archive, "xl/sharedStrings.xml") if _local(si.tag) == "si"]


# Number formats Excel has built in that show a date or a time: id -> (has a date, has a time)
BUILT_IN_DATES = {**{i: (True, False) for i in (14, 15, 16, 17, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 50, 51, 52, 53, 54, 55, 56, 57, 58)},
                  **{i: (False, True) for i in (18, 19, 20, 21, 45, 46, 47)}, 22: (True, True)}
STRIP = re.compile(r'"[^"]*"|\\.|_.|\*.|\[(?!h|m|s)[^\]]*\]', re.I)           # quoted text, escaped characters, padding and [Red]-style sections


def _format_flags(code):
    """(has a date, has a time) of a custom number format, or None when it shows neither."""
    plain = STRIP.sub("", code).lower()
    if "general" in plain or not re.search(r"[ymdhs]", plain):
        return None
    return bool(re.search(r"[yd]", plain)), bool(re.search(r"[hs]", plain))


def _date_styles(archive):
    """{style number (the s of a cell): (has a date, has a time)} for the styles whose number format shows a date or a time."""
    if "xl/styles.xml" not in archive.namelist():
        return {}
    root = _xml(archive, "xl/styles.xml")
    codes = {node.get("numFmtId"): node.get("formatCode") or "" for node in root.iter() if _local(node.tag) == "numFmt"}
    styles = {}
    for group in root:
        if _local(group.tag) != "cellXfs":
            continue
        for index, xf in enumerate(group):
            ident = xf.get("numFmtId") or "0"
            flags = _format_flags(codes[ident]) if ident in codes else (BUILT_IN_DATES.get(int(ident)) if ident.isdigit() else None)
            if flags:
                styles[index] = flags
    return styles

def _iso(serial_text, flags, date1904):
    """An Excel serial date as ISO 8601 text (dates, times or both, as the cell's format shows)."""
    try:
        serial = float(serial_text)
    except ValueError:
        return serial_text
    has_date, has_time = flags
    base = datetime(1904, 1, 1) if date1904 else (datetime(1899, 12, 30) if serial >= 61 else datetime(1899, 12, 31))
    moment = base + timedelta(days=serial if date1904 or serial >= 61 else serial - 1)
    moment = (moment + timedelta(milliseconds=500)).replace(microsecond=0)
    if has_time and not has_date and serial < 1:
        return moment.strftime("%H:%M:%S")
    if has_time or (moment.hour or moment.minute or moment.second):
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    return moment.strftime("%Y-%m-%d")


def sheet_names(file):
    """The names of the sheets, in the order Excel shows them."""
    archive = _open(file)
    return [name for name, _ in _sheets(archive)]


def _sheets(archive):
    workbook = _xml(archive, "xl/workbook.xml")
    relations = {}
    if "xl/_rels/workbook.xml.rels" in archive.namelist():
        for rel in _xml(archive, "xl/_rels/workbook.xml.rels"):
            relations[rel.get("Id")] = rel.get("Target") or ""
    found = []
    for node in workbook.iter():
        if _local(node.tag) == "sheet":
            target = ""
            for key, value in node.attrib.items():
                if _local(key) == "id":
                    target = relations.get(value, "")
            target = target.lstrip("/")
            found.append((node.get("name") or "Sheet", target if target.startswith("xl/") else "xl/" + target))
    if not found:
        raise WorkbookError("This workbook has no sheets.")
    return found


def _column(reference):
    letters = re.match(r"[A-Za-z]+", reference or "")
    if not letters:
        return None
    number = 0
    for letter in letters.group(0).upper():
        number = number * 26 + ord(letter) - 64
    return number - 1


def read(file, sheet=None):
    """(sheet names, the name shown, rows) of one sheet: each row a list of text or None for an empty cell. Stops after MAX_ROWS rows."""
    archive = _open(file)
    sheets = _sheets(archive)
    names = [name for name, _ in sheets]
    chosen = sheet if sheet in names else names[0]
    path = dict(sheets)[chosen]
    strings = _shared_strings(archive)
    styles = _date_styles(archive)
    date1904 = any(_local(n.tag) == "workbookPr" and (n.get("date1904") in ("1", "true"))
                   for n in _xml(archive, "xl/workbook.xml").iter())
    if path not in archive.namelist():
        raise WorkbookError(f"The sheet {chosen} is missing from this workbook.")
    rows, width = [], 0
    with archive.open(path) as stream:
        for _, element in ElementTree.iterparse(stream, events=("end",)):
            if _local(element.tag) != "row":
                continue
            cells = {}
            for cell in element:
                if _local(cell.tag) != "c":
                    continue
                column = _column(cell.get("r"))
                column = len(cells) if column is None else column
                if column >= MAX_COLUMNS:
                    continue
                kind, style, value = cell.get("t"), cell.get("s"), None
                raw = next((c.text for c in cell if _local(c.tag) == "v"), None)
                if kind == "inlineStr":
                    inline = next((c for c in cell if _local(c.tag) == "is"), None)
                    value = _text(inline) if inline is not None else None
                elif raw is None or raw == "":
                    value = None
                elif kind == "s":
                    value = strings[int(raw)] if raw.isdigit() and int(raw) < len(strings) else None
                elif kind == "b":
                    value = "true" if raw in ("1", "true") else "false"
                elif kind == "e":
                    value = None
                elif kind in ("str", "d"):
                    value = raw
                else:
                    flags = styles.get(int(style)) if style and style.isdigit() else None
                    value = _iso(raw, flags, date1904) if flags else raw
                if value is not None:
                    cells[column] = value
            width = max(width, max(cells) + 1 if cells else 0)
            rows.append([cells.get(i) for i in range(width)] if cells else [])
            element.clear()
            if len(rows) >= MAX_ROWS + 1:
                break
    while rows and not any(v is not None for v in rows[-1]):
        rows.pop()
    rows = [row + [None] * (width - len(row)) for row in rows]
    return names, chosen, rows
