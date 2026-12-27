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
cores/N), `--recheck` (ignore previous results), `--exclude NAME` (dirs to skip;
`.zfs`, `.snapshot`, `@eaDir`, `$RECYCLE.BIN` by default), `-v` (print warnings live),
`--stall S` (kill a checker whose process tree has read nothing for S seconds,
default 60).

There is deliberately no per-file time limit, only the stall check: decode cost scales with pixels, not
bytes, so a 4K HEVC 10-bit remux can take longer than its runtime to verify
(~1.5 MiB/s per job), and a low-bitrate 1080p HEVC episode is slower per MiB still.

`--retry STATUS` does not walk: it re-checks only the files under the given roots
whose stored status is STATUS, straight from the DB. New files are not picked up
(run a normal scan for those). Rows whose file no longer exists are marked `gone`
and printed as `[gone]`; rows that exist but aren't a regular file (walk-error
directories) are reported as `[retry skip]` and left as they are. A non-UTF-8 name
(stored escaped) also reads as missing and is marked `gone`; the next normal scan
re-adds it.

`gone` rows are left out of the `report` table (it prints how many there are),
and a normal scan re-checks a `gone` file if it comes back. To delete them from the DB:

```sh
./result/bin/nas-verify prune --db ~/nas-verify.sqlite            # every gone row
./result/bin/nas-verify prune --db ~/nas-verify.sqlite /media/TerminalDogma/Video
```

`prune` only deletes rows already marked `gone`; it doesn't look at the filesystem.
If a share wasn't mounted during a `--retry`, its files get marked `gone` too: check
the count in `report` before pruning, or just run a normal scan to re-add them.

Several scans (and `report`) can share one DB at the same time, e.g. one per
pool: the DB runs in WAL mode and each result is committed on its own. Give them
non-overlapping roots, or both will check the shared files. The switch to WAL
happens the first time the new code opens a DB and needs a moment when nothing
else has it open; until then it prints a note and keeps the old mode.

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
| other audio + all video | `ffmpeg` full decode of all audio/video streams; null-muxer timestamp-ordering lines ignored | good |
| VobSub `.sub` (DVD subtitles) | every packet offset in the sibling `.idx` must land on an MPEG pack header | truncation/mismatch only; no `.idx` = error |
| JPEG | `jpeginfo -c` + ffmpeg mjpeg decode | good |
| PNG | `pngcheck` (chunk CRCs); pillow decides warn (decodes anyway) vs fail | strong |
| other images (webp/gif/tiff/bmp/heic/...) | pillow full decode, ImageMagick fallback | good |
| SVG | XML parse | loose |
| PDF | `qpdf --check`; linearization hint-table warnings ignored | good; recovered damage = warn |
| Windows PE (exe/dll) | pefile structure + truncation; Authenticode digest via osslsigncode when signed; PE checksum when set | strong if signed, loose otherwise |
| ELF | pyelftools structure + truncation | loose (no checksums exist) |
| Legacy Office / MSI (OLE) | olefile, read every stream | loose |
| everything else (incl. text/json/xml for now) | not read → `UNCHECKED` | none |

Status: `ok`, `warn` (checker complained but the file may be usable — needs a human look),
`fail` (damaged), `error` (contents could not be checked: checker crashed or timed
out, encrypted, zero-byte file, unwalkable directory, mime detection failed),
`unchecked` (no content checker for that type; file not read),
`gone` (file deleted, found by `--retry`; removed with `prune`).
I/O errors on the pool are left to `zpool scrub`.

Known blind spots: bit flips in uncompressed/unchecksummed data (ELF, raw
binaries, BMP/WAV payloads, VobSub subtitle bitmaps, plain text) can't be detected by content checks;
an MP3 truncated exactly on a frame boundary looks complete. Encrypted files
are reported as `error`. For bit-rot on the pool itself, `zpool scrub`
on the server is the authoritative check; this tool catches what ZFS can't —
files that were already damaged when written (bad copies, failed rebuilds,
half-finished downloads/extractions).

To add a type: write `chk_xxx(path, ctx) -> (status, detail)` and register its
MIME types in `CHECKERS` (or a prefix in `PREFIX`) in `nas_verify.py`, add any tool to `default.nix`'s
`runtimeInputs`, then `nix build .#nas-verify` from the flake root.
