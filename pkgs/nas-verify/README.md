# nas-verify

Walks directory trees and checks that every file still opens and decodes,
then prints a per-MIME-type summary showing what could and couldn't be checked.
Results go into a SQLite DB, so runs are **resumable** (Ctrl-C is safe; re-run
the same command and it skips files already checked with the same size and mtime).

All tools are pinned by the flake, so nothing needs to be installed.

## Usage

```sh
# from glopFlake (package `nas-verify`, also in the overlay)
nix run ~/git/glopFlake#nas-verify -- scan --db ~/nas-verify.sqlite /media/TerminalDogma/*
# or: nix build ~/git/glopFlake#nas-verify   -> ./result/bin/nas-verify

# scan (any number of roots; DB defaults to ./nas-verify.sqlite)
./result/bin/nas-verify scan --db ~/nas-verify.sqlite /media/TerminalDogma/*

# summary table again / list every failure / every warning (with reasons)
./result/bin/nas-verify report --db ~/nas-verify.sqlite
./result/bin/nas-verify report --db ~/nas-verify.sqlite --failures
./result/bin/nas-verify report --db ~/nas-verify.sqlite --warnings
./result/bin/nas-verify report --db ~/nas-verify.sqlite /media/TerminalDogma/Video   # limit to a prefix

# re-run only things that previously failed/errored (e.g. after fixing the checker)
./result/bin/nas-verify scan --db ~/nas-verify.sqlite --retry fail --retry error /media/TerminalDogma/*
```

Useful options: `-j N` (parallel files, default 8; ffmpeg threads are capped to
cores/N), `--hash` (also store sha256 for future comparisons; costs an extra
read), `--recheck` (ignore previous results), `--exclude NAME` (dirs to skip;
`.zfs`, `.snapshot`, `@eaDir`, `$RECYCLE.BIN` by default), `-v` (print warnings live).

Query the DB directly for anything else:
`nix shell nixpkgs#sqlite -c sqlite3 ~/nas-verify.sqlite "select status,count(*) from results group by 1"`

## What gets checked

| Type | Checker | Strength |
|---|---|---|
| zip/jar/cbz/docx/xlsx/odt/epub | stdlib `zipfile` (CRC of every member), `7zz t` fallback for unsupported methods | strong |
| 7z/iso/cab/... | `7zz t` (CRC of every member) | strong |
| RAR | `lsar -t` from unar (free decoder; 7-Zip's RAR codec is unfree) | strong |
| gzip / xz / bzip2 / zstd / lzip | native `-t` | strong (CRC) |
| tar | read every member | headers only |
| FLAC | `flac -t` | strong (embedded audio MD5) |
| other audio + all video | `ffmpeg` full decode of all audio/video streams | good |
| JPEG | `jpeginfo -c` + ffmpeg mjpeg decode | good |
| PNG | `pngcheck` (chunk CRCs), pillow confirm | strong |
| other images (webp/gif/tiff/bmp/heic/...) | pillow full decode, ImageMagick fallback | good |
| SVG | XML parse | loose |
| PDF | `qpdf --check` | good; recovered damage = warn |
| Windows PE (exe/dll) | pefile structure + truncation; Authenticode digest via osslsigncode when signed; PE checksum when set | strong if signed, loose otherwise |
| ELF | pyelftools structure + truncation | loose (no checksums exist) |
| Legacy Office / MSI (OLE) | olefile, read every stream | loose |
| text/json/xml | read all bytes | loose |
| everything else | read all bytes → `UNCHECKED` | I/O errors only |

Status: `ok`, `warn` (likely fine / encrypted / recoverable damage — worth a look),
`fail` (damaged or I/O error), `error` (checker crashed or timed out),
`readonly` (shown as UNCHECKED — no content checker for that type).

Known blind spots: bit flips in uncompressed/unchecksummed data (ELF, raw
binaries, BMP/WAV payloads, plain text) can't be detected by content checks;
an MP3 truncated exactly on a frame boundary looks complete. Encrypted archives
can only be checked structurally. For bit-rot on the pool itself, `zpool scrub`
on the server is the authoritative check; this tool catches what ZFS can't —
files that were already damaged when written (bad copies, failed rebuilds,
half-finished downloads/extractions).

To add a type: write `chk_xxx(path, ctx) -> (status, detail)` and register its
MIME in `EXACT` or `PREFIX` in `nas_verify.py`, add any tool to `default.nix`'s
`runtimeInputs`, then `nix build .#nas-verify` from the flake root.
