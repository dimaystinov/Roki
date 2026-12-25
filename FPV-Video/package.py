"""Add Windows LAN tools to the verified FPV 1.2.0 distribution."""
import hashlib
from pathlib import Path
import shutil
import sys
import zipfile

source, dest = map(Path, sys.argv[1:3])
root = Path(__file__).parent
dest.mkdir(parents=True, exist_ok=True)
windows = 'FPV-Roki-windows-x64.zip'
mac = 'FPV-Roki-macOS-arm64.zip'
tools = 'FPV-Video-Windows.zip'
expected = {
    windows: '7e1ad8ab9909dedd3ba623a2a8cf9980eda276ee1ae3ffaddb86cde54a1ead35',
    mac: '229957da4682c55a7f6033c2b6087245c86fed4bd2b67f7cbd7ba7ce4e09cdc3',
}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


if sys.argv[3:] == ['--windows-only']:
    del expected[mac]
for name, checksum in expected.items():
    if digest(source / name) != checksum:
        raise ValueError(f'Unexpected SHA256 for {name}')
    shutil.copyfile(source / name, dest / name)

files = ['Allow-FPV.cmd', 'Check-FPV.cmd', 'Undo-FPV.cmd', 'FPV-Video.ps1', 'README.txt']
for name, mode in [(windows, 'a'), (tools, 'w')]:
    with zipfile.ZipFile(dest / name, mode) as archive:
        for filename in files:
            path = 'FPV-Video/' + filename
            if path in archive.namelist():
                raise ValueError(f'Duplicate {path}')
            content = (root / filename).read_text(encoding='utf-8').replace('\n', '\r\n')
            entry = zipfile.ZipInfo(path, (2026, 12, 25, 0, 0, 0))
            entry.create_system = 0
            entry.external_attr = 0x20
            archive.writestr(entry, content.encode('utf-8'))
    with zipfile.ZipFile(dest / name) as archive:
        if archive.testzip() is not None:
            raise ValueError(f'Corrupt archive: {name}')

with (dest / 'SHA256SUMS.txt').open('w', encoding='ascii', newline='\n') as checks:
    for name in (*expected, tools):
        print(digest(dest / name), name, sep='  ', file=checks)
