#!/bin/bash
# Runs after the existing isolated ARM64 fixture has started stock Beta 1.
set -Eeuo pipefail
root=/opt/voc-shopcam
work=/tmp/update-fixture
cd "$work"

find /var/lib/voc-shopcam -type f \( -name recording.mp4 -o -name camera-profile.json \) \
    -exec sha256sum {} + >> account.sha256
snapshot_state() {
    python3 - <<'PY'
import hashlib
import sqlite3

with sqlite3.connect('file:/var/lib/voc-shopcam/snapshots.sqlite3?mode=ro', uri=True) as db:
    rows = db.execute('SELECT id, name, jpeg FROM snapshots ORDER BY id').fetchall()
    assert rows, 'Missing retained snapshot'
    for snapshot_id, name, jpeg in rows:
        print(snapshot_id, name, hashlib.sha256(jpeg).hexdigest())
PY
}
snapshot_state > snapshot.expected
mkdir beta11 beta12
tar -xzf ShopCam-Appliance-0.6.11.tar.gz -C beta11
python3 - <<'PY'
import hashlib
from pathlib import Path
import sys
sys.path.insert(0, str(Path('beta11/appliance/admin').resolve()))
from releases import stage_package
p = Path('ShopCam-Appliance-0.6.12.tar.gz')
manifest = {'version': '0.6.12', 'channel': 'beta', 'size': p.stat().st_size,
            'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
stage_package(Path.cwd(), manifest, Path('beta12'))
PY
installer=$work/beta12/package/appliance/shopcam-appliance.sh
bash -n "$installer"
python3 "$work/beta12/package/tests/test_update_failure_reporting.py"

check_state() {
    test "$(cat "$root/current/VERSION")" = "$1"
    test ! -e /run/voc-shopcam-backup-active
    test -e "$work/camera.active"
    curl -sSf http://127.0.0.1:8765/api/preview.jpg -o /dev/null
    sha256sum -c account.sha256
    snapshot_state > snapshot.actual
    diff -u snapshot.expected snapshot.actual
}

bash "$work/beta11/appliance/shopcam-appliance.sh" update
check_state 0.6.11
beta11=$(readlink -f "$root/current")
beta1=$(readlink -f "$root/previous")
sha256sum "$beta11/RELEASE.json" "$beta11/bin/ffmpeg" > beta11.sha256
bash "$installer" update
check_state 0.6.12
test "$(readlink -f "$root/previous")" = "$beta11"
first=$(readlink -f "$root/current")
echo '0.6.11 to candidate 0.6.12 passed with preserved data.'

bash "$installer" rollback
check_state 0.6.11
test "$(readlink -f "$root/previous")" = "$first"
bash "$installer" update
check_state 0.6.12
second=$(readlink -f "$root/current")
test "$second" != "$first"
test "$(cat "$first/VERSION")" = 0.6.12
test "$(readlink -f "$root/previous")" = "$beta11"
echo 'Install, rollback and same-version reinstall passed. Both candidate generations remain intact.'

bash "$installer" rollback
check_state 0.6.11
# Recreate the affected spare's starting state: stock Beta 1 active, 0.6.11 retained.
# Only this disposable fixture rewires the previous pointer to reach the older baseline.
ln -sfn "$beta1" "$root/previous"
bash "$installer" rollback
check_state 0.6.7
test "$(readlink -f "$root/previous")" = "$beta11"
sha256sum -c beta11.sha256

# An incomplete or altered installation must remain available for inspection and
# must never be started. This is the first generation and neither link points to it.
test "$first" != "$(readlink -f "$root/current")"
test "$first" != "$(readlink -f "$root/previous")"
printf 'invalid fixture\n' > "$first/RELEASE.json"
mv "$first/shopcam" "$first/incomplete-shopcam"
bash "$installer" update
check_state 0.6.12
test "$(readlink -f "$root/current")" != "$first"
test "$(readlink -f "$root/previous")" = "$beta1"
test "$(cat "$first/RELEASE.json")" = 'invalid fixture'
test ! -e "$first/shopcam"
sha256sum -c beta11.sha256
echo 'Affected Beta 1 upgraded past the retained 0.6.11 and invalid 0.6.12 without touching either.'
