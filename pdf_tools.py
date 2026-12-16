"""Local PDF operations used by the document workspace."""

import os
import re
import shutil
import threading
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.errors import PyPdfError
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from converter import MIB, MediaError
from streamedjams_config import setting

PDF_MAX_BYTES = 256 * MIB
PDF_MAX_PAGES = 250
PDF_MAX_FILES = 20
PDFIUM_LOCK = threading.Lock()
FONT_LOCK = threading.Lock()

TOOLS = {
    "merge": ("Merge PDFs", "Combine documents in the order you choose.", "Pages", "Merge"),
    "split": ("Split PDF", "Save page ranges as separate PDFs in a ZIP file.", "Pages", "Split"),
    "organize": ("Organize pages", "Extract, reorder, remove, or duplicate pages.", "Pages", "Save pages"),
    "rotate": ("Rotate pages", "Rotate the entire PDF or selected pages.", "Pages", "Rotate"),
    "compress": ("Compress PDF", "Optimize the file structure and content streams without losing quality.", "Files", "Compress"),
    "to-jpg": ("PDF to JPG", "Export selected pages as images.", "Files", "Export JPG"),
    "from-images": ("Images to PDF", "Combine JPG, PNG, or WebP images into a PDF.", "Files", "Create PDF"),
    "numbers": ("Page numbers", "Add page numbers to the footer.", "Page design", "Add page numbers"),
    "watermark": ("Watermark", "Add semi-transparent text to the pages.", "Page design", "Add watermark"),
    "protect": ("Protect PDF", "Require a password to open the PDF.", "Page design", "Encrypt"),
    "unlock": ("Remove password", "Enter the current password to save an unlocked copy.", "Page design", "Remove password"),
}
MULTI_FILE = {"merge", "from-images"}
RESULT_NAMES = {
    "merge": "merged.pdf", "split": "pages.zip", "organize": "organized.pdf", "rotate": "rotated.pdf",
    "compress": "compressed.pdf", "to-jpg": "pages.zip", "from-images": "images.pdf", "numbers": "numbered.pdf",
    "watermark": "watermarked.pdf", "protect": "protected.pdf", "unlock": "unlocked.pdf",
}


def pages(spec, count):
    if not spec:
        return list(range(count))
    result = []
    for token in spec.split(","):
        parsed = re.fullmatch(r"\s*([0-9]{1,6})\s*(?:-\s*([0-9]{1,6})\s*)?", token)
        if not parsed:
            raise MediaError("Enter page numbers or ranges, for example 1-3, 5.")
        start = int(parsed[1])
        end = int(parsed[2] or start)
        if not 1 <= start <= end <= count:
            raise MediaError(f"This document has {count} pages. Check the page numbers and range order.")
        result.extend(range(start - 1, end))
        if len(result) > PDF_MAX_PAGES:
            raise MediaError(f"Process up to {PDF_MAX_PAGES} pages per operation.")
    return result


def read_pdf(path, operation, password):
    with path.open("rb") as stream:
        if b"%PDF-" not in stream.read(1024):
            raise MediaError("Could not read the PDF. Check the input file format.")
    reader = PdfReader(path)
    if operation == "unlock":
        if not reader.is_encrypted:
            raise MediaError("The PDF is already unlocked.")
        if not reader.decrypt(password):
            raise MediaError("The PDF password is incorrect.")
    elif reader.is_encrypted:
        raise MediaError("This PDF is protected. Unlock it with the current password first.")
    if not 1 <= len(reader.pages) <= PDF_MAX_PAGES:
        raise MediaError(f"The file must contain 1 to {PDF_MAX_PAGES} pages.")
    return reader


def numeric(settings, field, default, minimum, maximum):
    value = settings.get(field, "") or str(default)
    if not re.fullmatch(r"[0-9]{1,6}", value) or not minimum <= int(value) <= maximum:
        raise MediaError(f"Enter a value between {minimum} and {maximum}.")
    return int(value)


def select(settings, field, values):
    value = settings.get(field, values[0])
    if value not in values:
        raise MediaError("Choose a value from the list.")
    return value


def write_pages(reader, indices, output):
    writer = PdfWriter()
    writer.append(reader, pages=indices, import_outline=False)
    writer.write(output)


def render_thumbnails(path, directory, progress, *, password=None, limit=PDF_MAX_PAGES):
    try:
        with PDFIUM_LOCK:
            try:
                document = pdfium.PdfDocument(path, password=password)
            except pdfium.PdfiumError:
                read_pdf(path, "unlock" if password is not None else "organize", password or "")
                raise
            with document:
                count = len(document)
                if not 1 <= count <= limit:
                    raise MediaError(f"Thumbnails are limited to {PDF_MAX_PAGES} pages per selection.")
                for index in range(count):
                    progress(index * 100 / count, f"Thumbnail {index + 1} of {count}")
                    with closing(document[index]) as page:
                        width, height = page.get_size()
                        if min(width, height) <= 0 or max(width, height) / min(width, height) > 280:
                            raise MediaError(f"Page {index + 1} has an unsupported aspect ratio.")
                        with closing(page.render(scale=280 / max(width, height), draw_annots=True)) as bitmap:
                            bitmap.to_pil().convert("RGB").save(directory / f"thumb-{index}.jpg", "JPEG", quality=78)
    except (PyPdfError, pdfium.PdfiumError, RecursionError, NotImplementedError) as exc:
        raise MediaError("Could not create PDF thumbnails. Check the source file.") from exc
    return count


def render_image_thumbnail(path, directory):
    try:
        with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as original:
            original.thumbnail((280, 280), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(original).convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
            background.save(directory / "thumb-0.jpg", "JPEG", quality=78)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise MediaError("Could not preview this image.") from exc
    return 1


def arrange_pdf(path, count, layout, dest, progress):
    if not isinstance(layout, list) or not 1 <= len(layout) <= PDF_MAX_PAGES:
        raise MediaError(f"Keep 1 to {PDF_MAX_PAGES} pages.")
    indices = []
    rotations = []
    for item in layout:
        if not isinstance(item, dict):
            raise MediaError("Check the page order.")
        index, rotate = item.get("index"), item.get("rotation")
        if type(index) is not int or not 0 <= index < count:
            raise MediaError("The page does not exist in the source PDF.")
        if type(rotate) is not int or rotate not in (0, 90, 180, 270):
            raise MediaError("Use a rotation angle that is a multiple of 90°.")
        indices.append(index)
        rotations.append(rotate)
    progress(15, "Assembling pages")
    try:
        reader = read_pdf(path, "organize", "")
        writer = PdfWriter()
        writer.append(reader, pages=indices, import_outline=False)
        for page, rotate in zip(writer.pages, rotations):
            if rotate:
                page.rotate(rotate)
        progress(80, "Writing PDF")
        writer.write(dest)
    except (PyPdfError, RecursionError, NotImplementedError) as exc:
        raise MediaError("Could not assemble the PDF.") from exc


def split_pdf(reader, selection, dest, progress):
    groups = ([pages(group, len(reader.pages)) for group in selection.split(";")] if selection
              else [[index] for index in range(len(reader.pages))])
    if any(not item.strip() for item in selection.split(";")) and selection:
        raise MediaError("Separate ranges with semicolons and remove empty groups.")
    if sum(map(len, groups)) > PDF_MAX_PAGES:
        raise MediaError(f"The ZIP can contain up to {PDF_MAX_PAGES} pages total.")
    total_bytes = 0
    with ZipFile(dest, "w", compression=ZIP_DEFLATED) as archive:
        for i, group in enumerate(groups, 1):
            progress((i - 1) * 100 / len(groups), f"Creating PDF {i} of {len(groups)}")
            output = BytesIO()
            write_pages(reader, group, output)
            total_bytes += output.getbuffer().nbytes
            if total_bytes > PDF_MAX_BYTES * 2:
                raise MediaError("The split PDFs exceed 512 MiB. Shorten the page ranges.")
            archive.writestr(f"part-{i:03}.pdf", output.getvalue())


def export_jpg(path, indices, dest, dpi, progress):
    # PDFium calls from separate workers must not overlap.
    with PDFIUM_LOCK, pdfium.PdfDocument(path) as document:
        with ZipFile(dest, "w") as archive:
            for step, index in enumerate(indices, 1):
                progress((step - 1) * 100 / len(indices), f"Exporting page {step} of {len(indices)}")
                with closing(document[index]) as page:
                    width, height = page.get_size()
                    scale = dpi / 72
                    if not 0 < width * height * scale ** 2 <= 25_000_000 or max(width, height) * scale > 16000:
                        raise MediaError("The page is too large at the selected DPI. Lower the resolution.")
                    with closing(page.render(scale=scale, draw_annots=True)) as bitmap:
                        buffer = BytesIO()
                        bitmap.to_pil().convert("RGB").save(buffer, "JPEG", quality=90, dpi=(dpi, dpi))
                archive.writestr(f"page-{step:03}-{index + 1}.jpg", buffer.getvalue())


def images_to_pdf(paths, dest, paper, progress):
    canvas = Canvas(str(dest), pageCompression=1)
    for index, path in enumerate(paths):
        progress(index * 100 / len(paths), f"Adding image {index + 1} of {len(paths)}")
        try:
            with Image.open(path) as original:
                if original.format not in {"JPEG", "PNG", "WEBP"}:
                    raise MediaError("Choose a JPG, PNG, or WebP image.")
                if original.width * original.height > 25_000_000:
                    raise MediaError("The image exceeds the 25 megapixel limit.")
                image = ImageOps.exif_transpose(original)
                if image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info:
                    image = image.convert("RGBA")
                    white = Image.new("RGB", image.size, "white")
                    white.paste(image, mask=image.getchannel("A"))
                    image = white
                else:
                    image = image.convert("RGB")
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise MediaError("Could not read the image. Check whether the source file opens.") from exc
        w, h = image.size
        if paper == "a4":
            width, height = (841.89, 595.28) if w > h else (595.28, 841.89)
            scale = min((width - 48) / w, (height - 48) / h)
        else:
            width, height, scale = w * 0.75, h * 0.75, 0.75
        canvas.setPageSize((width, height))
        canvas.drawImage(ImageReader(image), (width - w * scale) / 2, (height - h * scale) / 2,
                         width=w * scale, height=h * scale)
        canvas.showPage()
    canvas.save()


def watermark_font():
    with FONT_LOCK:
        if "StreamedJamsSans" in pdfmetrics.getRegisteredFontNames():
            return "StreamedJamsSans"
        candidates = [
            Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arial.ttf",
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf"),
        ]
        if explicit := setting("PDF_FONT"):
            candidates.insert(0, Path(explicit))
        for font in candidates:
            if font.is_file():
                pdfmetrics.registerFont(TTFont("StreamedJamsSans", font))
                return "StreamedJamsSans"
    raise MediaError("This text requires a TrueType font. Set STREAMEDJAMS_PDF_FONT to its path.")


def overlay(page, text, watermark, position, opacity, font):
    box = page.cropbox
    rotation = page.rotation % 360
    width, height = float(box.width), float(box.height)
    if rotation in (90, 270):
        width, height = height, width
    if min(width, height) < 12:
        raise MediaError("A page has insufficient space for the text.")
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(width, height))
    if watermark:
        canvas.setFillColorRGB(0.23, 0.25, 0.33)
        canvas.setFillAlpha(opacity / 100)
        canvas.translate(width / 2, height / 2)
        canvas.rotate(32)
        line_width = pdfmetrics.stringWidth(text, font, 1)
        size = min(66, min(width, height) * 0.16, min(width, height) * 0.86 / (line_width or 1))
        canvas.setFont(font, size)
        canvas.drawCentredString(0, -size / 3, text)
    else:
        size = min(11, min(width, height) / 5)
        margin = min(22, min(width, height) * 0.08)
        canvas.setFont(font, size)
        methods = {"left": canvas.drawString, "center": canvas.drawCentredString, "right": canvas.drawRightString}
        x = {"left": margin, "center": width / 2, "right": width - margin}[position]
        methods[position](x, margin, text)
    canvas.save()
    buffer.seek(0)
    x = float(box.right if rotation in (90, 180) else box.left)
    y = float(box.top if rotation in (180, 270) else box.bottom)
    page.merge_transformed_page(PdfReader(buffer).pages[0], Transformation().rotate(rotation).translate(x, y))


def edit_pdf(reader, operation, settings, selection, password, dest, progress):
    writer = PdfWriter(clone_from=reader)
    if operation == "protect":
        writer.encrypt(password, algorithm="AES-256")
    elif operation == "compress":
        for index, page in enumerate(writer.pages):
            progress(index * 80 / len(writer.pages), "Optimizing PDF streams")
            page.compress_content_streams(level=9)
        writer.compress_identical_objects()
    elif operation == "rotate":
        angle = int(select(settings, "angle", ("90", "180", "270")))
        for index in set(pages(selection, len(writer.pages))):
            writer.pages[index].rotate(angle)
    elif operation in {"numbers", "watermark"}:
        watermark = operation == "watermark"
        text = settings.get("text", "").strip()
        if watermark and (not text or len(text) > 80 or not text.isprintable()):
            raise MediaError("Enter watermark text up to 80 characters long.")
        font = watermark_font() if watermark and not text.isascii() else "Helvetica"
        if font != "Helvetica" and any(ord(char) not in pdfmetrics.getFont(font).face.charWidths for char in text):
            raise MediaError("The selected font does not include some characters in the text.")
        first = numeric(settings, "first", 1, 0, 99999)
        opacity = numeric(settings, "opacity", 25, 5, 85)
        position = select(settings, "position", ("center", "left", "right"))
        indices = sorted(set(pages(selection, len(writer.pages))))
        for offset, index in enumerate(indices):
            progress(offset * 100 / len(indices), f"Updating page {offset + 1} of {len(indices)}")
            overlay(writer.pages[index], text if watermark else str(first + offset), watermark, position, opacity, font)
    writer.write(dest)


def process_pdf(operation, paths, settings, directory, progress):
    dest = directory / RESULT_NAMES[operation]
    selection = settings.get("pages", "").strip()
    password = settings.get("password", "")
    if len(selection) > 2500:
        raise MediaError("The page list is too long.")
    if operation in {"protect", "unlock"} and (not password or len(password.encode("utf-8")) > 127):
        raise MediaError("Enter a password between 1 and 127 bytes.")
    try:
        if operation == "from-images":
            images_to_pdf(paths, dest, select(settings, "paper", ("a4", "image")), progress)
            return dest
        readers = [read_pdf(path, operation, password) for path in paths]
        if sum(len(reader.pages) for reader in readers) > PDF_MAX_PAGES:
            raise MediaError(f"The source files can contain up to {PDF_MAX_PAGES} pages total.")
        reader = readers[0]
        if operation == "merge":
            writer = PdfWriter()
            for i, item in enumerate(readers, 1):
                progress((i - 1) * 100 / len(readers), f"Adding PDF {i} of {len(readers)}")
                if item.get_fields():
                    item.add_form_topname(f"document-{i}")
                writer.append(item)
            writer.write(dest)
        elif operation == "split":
            split_pdf(reader, selection, dest, progress)
        elif operation == "organize":
            write_pages(reader, pages(selection, len(reader.pages)), dest)
        elif operation == "to-jpg":
            dpi = int(select(settings, "dpi", ("144", "72", "200")))
            export_jpg(paths[0], pages(selection, len(reader.pages)), dest, dpi, progress)
        else:
            edit_pdf(reader, operation, settings, selection, password, dest, progress)
    except (PyPdfError, pdfium.PdfiumError, RecursionError, NotImplementedError) as exc:
        raise MediaError("Could not read or process the PDF. Check that the input file is a valid PDF.") from exc
    if operation == "compress" and dest.stat().st_size >= paths[0].stat().st_size:
        shutil.copyfile(paths[0], dest)
    return dest
