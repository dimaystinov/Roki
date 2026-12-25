"""Build the 1.2.2 Windows client with the exact native runtime shipped in 1.2.0."""
import hashlib
from pathlib import Path
import sys
import tempfile
import zipfile

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter
from PyInstaller.utils.win32.winutils import update_exe_pe_checksum

ROOT = Path(__file__).resolve().parents[2]
GUI = ROOT / "roki-ng-operator-gui"
BASE_SHA256 = "7e1ad8ab9909dedd3ba623a2a8cf9980eda276ee1ae3ffaddb86cde54a1ead35"
MODULES = {"operator_gui.transport", "operator_gui.video", "operator_gui.video_receiver"}
EXE = "FPV Roki/FPV Roki.exe"
SERVER = ("arena_camera_process", "arena_control", "arena_player", "arena_video")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Package(CArchiveWriter):
    """Reuse the original bootstrap, runtime hooks and entry point unchanged."""
    def _write_entry(self, fp, entry):
        name, data, compress, kind = entry
        return self._write_blob(fp, data, name, kind, compress=compress)


def build_exe(original, directory):
    base = directory / "base.exe"
    base.write_bytes(original)
    reader = CArchiveReader(str(base))
    pyz = reader.open_embedded_archive("PYZ.pyz")
    if not MODULES.issubset(pyz.toc):
        raise ValueError("Unexpected client modules")
    entries, code = [], {}
    for name, (kind, _, _) in pyz.toc.items():
        path = name.replace(".", "/") + ("/__init__.py" if kind == 1 else ".py")
        entries.append((name, None if kind == 3 else path, "PYMODULE"))
        if name in MODULES:
            code[name] = compile((GUI / path).read_bytes(), path, "exec")
        elif kind != 3:
            code[name] = pyz.extract(name)
    archive = directory / "PYZ.pyz"
    ZlibArchiveWriter(str(archive), entries, code)
    records = [(opt, b"", False, "o") for opt in reader.options]
    for name, (_, _, _, compressed, kind) in reader.toc.items():
        data = archive.read_bytes() if name == "PYZ.pyz" else reader.extract(name)
        records.append((name, data, bool(compressed), kind))
    pkg = directory / "fpv.pkg"
    Package(str(pkg), records, "python311.dll")
    out = directory / "FPV Roki.exe"
    out.write_bytes(original[:reader._start_offset] + pkg.read_bytes())
    update_exe_pe_checksum(str(out))
    rebuilt = CArchiveReader(str(out))
    check = rebuilt.open_embedded_archive("PYZ.pyz")
    if (rebuilt.options != reader.options or rebuilt.toc.keys() != reader.toc.keys()
            or check.toc.keys() != pyz.toc.keys()
            or "session-rtp-v1" not in check.extract("operator_gui.transport").co_consts):
        raise ValueError("Invalid client package")
    print("FPV Roki.exe", digest(out))
    return out.read_bytes()


def main(source, dist):
    if sys.version_info[:2] != (3, 11) or digest(source) != BASE_SHA256:
        raise ValueError("Expected Python 3.11 and the official fpv-1.2.0 Windows ZIP")
    dist.mkdir(exist_ok=True, parents=True)
    full = dist / "FPV-Roki-windows-x64.zip"
    update = dist / "FPV-Roki-Session-Update.zip"
    server = dist / "Roki-MuJoCo-Server-Update.zip"
    with zipfile.ZipFile(source) as base, tempfile.TemporaryDirectory() as tmp:
        exe = build_exe(base.read(EXE), Path(tmp))
        with zipfile.ZipFile(full, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            for path in base.namelist():
                z.writestr(path, exe if path == EXE else base.read(path))
        with zipfile.ZipFile(update, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("FPV Roki.exe", exe)
    with zipfile.ZipFile(server, "w", zipfile.ZIP_DEFLATED) as z:
        for name in SERVER:
            path = GUI / "scripts" / (name + ".py")
            compile(path.read_bytes(), str(path), "exec")
            z.write(path, path.relative_to(ROOT).as_posix())
        z.write(Path(__file__).with_name("release-1.2.2.md"), "README.md")
    with (dist / "SHA256SUMS.txt").open("w", encoding="ascii", newline="\n") as checks:
        for path in (full, update, server):
            with zipfile.ZipFile(path) as z:
                if z.testzip() is not None:
                    raise ValueError(f"Corrupt archive {path}")
            print(digest(path), path.name, sep="  ", file=checks)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
