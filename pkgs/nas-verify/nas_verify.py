#!/usr/bin/env python3
"""
nas-verify: walk directory trees and loosely verify that every file still
opens / decodes. Results go into a SQLite DB so runs are resumable and
reportable.

  nas-verify scan  [opts] ROOT [ROOT...]
  nas-verify report [--db DB] [--failures] [--warnings]

Status meanings:
  ok         content checker ran and was happy
  warn       checker ran and complained, but the file may be usable; needs a human look
  fail       checker says the content is damaged / unreadable
  error      contents could not be checked: checker crashed or timed out, file is
             encrypted or zero bytes, directory could not be walked, mime detection failed
  unchecked  no content checker for this type; the file is not read at all
"""
import argparse
import concurrent.futures as cf
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

import magic
import pillow_heif
from PIL import Image, UnidentifiedImageError

Image.MAX_IMAGE_PIXELS = None
pillow_heif.register_heif_opener()

CHUNK = 4 * 1024 * 1024
_tls = threading.local()


def mime_of(path):
    # libmagic handles aren't thread safe -> one per thread
    m = getattr(_tls, "magic", None)
    if m is None:
        m = _tls.magic = magic.Magic(mime=True)
    try:
        return m.from_file(path)
    except Exception as e:  # noqa: BLE001
        return f"error/{type(e).__name__}"


# --------------------------------------------------------------------------
# helpers

@dataclass(frozen=True)
class Ctx:
    """Per-file limits handed to every checker (and on to run())."""
    threads: int     # ffmpeg threads per job
    stall: float     # kill after this many seconds without read progress


class CheckTimeout(Exception):
    pass


_children = set()
_children_lock = threading.Lock()


def tree_rchar(pid):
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


def run(cmd, ctx, stdout=subprocess.PIPE, stderr=subprocess.STDOUT):
    """Run cmd -> (returncode, output). Raises CheckTimeout if the process tree
    stops reading for ctx.stall seconds.
    There is no size-based deadline: decode cost scales with pixels, not bytes
    (4K HEVC can run <1.5 MiB/s per job), so only a stalled reader is killed.
    Children are tracked so an interrupt can kill them instead of orphaning them."""
    # own process group, so a kill also reaches grandchildren that would
    # otherwise hold the output pipe open
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                         process_group=0)
    with _children_lock:
        _children.add(p)
    poll = max(1.0, min(15.0, ctx.stall / 4))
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
            elif now - last_change >= ctx.stall:
                raise CheckTimeout(f"stalled: no read progress for {now - last_change:.0f}s "
                                   f"({human(io)} read)")
    except BaseException:
        kill_tree(p)
        p.communicate()
        raise
    finally:
        with _children_lock:
            _children.discard(p)
    data = out if stdout == subprocess.PIPE else err
    return p.returncode, (data or b"").decode("utf-8", "replace")


def kill_tree(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def kill_children():
    with _children_lock:
        for p in list(_children):
            kill_tree(p)


def tail(text, n=6):
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return " | ".join(lines[-n:])[:1000]


# --------------------------------------------------------------------------
# checkers: fn(path, ctx) -> (status, detail)

# lines ffmpeg prints that say nothing about the file's integrity:
# - the null muxer complaining about container timestamp ordering
# - "Last message repeated N times" (any real message it follows is kept)
FFMPEG_NOISE = re.compile(r"non monotonically increasing dts to muxer|Last message repeated \d+ times")
FFMPEG_FATAL = re.compile(r"ended prematurely|truncat|invalid data|corrupt|moov atom not found"
                          r"|error while decoding|header missing|error submitting packet|crc|checksum", re.I)


def chk_media(path, ctx):
    # full decode of every audio/video stream (demux alone misses bit flips)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", str(ctx.threads), "-i", path,
           "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"]
    rc, out = run(cmd, ctx)
    real = "\n".join(l for l in out.splitlines() if l.strip() and not FFMPEG_NOISE.search(l))
    if rc != 0:
        return "fail", tail(real or out)
    if real:
        return ("fail" if FFMPEG_FATAL.search(real) else "warn"), "ffmpeg: " + tail(real, 3)
    return "ok", "decoded"


VOBSUB_FILEPOS = re.compile(rb"filepos:\s*([0-9a-fA-F]+)")
MPEG_PACK = b"\x00\x00\x01\xba"


def vobsub_idx(path):
    base = os.path.splitext(path)[0]
    return next((base + e for e in (".idx", ".IDX", ".Idx") if os.path.exists(base + e)), None)


def chk_vobsub(path, ctx):
    # DVD subtitle .sub: an MPEG-PS of subtitle packets only. There are no
    # checksums and ffmpeg's dvd_subtitle decoder accepts garbage silently, so
    # the only real check is that every packet offset listed in the sibling .idx
    # lands on a pack header (catches truncation, shifted bytes, mismatched
    # idx/sub). Bit flips inside subtitle bitmaps stay undetectable.
    idx = vobsub_idx(path)
    if idx is None:
        return "error", "VobSub without .idx: contents not validated"
    with open(idx, "rb") as f:
        offs = [int(m, 16) for m in VOBSUB_FILEPOS.findall(f.read())]
    if not offs:
        return "error", f"{os.path.basename(idx)} lists no packets: contents not validated"
    size = os.path.getsize(path)
    past_end, bad = [], []
    with open(path, "rb") as f:
        for o in offs:
            if o + len(MPEG_PACK) > size:
                past_end.append(o)
                continue
            f.seek(o)
            if f.read(len(MPEG_PACK)) != MPEG_PACK:
                bad.append(o)
    if past_end:
        return "fail", (f"truncated: {len(past_end)}/{len(offs)} idx offsets past end of file "
                        f"(size {size}, first missing at {min(past_end)})")
    if bad:
        return "fail", (f"{len(bad)}/{len(offs)} idx offsets not on an MPEG pack header "
                        f"(first at {bad[0]}); damaged or mismatched .idx/.sub")
    return "ok", f"{len(offs)} idx offsets valid (no payload checksums)"


def chk_flac(path, ctx):
    rc, out = run(["flac", "-t", "-s", "-w", path], ctx)
    return ("ok", "md5 verified") if rc == 0 else ("fail", tail(out))


# Linearization ("fast web view") hint tables are optional indexing data that
# many producers write wrong; mismatches there say nothing about page content.
QPDF_LINEARIZATION = re.compile(r"hint table|computed list|shared identifier entries|linearized file"
                                r"|nshared_total|first page object offset mismatch"
                                r"|end of first page section|object count mismatch for page")


def chk_pdf(path, ctx):
    rc, out = run(["qpdf", "--check", path], ctx)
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


def chk_7z(path, ctx):
    # dummy password so encrypted archives fail fast instead of prompting
    rc, out = run(["7zz", "t", "-bd", "-y", "-pNASVERIFY_DUMMY", path], ctx)
    if rc == 0:
        m = re.search(r"^Files: (\d+)", out, re.M)
        return "ok", f"{m.group(1)} files CRC ok" if m else "ok"
    low = out.lower()
    if "wrong password" in low or "encrypted" in low:
        return "error", "encrypted (cannot verify contents)"
    if rc == 1:
        return "warn", tail(out)
    return "fail", tail(out)


def chk_zip(path, ctx):
    """stdlib zipfile first: ~25% less CPU than 7zz and copes with prepended
    data (py2exe library.zip, SFX stubs) that 7-Zip refuses. Falls back to
    7zz only for archives zipfile can't open or compression it doesn't know."""
    import zipfile
    import zlib
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        st, det = chk_7z(path, ctx)
        return st, "zipfile can't open; 7zz: " + det
    with z:
        infos = z.infolist()
        if any(i.flag_bits & 0x1 for i in infos):
            return "error", "encrypted (cannot verify contents)"
        for info in infos:
            if info.is_dir():
                continue
            try:
                with z.open(info) as f:  # CRC is verified when the member is read to EOF
                    while f.read(CHUNK):
                        pass
            except NotImplementedError:
                st, det = chk_7z(path, ctx)  # e.g. Deflate64, PPMd
                return st, "unsupported method; 7zz: " + det
            except (zipfile.BadZipFile, zlib.error, EOFError) as e:
                return "fail", f"{info.filename}: {type(e).__name__}: {e}"[:500]
    return "ok", f"{len(infos)} members CRC ok"


def chk_rar(path, ctx):
    # unar's lsar: free (LGPL) RAR 1.5-5 decoder; 7-Zip's RAR codec is unfree
    rc, out = run(["lsar", "-t", "-p", "NASVERIFY_DUMMY", path], ctx)
    m = re.search(r"(\d+) passed, (\d+) failed", out)
    if rc == 0 and m and m.group(2) == "0":
        return "ok", f"{m.group(1)} members checksum ok"
    if "password" in out.lower() or "encrypt" in out.lower():
        return "error", "encrypted (cannot verify contents)"
    bad = [l for l in out.splitlines() if re.search(r"failed!|error", l, re.I)]
    return "fail", " | ".join(bad[:3])[:900] or tail(out)


def _simple(cmd):
    def f(path, ctx):
        rc, out = run(cmd + [path], ctx)
        return ("ok", "") if rc == 0 else ("fail", tail(out))
    return f


chk_gzip = _simple(["gzip", "-t"])
chk_xz = _simple(["xz", "-t"])
chk_bz2 = _simple(["bzip2", "-t"])
chk_zstd = _simple(["zstd", "-q", "-t"])
chk_lzip = _simple(["lzip", "-t"])


def chk_tar(path, ctx):
    # tar only checksums headers; reading every member at least proves framing
    rc, err = run(["tar", "-xOf", path], ctx, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if rc == 0:
        return "ok", "headers ok, members readable"
    return "fail", tail(err)


def chk_jpeg(path, ctx):
    # jpeginfo catches structural damage/truncation; libjpeg is very tolerant of
    # bit flips in entropy data, ffmpeg's mjpeg decoder reports them.
    rc, out = run(["jpeginfo", "-c", path], ctx)
    if "ERROR" in out or "Premature end" in out:
        return "fail", "jpeginfo: " + tail(out, 2)
    rc2, out2 = run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", str(ctx.threads), "-i", path,
                     "-f", "null", "-"], ctx)
    if rc2 != 0 or out2.strip():
        return "fail", "decode errors: " + tail(out2, 3)
    # non-zero rc without an ERROR line: jpeginfo unhappy in a way we don't parse
    if rc != 0 or "WARNING" in out:
        return "warn", f"jpeginfo rc={rc}: " + tail(out, 2)
    return "ok", "jpeginfo+decode"


def chk_png(path, ctx):
    rc, out = run(["pngcheck", "-q", path], ctx)
    if rc == 0:
        return "ok", "chunk CRCs ok"
    # pngcheck is strict about some odd-but-valid files; pillow decides between
    # warn (decodes anyway) and fail (pillow agrees it's broken)
    st, det = chk_pillow(path, ctx)
    if st == "ok":
        return "warn", "pngcheck: " + tail(out, 2) + " (pillow decodes ok)"
    return "fail", "pngcheck: " + tail(out, 2) + f"; pillow {st}: {det}"


def chk_pillow(path, ctx):
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            n = getattr(im, "n_frames", 1)
            for i in range(n):  # decode every frame of gifs/tiffs
                im.seek(i)
                im.load()
            return "ok", f"{im.format} {im.size[0]}x{im.size[1]}" + (f" {n}fr" if n > 1 else "")
    except UnidentifiedImageError:
        return chk_magick(path, ctx)
    except Exception as e:  # noqa: BLE001
        return "fail", f"{type(e).__name__}: {e}"[:500]


def chk_magick(path, ctx):
    rc, out = run(["magick", "-regard-warnings", path, "null:"], ctx)
    return ("ok", "imagemagick decode") if rc == 0 else ("fail", tail(out, 3))


def chk_svg(path, ctx):
    import xml.etree.ElementTree as ET
    try:
        ET.parse(path)
        return "ok", "xml parses"
    except ET.ParseError as e:
        return "fail", f"xml: {e}"


def chk_pe(path, ctx):
    import pefile
    size = os.path.getsize(path)
    try:
        pe = pefile.PE(path, fast_load=False)
    except pefile.PEFormatError as e:
        return "fail", f"PE parse: {e}"
    notes = []
    status = "ok"
    for w in pe.get_warnings():
        if "suspicious" in w.lower() or "invalid" in w.lower():
            notes.append(w[:120])
    for s in pe.sections:
        end = s.PointerToRawData + s.SizeOfRawData
        if s.SizeOfRawData and end > size:
            status = "fail"
            notes.append(f"section {s.Name.rstrip(bytes(1)).decode(errors='replace')} past EOF (truncated)")
    # Authenticode: digest covers (almost) the whole file -> strong check
    sec = pe.OPTIONAL_HEADER.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]]
    if sec.VirtualAddress and sec.Size:
        if sec.VirtualAddress + sec.Size > size:
            status = "fail"
            notes.append("signature block past EOF (truncated)")
        else:
            rc, out = run(["osslsigncode", "verify", "-in", path], ctx)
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


def chk_elf(path, ctx):
    from elftools.elf.elffile import ELFFile
    size = os.path.getsize(path)
    try:
        with open(path, "rb") as f:
            elf = ELFFile(f)
            for s in elf.iter_sections():
                if s["sh_type"] != "SHT_NOBITS" and s["sh_offset"] + s["sh_size"] > size:
                    return "fail", f"section {s.name} past EOF"
            return "ok", f"{elf['e_machine']} {elf.num_sections()} sections"
    except Exception as e:  # noqa: BLE001
        return "fail", f"{type(e).__name__}: {e}"[:500]


def chk_ole(path, ctx):
    import olefile
    try:
        if not olefile.isOleFile(path):
            return "fail", "not an OLE file"
        with olefile.OleFileIO(path) as ole:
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

CHECKERS = [  # (name, fn, exact mime types)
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
EXACT = {m: (name, fn) for name, fn, mimes in CHECKERS for m in mimes}
assert len(EXACT) == sum(len(c[2]) for c in CHECKERS), "mime type registered twice"

PREFIX = [
    ("application/vnd.openxmlformats-officedocument.", ("zipfile", chk_zip)),
    ("application/vnd.oasis.opendocument.", ("zipfile", chk_zip)),
    ("video/", ("ffmpeg", chk_media)),
    ("audio/", ("ffmpeg", chk_media)),
    ("image/", ("pillow", chk_pillow)),
]


def pick_checker(mime, path):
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

def check_file(path, st, args):
    started = time.monotonic()
    ctx = Ctx(args.threads, args.stall)
    mime = mime_of(path) if st.st_size else "error/empty"
    name, fn = ("none", None) if mime.startswith("error/") else pick_checker(mime, path)
    if mime == "error/empty":
        status, detail = "error", "zero-byte file"
    elif mime.startswith("error/"):
        status, detail = "error", "mime detection failed"
    elif fn is None:
        status, detail = "unchecked", ""
    else:
        try:
            status, detail = fn(path, ctx)
        except CheckTimeout as e:
            status, detail = "error", f"timeout: {e}"
        except OSError as e:
            # an I/O error reading the file is exactly what we're hunting for
            status, detail = "fail", f"I/O error: {e}"
        except Exception as e:  # noqa: BLE001
            status, detail = "error", f"{type(e).__name__}: {e}"[:500]
    return dict(path=path, size=st.st_size, mtime=int(st.st_mtime), mime=mime,
                checker=name, status=status, detail=detail,
                seconds=round(time.monotonic() - started, 3), checked_at=int(time.time()))


SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
  path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, mime TEXT, checker TEXT,
  status TEXT, detail TEXT, seconds REAL, checked_at INTEGER);
CREATE INDEX IF NOT EXISTS results_status ON results(status);
CREATE INDEX IF NOT EXISTS results_mime ON results(mime);
"""


def db_text(v):
    """Filenames that aren't valid UTF-8 arrive as str with lone surrogates
    (surrogateescape), which SQLite refuses. Store raw bytes as \\xNN escapes
    instead; lossy for exotic names but readable and stable for resume.
    Valid UTF-8 round-trips unchanged."""
    if not isinstance(v, str):
        return v
    return v.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


COLUMNS = ["path", "size", "mtime", "mime", "checker", "status", "detail", "seconds", "checked_at"]
INSERT = (f"INSERT OR REPLACE INTO results ({','.join(COLUMNS)}) "
          f"VALUES ({','.join(':' + c for c in COLUMNS)})")


def open_db(path):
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


def walk(roots, excludes, on_error):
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
                if not os.path.stat.S_ISREG(st.st_mode):
                    continue
                yield p, st


def under_roots(roots):
    """-> (SQL condition, params) matching paths that are one of roots or inside
    one. Compares whole path components, so /a/Video does not match /a/Video2,
    and uses substr instead of LIKE so '_' and '%' in names are literal."""
    if not roots:
        return "1", []
    conds, params = [], []
    for r in roots:
        r = db_text(os.path.abspath(r))
        pre = r.rstrip("/") + "/"
        conds.append("(path = ? OR substr(path, 1, ?) = ?)")
        params += [r, len(pre), pre]
    return "(" + " OR ".join(conds) + ")", params


def retry_targets(db, roots, statuses):
    """Files under roots whose stored status is in statuses, straight from the
    DB: no walk, so new files are not picked up. Rows whose path no longer
    stats as a regular file (deleted, a walk-error directory, or a non-UTF-8
    name stored escaped) are reported and skipped."""
    cond, params = under_roots(roots)
    marks = ",".join("?" * len(statuses))
    rows = db.execute(f"SELECT path FROM results WHERE {cond} AND status IN ({marks}) ORDER BY path",
                      params + list(statuses)).fetchall()
    for (p,) in rows:
        try:
            st = os.lstat(p)
        except OSError as e:
            print(f"\r\033[K[retry skip] {p}: {e.strerror}", file=sys.stderr)
            continue
        if not os.path.stat.S_ISREG(st.st_mode):
            print(f"\r\033[K[retry skip] {p}: not a regular file", file=sys.stderr)
            continue
        yield p, st


def human(n):
    for u in "B KiB MiB GiB TiB PiB".split():
        if abs(n) < 1024 or u == "PiB":
            return f"{n:.1f} {u}" if u != "B" else f"{n} B"
        n /= 1024


def cmd_scan(args):
    db = open_db(args.db)
    known = {}
    if not args.recheck and not args.retry:
        for p, s, m in db.execute("SELECT path,size,mtime FROM results"):
            known[p] = (s, m)

    def save(r):
        r = {k: db_text(v) for k, v in r.items()}
        try:
            db.execute(INSERT, r)
        except Exception as e:  # noqa: BLE001 - never let one row kill a multi-hour scan
            print(f"\r\033[K[DB ERROR] {r['path']}: {type(e).__name__}: {e}", file=sys.stderr)
        return r

    def on_error(e):
        p = getattr(e, "filename", "?")
        print(f"\n[walk error] {p}: {e}", file=sys.stderr)
        save(dict(path=str(p), size=0, mtime=0, mime="error/walk", checker="walk", status="error",
                  detail=f"walk: {e}", seconds=0, checked_at=int(time.time())))

    counts = {}
    done = skipped = 0
    bytes_done = 0
    t0 = time.monotonic()
    last_print = 0

    def record(r):
        nonlocal done, bytes_done
        r = save(r)
        done += 1
        bytes_done += r["size"]
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] in ("fail", "error") or (args.verbose and r["status"] == "warn"):
            print(f"\r\033[K[{r['status'].upper()}] {r['path']}  ({r['mime']}, {r['checker']}): {r['detail']}",
                  file=sys.stderr)
    def progress(force=False):
        nonlocal last_print
        now = time.monotonic()
        if not force and now - last_print < 1:
            return
        last_print = now
        el = now - t0
        rate = bytes_done / el if el else 0
        c = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"\r\033[K{done} checked, {skipped} skipped, {human(bytes_done)} @ {human(rate)}/s  {c}",
              end="", file=sys.stderr, flush=True)

    max_pending = args.jobs * 4
    ex = cf.ThreadPoolExecutor(args.jobs)
    pending = set()
    interrupted = False
    try:
        if args.retry:
            files = retry_targets(db, args.roots, args.retry)
        else:
            files = walk(args.roots, set(args.exclude), on_error)
        for p, st in files:
            if known.get(db_text(p)) == (st.st_size, int(st.st_mtime)):
                skipped += 1
                progress()
                continue
            pending.add(ex.submit(check_file, p, st, args))
            if len(pending) >= max_pending:
                fin, pending = cf.wait(pending, return_when=cf.FIRST_COMPLETED)
                for f in fin:
                    record(f.result())
                progress()
        for f in cf.as_completed(pending):  # iterates a copy
            pending.discard(f)
            record(f.result())
            progress()
    except KeyboardInterrupt:
        # checkers run in their own process groups, so Ctrl-C only reached us.
        # Keep results that finished before we kill the rest; killed files are
        # simply re-checked next run.
        interrupted = True
        finished = [f for f in pending if f.done() and not f.cancelled()]
        kill_children()
        ex.shutdown(wait=False, cancel_futures=True)
        for f in finished:
            record(f.result())
    else:
        ex.shutdown()
    progress(force=True)
    print(file=sys.stderr)
    if interrupted:
        print("Interrupted - progress saved; re-run the same command to resume.", file=sys.stderr)
    report(db, list_statuses=())
    if interrupted:
        sys.stdout.flush()
        os._exit(130)  # don't wait on worker threads still running checkers


def report(db, list_statuses=(), roots=None):
    cond, params = under_roots(roots)
    rows = db.execute(f"""
        SELECT mime, checker, COUNT(*), SUM(size),
               SUM(status='ok'), SUM(status='warn'), SUM(status='fail'),
               SUM(status='error'), SUM(status='unchecked')
        FROM results WHERE {cond} GROUP BY mime, checker ORDER BY COUNT(*) DESC""", params).fetchall()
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
    if list_statuses:
        marks = ",".join("?" * len(list_statuses))
        print()
        for p, mime, chk, stt, det in db.execute(
                f"SELECT path,mime,checker,status,detail FROM results"
                f" WHERE {cond} AND status IN ({marks}) ORDER BY status, mime, path",
                params + list(list_statuses)):
            print(f"[{stt.upper()}] {p}\n    {mime} via {chk}: {det}")


def main():
    ap = argparse.ArgumentParser(prog="nas-verify", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="walk ROOTs and check files")
    s.add_argument("roots", nargs="+")
    s.add_argument("--db", default="nas-verify.sqlite")
    s.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 4))
    again = s.add_mutually_exclusive_group()
    again.add_argument("--recheck", action="store_true", help="ignore previous results, check everything")
    again.add_argument("--retry", action="append", metavar="STATUS",
                       choices=["ok", "warn", "fail", "error", "unchecked"],
                       help="only re-check files under ROOTs whose stored status is STATUS; no walk, "
                            "new files are not picked up (repeatable: --retry fail --retry error)")
    s.add_argument("--exclude", action="append", default=[".zfs", ".snapshot", "@eaDir", "$RECYCLE.BIN"],
                   help="directory names to skip (repeatable)")
    s.add_argument("--stall", type=float, default=60,
                   help="kill a checker that has read nothing for this many seconds (default 60)")
    s.add_argument("-v", "--verbose", action="store_true", help="also print warnings as they happen")

    r = sub.add_parser("report", help="summarize an existing DB")
    r.add_argument("--db", default="nas-verify.sqlite")
    r.add_argument("--failures", action="store_true", help="list every fail/error")
    r.add_argument("--warnings", action="store_true", help="list every warn")
    r.add_argument("roots", nargs="*", help="limit report to these path prefixes")

    args = ap.parse_args()
    if args.cmd == "scan":
        args.roots = [os.path.abspath(p) for p in args.roots]
        args.threads = max(1, (os.cpu_count() or 4) // args.jobs)
        cmd_scan(args)
    else:
        db = open_db(args.db)
        st = (["fail", "error"] if args.failures else []) + (["warn"] if args.warnings else [])
        report(db, list_statuses=st, roots=args.roots)


if __name__ == "__main__":
    main()
