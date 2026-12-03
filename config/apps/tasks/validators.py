"""
Validation of the files uploaded to a task (section 9).

Nothing the client says about the file is trusted: not the `Content-Type` of the
request, not the extension alone. A file is accepted only if

1. its name is clean (no path, no control characters) and does not hide a dangerous
   extension (`report.php.png`),
2. the extension is in `ALLOWED_TYPES` (no HTML / SVG / scripts / executables: a browser
   could run them),
3. it is not empty and not bigger than `settings.ATTACHMENT_MAX_SIZE`,
4. its first bytes ("magic number") agree with the extension (text files must be UTF-8
   text without NUL bytes),
5. an image can really be opened by Pillow, has the format its extension says and is
   not absurdly big (decompression bomb).

`validate_attachment()` raises Django's `ValidationError`; DRF turns it into a 400.
"""

import codecs
import os
import re
import unicodedata
from collections import namedtuple

from django.conf import settings
from django.core.exceptions import ValidationError
from PIL import Image

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

# extension -> (content type, kind)
ALLOWED_TYPES = {
    ".jpg": ("image/jpeg", "image"),
    ".jpeg": ("image/jpeg", "image"),
    ".png": ("image/png", "image"),
    ".gif": ("image/gif", "image"),
    ".webp": ("image/webp", "image"),
    ".pdf": ("application/pdf", "file"),
    ".txt": ("text/plain", "file"),
    ".csv": ("text/csv", "file"),
    ".md": ("text/markdown", "file"),
    ".docx": (DOCX, "file"),
    ".xlsx": (XLSX, "file"),
    ".pptx": (PPTX, "file"),
    ".zip": ("application/zip", "file"),
}

# Pillow's name of the format that every image extension must have.
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".gif": "GIF", ".webp": "WEBP"}

# Extensions that are refused even in the middle of a name ("invoice.exe.pdf").
DANGEROUS_EXTENSIONS = {
    "php", "phtml", "py", "pyc", "js", "mjs", "html", "htm", "xhtml", "svg", "xml",
    "exe", "dll", "bat", "cmd", "com", "msi", "scr", "sh", "bash", "ps1", "vbs",
    "jar", "apk", "app", "lnk", "hta",
}  # fmt: skip

TEXT_SAMPLE_SIZE = 8192
MAX_NAME_LENGTH = 120  # characters, extension included

AttachmentInfo = namedtuple("AttachmentInfo", "name extension content_type kind")


def clean_filename(name):
    """The name the user sees: no folders, no control characters, not too long."""
    name = os.path.basename((name or "").replace("\\", "/"))
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = re.sub(r'[<>:"|?*]', "_", name).strip().strip(".")
    stem, extension = os.path.splitext(name)
    return stem[: MAX_NAME_LENGTH - len(extension)] + extension


def _check_name(name):
    if not name or name.startswith("."):
        raise ValidationError("The file has no name.")
    extension = os.path.splitext(name)[1].lower()
    if extension not in ALLOWED_TYPES:
        allowed = ", ".join(sorted(ALLOWED_TYPES))
        raise ValidationError(f"This type of file is not allowed. Allowed extensions: {allowed}.")
    hidden = set(name.lower().split(".")[1:-1])
    if hidden & DANGEROUS_EXTENSIONS:
        raise ValidationError("The name of the file contains a forbidden extension.")
    return extension


def _check_size(upload):
    if upload.size == 0:
        raise ValidationError("The file is empty.")
    if upload.size > settings.ATTACHMENT_MAX_SIZE:
        limit_mb = settings.ATTACHMENT_MAX_SIZE / (1024 * 1024)
        raise ValidationError(f"The file is too big (the limit is {limit_mb:g} MB).")


def _is_text(head):
    if b"\x00" in head:
        return False
    try:
        # incremental: the sample may end in the middle of a multi-byte character
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return False
    return True


def _matches_signature(extension, head):
    if extension in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if extension == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if extension == ".gif":
        return head[:6] in (b"GIF87a", b"GIF89a")
    if extension == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if extension == ".pdf":
        return b"%PDF-" in head[:1024]
    if extension in (".docx", ".xlsx", ".pptx", ".zip"):
        return head.startswith(b"PK\x03\x04")  # all of them are ZIP archives
    return _is_text(head)  # .txt .csv .md


def _check_content(upload, extension):
    upload.seek(0)
    head = upload.read(TEXT_SAMPLE_SIZE)
    upload.seek(0)
    if not _matches_signature(extension, head):
        raise ValidationError("The content of the file does not match its extension.")


def _check_image(upload, extension):
    upload.seek(0)
    try:
        with Image.open(upload) as image:
            width, height = image.size
            if width * height > settings.ATTACHMENT_IMAGE_MAX_PIXELS:
                raise ValidationError("The image is too big (too many pixels).")
            if image.format != IMAGE_FORMATS[extension]:
                raise ValidationError("The content of the image does not match its extension.")
            image.verify()
    except ValidationError:
        raise
    except Exception as exc:  # Pillow raises many kinds of errors for a damaged image
        raise ValidationError("The image is damaged or is not a valid image.") from exc
    finally:
        upload.seek(0)


def validate_attachment(upload):
    """Checks an uploaded file; returns `AttachmentInfo(name, extension, content_type, kind)`."""
    name = clean_filename(upload.name)
    extension = _check_name(name)
    _check_size(upload)
    _check_content(upload, extension)
    content_type, kind = ALLOWED_TYPES[extension]
    if kind == "image":
        _check_image(upload, extension)
    return AttachmentInfo(name, extension, content_type, kind)
