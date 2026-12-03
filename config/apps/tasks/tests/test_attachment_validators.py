from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from apps.tasks.validators import clean_filename, validate_attachment

from .base import PDF_BYTES, image_bytes


def upload(name, content):
    return SimpleUploadedFile(name, content)


class CleanFilenameTests(SimpleTestCase):
    def test_folders_are_removed(self):
        self.assertEqual(clean_filename("../../etc/passwd.txt"), "passwd.txt")
        self.assertEqual(clean_filename("C:\\Users\\ali\\plan.pdf"), "plan.pdf")

    def test_control_characters_and_odd_symbols_are_removed(self):
        self.assertEqual(clean_filename("a\x00b\nc<>.txt"), "abc__.txt")

    def test_persian_names_are_kept(self):
        self.assertEqual(clean_filename("گزارش نهایی.pdf"), "گزارش نهایی.pdf")

    def test_long_names_are_shortened_but_keep_the_extension(self):
        name = clean_filename("x" * 500 + ".pdf")
        self.assertEqual(len(name), 120)
        self.assertTrue(name.endswith(".pdf"))


@override_settings(ATTACHMENT_MAX_SIZE=1024 * 1024, ATTACHMENT_IMAGE_MAX_PIXELS=10_000)
class ValidateAttachmentTests(SimpleTestCase):
    def assertRejected(self, name, content, *words):
        with self.assertRaises(ValidationError) as caught:
            validate_attachment(upload(name, content))
        message = " ".join(caught.exception.messages).lower()
        for word in words:
            self.assertIn(word, message)

    def test_real_files_are_accepted(self):
        for name, content, kind, content_type in (
            ("photo.png", image_bytes("PNG"), "image", "image/png"),
            ("photo.JPG", image_bytes("JPEG"), "image", "image/jpeg"),
            ("photo.jpeg", image_bytes("JPEG"), "image", "image/jpeg"),
            ("photo.gif", image_bytes("GIF"), "image", "image/gif"),
            ("photo.webp", image_bytes("WEBP"), "image", "image/webp"),
            ("spec.pdf", PDF_BYTES, "file", "application/pdf"),
            ("notes.txt", "سلام دنیا".encode(), "file", "text/plain"),
            ("data.csv", b"a,b\n1,2\n", "file", "text/csv"),
            ("sheet.xlsx", b"PK\x03\x04rest", "file", None),
            ("pack.zip", b"PK\x03\x04rest", "file", "application/zip"),
        ):
            info = validate_attachment(upload(name, content))
            self.assertEqual(info.kind, kind, name)
            if content_type:
                self.assertEqual(info.content_type, content_type, name)

    def test_the_client_content_type_is_ignored(self):
        file = SimpleUploadedFile("a.pdf", PDF_BYTES, content_type="text/html")
        self.assertEqual(validate_attachment(file).content_type, "application/pdf")

    def test_file_position_is_rewound(self):
        file = upload("photo.png", image_bytes())
        validate_attachment(file)
        self.assertEqual(file.tell(), 0)

    def test_extension_must_be_allowed(self):
        for name in ("run.exe", "page.html", "logo.svg", "script.js", "tool.sh", "noextension", "x.PHP"):
            self.assertRejected(name, b"hello", "not allowed")

    def test_dangerous_extension_in_the_middle_of_the_name(self):
        self.assertRejected("shell.php.png", image_bytes(), "forbidden extension")
        self.assertRejected("invoice.exe.pdf", PDF_BYTES, "forbidden extension")

    def test_a_dotted_name_is_fine(self):
        self.assertEqual(validate_attachment(upload("report.v2.final.pdf", PDF_BYTES)).kind, "file")

    def test_empty_and_big_files(self):
        self.assertRejected("a.txt", b"", "empty")
        self.assertRejected("a.txt", b"x" * (1024 * 1024 + 1), "too big")

    def test_content_must_match_the_extension(self):
        self.assertRejected("fake.png", b"just text", "does not match")
        self.assertRejected("fake.pdf", b"MZ\x90\x00 program", "does not match")
        self.assertRejected("fake.docx", b"plain", "does not match")
        self.assertRejected("fake.txt", b"abc\x00def", "does not match")
        self.assertRejected("binary.csv", b"\xff\xfe\x80\x81", "does not match")

    def test_jpeg_named_png_is_rejected(self):
        self.assertRejected("photo.png", image_bytes("JPEG"), "does not match")

    def test_damaged_image(self):
        self.assertRejected("broken.png", image_bytes("PNG")[:40], "damaged")

    def test_image_with_too_many_pixels(self):
        self.assertRejected("huge.png", image_bytes("PNG", size=(200, 200)), "too big")
