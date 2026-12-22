#!/bin/bash
set -Eeuo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
payload=$(dirname -- "$source_dir")
config=/etc/voc-shopcam
root=/opt/voc-shopcam
backup_root=/var/backups/voc-shopcam
state=/var/lib/voc-shopcam
services=(voc-shopcam-camera.service voc-shopcam.service voc-shopcam-https.service)

die() { printf 'ShopCam: %s\n' "$*" >&2; exit 1; }
verify_host() {
    [[ $(id -u) == 0 ]] || die 'Run the installer from the Pi with sudo.'
    [[ $(dpkg --print-architecture) == arm64 ]] || die 'The appliance release requires arm64.'
    exec 9>/run/lock/voc-shopcam-install.lock
    flock -n 9 || die 'Another ShopCam maintenance action is running.'
}

require_idle() {
    curl --silent --fail --max-time 4 http://127.0.0.1:8765/api/status | python3 -c '
import json,sys
d=json.load(sys.stdin)
if d["active"] or d.get("configuring_camera") or any(r["state"] in ("queued", "rendering") for r in d["recordings"]):
    raise SystemExit("Finish recording, rendering, and camera configuration before maintenance.")'
    [[ ! -e $state/camera-request.json ]] || die 'Wait for the pending camera change.'
}

read_version() {
    local value version_file="$source_dir/VERSION"
    if ! IFS= read -r value < "$version_file" ||
        [[ ! $value =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
        ! cmp -s -- "$version_file" <(printf '%s\n' "$value"); then
        die 'Invalid package version. VERSION must contain one ASCII major.minor.patch line ending in LF.'
    fi
    printf '%s\n' "$value"
}

build_release() {
    version=$(read_version)
    release="$root/releases/$version"
    [[ ! -e $release ]] || die "Release folder already exists: $release. Preserve it for review before retrying."
    install -d -m 0755 "$root" "$root/releases" "$release"
    cp -r -- "$payload/shopcam" "$release/"
    chmod -R a+rX "$release/shopcam"
    install -m 0644 "$source_dir/VERSION" "$release/VERSION"
    if [[ -f $source_dir/RELEASE.json ]]; then
        install -m 0644 "$source_dir/RELEASE.json" "$release/RELEASE.json"
    fi
    install -m 0644 "$payload/requirements.txt" "$release/requirements.txt"
    install -d -m 0755 "$release/units"
    install -m 0644 "$source_dir"/units/*.service "$release/units/"
    install -d -m 0755 "$release/maintenance/admin"
    install -m 0644 "$source_dir"/admin/*.py "$release/maintenance/admin/"
    install -m 0644 "$source_dir"/{shopcam-appliance.sh,verify-backup.py,VERSION,admin-release.conf} "$release/maintenance/"
    install -m 0644 "$source_dir/90-voc-shopcam-journal.conf" "$source_dir/00-voc-shopcam.conf" "$release/maintenance/"
    (umask 022
     python3 -m venv "$release/.venv"
     install -m 0644 "$source_dir/requirements-arm64.lock" "$release/requirements-arm64.lock"
     "$release/.venv/bin/python" -m pip --disable-pip-version-check install --only-binary=:all: \
        --no-index --find-links "$payload/wheels" --require-hashes -r "$release/requirements-arm64.lock")
    (cd "$release" && .venv/bin/python -m shopcam.web --help >/dev/null)
}

point_release() {
    local dest=$1 link=$2
    test -d "$dest/shopcam"
    ln -s "$dest" "$root/$link.new" || return
    mv -Tf "$root/$link.new" "$root/$link"
}

wait_camera() {
    for ((attempt=0; attempt<45; attempt++)); do
        if curl --fail --silent --max-time 2 http://127.0.0.1:8765/api/preview.jpg -o /dev/null; then return; fi
        sleep 2
    done
    return 1
}

write_backup() {
    local label=$1 destination
    install -d -m 0700 "$backup_root"
    destination="$backup_root/$(date -u +%Y%m%dT%H%M%SZ)-$label.tar.gz"
    test ! -e "$destination"
    local extra=()
    if [[ -f $root/local-install ]]; then
        extra+=(opt/voc-shopcam/local-install var/lib/voc-shopcam-admin/local-account.json)
        if [[ -f /var/lib/voc-shopcam-admin/transport.json ]]; then extra+=(var/lib/voc-shopcam-admin/transport.json); fi
    fi
    tar -C / -czf "$destination" etc/hosts etc/voc-shopcam var/lib/voc-shopcam var/lib/voc-shopcam-proxy opt/voc-shopcam/current "${extra[@]}" \
        etc/systemd/system/voc-shopcam.service etc/systemd/system/voc-shopcam-camera.service etc/systemd/system/voc-shopcam-https.service
    tar -tzf "$destination" >/dev/null
    (cd "$backup_root" && sha256sum "${destination##*/}" > "${destination##*/}.sha256" && sha256sum -c "${destination##*/}.sha256")
    python3 "$source_dir/verify-backup.py" "$destination"
    printf 'Verified backup: %s\n' "$destination"
}

switch_release() {
    local target=$1
    point_release "$target" current || return
    install -m 0644 "$target/units/voc-shopcam-camera.service" "$target/units/voc-shopcam.service" /etc/systemd/system/ || return
    systemctl daemon-reload || return
    systemctl start voc-shopcam-camera.service voc-shopcam.service
}

restart_release_admin() {
    local dropin=/etc/systemd/system/voc-shopcam-admin.service.d
    if [[ ! -f $dropin/10-release.conf ]]; then
        install -d -m 0755 "$dropin" || return
    fi
    install -m 0644 "$source_dir/admin-release.conf" "$dropin/10-release.conf" || return
    systemctl daemon-reload || return
    # The old helper may still be waiting for this installer to return.
    systemd-run --quiet --collect --on-active=12s /usr/bin/systemctl restart voc-shopcam-admin.service
}

enable_persistent_diagnostics() {
    local settings=/etc/systemd/journald.conf.d/90-voc-shopcam-journal.conf
    install -d -m 0755 /etc/systemd/journald.conf.d || return
    if ! cmp -s "$source_dir/90-voc-shopcam-journal.conf" "$settings"; then
        install -m 0644 "$source_dir/90-voc-shopcam-journal.conf" "$settings" || return
    fi
    systemctl restart systemd-journald.service && journalctl --flush
}

repair_local_hostname() {
    [[ -f $root/local-install ]] || return 0
    local name
    name=$(hostname -s) || return
    python3 "$source_dir/admin/hostname_config.py" /etc/hosts "$name" "$name"
}

maintenance() {
    local operation=$1 previous candidate
    test -L "$root/current"
    previous=$(readlink -f "$root/current")
    case "$operation" in
        update)
            command -v v4l2-ctl >/dev/null || die 'The existing Pi v4l-utils package is required.'
            build_release
            candidate=$release
            ;;
        rollback) candidate=$(readlink -f "$root/previous"); test -d "$candidate/units" ;;
    esac
    require_idle
    if [[ $operation == update ]]; then
        enable_persistent_diagnostics || die 'Could not enable the persistent diagnostic journal.'
    fi
    trap 'systemctl start voc-shopcam.service voc-shopcam-https.service || true' EXIT
    systemctl stop voc-shopcam-https.service
    require_idle
    systemctl stop voc-shopcam.service
    write_backup "$operation"
    if [[ $operation == backup ]]; then
        systemctl start voc-shopcam.service voc-shopcam-https.service
        wait_camera
    else
        if [[ ! -d $previous/units ]]; then
            install -d -m 0755 "$previous/units"
            install -m 0644 /etc/systemd/system/voc-shopcam-camera.service /etc/systemd/system/voc-shopcam.service "$previous/units/"
        fi
        if [[ -f $config/ShopCam-Local-CA.cer ]]; then
            install -m 0644 "$config/ShopCam-Local-CA.cer" "$root/ShopCam-Local-CA.cer"
        fi
        systemctl stop voc-shopcam-camera.service
        if ! switch_release "$candidate" || ! wait_camera || ! systemctl start voc-shopcam-https.service ||
            ! restart_release_admin || { [[ $operation == update ]] && ! repair_local_hostname; }; then
            systemctl stop voc-shopcam.service voc-shopcam-camera.service
            if ! switch_release "$previous" || ! wait_camera; then
                die 'The prior release was selected but camera recovery requires review. The backup is retained.'
            fi
            die 'Health check failed. The previous release and camera service are active again.'
        fi
        point_release "$previous" previous
    fi
    trap - EXIT
}

if [[ ${1:-} == check-version ]]; then
    read_version
    exit
fi
verify_host
case "${1:-}" in
    backup|update|rollback) maintenance "$1" ;;
    uninstall)
        require_idle
        trap 'systemctl start voc-shopcam.service || true' EXIT
        systemctl stop voc-shopcam.service
        write_backup uninstall
        systemctl disable --now "${services[@]}"
        trap - EXIT
        printf 'Appliance services disabled. Data, certificates, releases and the backup are retained.\n'
        ;;
    *) die 'Use check-version, backup, update, rollback or uninstall.' ;;
esac
