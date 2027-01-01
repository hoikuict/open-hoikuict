from io import BytesIO
from zipfile import ZipFile

from docx import Document
import unittest

from meeting_note_export import export_note
import test_meeting_notes as meeting_notes_tests


def table_op(rows=None, header=True):
    return {"insert": {"meeting_table": {"version": 1, "header": header, "rows": rows or [["担当", "期限"], ["職員A\n職員B", "12月1日"]]}}}


INVALID_TABLES = [
    {"version": 2, "header": True, "rows": [["a"]]},
    {"version": 1, "header": "true", "rows": [["a"]]},
    {"version": 1, "header": True, "rows": []},
    {"version": 1, "header": True, "rows": [["a"], ["b", "c"]]},
    {"version": 1, "header": True, "rows": [[{"html": "bad"}]]},
    {"version": 1, "header": True, "rows": [["\x00"]]},
    {"version": 1, "header": True, "rows": [["a"] * 33]},
]

class MeetingTableTests(unittest.TestCase):
    def test_column_widths_in_word_grid_and_every_cell(self):
        op = table_op()
        op['insert']['meeting_table']['column_widths'] = [75, 25]
        data, _, _ = export_note('会議', [op], 'docx')
        table = Document(BytesIO(data)).tables[0]
        self.assertAlmostEqual(table.columns[0].width / table.columns[1].width, 3, places=2)
        self.assertAlmostEqual(sum(column.width.mm for column in table.columns), 166, places=1)
        for row in table.rows:
            self.assertAlmostEqual(row.cells[0].width / row.cells[1].width, 3, places=2)
        original, _, _ = export_note('会議', [table_op()], 'md')
        with_widths, _, _ = export_note('会議', [op], 'md')
        self.assertEqual(original, with_widths)

    def test_old_tables_export_with_equal_widths(self):
        data, _, _ = export_note('会議', [table_op()], 'docx')
        table = Document(BytesIO(data)).tables[0]
        self.assertEqual(table.columns[0].width, table.columns[1].width)

    def test_malformed_column_widths_are_rejected(self):
        for widths in (None, '75,25', [], [100], [0, 100], [-1, 101], [50, 25], [True, 99], [float('nan'), 50], [float('inf'), 50], ['50', 50]):
            for format_name in ('docx', 'md'):
                op = table_op()
                op['insert']['meeting_table']['column_widths'] = widths
                with self.subTest(widths=widths, format=format_name), self.assertRaises(ValueError):
                    export_note('会議', [op], format_name)

    def test_word_preserves_editable_table_order_header_and_cell_breaks(self):
        data, _, extension = export_note("会議", [{"insert": "表の前\n"}, table_op(), {"insert": "表の後\n"}], "docx")
        doc = Document(BytesIO(data))
        assert extension == "docx"
        assert len(doc.tables) == 1
        assert [[cell.text for cell in row.cells] for row in doc.tables[0].rows] == [["担当", "期限"], ["職員A\n職員B", "12月1日"]]
        assert doc.tables[0].cell(0, 0).paragraphs[0].runs[0].bold
        assert [element.tag.rsplit("}", 1)[-1] for element in doc.element.body] == ["p", "p", "tbl", "p", "sectPr"]
        with ZipFile(BytesIO(data)) as archive:
            assert b"tblHeader" in archive.read("word/document.xml")


    def test_markdown_table_escapes_cells_and_keeps_non_header_first_row(self):
        data, _, _ = export_note("会議", [table_op([["A|B", "<script>"], ["2行\n本文", "担当"]], False)], "md")
        text = data.decode()
        assert "|  |  |\n| --- | --- |" in text
        assert "A\\|B" in text and "\\<script\\>" in text and "2行<br>本文" in text


    def test_export_rejects_malformed_tables(self):
        for value in INVALID_TABLES:
            for format_name in ("docx", "md"):
                with self.subTest(value=value, format=format_name), self.assertRaises(ValueError):
                    export_note("会議", [{"insert": {"meeting_table": value}}], format_name)


    def test_table_text_counts_towards_document_limit(self):
        with self.assertRaises(ValueError):
            export_note("会議", [{"insert": "a" * 499999}, table_op([["ab"]])], "docx")


    def test_old_editor_cannot_overwrite_saved_table_document(self):
        case = meeting_notes_tests.MeetingNoteRouterTests()
        case.setUp()
        try:
            created = case.client.post('/meeting-notes/', follow_redirects=False)
            note_id = int(created.headers['location'].rsplit('/', 1)[1])
            value = {'title': '保存済み', 'content_base64': 'AQID', 'plain_text': '担当表', 'editor_version': 3}
            assert case.client.post(f'/meeting-notes/api/{note_id}/save', json=value).status_code == 200
            before = case.client.get(f'/meeting-notes/api/{note_id}/content').json()
            for old_version in (1, 2):
                value.update(title='旧画面からの保存', content_base64='BAUG', editor_version=old_version)
                response = case.client.post(f'/meeting-notes/api/{note_id}/save', json=value)
                assert response.status_code == 426 and response.json()['status'] == 'upgrade_required'
                assert case.client.get(f'/meeting-notes/api/{note_id}/content').json() == before
                from starlette.websockets import WebSocketDisconnect
                with self.assertRaises(WebSocketDisconnect):
                    with case.client.websocket_connect(f'/meeting-notes/ws/{note_id}?editor_version={old_version}'):
                        pass
        finally:
            case.tearDown()
