#!/bin/bash
set -Eeuo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
payload=$(dirname -- "$source_dir")
config=/etc/voc-shopcam
root=/opt/voc-shopcam
backup_root=/var/backups/voc-shopcam
backup_active=/run/voc-shopcam-backup-active
state=/var/lib/voc-shopcam
services=(voc-shopcam-camera.service voc-shopcam.service voc-shopcam-https.service)
phase=20

report_failure() {
    logger -t voc-shopcam-install -- "Maintenance failed in phase $phase" || true
}

die() { printf 'ShopCam: %s\n' "$*" >&2; report_failure; exit "$phase"; }
trap 'report_failure; exit "$phase"' ERR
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
    [[ ! -e $state/camera-request.json && ! -e $state/camera-secondary/camera-request.json ]] || die 'Wait for the pending camera change.'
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
    # A retained or incomplete directory is never trusted as package content.
    # Build in its final location so venv entry points keep valid paths.
    if [[ -e $release || -L $release ]]; then
        release=$(mktemp -d -- "$root/releases/$version.XXXXXXXX")
        chmod 0755 "$release"
    fi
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
    local ffmpeg="$root/current/bin/ffmpeg"
    printf '%s  %s\n' b981c3bcf3250d352bcdb568ab028ef3dfe9140897d8d3d95a3a2a09b44fc7a4 "$ffmpeg" | sha256sum -c - \
        || die 'The active release does not have the expected hardware encoder.'
    install -D -m 0755 "$ffmpeg" "$release/bin/ffmpeg"
    install -d -m 0755 "$release/maintenance/admin"
    install -m 0644 "$source_dir"/admin/*.py "$release/maintenance/admin/"
    install -m 0644 "$source_dir"/{shopcam-appliance.sh,verify-backup.py,VERSION,admin-release.conf,shopcam-maintenance.caddy} "$release/maintenance/"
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
    local label=$1 destination partial checksum file entry
    install -d -m 0700 "$backup_root"
    destination="$backup_root/$(date -u +%Y%m%dT%H%M%SZ)-$label.tar.gz"
    partial="$destination.partial"
    checksum="$destination.sha256.partial"
    [[ ! -e $destination && ! -e $partial && ! -e $checksum ]] || die 'A backup with the same timestamp already exists.'
    local extra=()
    if [[ -f $root/local-install ]]; then
        extra+=(opt/voc-shopcam/local-install var/lib/voc-shopcam-admin/local-account.json)
        if [[ -f /var/lib/voc-shopcam-admin/transport.json ]]; then extra+=(var/lib/voc-shopcam-admin/transport.json); fi
    fi
    if [[ -d /etc/NetworkManager/system-connections ]]; then extra+=(etc/NetworkManager/system-connections); fi
    # Caddy stays online. Archive the CA material, leaving its live caches and logs alone.
    for file in root.crt root.key intermediate.crt intermediate.key; do
        entry="var/lib/voc-shopcam-proxy/caddy/pki/authorities/local/$file"
        if [[ -f /$entry ]]; then extra+=("$entry"); fi
    done
    if ! tar -C / -czf "$partial" "${extra[@]}" etc/hosts etc/voc-shopcam opt/voc-shopcam/current \
            etc/systemd/system/voc-shopcam.service etc/systemd/system/voc-shopcam-camera.service \
            etc/systemd/system/voc-shopcam-https.service var/lib/voc-shopcam; then
        die 'Backup archive creation failed. The incomplete archive is marked .partial.'
    fi
    tar -tzf "$partial" >/dev/null || die 'Backup archive readback failed.'
    python3 "$source_dir/verify-backup.py" "$partial" || die 'Backup data verification failed.'
    local digest
    digest=$(sha256sum "$partial") || die 'Backup checksum failed.'
    printf '%s  %s\n' "${digest%% *}" "${destination##*/}" > "$checksum"
    mv -T -- "$partial" "$destination"
    mv -T -- "$checksum" "$destination.sha256"
    printf 'Verified backup: %s\n' "$destination"
}

install_maintenance_gateway() {
    local live="$config/Caddyfile" snippet="$config/shopcam-maintenance.caddy" saved
    local import_line="    import /etc/voc-shopcam/shopcam-maintenance.caddy"
    if grep -Fxq "$import_line" "$live" && cmp -s "$source_dir/shopcam-maintenance.caddy" "$snippet"; then
        return 0
    fi
    # Fresh images already include the snippet. Migrate only the known local install template.
    grep -Fxq '(shopcam_local_proxy) {' "$live" || return 1
    saved=$(mktemp -d "$config/.maintenance-gateway.XXXXXX") || return
    if ! cp -a "$live" "$saved/Caddyfile" ||
        { [[ -e $snippet ]] && ! cp -a "$snippet" "$saved/snippet"; }; then
        return 1
    fi
    if install -m 0644 "$source_dir/shopcam-maintenance.caddy" "$snippet" &&
        { grep -Fxq "$import_line" "$live" ||
            { cp -a "$live" "$saved/updated" &&
              awk -v line="$import_line" '{ print } $0 == "(shopcam_local_proxy) {" { print line }' "$live" > "$saved/updated" &&
              mv -T "$saved/updated" "$live"; }; } &&
        /usr/bin/caddy adapt --config "$live" --adapter caddyfile >/dev/null &&
        systemctl restart voc-shopcam-https.service; then
        rm -f "$saved/Caddyfile" "$saved/snippet"
        rmdir "$saved"
        return 0
    fi
    mv -T "$saved/Caddyfile" "$live"
    if [[ -e $saved/snippet ]]; then mv -T "$saved/snippet" "$snippet"; else rm -f "$snippet"; fi
    systemctl start voc-shopcam-https.service || true
    rmdir "$saved" 2>/dev/null || true
    return 1
}

end_backup_window() {
    local result=$?
    trap - EXIT
    if (( result )); then
        systemctl start "${services[@]}" || printf 'ShopCam: Service recovery requires review.\n' >&2
    fi
    rm -f -- "$backup_active"
    exit "$result"
}

begin_backup_window() {
    require_idle
    trap end_backup_window EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    install -m 0644 /dev/null "$backup_active"
    require_idle
    # There is no stable backup while the recorder or the camera inventory can write.
    systemctl stop voc-shopcam.service voc-shopcam-camera.service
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
    require_idle
    case "$operation" in
        update)
            phase=21
            command -v v4l2-ctl >/dev/null || die 'The existing Pi v4l-utils package is required.'
            build_release
            candidate=$release
            phase=22
            enable_persistent_diagnostics || die 'Could not enable the persistent diagnostic journal.'
            install_maintenance_gateway || die 'Could not configure the maintenance page.'
            ;;
        rollback) phase=24; candidate=$(readlink -f "$root/previous"); test -d "$candidate/units" ;;
    esac
    phase=23
    begin_backup_window
    write_backup "$operation"
    phase=24
    if [[ $operation == backup ]]; then
        systemctl start voc-shopcam-camera.service voc-shopcam.service
        wait_camera || die 'Backup verified, but the recorder or camera did not recover.'
    else
        if [[ ! -d $previous/units ]]; then
            install -d -m 0755 "$previous/units"
            install -m 0644 /etc/systemd/system/voc-shopcam-camera.service /etc/systemd/system/voc-shopcam.service "$previous/units/"
        fi
        if [[ -f $config/ShopCam-Local-CA.cer ]]; then
            install -m 0644 "$config/ShopCam-Local-CA.cer" "$root/ShopCam-Local-CA.cer"
        fi
        if ! switch_release "$candidate" || ! wait_camera ||
            { [[ $operation == update ]] && ! repair_local_hostname; } ||
            ! restart_release_admin; then
            systemctl stop voc-shopcam.service voc-shopcam-camera.service
            if ! switch_release "$previous" || ! wait_camera; then
                phase=25
                die 'The prior release was selected but camera recovery requires review. The backup is retained.'
            fi
            die 'Health check failed. The previous release and camera service are active again.'
        fi
        point_release "$previous" previous
    fi
}


if [[ ${1:-} == check-version ]]; then
    read_version
    exit
fi
verify_host
case "${1:-}" in
    backup|update|rollback) maintenance "$1" ;;
    uninstall)
        begin_backup_window
        write_backup uninstall
        systemctl disable --now "${services[@]}"
        printf 'Appliance services disabled. Data, certificates, releases and the backup are retained.\n'
        ;;
    *) die 'Use check-version, backup, update, rollback or uninstall.' ;;
esac
