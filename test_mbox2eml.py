import mailbox
import tempfile
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from mbox2eml import convert, unique_path


class FilenameTest(unittest.TestCase):
    def test_multibyte_subject_survives_export_and_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "in.mbox"
            output = Path(tmp) / "out"
            message = EmailMessage()
            message["Subject"] = "日本語" * 35
            message.set_content("Original body")
            box = mailbox.mbox(str(source))
            try:
                box.add(message)
            finally:
                box.close()

            for _ in range(2):
                self.assertEqual(convert(source, output, "none", False, False), (1, 0))

            files = sorted(output.glob("*.eml"))
            self.assertEqual(len(files), 2)
            self.assertTrue(any(p.stem.endswith("-2") for p in files))
            for path in files:
                self.assertLessEqual(len(path.name.encode("utf-8")), 255)
                self.assertIn("日本語", path.name)
                self.assertNotIn("\\ufffd", path.name)
                exported = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
                self.assertEqual(exported["Subject"], message["Subject"])
                self.assertEqual(exported.get_content().strip(), "Original body")

    def test_existing_ascii_names_are_unchanged(self):
        taken = set()
        stem = "1_0000-00-00_000000_" + "a" * 120
        self.assertEqual(unique_path(Path("."), stem, taken).name, stem + ".eml")
        self.assertEqual(unique_path(Path("."), stem, taken).name, stem[:118] + "-2.eml")

    def test_suffix_growth_at_byte_limit(self):
        taken = set()
        for n in range(1, 12):
            path = unique_path(Path("."), "abc" + "📧" * 62, taken)
            suffix = "" if n == 1 else f"-{n}"
            self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertTrue(path.name.endswith(suffix + ".eml"))
        self.assertEqual(len(taken), 11)
