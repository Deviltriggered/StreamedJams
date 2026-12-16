import time
import unittest
from io import BytesIO
from zipfile import ZipFile

from PIL import Image
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from app import app


def document(*headings):
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(200, 280))
    for heading in headings:
        canvas.drawString(16, 250, heading)
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def headings(data):
    reader = PdfReader(BytesIO(data))
    return [page.extract_text().strip().splitlines()[0] for page in reader.pages]


class PdfWorkflows(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.pdf = document("Page A", "Page B", "Page C")

    def run_tool(self, operation, data=None, filenames=None, *, error=None, **settings):
        inputs = [self.pdf] if data is None else data
        names = filenames or [f"input-{i}.pdf" for i in range(len(inputs))]
        response = self.client.post(
            "/api/pdf", headers={"X-StreamedJams": "1"},
            data={"operation": operation, "files": [(BytesIO(content), name)
                   for content, name in zip(inputs, names)], **settings},
        )
        self.assertEqual(response.status_code, 202, response.get_json())
        job = self.wait_job(response.get_json()["id"])
        if job["state"] == "error":
            self.assertIsNotNone(error, job["error"])
            self.assertIn(error, job["error"])
            return
        self.assertIsNone(error)
        with self.client.get(job["result"]["url"]) as result:
            self.assertEqual(result.status_code, 200)
            payload = result.data
            self.assertEqual(job["result"]["size"], len(payload))
            return payload

    def wait_job(self, job_id):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/job/{job_id}").get_json()
            if job["state"] in {"done", "error"}:
                return job
            time.sleep(0.03)
        self.fail(f"Timed out waiting for job {job_id}")

    def test_merge_split_organize_rotate(self):
        merged = self.run_tool("merge", [document("Other"), self.pdf])
        self.assertEqual(headings(merged), ["Other", "Page A", "Page B", "Page C"])
        organized = self.run_tool("organize", pages="3,1,3")
        self.assertEqual(headings(organized), ["Page C", "Page A", "Page C"])
        split = self.run_tool("split", pages="1-2;3")
        with ZipFile(BytesIO(split)) as archive:
            self.assertEqual([headings(archive.read(name)) for name in archive.namelist()],
                             [["Page A", "Page B"], ["Page C"]])
        rotated = self.run_tool("rotate", pages="2", angle="270")
        reader = PdfReader(BytesIO(rotated))
        self.assertEqual([page.rotation for page in reader.pages], [0, 270, 0])

    def test_compress_export_images_and_create_pdf(self):
        compressed = self.run_tool("compress")
        self.assertLessEqual(len(compressed), len(self.pdf))
        self.assertEqual(headings(compressed), headings(self.pdf))
        jpg = self.run_tool("to-jpg", pages="3", dpi="144")
        with ZipFile(BytesIO(jpg)) as archive:
            self.assertEqual(archive.namelist(), ["page-001-3.jpg"])
            jpg_image = archive.read(archive.namelist()[0])
        with Image.open(BytesIO(jpg_image)) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (400, 560))
        assembled = self.run_tool("from-images", [jpg_image, jpg_image], ["a.jpg", "b.jpg"], paper="image")
        self.assertEqual(len(PdfReader(BytesIO(assembled)).pages), 2)

    def test_preview_and_apply_page_layout_without_rasterizing_the_pdf(self):
        response = self.client.post("/api/pdf/preview", headers={"X-StreamedJams": "1"},
                                    data={"file": (BytesIO(self.pdf), "source.pdf")})
        self.assertEqual(response.status_code, 202)
        key = response.get_json()["id"]
        preview = self.wait_job(key)
        self.assertEqual(preview.get("result", {}).get("count"), 3, preview)
        for index in range(3):
            with self.client.get(f"/api/pdf/preview/{key}/{index}") as thumbnail:
                with Image.open(BytesIO(thumbnail.data)) as image:
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(max(image.size), 280)
        source = {"source": key, "pages": [{"index": 2, "rotation": 90}, {"index": 0, "rotation": 180},
                                           {"index": 2, "rotation": 270}]}
        response = self.client.post("/api/pdf/arrange", headers={"X-StreamedJams": "1"}, json=source)
        result = self.wait_job(response.get_json()["id"])
        with self.client.get(result["result"]["url"]) as output:
            self.assertEqual(headings(output.data), ["Page C", "Page A", "Page C"])
            self.assertEqual([page.rotation for page in PdfReader(BytesIO(output.data)).pages], [90, 180, 270])

    def test_preview_batch_can_be_merged_in_display_order(self):
        header = {"X-StreamedJams": "1"}
        response = self.client.post("/api/pdf/preview", headers=header, data={
            "files": [(BytesIO(self.pdf), "first.pdf"), (BytesIO(document("Other")), "second.pdf")],
        })
        key = response.get_json()["id"]
        preview = self.wait_job(key)
        self.assertEqual([file["count"] for file in preview["result"]["files"]], [3, 1])
        with self.client.get(f"/api/pdf/preview/{key}/1/0") as thumbnail:
            self.assertEqual(thumbnail.mimetype, "image/jpeg")
        response = self.client.post("/api/pdf", headers=header,
                                    json={"operation": "merge", "source": key, "indices": [1, 0]})
        result = self.wait_job(response.get_json()["id"])
        with self.client.get(result["result"]["url"]) as output:
            self.assertEqual(headings(output.data), ["Other", "Page A", "Page B", "Page C"])
        with self.client.get(f"/api/pdf/preview/{key}/0/0") as thumbnail:
            self.assertEqual(thumbnail.status_code, 200)

    def test_stamp_number_encrypt_decrypt_and_reject_invalid_inputs(self):
        marked = self.run_tool("watermark", text="DRAFT", opacity="25", pages="2")
        extracted = [page.extract_text() for page in PdfReader(BytesIO(marked)).pages]
        self.assertEqual(["DRAFT" in page for page in extracted], [False, True, False])
        numbered = self.run_tool("numbers", first="10")
        extracted = [page.extract_text().strip().splitlines()[-1] for page in PdfReader(BytesIO(numbered)).pages]
        self.assertEqual(extracted, ["10", "11", "12"])
        encrypted = self.run_tool("protect", password="A secure password")
        reader = PdfReader(BytesIO(encrypted))
        self.assertTrue(reader.is_encrypted)
        self.assertEqual(reader.trailer["/Encrypt"]["/Length"], 256)
        self.run_tool("unlock", [encrypted], password="incorrect", error="The PDF password is incorrect")
        unlocked = self.run_tool("unlock", [encrypted], password="A secure password")
        self.assertFalse(PdfReader(BytesIO(unlocked)).is_encrypted)
        self.assertEqual(headings(unlocked), headings(self.pdf))
        self.run_tool("organize", pages="4", error="Check the page numbers")
        self.run_tool("compress", [b"not a PDF"], error="Could not read")
