"""CSV import reads Atom's own export and Excel's UTF-8 files: the byte order mark is not part of the first column's name."""
import io
import unittest
from function import func_middleware_api_response_error
from function import func_request_csv_chunks_read


class Upload:
    def __init__(self, data): self.data = data
    async def read(self): return self.data


class CsvImportTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_leading_byte_order_mark_is_dropped(self):
        for data in ("﻿id,title\n1,a\n".encode(), b"id,title\n1,a\n"):
            with self.subTest(data=data):
                self.assertEqual([chunk async for chunk in func_request_csv_chunks_read(upload_file=Upload(data), chunk_size=10)], [[{"id": "1", "title": "a"}]])

    async def test_a_file_that_is_not_utf8_is_a_400(self):
        class Wrapped:
            file = io.BytesIO(b"id,name\n1,\xe9t\xe9\n")
            async def seek(self, offset): self.file.seek(offset)
        for upload in (Upload(b"id,name\n1,\xe9t\xe9\n"), Wrapped()):
            with self.subTest(upload=type(upload).__name__):
                with self.assertRaisesRegex(Exception, "the CSV file is not UTF-8") as caught: [chunk async for chunk in func_request_csv_chunks_read(upload_file=upload, chunk_size=10)]
                self.assertEqual(func_middleware_api_response_error(exception=caught.exception, is_traceback=False, sentry_dsn=None)[1].status_code, 400)

    async def test_a_wrapped_upload_is_read_the_same(self):
        class Wrapped:
            file = io.BytesIO("﻿id\n7\n".encode())
            async def seek(self, offset): self.file.seek(offset)
        self.assertEqual([chunk async for chunk in func_request_csv_chunks_read(upload_file=Wrapped(), chunk_size=10)], [[{"id": "7"}]])
