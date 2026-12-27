#!/usr/bin/env python3
"""
nas-verify: walk directory trees and loosely verify that every file still
opens / decodes. Results go into a SQLite DB so runs are resumable and
reportable.

  nas-verify scan  [opts] ROOT [ROOT...]
  nas-verify report [--db DB] [--failures] [--warnings]
  nas-verify prune  [--db DB] [ROOT...]

Status meanings:
  ok         content checker ran and was happy
  warn       checker ran and complained, but the file may be usable; needs a human look
  fail       checker says the content is damaged / unreadable
  error      contents could not be checked: checker crashed or timed out, file is
             encrypted or zero bytes, directory could not be walked, mime detection failed
  unchecked  no content checker for this type; the file is not read at all
  gone       file no longer exists (found by --retry); delete these rows with `prune`
"""
import argparse
import concurrent.futures as cf
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import astuple, dataclass, fields
from typing import Literal, get_args

import magic
import pillow_heif
from PIL import Image, UnidentifiedImageError

Image.MAX_IMAGE_PIXELS = None
pillow_heif.register_heif_opener()

CHUNK = 4 * 1024 * 1024
_tls = threading.local()


# --------------------------------------------------------------------------
# types

Status = Literal["ok", "warn", "fail", "error", "unchecked", "gone"]
STATUSES: tuple[Status, ...] = get_args(Status)


@dataclass(frozen=True)
class Settings:
    """Run-wide knobs. Replaced once in main() before any worker starts."""
    threads: int = 1     # ffmpeg threads per job
    stall: float = 60.0  # kill a checker after this many seconds without read progress


SETTINGS = Settings()


@dataclass
class FileCheck:
    """One regular file on its way through a scan: yielded by the walk, gets its
    mime filled in by the worker, then handed to the checker."""
    path: str
    size: int
    mtime: int
    mime: str | None = None

    @classmethod
    def from_stat(cls, path: str, st: os.stat_result) -> "FileCheck":
        return cls(path, st.st_size, int(st.st_mtime))

    def result(self, checker: str, status: Status, detail: str, seconds: float) -> "FileResult":
        assert self.mime is not None, "result() before mime was filled in"
        return FileResult(self.path, self.size, self.mtime, self.mime, checker, status, detail,
                          round(seconds, 3), int(time.time()))


@dataclass(frozen=True)
class FileResult:
    """One row of the results table; field order is the column order."""
    path: str
    size: int
    mtime: int
    mime: str
    checker: str
    status: Status
    detail: str
    seconds: float
    checked_at: int


# a checker only reads the FileCheck (mime is set by then) and reports back
Checker = Callable[[FileCheck], tuple[Status, str]]


def mime_of(path: str) -> str:
    # libmagic handles aren't thread safe -> one per thread
    m = getattr(_tls, "magic", None)
    if m is None:
        m = _tls.magic = magic.Magic(mime=True)
    try:
        return str(m.from_file(path))
    except Exception as e:  # noqa: BLE001
        return f"error/{type(e).__name__}"


# --------------------------------------------------------------------------
# helpers

class CheckTimeout(Exception):
    pass


_children: set["subprocess.Popen[bytes]"] = set()
_children_lock = threading.Lock()


def tree_rchar(pid: int) -> int | None:
    """Bytes read via read()-like syscalls by pid and its live descendants,
    or None once pid is gone. Any change means the checker is progressing."""
    total, todo = 0, [pid]
    while todo:
        q = todo.pop()
        try:
            with open(f"/proc/{q}/io") as f:
                for line in f:
                    if line.startswith("rchar:"):
                        total += int(line.split()[1])
                        break
            for tid in os.listdir(f"/proc/{q}/task"):
                with open(f"/proc/{q}/task/{tid}/children") as f:
                    todo.extend(int(c) for c in f.read().split())
        except (OSError, ValueError):
            if q == pid:
                return None
    return total


def run(cmd: list[str], discard_stdout: bool = False) -> tuple[int, str]:
    """Run cmd -> (returncode, stdout+stderr), or only stderr with discard_stdout.
    Raises CheckTimeout if the process tree stops reading for SETTINGS.stall
    seconds. There is no other deadline: decode cost scales with pixels, not
    bytes (4K HEVC can run <1.5 MiB/s per job), so only a stalled reader is
    killed. Children are tracked so an interrupt can kill them instead of
    orphaning them."""
    # own process group, so a kill also reaches grandchildren that would
    # otherwise hold the output pipe open
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL if discard_stdout else subprocess.PIPE,
                         stderr=subprocess.PIPE if discard_stdout else subprocess.STDOUT,
                         process_group=0)
    with _children_lock:
        _children.add(p)
    stall = SETTINGS.stall
    poll = max(1.0, min(15.0, stall / 4))
    last_io, last_change = None, time.monotonic()
    try:
        while True:
            try:
                # re-calling communicate after TimeoutExpired is supported and
                # keeps already-collected output
                out, err = p.communicate(timeout=poll)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            io = tree_rchar(p.pid)
            if io is None or io != last_io:
                last_io, last_change = io, now
            elif now - last_change >= stall:
                raise CheckTimeout(f"stalled: no read progress for {now - last_change:.0f}s "
                                   f"({human(io)} read)")
    except BaseException:
        kill_tree(p)
        p.communicate()
        raise
    finally:
        with _children_lock:
            _children.discard(p)
    data = err if discard_stdout else out
    return p.returncode, (data or b"").decode("utf-8", "replace")


def kill_tree(p: "subprocess.Popen[bytes]") -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def kill_children() -> None:
    with _children_lock:
        for p in list(_children):
            kill_tree(p)


def tail(text: str, n: int = 6) -> str:
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return " | ".join(lines[-n:])[:1000]


# --------------------------------------------------------------------------
# checkers: Checker = fn(FileCheck) -> (status, detail)

# lines ffmpeg prints that say nothing about the file's integrity:
# - the null muxer complaining about container timestamp ordering
# - "Last message repeated N times" (any real message it follows is kept)
FFMPEG_NOISE = re.compile(r"non monotonically increasing dts to muxer|Last message repeated \d+ times")
FFMPEG_FATAL = re.compile(r"ended prematurely|truncat|invalid data|corrupt|moov atom not found"
                          r"|error while decoding|header missing|error submitting packet|crc|checksum", re.I)


def ffmpeg_decode(path: str, *extra: str) -> tuple[int, str]:
    return run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", str(SETTINGS.threads),
                "-i", path, *extra, "-f", "null", "-"])


def chk_media(f: FileCheck) -> tuple[Status, str]:
    # full decode of every audio/video stream (demux alone misses bit flips)
    rc, out = ffmpeg_decode(f.path, "-map", "0:v?", "-map", "0:a?")
    real = "\n".join(l for l in out.splitlines() if l.strip() and not FFMPEG_NOISE.search(l))
    if rc != 0:
        return "fail", tail(real or out)
    if real:
        return ("fail" if FFMPEG_FATAL.search(real) else "warn"), "ffmpeg: " + tail(real, 3)
    return "ok", "decoded"


VOBSUB_FILEPOS = re.compile(rb"filepos:\s*([0-9a-fA-F]+)")
MPEG_PACK = b"\x00\x00\x01\xba"


def vobsub_idx(path: str) -> str | None:
    base = os.path.splitext(path)[0]
    return next((base + e for e in (".idx", ".IDX", ".Idx") if os.path.exists(base + e)), None)


def chk_vobsub(f: FileCheck) -> tuple[Status, str]:
    # DVD subtitle .sub: an MPEG-PS of subtitle packets only. There are no
    # checksums and ffmpeg's dvd_subtitle decoder accepts garbage silently, so
    # the only real check is that every packet offset listed in the sibling .idx
    # lands on a pack header (catches truncation, shifted bytes, mismatched
    # idx/sub). Bit flips inside subtitle bitmaps stay undetectable.
    idx = vobsub_idx(f.path)
    if idx is None:
        return "error", "VobSub without .idx: contents not validated"
    with open(idx, "rb") as fh:
        offs = [int(m, 16) for m in VOBSUB_FILEPOS.findall(fh.read())]
    if not offs:
        return "error", f"{os.path.basename(idx)} lists no packets: contents not validated"
    past_end, bad = [], []
    with open(f.path, "rb") as fh:
        for o in offs:
            if o + len(MPEG_PACK) > f.size:
                past_end.append(o)
                continue
            fh.seek(o)
            if fh.read(len(MPEG_PACK)) != MPEG_PACK:
                bad.append(o)
    if past_end:
        return "fail", (f"truncated: {len(past_end)}/{len(offs)} idx offsets past end of file "
                        f"(size {f.size}, first missing at {min(past_end)})")
    if bad:
        return "fail", (f"{len(bad)}/{len(offs)} idx offsets not on an MPEG pack header "
                        f"(first at {bad[0]}); damaged or mismatched .idx/.sub")
    return "ok", f"{len(offs)} idx offsets valid (no payload checksums)"


def chk_flac(f: FileCheck) -> tuple[Status, str]:
    rc, out = run(["flac", "-t", "-s", "-w", f.path])
    return ("ok", "md5 verified") if rc == 0 else ("fail", tail(out))


# Linearization ("fast web view") hint tables are optional indexing data that
# many producers write wrong; mismatches there say nothing about page content.
QPDF_LINEARIZATION = re.compile(r"hint table|computed list|shared identifier entries|linearized file"
                                r"|nshared_total|first page object offset mismatch"
                                r"|end of first page section|object count mismatch for page")


def chk_pdf(f: FileCheck) -> tuple[Status, str]:
    rc, out = run(["qpdf", "--check", f.path])
    if rc == 0:
        return "ok", ""
    if rc == 3:
        w = [l.split(": ", 2)[-1] for l in out.splitlines() if "WARNING" in l]
        real = [l for l in w if not QPDF_LINEARIZATION.search(l)]
        if not real:
            return "ok", f"{len(w)} linearization hint-table warnings ignored"
        return "warn", f"repaired/damaged ({len(real)} qpdf warnings): " + " | ".join(real[:3])[:900]
    if "password" in out.lower() or "encrypt" in out.lower():
        return "error", "encrypted: " + tail(out, 2)
    return "fail", tail(out)


def chk_7z(f: FileCheck) -> tuple[Status, str]:
    # dummy password so encrypted archives fail fast instead of prompting
    rc, out = run(["7zz", "t", "-bd", "-y", "-pNASVERIFY_DUMMY", f.path])
    if rc == 0:
        m = re.search(r"^Files: (\d+)", out, re.M)
        return "ok", f"{m.group(1)} files CRC ok" if m else "ok"
    low = out.lower()
    if "wrong password" in low or "encrypted" in low:
        return "error", "encrypted (cannot verify contents)"
    if rc == 1:
        return "warn", tail(out)
    return "fail", tail(out)


def chk_zip(f: FileCheck) -> tuple[Status, str]:
    """stdlib zipfile first: ~25% less CPU than 7zz and copes with prepended
    data (py2exe library.zip, SFX stubs) that 7-Zip refuses. Falls back to
    7zz only for archives zipfile can't open or compression it doesn't know."""
    import zipfile
    import zlib
    try:
        z = zipfile.ZipFile(f.path)
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        st, det = chk_7z(f)
        return st, "zipfile can't open; 7zz: " + det
    with z:
        infos = z.infolist()
        if any(i.flag_bits & 0x1 for i in infos):
            return "error", "encrypted (cannot verify contents)"
        for info in infos:
            if info.is_dir():
                continue
            try:
                with z.open(info) as member:  # CRC is verified when the member is read to EOF
                    while member.read(CHUNK):
                        pass
            except NotImplementedError:
                st, det = chk_7z(f)  # e.g. Deflate64, PPMd
                return st, "unsupported method; 7zz: " + det
            except (zipfile.BadZipFile, zlib.error, EOFError) as e:
                return "fail", f"{info.filename}: {type(e).__name__}: {e}"[:500]
    return "ok", f"{len(infos)} members CRC ok"


def chk_rar(f: FileCheck) -> tuple[Status, str]:
    # unar's lsar: free (LGPL) RAR 1.5-5 decoder; 7-Zip's RAR codec is unfree
    rc, out = run(["lsar", "-t", "-p", "NASVERIFY_DUMMY", f.path])
    m = re.search(r"(\d+) passed, (\d+) failed", out)
    if rc == 0 and m and m.group(2) == "0":
        return "ok", f"{m.group(1)} members checksum ok"
    if "password" in out.lower() or "encrypt" in out.lower():
        return "error", "encrypted (cannot verify contents)"
    bad = [l for l in out.splitlines() if re.search(r"failed!|error", l, re.I)]
    return "fail", " | ".join(bad[:3])[:900] or tail(out)


def _simple(cmd: list[str]) -> Checker:
    def chk(f: FileCheck) -> tuple[Status, str]:
        rc, out = run(cmd + [f.path])
        return ("ok", "") if rc == 0 else ("fail", tail(out))
    return chk


chk_gzip = _simple(["gzip", "-t"])
chk_xz = _simple(["xz", "-t"])
chk_bz2 = _simple(["bzip2", "-t"])
chk_zstd = _simple(["zstd", "-q", "-t"])
chk_lzip = _simple(["lzip", "-t"])


def chk_tar(f: FileCheck) -> tuple[Status, str]:
    # tar only checksums headers; reading every member at least proves framing
    rc, err = run(["tar", "-xOf", f.path], discard_stdout=True)
    if rc == 0:
        return "ok", "headers ok, members readable"
    return "fail", tail(err)


def chk_jpeg(f: FileCheck) -> tuple[Status, str]:
    # jpeginfo catches structural damage/truncation; libjpeg is very tolerant of
    # bit flips in entropy data, ffmpeg's mjpeg decoder reports them.
    rc, out = run(["jpeginfo", "-c", f.path])
    if "ERROR" in out or "Premature end" in out:
        return "fail", "jpeginfo: " + tail(out, 2)
    rc2, out2 = ffmpeg_decode(f.path)
    if rc2 != 0 or out2.strip():
        return "fail", "decode errors: " + tail(out2, 3)
    # non-zero rc without an ERROR line: jpeginfo unhappy in a way we don't parse
    if rc != 0 or "WARNING" in out:
        return "warn", f"jpeginfo rc={rc}: " + tail(out, 2)
    return "ok", "jpeginfo+decode"


def chk_png(f: FileCheck) -> tuple[Status, str]:
    rc, out = run(["pngcheck", "-q", f.path])
    if rc == 0:
        return "ok", "chunk CRCs ok"
    # pngcheck is strict about some odd-but-valid files; pillow decides between
    # warn (decodes anyway) and fail (pillow agrees it's broken)
    st, det = chk_pillow(f)
    if st == "ok":
        return "warn", "pngcheck: " + tail(out, 2) + " (pillow decodes ok)"
    return "fail", "pngcheck: " + tail(out, 2) + f"; pillow {st}: {det}"


def chk_pillow(f: FileCheck) -> tuple[Status, str]:
    try:
        with Image.open(f.path) as im:
            im.verify()
        with Image.open(f.path) as im:
            n = getattr(im, "n_frames", 1)
            for i in range(n):  # decode every frame of gifs/tiffs
                im.seek(i)
                im.load()
            return "ok", f"{im.format} {im.size[0]}x{im.size[1]}" + (f" {n}fr" if n > 1 else "")
    except UnidentifiedImageError:
        return chk_magick(f)
    except Exception as e:  # noqa: BLE001
        return "fail", f"{type(e).__name__}: {e}"[:500]


def chk_magick(f: FileCheck) -> tuple[Status, str]:
    rc, out = run(["magick", "-regard-warnings", f.path, "null:"])
    return ("ok", "imagemagick decode") if rc == 0 else ("fail", tail(out, 3))


def chk_svg(f: FileCheck) -> tuple[Status, str]:
    import xml.etree.ElementTree as ET
    try:
        ET.parse(f.path)
        return "ok", "xml parses"
    except ET.ParseError as e:
        return "fail", f"xml: {e}"


def chk_pe(f: FileCheck) -> tuple[Status, str]:
    import pefile
    try:
        pe = pefile.PE(f.path, fast_load=False)
    except pefile.PEFormatError as e:
        return "fail", f"PE parse: {e}"
    notes: list[str] = []
    status: Status = "ok"
    for w in pe.get_warnings():
        if "suspicious" in w.lower() or "invalid" in w.lower():
            notes.append(w[:120])
    for s in pe.sections:
        end = s.PointerToRawData + s.SizeOfRawData
        if s.SizeOfRawData and end > f.size:
            status = "fail"
            notes.append(f"section {s.Name.rstrip(bytes(1)).decode(errors='replace')} past EOF (truncated)")
    # Authenticode: digest covers (almost) the whole file -> strong check
    sec = pe.OPTIONAL_HEADER.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]]
    if sec.VirtualAddress and sec.Size:
        if sec.VirtualAddress + sec.Size > f.size:
            status = "fail"
            notes.append("signature block past EOF (truncated)")
        else:
            rc, out = run(["osslsigncode", "verify", "-in", f.path])
            cur = re.search(r"Current message digest\s*:\s*(\S+)", out)
            calc = re.search(r"Calculated message digest\s*:\s*(\S+)", out)
            if cur and calc:
                if cur.group(1) == calc.group(1):
                    notes.insert(0, "authenticode digest OK")
                else:
                    status = "fail"
                    notes.insert(0, "authenticode digest MISMATCH")
            else:
                notes.append("signed, digest not parsed: " + tail(out, 2))
    elif pe.OPTIONAL_HEADER.CheckSum:
        if pe.OPTIONAL_HEADER.CheckSum == pe.generate_checksum():
            notes.insert(0, "PE checksum OK")
        else:
            # lots of tooling writes bogus checksums; don't call it a failure
            if status == "ok":
                status = "warn"
            notes.insert(0, "PE checksum mismatch")
    else:
        notes.insert(0, "headers parsed (no checksum/signature)")
    pe.close()
    return status, "; ".join(notes)[:1000]


def chk_elf(f: FileCheck) -> tuple[Status, str]:
    from elftools.elf.elffile import ELFFile
    try:
        with open(f.path, "rb") as fh:
            elf = ELFFile(fh)
            for s in elf.iter_sections():
                if s["sh_type"] != "SHT_NOBITS" and s["sh_offset"] + s["sh_size"] > f.size:
                    return "fail", f"section {s.name} past EOF"
            return "ok", f"{elf['e_machine']} {elf.num_sections()} sections"
    except Exception as e:  # noqa: BLE001
        return "fail", f"{type(e).__name__}: {e}"[:500]


def chk_ole(f: FileCheck) -> tuple[Status, str]:
    import olefile
    try:
        if not olefile.isOleFile(f.path):
            return "fail", "not an OLE file"
        with olefile.OleFileIO(f.path) as ole:
            n = 0
            for entry in ole.listdir(streams=True, storages=False):
                with ole.openstream(entry) as s:
                    s.read()
                n += 1
        return "ok", f"{n} streams readable"
    except Exception as e:  # noqa: BLE001
        return "fail", f"{type(e).__name__}: {e}"[:500]


# --------------------------------------------------------------------------
# dispatch: exact mime first, then prefix

CHECKERS: list[tuple[str, Checker, list[str]]] = [  # (name, fn, exact mime types)
    ("qpdf", chk_pdf, ["application/pdf"]),
    ("flac", chk_flac, ["audio/flac", "audio/x-flac"]),
    ("jpeginfo", chk_jpeg, ["image/jpeg"]),
    ("pngcheck", chk_png, ["image/png"]),
    ("xml", chk_svg, ["image/svg+xml"]),
    ("gzip", chk_gzip, ["application/gzip", "application/x-gzip"]),
    ("xz", chk_xz, ["application/x-xz"]),
    ("bzip2", chk_bz2, ["application/x-bzip2"]),
    ("zstd", chk_zstd, ["application/zstd", "application/x-zstd"]),
    ("lzip", chk_lzip, ["application/x-lzip"]),
    ("tar", chk_tar, ["application/x-tar"]),
    ("zipfile", chk_zip, [
        "application/zip", "application/x-zip-compressed", "application/java-archive",
        "application/epub+zip", "application/vnd.android.package-archive",
        "application/x-chrome-extension"]),
    ("7zip", chk_7z, [
        "application/x-7z-compressed", "application/x-iso9660-image",
        "application/vnd.ms-cab-compressed", "application/x-lzh-compressed", "application/x-lha",
        "application/x-arj", "application/x-cpio", "application/x-rpm",
        "application/vnd.debian.binary-package", "application/x-xar", "application/x-apple-diskimage",
        "application/x-lzma", "application/x-compress", "application/x-archive",
        "application/x-qemu-disk", "application/x-virtualbox-vdi", "application/x-vhd",
        "application/x-ms-wim"]),
    ("lsar", chk_rar, ["application/x-rar", "application/vnd.rar", "application/x-rar-compressed"]),
    ("pefile", chk_pe, [
        "application/x-dosexec", "application/vnd.microsoft.portable-executable",
        "application/x-msdownload"]),
    ("elf", chk_elf, [
        "application/x-executable", "application/x-sharedlib", "application/x-pie-executable",
        "application/x-object", "application/x-coredump"]),
    ("olefile", chk_ole, [
        "application/x-ole-storage", "application/CDFV2", "application/msword",
        "application/vnd.ms-excel", "application/vnd.ms-powerpoint", "application/vnd.ms-outlook",
        "application/x-msi"]),
    ("ffmpeg", chk_media, [
        "application/ogg", "application/vnd.rn-realmedia", "application/x-matroska", "application/mxf"]),
]
EXACT: dict[str, tuple[str, Checker]] = {m: (name, fn) for name, fn, mimes in CHECKERS for m in mimes}
assert len(EXACT) == sum(len(c[2]) for c in CHECKERS), "mime type registered twice"

PREFIX: list[tuple[str, tuple[str, Checker]]] = [
    ("application/vnd.openxmlformats-officedocument.", ("zipfile", chk_zip)),
    ("application/vnd.oasis.opendocument.", ("zipfile", chk_zip)),
    ("video/", ("ffmpeg", chk_media)),
    ("audio/", ("ffmpeg", chk_media)),
    ("image/", ("pillow", chk_pillow)),
]


def pick_checker(path: str, mime: str) -> tuple[str, Checker | None]:
    """-> (name, fn), fn None when no checker handles this type."""
    # VobSub .sub is detected as video/mpeg but holds no audio/video streams.
    # A sibling .idx also claims it, so a .sub whose header is damaged (and no
    # longer sniffs as MPEG) still fails instead of passing as unchecked.
    if path.lower().endswith(".sub") and (mime == "video/mpeg" or vobsub_idx(path)):
        return ("vobsub", chk_vobsub)
    if mime in EXACT:
        return EXACT[mime]
    for pre, c in PREFIX:
        if mime.startswith(pre):
            return c
    return ("none", None)


# --------------------------------------------------------------------------
# per-file work

def check_file(f: FileCheck) -> FileResult:
    started = time.monotonic()
    f.mime = mime = mime_of(f.path) if f.size else "error/empty"
    name, status, detail = run_checker(f, mime)
    return f.result(name, status, detail, time.monotonic() - started)


def run_checker(f: FileCheck, mime: str) -> tuple[str, Status, str]:
    """-> (checker name, status, detail)."""
    if mime == "error/empty":
        return "none", "error", "zero-byte file"
    if mime.startswith("error/"):
        return "none", "error", "mime detection failed"
    name, fn = pick_checker(f.path, mime)
    if fn is None:
        return name, "unchecked", ""
    try:
        status, detail = fn(f)
    except CheckTimeout as e:
        return name, "error", f"timeout: {e}"
    except OSError as e:
        # an I/O error reading the file is exactly what we're hunting for
        return name, "fail", f"I/O error: {e}"
    except Exception as e:  # noqa: BLE001
        return name, "error", f"{type(e).__name__}: {e}"[:500]
    return name, status, detail


SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
  path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, mime TEXT, checker TEXT,
  status TEXT, detail TEXT, seconds REAL, checked_at INTEGER);
CREATE INDEX IF NOT EXISTS results_status ON results(status);
CREATE INDEX IF NOT EXISTS results_mime ON results(mime);
"""

COLUMNS = [c.name for c in fields(FileResult)]
INSERT = f"INSERT OR REPLACE INTO results ({','.join(COLUMNS)}) VALUES ({','.join('?' * len(COLUMNS))})"


def db_text(v: str) -> str:
    """Filenames that aren't valid UTF-8 arrive as str with lone surrogates
    (surrogateescape), which SQLite refuses. Store raw bytes as \\xNN escapes
    instead; lossy for exotic names but readable and stable for resume.
    Valid UTF-8 round-trips unchanged."""
    return v.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def open_db(path: str) -> sqlite3.Connection:
    """Autocommit + WAL so several scans can share one DB: every INSERT is its
    own transaction, holding the write lock for microseconds; WAL with
    synchronous=NORMAL makes those commits cheap (no fsync each) and lets
    readers run alongside the writer. A writer that does collide waits up to
    `timeout` seconds instead of failing."""
    db = sqlite3.connect(path, timeout=60, autocommit=True)
    try:
        # persistent: the first open converts (needs a moment with no other
        # user), every later open is a no-op even with other writers attached
        db.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError as e:
        print(f"[db] could not switch to WAL ({e}); continuing in the current mode", file=sys.stderr)
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    return db


def walk(roots: Sequence[str], excludes: set[str],
         on_error: Callable[[OSError], None]) -> Iterator[FileCheck]:
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
            dirnames[:] = sorted(d for d in dirnames if d not in excludes)
            for fn in sorted(filenames):
                p = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(p)
                except OSError as e:
                    on_error(e)
                    continue
                if stat.S_ISREG(st.st_mode):
                    yield FileCheck.from_stat(p, st)


def under_roots(roots: Sequence[str] | None) -> tuple[str, list[str | int]]:
    """-> (SQL condition, params) matching paths that are one of roots or inside
    one. Compares whole path components, so /a/Video does not match /a/Video2,
    and uses substr instead of LIKE so '_' and '%' in names are literal."""
    if not roots:
        return "1", []
    conds: list[str] = []
    params: list[str | int] = []
    for r in roots:
        r = db_text(os.path.abspath(r))
        pre = r.rstrip("/") + "/"
        conds.append("(path = ? OR substr(path, 1, ?) = ?)")
        params += [r, len(pre), pre]
    return "(" + " OR ".join(conds) + ")", params


def retry_targets(db: sqlite3.Connection, roots: Sequence[str],
                  statuses: Sequence[Status]) -> Iterator[FileCheck]:
    """Files under roots whose stored status is in statuses, straight from the
    DB: no walk, so new files are not picked up. Rows whose path no longer
    exists are marked gone (for `prune`); rows that exist but are not a regular
    file (a walk-error directory) or can't be stat'ed are reported and skipped.
    A non-UTF-8 name stored escaped also reads as missing and gets marked gone;
    the next normal scan re-adds it."""
    cond, params = under_roots(roots)
    marks = ",".join("?" * len(statuses))
    rows = db.execute(f"SELECT path FROM results WHERE {cond} AND status IN ({marks}) ORDER BY path",
                      [*params, *statuses]).fetchall()
    for (p,) in rows:
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            db.execute("UPDATE results SET status='gone', detail='file no longer exists', checked_at=?"
                       " WHERE path=?", [int(time.time()), p])
            print(f"\r\033[K[gone] {p}", file=sys.stderr)
            continue
        except OSError as e:
            print(f"\r\033[K[retry skip] {p}: {e.strerror}", file=sys.stderr)
            continue
        if not stat.S_ISREG(st.st_mode):
            print(f"\r\033[K[retry skip] {p}: not a regular file", file=sys.stderr)
            continue
        yield FileCheck.from_stat(p, st)


def human(n: float) -> str:
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024:
            return f"{n:.0f} B" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PiB"


def cmd_scan(args: argparse.Namespace) -> None:
    db = open_db(args.db)
    known: dict[str, tuple[int, int]] = {}
    if not args.recheck and not args.retry:
        # gone rows are not "known": a file that comes back gets checked again
        for p, s, m in db.execute("SELECT path,size,mtime FROM results WHERE status != 'gone'"):
            known[p] = (s, m)

    def save(r: FileResult) -> None:
        try:
            db.execute(INSERT, [db_text(v) if isinstance(v, str) else v for v in astuple(r)])
        except Exception as e:  # noqa: BLE001 - never let one row kill a multi-hour scan
            print(f"\r\033[K[DB ERROR] {r.path}: {type(e).__name__}: {e}", file=sys.stderr)

    def on_error(e: OSError) -> None:
        p = str(e.filename)
        print(f"\n[walk error] {p}: {e}", file=sys.stderr)
        save(FileResult(path=p, size=0, mtime=0, mime="error/walk", checker="walk", status="error",
                        detail=f"walk: {e}", seconds=0, checked_at=int(time.time())))

    counts: dict[Status, int] = {}
    done = skipped = 0
    bytes_done = 0
    scan_start = time.monotonic()
    last_print = 0.0

    def record(r: FileResult) -> None:
        nonlocal done, bytes_done
        save(r)
        done += 1
        bytes_done += r.size
        counts[r.status] = counts.get(r.status, 0) + 1
        if r.status in ("fail", "error") or (args.verbose and r.status == "warn"):
            print(f"\r\033[K[{r.status.upper()}] {r.path}  ({r.mime}, {r.checker}): {r.detail}",
                  file=sys.stderr)

    def progress(force: bool = False) -> None:
        nonlocal last_print
        now = time.monotonic()
        if not force and now - last_print < 1:
            return
        last_print = now
        el = now - scan_start
        rate = bytes_done / el if el else 0
        c = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"\r\033[K{done} checked, {skipped} skipped, {human(bytes_done)} @ {human(rate)}/s  {c}",
              end="", file=sys.stderr, flush=True)

    max_pending = args.jobs * 4
    ex = cf.ThreadPoolExecutor(args.jobs)
    pending: set[cf.Future[FileResult]] = set()
    interrupted = False
    try:
        if args.retry:
            files = retry_targets(db, args.roots, args.retry)
        else:
            files = walk(args.roots, set(args.exclude), on_error)
        for f in files:
            if known.get(db_text(f.path)) == (f.size, f.mtime):
                skipped += 1
                progress()
                continue
            pending.add(ex.submit(check_file, f))
            if len(pending) >= max_pending:
                fin, pending = cf.wait(pending, return_when=cf.FIRST_COMPLETED)
                for fut in fin:
                    record(fut.result())
                progress()
        for fut in cf.as_completed(pending):  # iterates a copy
            pending.discard(fut)
            record(fut.result())
            progress()
    except KeyboardInterrupt:
        # checkers run in their own process groups, so Ctrl-C only reached us.
        # Keep results that finished before we kill the rest; killed files are
        # simply re-checked next run.
        interrupted = True
        finished = [fut for fut in pending if fut.done() and not fut.cancelled()]
        kill_children()
        ex.shutdown(wait=False, cancel_futures=True)
        for fut in finished:
            record(fut.result())
    else:
        ex.shutdown()
    progress(force=True)
    print(file=sys.stderr)
    if interrupted:
        print("Interrupted - progress saved; re-run the same command to resume.", file=sys.stderr)
    report(db)
    if interrupted:
        sys.stdout.flush()
        os._exit(130)  # don't wait on worker threads still running checkers


def report(db: sqlite3.Connection, list_statuses: Sequence[Status] = (),
           roots: Sequence[str] | None = None) -> None:
    cond, params = under_roots(roots)
    rows = db.execute(f"""
        SELECT mime, checker, COUNT(*), SUM(size),
               SUM(status='ok'), SUM(status='warn'), SUM(status='fail'),
               SUM(status='error'), SUM(status='unchecked')
        FROM results WHERE {cond} AND status != 'gone'
        GROUP BY mime, checker ORDER BY COUNT(*) DESC""", params).fetchall()
    hdr = ("MIME", "CHECKER", "FILES", "SIZE", "OK", "WARN", "FAIL", "ERROR", "UNCHECKED")
    w = max([len(hdr[0])] + [len(r[0]) for r in rows])
    fmt = f"{{:<{w}}}  {{:<9}} {{:>8}} {{:>11}} {{:>8}} {{:>6}} {{:>6}} {{:>6}} {{:>9}}"
    print("\n" + fmt.format(*hdr))
    print("-" * (w + 72))
    tot = [0] * 7
    for mime, chk, n, sz, ok, wa, fa, er, ro in rows:
        print(fmt.format(mime, chk, n, human(sz or 0), ok, wa, fa, er, ro))
        for i, v in enumerate((n, sz or 0, ok, wa, fa, er, ro)):
            tot[i] += v
    print("-" * (w + 72))
    print(fmt.format("TOTAL", "", tot[0], human(tot[1]), *tot[2:]))
    print("\nUNCHECKED = no content checker for that mime type; file was not read.")
    if tot[4] or tot[5]:
        print(f"{tot[4]} failures / {tot[5]} errors. List them with: nas-verify report --failures")
    if tot[3]:
        print(f"{tot[3]} warnings. List them with: nas-verify report --warnings")
    gone = db.execute(f"SELECT COUNT(*) FROM results WHERE {cond} AND status = 'gone'", params).fetchone()[0]
    if gone:
        print(f"{gone} rows marked gone (file deleted), not counted above. Remove them with: nas-verify prune")
    if list_statuses:
        marks = ",".join("?" * len(list_statuses))
        print()
        for p, mime, chk, stt, det in db.execute(
                f"SELECT path,mime,checker,status,detail FROM results"
                f" WHERE {cond} AND status IN ({marks}) ORDER BY status, mime, path",
                [*params, *list_statuses]):
            print(f"[{stt.upper()}] {p}\n    {mime} via {chk}: {det}")


def cmd_prune(db: sqlite3.Connection, roots: Sequence[str]) -> None:
    """Delete rows marked gone. Does not look at the filesystem."""
    cond, params = under_roots(roots)
    n = db.execute(f"DELETE FROM results WHERE {cond} AND status = 'gone'", params).rowcount
    print(f"pruned {n} gone rows")


def main() -> None:
    global SETTINGS
    ap = argparse.ArgumentParser(prog="nas-verify", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="walk ROOTs and check files")
    s.add_argument("roots", nargs="+")
    s.add_argument("--db", default="nas-verify.sqlite")
    s.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 4))
    again = s.add_mutually_exclusive_group()
    again.add_argument("--recheck", action="store_true", help="ignore previous results, check everything")
    again.add_argument("--retry", action="append", metavar="STATUS", choices=STATUSES,
                       help="only re-check files under ROOTs whose stored status is STATUS; no walk, "
                            "new files are not picked up (repeatable: --retry fail --retry error)")
    s.add_argument("--exclude", action="append", default=[".zfs", ".snapshot", "@eaDir", "$RECYCLE.BIN"],
                   help="directory names to skip (repeatable)")
    s.add_argument("--stall", type=float, default=Settings.stall,
                   help=f"kill a checker that has read nothing for this many seconds (default {Settings.stall:g})")
    s.add_argument("-v", "--verbose", action="store_true", help="also print warnings as they happen")

    r = sub.add_parser("report", help="summarize an existing DB")
    r.add_argument("--db", default="nas-verify.sqlite")
    r.add_argument("--failures", action="store_true", help="list every fail/error")
    r.add_argument("--warnings", action="store_true", help="list every warn")
    r.add_argument("roots", nargs="*", help="limit report to these path prefixes")

    pr = sub.add_parser("prune", help="delete rows marked gone (by --retry); does not touch the filesystem")
    pr.add_argument("--db", default="nas-verify.sqlite")
    pr.add_argument("roots", nargs="*", help="limit to these path prefixes")

    args = ap.parse_args()
    if args.cmd == "scan":
        args.roots = [os.path.abspath(p) for p in args.roots]
        SETTINGS = Settings(threads=max(1, (os.cpu_count() or 4) // args.jobs), stall=args.stall)
        cmd_scan(args)
    elif args.cmd == "prune":
        cmd_prune(open_db(args.db), args.roots)
    else:
        db = open_db(args.db)
        listed: list[Status] = []
        if args.failures:
            listed += ["fail", "error"]
        if args.warnings:
            listed.append("warn")
        report(db, list_statuses=listed, roots=args.roots)


if __name__ == "__main__":
    main()
