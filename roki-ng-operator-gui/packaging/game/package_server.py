"""Refresh the verified 1.1.0 Windows runtime and make the source update."""
import hashlib
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASE_SHA256 = "7de6dc493051b035a37870e1cec6d4ee3deef7e5e40460b0773bd6a0a8c7bb87"
SCRIPTS = ("arena_camera_process", "arena_control", "arena_player", "arena_video")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def package(base, dist):
    dist.mkdir(exist_ok=True, parents=True)
    scripts = {}
    for stem in SCRIPTS:
        path = f"roki-ng-operator-gui/scripts/{stem}.py"
        scripts[path] = (ROOT / path).read_bytes()
        compile(scripts[path], path, "exec")
    update = dist / "Roki-MuJoCo-Server-Update.zip"
    with zipfile.ZipFile(update, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in scripts.items():
            z.writestr(path, data)
        z.write(ROOT / "docs/Football-1.2.0-RU.md", "README.md")
        z.write(ROOT / "docs/Match-server-RU.md", "Match-server-RU.md")
    if base is None:
        return
    if digest(base) != BASE_SHA256:
        raise ValueError("Unexpected football-1.1.0 Windows archive")
    output = dist / "Roki-Football-Server-Windows-x64.zip"
    replacements = {"Roki Football/game/" + path: data for path, data in scripts.items()}
    replacements["Roki Football/Как играть.txt"] = (ROOT / "docs/Match-server-RU.md").read_bytes()
    with zipfile.ZipFile(base) as old, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
        for entry in old.infolist():
            if entry.filename not in replacements:
                z.writestr(entry, old.read(entry))
        for path, data in replacements.items():
            z.writestr(path, data)
    with zipfile.ZipFile(output) as z:
        assert "Roki Football/Roki Football Server.exe" in z.namelist()
        assert "Roki Football/runtime/pythonw.exe" in z.namelist()
        for path, data in replacements.items():
            assert z.read(path) == data
    with (dist / "SHA256SUMS.txt").open("w", encoding="ascii", newline="\n") as checks:
        for path in (output, update):
            with zipfile.ZipFile(path) as z:
                if z.testzip() is not None or len(z.namelist()) != len(set(z.namelist())):
                    raise ValueError(f"Invalid archive {path}")
            print(digest(path), path.name, sep="  ", file=checks)


if __name__ == "__main__":
    package(None if sys.argv[1] == "--update-only" else Path(sys.argv[1]), Path(sys.argv[2]))
