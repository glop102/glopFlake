#!/usr/bin/env python3
"""
nas-verify: walk directory trees and loosely verify that every file still
opens / decodes. Results go into a SQLite DB so runs are resumable and
reportable.

  nas-verify scan  [opts] ROOT [ROOT...]
  nas-verify report [--db DB] [--failures] [--warnings]

Status meanings:
  ok        content checker ran and was happy
  warn      checker ran, complained but file is likely usable (or encrypted)
  fail      checker says the content is damaged / unreadable
  error     the checker itself blew up or timed out
  readonly  no content checker for this type; all bytes were read without
            an I/O error, but contents are NOT validated
"""
import argparse
import concurrent.futures as cf
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time

import magic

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

class Ctx:
    def __init__(self, args, size, mime):
        self.mime = mime
        self.threads = max(1, (os.cpu_count() or 4) // args.jobs)
        # base timeout + time to stream the file at a pessimistic rate
        self.timeout = args.timeout + size / (args.min_rate * 1024 * 1024)


_children = set()
_children_lock = threading.Lock()


def run(cmd, ctx, stdout=subprocess.PIPE, stderr=subprocess.STDOUT):
    """Run cmd -> (returncode, output). Raises TimeoutExpired. Children are
    tracked so an interrupt can kill them instead of orphaning them."""
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
    with _children_lock:
        _children.add(p)
    try:
        out, err = p.communicate(timeout=ctx.timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise
    finally:
        with _children_lock:
            _children.discard(p)
    data = out if stdout == subprocess.PIPE else err
    return p.returncode, (data or b"").decode("utf-8", "replace")


def kill_children():
    with _children_lock:
        for p in list(_children):
            try:
                p.kill()
            except OSError:
                pass


def tail(text, n=6):
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return " | ".join(lines[-n:])[:1000]


def read_all(path, hasher=None):
    with open(path, "rb", buffering=0) as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            if hasher:
                hasher.update(b)


# --------------------------------------------------------------------------
# checkers: fn(path, ctx) -> (status, detail)

def chk_readonly(path, ctx):
    read_all(path)
    return "readonly", ""


def chk_empty(path, ctx):
    return "warn", "zero-byte file"


FFMPEG_FATAL = re.compile(r"ended prematurely|truncat|invalid data|corrupt|moov atom not found"
                          r"|error while decoding|header missing|error submitting packet|crc|checksum", re.I)


def chk_media(path, ctx):
    # full decode of every audio/video stream (demux alone misses bit flips)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", str(ctx.threads), "-i", path,
           "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"]
    rc, out = run(cmd, ctx)
    if rc != 0:
        return "fail", tail(out)
    if out.strip():
        n = len(out.strip().splitlines())
        st = "fail" if FFMPEG_FATAL.search(out) else "warn"
        return st, f"{n} ffmpeg error lines: " + tail(out, 3)
    return "ok", "decoded"


def chk_flac(path, ctx):
    rc, out = run(["flac", "-t", "-s", "-w", path], ctx)
    return ("ok", "md5 verified") if rc == 0 else ("fail", tail(out))


def chk_pdf(path, ctx):
    rc, out = run(["qpdf", "--check", path], ctx)
    if rc == 0:
        return "ok", ""
    if rc == 3:
        w = [l.split(": ", 2)[-1] for l in out.splitlines() if "WARNING" in l]
        return "warn", f"repaired/damaged ({len(w)} qpdf warnings): " + " | ".join(w[:3])[:900]
    if "password" in out.lower() or "encrypt" in out.lower():
        return "warn", "encrypted: " + tail(out, 2)
    return "fail", tail(out)


def chk_7z(path, ctx):
    # dummy password so encrypted archives fail fast instead of prompting
    rc, out = run(["7zz", "t", "-bd", "-y", "-pNASVERIFY_DUMMY", path], ctx)
    if rc == 0:
        m = re.search(r"^Files: (\d+)", out, re.M)
        return "ok", f"{m.group(1)} files CRC ok" if m else "ok"
    low = out.lower()
    if "wrong password" in low or "encrypted" in low:
        return "warn", "encrypted (cannot verify contents)"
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
            return "warn", "encrypted (cannot verify contents)"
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
        return "warn", "encrypted (cannot verify contents)"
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
    if "ERROR" in out:
        return "fail", "jpeginfo: " + tail(out, 2)
    if "Premature end" in out:
        return "fail", "truncated: " + tail(out, 2)
    rc2, out2 = run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-threads", str(ctx.threads), "-i", path,
                     "-f", "null", "-"], ctx)
    if rc2 != 0 or out2.strip():
        return "fail", "decode errors: " + tail(out2, 3)
    if "WARNING" in out:
        return "warn", "jpeginfo: " + tail(out, 2)
    return "ok", "jpeginfo+decode"


def chk_png(path, ctx):
    rc, out = run(["pngcheck", "-q", path], ctx)
    if rc == 0:
        return "ok", "chunk CRCs ok"
    # pngcheck is strict about some odd-but-valid files; confirm with pillow
    st, det = chk_pillow(path, ctx)
    if st == "ok":
        return "warn", "pngcheck: " + tail(out, 2) + " (pillow decodes ok)"
    return "fail", tail(out, 2)


_pillow_ready = False


def _pillow():
    global _pillow_ready
    from PIL import Image, ImageFile
    if not _pillow_ready:
        Image.MAX_IMAGE_PIXELS = None
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass
        _pillow_ready = True
    return Image


def chk_pillow(path, ctx):
    Image = _pillow()
    from PIL import UnidentifiedImageError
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
            for s in elf.iter_sections():  # touch the data
                if s["sh_type"] != "SHT_NOBITS":
                    s.data()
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


def chk_text(path, ctx):
    read_all(path)
    return "ok", "readable text"


# --------------------------------------------------------------------------
# dispatch: exact mime first, then prefix

EXACT = {
    "inode/x-empty": ("empty", chk_empty),
    "application/x-empty": ("empty", chk_empty),
    "application/pdf": ("qpdf", chk_pdf),
    "audio/flac": ("flac", chk_flac),
    "audio/x-flac": ("flac", chk_flac),
    "image/jpeg": ("jpeginfo", chk_jpeg),
    "image/png": ("pngcheck", chk_png),
    "image/svg+xml": ("xml", chk_svg),
    "application/gzip": ("gzip", chk_gzip),
    "application/x-gzip": ("gzip", chk_gzip),
    "application/x-xz": ("xz", chk_xz),
    "application/x-bzip2": ("bzip2", chk_bz2),
    "application/zstd": ("zstd", chk_zstd),
    "application/x-zstd": ("zstd", chk_zstd),
    "application/x-lzip": ("lzip", chk_lzip),
    "application/x-tar": ("tar", chk_tar),
    "application/x-dosexec": ("pefile", chk_pe),
    "application/vnd.microsoft.portable-executable": ("pefile", chk_pe),
    "application/x-msdownload": ("pefile", chk_pe),
    "application/x-executable": ("elf", chk_elf),
    "application/x-sharedlib": ("elf", chk_elf),
    "application/x-pie-executable": ("elf", chk_elf),
    "application/x-object": ("elf", chk_elf),
    "application/x-coredump": ("elf", chk_elf),
    "application/x-ole-storage": ("olefile", chk_ole),
    "application/CDFV2": ("olefile", chk_ole),
    "application/msword": ("olefile", chk_ole),
    "application/vnd.ms-excel": ("olefile", chk_ole),
    "application/vnd.ms-powerpoint": ("olefile", chk_ole),
    "application/vnd.ms-outlook": ("olefile", chk_ole),
    "application/x-msi": ("olefile", chk_ole),
    "application/ogg": ("ffmpeg", chk_media),
    "application/vnd.rn-realmedia": ("ffmpeg", chk_media),
    "application/x-matroska": ("ffmpeg", chk_media),
    "application/mxf": ("ffmpeg", chk_media),
}
# everything 7-Zip can test (zip-based office/epub/jar included)
for _m in [
    "application/zip", "application/x-zip-compressed", "application/x-7z-compressed",
    "application/x-iso9660-image", "application/vnd.ms-cab-compressed",
    "application/x-lzh-compressed", "application/x-lha", "application/x-arj",
    "application/java-archive", "application/epub+zip", "application/x-cpio",
    "application/x-rpm", "application/vnd.debian.binary-package",
    "application/x-xar", "application/x-apple-diskimage", "application/x-lzma",
    "application/x-compress", "application/x-archive", "application/x-cpio",
    "application/x-qemu-disk", "application/x-virtualbox-vdi",
    "application/x-vhd", "application/x-ms-wim", "application/x-chrome-extension",
    "application/vnd.android.package-archive",
]:
    EXACT[_m] = ("7zip", chk_7z)
for _m in ["application/x-rar", "application/vnd.rar", "application/x-rar-compressed"]:
    EXACT[_m] = ("lsar", chk_rar)
for _m in ["application/zip", "application/x-zip-compressed", "application/java-archive",
           "application/epub+zip", "application/vnd.android.package-archive",
           "application/x-chrome-extension"]:
    EXACT[_m] = ("zipfile", chk_zip)

PREFIX = [
    ("application/vnd.openxmlformats-officedocument.", ("zipfile", chk_zip)),
    ("application/vnd.oasis.opendocument.", ("zipfile", chk_zip)),
    ("video/", ("ffmpeg", chk_media)),
    ("audio/", ("ffmpeg", chk_media)),
    ("image/", ("pillow", chk_pillow)),
    ("text/", ("text", chk_text)),
]


def pick_checker(mime):
    if mime in EXACT:
        return EXACT[mime]
    for pre, c in PREFIX:
        if mime.startswith(pre):
            return c
    if mime.endswith("+xml") or mime.endswith("/json") or mime.endswith("/xml"):
        return ("text", chk_text)
    return ("none", chk_readonly)


# --------------------------------------------------------------------------
# per-file work

def check_file(path, st, args):
    t0 = time.monotonic()
    mime = mime_of(path) if st.st_size else "inode/x-empty"
    name, fn = pick_checker(mime)
    ctx = Ctx(args, st.st_size, mime)
    sha = None
    try:
        status, detail = fn(path, ctx)
        if args.hash:
            h = hashlib.sha256()
            read_all(path, h)
            sha = h.hexdigest()
    except subprocess.TimeoutExpired:
        status, detail = "error", f"timeout after {ctx.timeout:.0f}s"
    except OSError as e:
        # an I/O error reading the file is exactly what we're hunting for
        status, detail = "fail", f"I/O error: {e}"
    except Exception as e:  # noqa: BLE001
        status, detail = "error", f"{type(e).__name__}: {e}"[:500]
    return dict(path=path, size=st.st_size, mtime=int(st.st_mtime), mime=mime,
                checker=name, status=status, detail=detail, sha256=sha,
                seconds=round(time.monotonic() - t0, 3), checked_at=int(time.time()))


SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
  path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, mime TEXT, checker TEXT,
  status TEXT, detail TEXT, sha256 TEXT, seconds REAL, checked_at INTEGER);
CREATE INDEX IF NOT EXISTS results_status ON results(status);
CREATE INDEX IF NOT EXISTS results_mime ON results(mime);
"""


def db_text(v):
    """Filenames that aren't valid UTF-8 arrive as str with lone surrogates
    (surrogateescape), which SQLite refuses. Store raw bytes as \\xNN escapes
    instead; lossy for exotic names but readable and stable for resume."""
    if not isinstance(v, str):
        return v
    try:
        v.encode("utf-8")
        return v
    except UnicodeEncodeError:
        pass
    try:
        return v.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    except UnicodeEncodeError:  # surrogates that didn't come from surrogateescape
        return v.encode("utf-8", "backslashreplace").decode("utf-8")


def open_db(path):
    db = sqlite3.connect(path)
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


def human(n):
    for u in "B KiB MiB GiB TiB PiB".split():
        if abs(n) < 1024 or u == "PiB":
            return f"{n:.1f} {u}" if u != "B" else f"{n} B"
        n /= 1024


def cmd_scan(args):
    db = open_db(args.db)
    known = {}
    if not args.recheck:
        for p, s, m, stt in db.execute("SELECT path,size,mtime,status FROM results"):
            known[p] = (s, m, stt)
    retry = set(args.retry or [])

    def on_error(e):
        p = getattr(e, "filename", "?")
        print(f"\n[walk error] {p}: {e}", file=sys.stderr)
        db.execute("INSERT OR REPLACE INTO results VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (db_text(str(p)), 0, 0, "error/walk", "walk", "fail", db_text(f"walk: {e}"),
                    None, 0, int(time.time())))

    counts = {}
    done = skipped = 0
    bytes_done = 0
    t0 = time.monotonic()
    last_print = 0

    def record(r):
        nonlocal done, bytes_done
        r = {k: db_text(v) for k, v in r.items()}
        try:
            db.execute("INSERT OR REPLACE INTO results VALUES (:path,:size,:mtime,:mime,:checker,"
                       ":status,:detail,:sha256,:seconds,:checked_at)", r)
        except Exception as e:  # noqa: BLE001 - never let one row kill a multi-hour scan
            print(f"\r\033[K[DB ERROR] {r['path']}: {type(e).__name__}: {e}", file=sys.stderr)
        done += 1
        bytes_done += r["size"]
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] in ("fail", "error") or (args.verbose and r["status"] == "warn"):
            print(f"\r\033[K[{r['status'].upper()}] {r['path']}  ({r['mime']}, {r['checker']}): {r['detail']}",
                  file=sys.stderr)
        if done % 200 == 0:
            db.commit()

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
        for p, st in walk(args.roots, set(args.exclude), on_error):
            k = known.get(db_text(p))
            if k and k[0] == st.st_size and k[1] == int(st.st_mtime) and k[2] not in retry:
                skipped += 1
                progress()
                continue
            pending.add(ex.submit(check_file, p, st, args))
            if len(pending) >= max_pending:
                fin, pending = cf.wait(pending, return_when=cf.FIRST_COMPLETED)
                for f in fin:
                    record(f.result())
                progress()
        for f in cf.as_completed(pending):
            record(f.result())
            progress()
    except KeyboardInterrupt:
        # child checkers got the SIGINT too; keep whatever finished cleanly,
        # in-flight files are simply re-checked next run
        interrupted = True
        kill_children()
        ex.shutdown(wait=False, cancel_futures=True)
        for f in pending:
            if f.done() and not f.cancelled() and f.exception() is None:
                r = f.result()
                if r["status"] != "error":
                    record(r)
    else:
        ex.shutdown()
    db.commit()
    progress(force=True)
    print(file=sys.stderr)
    if interrupted:
        print("Interrupted - progress saved; re-run the same command to resume.", file=sys.stderr)
    report(db, list_statuses=())
    if interrupted:
        sys.stdout.flush()
        os._exit(130)  # don't wait on worker threads still running checkers


def report(db, list_statuses=(), roots=None):
    where, params = "", []
    if roots:
        where = "WHERE " + " OR ".join("path LIKE ? || '%'" for _ in roots)
        params = [os.path.abspath(r) for r in roots]
    rows = db.execute(f"""
        SELECT mime, checker, COUNT(*), SUM(size),
               SUM(status='ok'), SUM(status='warn'), SUM(status='fail'),
               SUM(status='error'), SUM(status='readonly')
        FROM results {where} GROUP BY mime, checker ORDER BY COUNT(*) DESC""", params).fetchall()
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
    print("\nUNCHECKED = bytes read without I/O error, but no content checker for that mime type.")
    if tot[4] or tot[5]:
        print(f"{tot[4]} failures / {tot[5]} errors. List them with: nas-verify report --failures")
    if tot[3]:
        print(f"{tot[3]} warnings. List them with: nas-verify report --warnings")
    if list_statuses:
        marks = ",".join("?" * len(list_statuses))
        print()
        for p, mime, chk, stt, det in db.execute(
                f"SELECT path,mime,checker,status,detail FROM results {where}"
                f"{' AND' if where else ' WHERE'} status IN ({marks}) ORDER BY status, mime, path",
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
    s.add_argument("--hash", action="store_true",
                   help="also store sha256 of each file (extra full read) for future comparisons")
    s.add_argument("--recheck", action="store_true", help="ignore previous results, check everything")
    s.add_argument("--retry", action="append", metavar="STATUS",
                   help="re-check files whose previous status was STATUS (repeatable: --retry fail --retry error)")
    s.add_argument("--exclude", action="append", default=[".zfs", ".snapshot", "@eaDir", "$RECYCLE.BIN"],
                   help="directory names to skip (repeatable)")
    s.add_argument("--timeout", type=float, default=300, help="base per-file timeout seconds")
    s.add_argument("--min-rate", type=float, default=2,
                   help="MiB/s used to extend timeout for big files (default 2)")
    s.add_argument("-v", "--verbose", action="store_true", help="also print warnings as they happen")

    r = sub.add_parser("report", help="summarize an existing DB")
    r.add_argument("--db", default="nas-verify.sqlite")
    r.add_argument("--failures", action="store_true", help="list every fail/error")
    r.add_argument("--warnings", action="store_true", help="list every warn")
    r.add_argument("roots", nargs="*", help="limit report to these path prefixes")

    args = ap.parse_args()
    if args.cmd == "scan":
        args.roots = [os.path.abspath(p) for p in args.roots]
        cmd_scan(args)
    else:
        db = open_db(args.db)
        st = (["fail", "error"] if args.failures else []) + (["warn"] if args.warnings else [])
        report(db, list_statuses=st, roots=args.roots)


if __name__ == "__main__":
    main()
