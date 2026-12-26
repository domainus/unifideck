"""Exercise the real snapshot writer in a disposable XDG data directory."""
import json
import sys
from pathlib import Path

from unifideck.services.cloud_save.safety import _backups_root, snapshot_backup

root, slot = sys.argv[1:]
live = Path(root) / "live"
live.mkdir(exist_ok=True)
for old in live.glob("*.sav"):
    old.unlink()
(live / f"{slot}.sav").write_bytes(b"progress")
if slot == "failed-copy":
    snapshots = _backups_root() / "dlsite" / "RJ123456"
    before = set(snapshots.glob("*"))
    broken = live / "broken"
    broken.symlink_to(live / "missing")
    result = snapshot_backup(live, "dlsite", "RJ123456", now=1700000000)
    broken.unlink()
    print(json.dumps(result is None and before == set(snapshots.glob("*"))))
    sys.exit()
backup = snapshot_backup(live, "dlsite", "RJ123456", now=1700000000)
print(json.dumps(sorted(p.stem for p in backup.glob("*.sav"))))
