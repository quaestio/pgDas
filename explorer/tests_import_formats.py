"""Importing rows from Excel (.xlsx) and JSON files, next to CSV."""
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse

from . import xlsx
from .tests_admin import DB
from .tests_table_script import ScriptFixture

BASE_DIR = Path(__file__).resolve().parent.parent
MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def workbook(sheets, strings=(), styles="", date1904=False, extra=None):
    """An .xlsx file in memory. `sheets` is {name: sheet XML body (the rows)}; styles is the inside of <styleSheet>."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        names = list(sheets)
        z.writestr("xl/workbook.xml", f'<workbook {MAIN} {REL}>' + ("<workbookPr date1904=\"1\"/>" if date1904 else "") + "<sheets>" +
                   "".join(f'<sheet name="{n}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
                   "".join(f'<Relationship Id="rId{i + 1}" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(names))) + "</Relationships>")
        for i, name in enumerate(names):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", f'<worksheet {MAIN}><sheetData>{sheets[name]}</sheetData></worksheet>')
        if strings:
            z.writestr("xl/sharedStrings.xml", f'<sst {MAIN}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        if styles:
            z.writestr("xl/styles.xml", f'<styleSheet {MAIN}>{styles}</styleSheet>')
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return out.getvalue()


STYLES = ('<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd\\ hh:mm"/></numFmts>'
          '<cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="20"/></cellXfs>')


class WorkbookReadingTests(SimpleTestCase):
    def read(self, data, sheet=None):
        return xlsx.read(io.BytesIO(data), sheet)

    def test_text_numbers_booleans_dates_and_gaps_are_read(self):
        rows = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="D1" t="s"><v>2</v></c></row>'
                '<row r="2"><c r="A2"><v>12.5</v></c><c r="B2" s="1"><v>45000</v></c><c r="C2" t="b"><v>1</v></c><c r="D2" s="2"><v>45000.75</v></c></row>'
                '<row r="3"><c r="A3" t="inlineStr"><is><t>typed</t></is></c><c r="B3" t="e"><v>#N/A</v></c><c r="D3" s="3"><v>0.5</v></c></row>')
        names, shown, data = self.read(workbook({"People": rows}, strings=["name", "born", "seen"], styles=STYLES))
        self.assertEqual((names, shown), (["People"], "People"))
        self.assertEqual(data[0], ["name", "born", None, "seen"])
        self.assertEqual(data[1], ["12.5", "2023-03-15", "true", "2023-03-15 18:00:00"])
        self.assertEqual(data[2], ["typed", None, None, "12:00:00"])                       # an error cell is NULL; a time of day stays a time

    def test_the_other_sheet_can_be_chosen_and_an_unknown_name_gives_the_first(self):
        data = workbook({"One": '<row r="1"><c r="A1" t="str"><v>a</v></c></row>', "Two": '<row r="1"><c r="A1" t="str"><v>b</v></c></row>'})
        self.assertEqual(self.read(data, "Two")[1:], ("Two", [["b"]]))
        self.assertEqual(self.read(data, "Nope")[1], "One")

    def test_rich_text_is_joined_and_phonetic_hints_are_left_out(self):
        sst = '<sst %s><si><r><t>Hel</t></r><r><t>lo</t></r><rPh><t>ignored</t></rPh></si></sst>' % MAIN
        data = workbook({"S": '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'}, extra={"xl/sharedStrings.xml": sst})
        self.assertEqual(self.read(data)[2], [["Hello"]])

    def test_the_1904_date_system_is_understood(self):
        data = workbook({"S": '<row r="1"><c r="A1" s="1"><v>1</v></c></row>'}, styles=STYLES, date1904=True)
        self.assertEqual(self.read(data)[2], [["1904-01-02"]])

    def test_empty_trailing_rows_are_dropped_and_rows_are_padded(self):
        data = workbook({"S": '<row r="1"><c r="A1" t="str"><v>a</v></c><c r="C1" t="str"><v>c</v></c></row><row r="2"><c r="A2" t="str"><v>x</v></c></row><row r="3"/>'})
        self.assertEqual(self.read(data)[2], [["a", None, "c"], ["x", None, None]])

    def test_only_the_first_rows_are_read_of_a_long_sheet(self):
        body = "".join(f'<row r="{n}"><c r="A{n}"><v>{n}</v></c></row>' for n in range(1, xlsx.MAX_ROWS + 50))
        rows = self.read(workbook({"S": body}))[2]
        self.assertEqual(len(rows), xlsx.MAX_ROWS + 1)

    def test_files_that_are_not_workbooks_or_are_dangerous_are_refused(self):
        with self.assertRaisesMessage(xlsx.WorkbookError, "not an Excel"):
            self.read(b"id,name\n1,a\n")
        with self.assertRaisesMessage(xlsx.WorkbookError, "missing"):
            self.read(self.empty_zip())
        bomb = workbook({"S": "<row/>"}, extra={"xl/styles.xml": '<!DOCTYPE x [<!ENTITY a "aaaa">]><styleSheet %s>&a;</styleSheet>' % MAIN})
        with self.assertRaisesMessage(xlsx.WorkbookError, "document type"):
            self.read(bomb)
        many = workbook({"S": "<row/>"}, extra={f"xl/junk{n}.xml": "<a/>" for n in range(xlsx.MAX_PARTS + 5)})
        with self.assertRaisesMessage(xlsx.WorkbookError, "too large"):
            self.read(many)
        big = workbook({"S": "<row/>"}, extra={"xl/junk.xml": "0" * (xlsx.MAX_UNPACKED + 1)})
        with self.assertRaisesMessage(xlsx.WorkbookError, "too large"):
            self.read(big)

    def empty_zip(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("readme.txt", "x")
        return out.getvalue()


class ImportParseViewTests(ScriptFixture):
    def post(self, data, name="people.xlsx", client=None, **fields):
        upload = SimpleUploadedFile(name, data)
        return (client or self.client).post(reverse("import_parse", args=[self.server.pk]), {"db": DB, "file": upload, **fields})

    def test_a_sheet_is_read_and_returned_as_rows(self):
        data = workbook({"A": '<row r="1"><c r="A1" t="str"><v>id</v></c></row><row r="2"><c r="A2"><v>7</v></c></row>', "B": '<row r="1"><c r="A1" t="str"><v>z</v></c></row>'})
        answer = self.post(data).json()
        self.assertEqual((answer["sheets"], answer["sheet"], answer["rows"], answer["cut"]), (["A", "B"], "A", [["id"], ["7"]], False))
        self.assertEqual(self.post(data, sheet="B").json()["rows"], [["z"]])

    def test_bad_files_and_missing_files_are_refused_with_a_reason(self):
        response = self.post(b"not a workbook")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not an Excel", response.json()["error"])
        self.assertEqual(self.client.post(reverse("import_parse", args=[self.server.pk]), {"db": DB}).status_code, 400)
        self.assertEqual(self.client.get(reverse("import_parse", args=[self.server.pk])).status_code, 405)

    def test_a_file_over_five_megabytes_is_refused(self):
        response = self.post(b"0" * (xlsx.MAX_BYTES + 1))
        self.assertEqual(response.status_code, 400)
        self.assertIn("5 MB", response.json()["error"])

    def test_a_person_who_may_not_add_rows_cannot_use_it(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        plain = Client()
        plain.force_login(get_user_model().objects.create_user("pat", password="pw-12345-abc"))
        self.assertIn(self.post(workbook({"A": "<row/>"}), client=plain).status_code, (302, 403, 404))
        self.assertEqual(self.client.post(reverse("import_parse", args=[self.server.pk]), {"db": DB, "file": SimpleUploadedFile("a.xlsx", workbook({"A": "<row/>"}))}).status_code, 200)

    def test_the_dialog_script_knows_the_new_formats_and_stays_safe(self):
        script = (BASE_DIR / "static" / "table_io.js").read_text(encoding="utf-8")
        for needle in ("parseJson", "/import/parse/", "xlsx", "jsonl", "data-row-sheet", "FormData", "MAX_ROWS = 5000"):
            self.assertIn(needle, script)
        self.assertNotIn("innerHTML", script)
        self.assertNotRegex(script, r"\beval\(|\bnew Function\(")


class JsonParsingTests(SimpleTestCase):
    """parseJson runs in Node.js, taken out of the dialog script."""

    def parse(self, text):
        if not shutil.which("node"):
            self.skipTest("needs Node.js")
        script = (BASE_DIR / "static" / "table_io.js").read_text(encoding="utf-8")
        source = script[script.index("function cellOf"):script.index("var open = null;")]
        code = source + "\ntry { process.stdout.write(JSON.stringify(parseJson(" + json.dumps(text) + "))); } catch (e) { process.stdout.write(JSON.stringify({error: e.message})); }"
        done = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_an_array_of_objects_uses_the_keys_as_column_names(self):
        got = self.parse('[{"id": 1, "name": "a", "tags": ["x"]}, {"id": 2, "extra": null, "ok": true}]')
        self.assertTrue(got["objects"])
        self.assertEqual(got["rows"], [["id", "name", "tags", "extra", "ok"], ["1", "a", '["x"]', None, None], ["2", None, None, None, "true"]])

    def test_arrays_of_arrays_and_wrapped_arrays_and_single_objects(self):
        self.assertEqual(self.parse("[[1, 2], [\"a\", null]]"), {"rows": [["1", "2"], ["a", None]], "objects": False})
        self.assertEqual(self.parse('{"data": [{"a": 1}]}')["rows"], [["a"], ["1"]])
        self.assertEqual(self.parse('{"a": 1, "b": "x"}')["rows"], [["a", "b"], ["1", "x"]])

    def test_json_lines_and_a_byte_order_mark(self):
        self.assertEqual(self.parse('{"a": 1}\n{"a": 2}\n')["rows"], [["a"], ["1"], ["2"]])
        self.assertEqual(self.parse('﻿[{"a": 1}]')["rows"], [["a"], ["1"]])

    def test_things_that_are_not_rows_are_refused(self):
        for text in ("not json", "[1, 2, 3]", '[{"a": 1}, [2]]', '"text"'):
            with self.subTest(text=text):
                self.assertIn("error", self.parse(text))
