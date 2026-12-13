{
  lib,
  writeShellApplication,
  python3,
  file,
  ffmpeg-headless,
  flac,
  qpdf,
  _7zz,
  unar,
  gnutar,
  gzip,
  xz,
  bzip2,
  zstd,
  lzip,
  jpeginfo,
  pngcheck,
  imagemagick,
  osslsigncode,
}:

let
  python = python3.withPackages (
    ps: with ps; [
      python-magic # libmagic mime detection
      pillow # generic image decode
      pillow-heif # HEIC/AVIF support for pillow
      pefile # Windows PE parsing
      pyelftools # ELF parsing
      olefile # legacy Office / MSI compound files
    ]
  );
in
writeShellApplication {
  name = "nas-verify";
  runtimeInputs = [
    python
    file
    ffmpeg-headless # audio/video full decode
    flac # flac -t (checks embedded audio MD5)
    qpdf # qpdf --check
    _7zz # 7zz t for 7z/iso/cab/... (free build, no RAR)
    unar # lsar -t for RAR (free decoder)
    gnutar
    gzip
    xz
    bzip2
    zstd
    lzip
    jpeginfo # jpeginfo -c
    pngcheck # per-chunk CRC check
    imagemagick # fallback image decoder
    osslsigncode # Authenticode digest check on signed PE files
  ];
  # -I: isolated mode, never import modules from cwd / the scanned tree
  text = ''exec python3 -I ${./nas_verify.py} "$@"'';
  meta = {
    description = "Walk directory trees and loosely verify that every file still opens/decodes";
    license = lib.licenses.unlicense;
    mainProgram = "nas-verify";
  };
}
