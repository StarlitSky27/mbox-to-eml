#!/usr/bin/env python3
"""Convert mbox mailboxes into individual .eml files.

Standard library only. Works on Python 3.8+.

Usage:
    python3 mbox2eml.py INBOX.mbox -o out/
    python3 mbox2eml.py *.mbox -o out/ --per-mailbox-dir
    python3 mbox2eml.py INBOX.mbox -o out/ --unescape mboxrd
"""

from __future__ import annotations

import argparse
import email.utils
import mailbox
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from email.header import decode_header, make_header
from pathlib import Path

MAX_STEM = 120  # subject character limit
MAX_STEM_BYTES = 255 - len(".eml")  # include the index, timestamp and collision suffix

# Characters illegal on Windows/macOS, plus control characters.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def decode_subject(raw: str | None) -> str:
    """Decode an RFC 2047 encoded header into plain text."""
    if not raw:
        return "no-subject"
    try:
        text = str(make_header(decode_header(raw)))
    except Exception:
        text = raw
    return text.replace("\n", " ").replace("\r", " ").strip() or "no-subject"


def safe_stem(text: str) -> str:
    """Reduce arbitrary header text to a portable filename component."""
    text = unicodedata.normalize("NFC", text)
    text = _ILLEGAL.sub("-", text)
    text = re.sub(r"\s+", " ", text).strip(" .-")
    text = text[:MAX_STEM].strip(" .-")
    if not text or text.upper().split(".")[0] in _WINDOWS_RESERVED:
        text = f"_{text}" if text else "message"
    return text


def parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def unescape_body(data: bytes, mode: str) -> bytes:
    """Reverse the From_ line quoting that mbox writers apply.

    mboxo quotes any body line beginning with "From "; reversing it strips
    one leading ">" from those lines only. mboxrd also quotes already-quoted
    variants (">From ", ">>From " and so on), so reversing it strips one ">"
    from any line matching >+From_.
    """
    if mode == "none":
        return data
    pattern = rb"(?m)^>(From )" if mode == "mboxo" else rb"(?m)^>(>*From )"
    return re.sub(pattern, rb"\1", data)


def message_bytes(mbox: mailbox.mbox, key: int, unescape: str) -> bytes:
    """Return one message as RFC 5322 bytes, without the From_ separator."""
    raw = mbox.get_bytes(key)
    # get_bytes() drops the From_ line, but be defensive about odd mailboxes.
    if raw.startswith(b"From "):
        raw = raw.split(b"\n", 1)[1] if b"\n" in raw else b""
    head, sep, body = raw.partition(b"\n\n")
    if not sep:
        return raw
    return head + sep + unescape_body(body, unescape)


def unique_path(directory: Path, stem: str, taken: set[str]) -> Path:
    # Truncate only the filename, never the original message header.
    encoded = stem.encode("utf-8")
    candidate = encoded[:MAX_STEM_BYTES].decode("utf-8", errors="ignore")
    counter = 2
    while candidate.lower() in taken:
        suffix = f"-{counter}"
        prefix = stem[:MAX_STEM - len(suffix)].encode("utf-8")
        budget = MAX_STEM_BYTES - len(suffix)
        candidate = prefix[:budget].decode("utf-8", errors="ignore") + suffix
        counter += 1
    taken.add(candidate.lower())
    return directory / f"{candidate}.eml"


def convert(
    mbox_path: Path,
    out_dir: Path,
    unescape: str,
    keep_dates: bool,
    dry_run: bool,
) -> tuple[int, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    taken: set[str] = {p.stem.lower() for p in out_dir.glob("*.eml")}

    # factory=None keeps parsing lazy and tolerant of malformed messages.
    box = mailbox.mbox(str(mbox_path), create=False)
    written = failed = 0
    try:
        keys = box.keys()
        width = len(str(len(keys))) if keys else 1
        for index, key in enumerate(keys, start=1):
            try:
                message = box[key]
                dt = parse_date(message.get("Date"))
                stamp = (
                    dt.astimezone().strftime("%Y-%m-%d_%H%M%S")
                    if dt
                    else "0000-00-00_000000"
                )
                subject = safe_stem(decode_subject(message.get("Subject")))
                stem = f"{index:0{width}d}_{stamp}_{subject}"
                target = unique_path(out_dir, stem, taken)
                data = message_bytes(box, key, unescape)
            except Exception as exc:  # noqa: BLE001 — one bad message must not stop the run
                print(f"  ! message {index}: {exc}", file=sys.stderr)
                failed += 1
                continue

            if dry_run:
                print(f"  would write {target.name} ({len(data)} bytes)")
            else:
                target.write_bytes(data)
                if keep_dates and dt is not None:
                    ts = dt.timestamp()
                    os.utime(target, (ts, ts))
            written += 1
    finally:
        box.close()
    return written, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Split mbox mailboxes into individual .eml files.",
    )
    parser.add_argument("mbox", nargs="+", type=Path, help="one or more .mbox files")
    parser.add_argument(
        "-o", "--out", type=Path, default=Path("eml"), help="output directory"
    )
    parser.add_argument(
        "--per-mailbox-dir",
        action="store_true",
        help="write each mailbox into its own subdirectory of the output directory",
    )
    parser.add_argument(
        "--unescape",
        choices=("none", "mboxo", "mboxrd"),
        default="mboxo",
        help='reverse From_ quoting in bodies (default: mboxo)',
    )
    parser.add_argument(
        "--no-dates",
        action="store_true",
        help="do not set each file's modification time from its Date header",
    )
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="list what would be written"
    )
    args = parser.parse_args(argv)

    total_written = total_failed = 0
    for path in args.mbox:
        if not path.is_file():
            print(f"skipping {path}: not a file", file=sys.stderr)
            total_failed += 1
            continue
        destination = args.out / path.stem if args.per_mailbox_dir else args.out
        print(f"{path} → {destination}")
        written, failed = convert(
            path, destination, args.unescape, not args.no_dates, args.dry_run
        )
        print(f"  {written} message(s) written, {failed} skipped")
        total_written += written
        total_failed += failed

    print(f"done: {total_written} written, {total_failed} skipped")
    return 1 if total_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())