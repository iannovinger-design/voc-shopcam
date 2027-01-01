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
gateway_recovery_copy=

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

wait_recorder() {
    for ((attempt=0; attempt<45; attempt++)); do
        if curl --fail --silent --max-time 2 http://127.0.0.1:8765/api/status |
            python3 -c 'import json,sys; s=json.load(sys.stdin); sys.exit(not (isinstance(s.get("recordings"),list) and isinstance(s.get("camera",{}).get("ready"),bool)))' 2>/dev/null; then
            return
        fi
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

known_gateway_snippet() {
    local digest
    [[ -f $1 && ! -L $1 ]] || return 1
    digest=$(sha256sum -- "$1") || return
    case "${digest%% *}" in
        c458d19c22106b8cc6f58fbc0dd5d1c4c5f591d326e25778a1ed45115cab4048|\
        9e00cee5583842ac0fe7abcd0c23673332f516c8b044a8bace6259f8ab826a65|\
        4a49542f83ce0bf83c2410e3a6501a8e896804afc7c3d83be1b145089a67f6a6|\
        7a3dcaf293c133e4f9ed0015cf66334fa0e95d482e90f1a4f8ae4cfed6cf0313) return 0 ;;
        *) return 1 ;;
    esac
}

gateway_layout() {
    local live="$config/Caddyfile" snippet="$config/shopcam-maintenance.caddy" digest
    [[ -f $live && ! -L $live ]] || return 1
    digest=$(sed 's/\r$//' "$live" | sha256sum) || return
    case "${digest%% *}" in
        ccb1a895fa3c69931b2b9618246bb6f1504751a49426720bf2aa8bc9170788dc)
            if [[ -e $snippet || -L $snippet ]]; then known_gateway_snippet "$snippet" || return 1; fi
            printf 'legacy\n' ;;
        6448c717534f0bf70c172da3e239b86ffaead760dc44b4b7643ed1e899c82040)
            known_gateway_snippet "$snippet" || return 1
            printf 'imported\n' ;;
        *) return 1 ;;
    esac
}

install_maintenance_gateway() {
    local wanted=$1 live="$config/Caddyfile" snippet="$config/shopcam-maintenance.caddy" saved
    local import_line="    import /etc/voc-shopcam/shopcam-maintenance.caddy" layout
    layout=$(gateway_layout) || return 1
    if [[ $wanted == legacy && $layout == legacy ]]; then return 0; fi
    if [[ $wanted != legacy ]]; then known_gateway_snippet "$wanted" || return 1; fi
    if grep -Fxq "$import_line" "$live" && cmp -s "$wanted" "$snippet"; then
        return 0
    fi
    # Fresh images already include the snippet. Migrate only the known local install template.
    grep -Fxq '(shopcam_local_proxy) {' "$live" || return 1
    saved=$(mktemp -d "$config/.maintenance-gateway.XXXXXX") || return
    if ! cp -a "$live" "$saved/Caddyfile" ||
        { [[ -e $snippet ]] && ! cp -a "$snippet" "$saved/snippet"; }; then
        return 1
    fi
    if { [[ $wanted == legacy ]] || install -m 0644 "$wanted" "$snippet"; } &&
        cp -a "$live" "$saved/updated" &&
        awk -v line="$import_line" -v legacy="$wanted" '
            { sub(/\r$/, "") }
            $0 == line { next }
            { print }
            $0 == "(shopcam_local_proxy) {" && legacy != "legacy" { print line }
        ' "$live" > "$saved/updated" &&
        mv -T "$saved/updated" "$live" &&
        /usr/bin/caddy adapt --config "$live" --adapter caddyfile >/dev/null &&
        systemctl restart voc-shopcam-https.service; then
        rm -f "$saved/Caddyfile" "$saved/snippet"
        rmdir "$saved"
        return 0
    fi
    mv -T "$saved/Caddyfile" "$live"
    if [[ -e $saved/snippet ]]; then mv -T "$saved/snippet" "$snippet"; else rm -f "$snippet"; fi
    systemctl restart voc-shopcam-https.service || return 1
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
    if [[ -n $gateway_recovery_copy ]]; then rm -f -- "$gateway_recovery_copy"; fi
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
    local operation=$1 previous candidate layout target_gateway recovery_gateway
    test -L "$root/current"
    previous=$(readlink -f "$root/current")
    require_idle
    if [[ $operation != backup ]]; then
        phase=22
        layout=$(gateway_layout) || die 'The gateway is not a supported ShopCam layout. Keep the installed release and check the system journal.'
        if [[ $layout == legacy && $(cat "$previous/VERSION") != 0.6.7 ]]; then
            die 'Only stock Public Beta 1 can use the legacy gateway layout.'
        fi
        recovery_gateway=legacy
        if [[ $layout == imported ]]; then
            recovery_gateway="$previous/maintenance/shopcam-maintenance.caddy"
            if [[ $(cat "$previous/VERSION") == 0.6.7 && ! -e $recovery_gateway ]]; then
                # Stock Beta 1 can have an imported public snippet after a 0.6.x rollback.
                recovery_gateway="$config/shopcam-maintenance.caddy"
            fi
            cmp -s "$recovery_gateway" "$config/shopcam-maintenance.caddy" ||
                die 'The active gateway does not match the installed release.'
        fi
    fi
    case "$operation" in
        update)
            phase=21
            command -v v4l2-ctl >/dev/null || die 'The existing Pi v4l-utils package is required.'
            build_release
            candidate=$release
            phase=22
            enable_persistent_diagnostics || die 'Could not enable the persistent diagnostic journal.'
            ;;
        rollback) phase=24; candidate=$(readlink -f "$root/previous"); test -d "$candidate/units" ;;
    esac
    if [[ $operation != backup ]]; then
        target_gateway="$candidate/maintenance/shopcam-maintenance.caddy"
        if [[ $(cat "$candidate/VERSION") == 0.6.7 && ! -e $target_gateway ]]; then
            target_gateway=legacy
        else
            known_gateway_snippet "$target_gateway" || die 'The selected release has an unsupported maintenance gateway.'
        fi
    fi
    phase=23
    begin_backup_window
    if [[ ${recovery_gateway:-} == "$config/shopcam-maintenance.caddy" ]]; then
        gateway_recovery_copy=$(mktemp /run/voc-shopcam-gateway.XXXXXXXX)
        install -m 0600 "$recovery_gateway" "$gateway_recovery_copy"
        recovery_gateway=$gateway_recovery_copy
    fi
    write_backup "$operation"
    phase=24
    if [[ $operation == backup ]]; then
        systemctl start voc-shopcam-camera.service voc-shopcam.service
        wait_recorder || die 'Backup verified, but the recorder did not recover.'
    else
        if [[ ! -d $previous/units ]]; then
            install -d -m 0755 "$previous/units"
            install -m 0644 /etc/systemd/system/voc-shopcam-camera.service /etc/systemd/system/voc-shopcam.service "$previous/units/"
        fi
        if [[ -f $config/ShopCam-Local-CA.cer ]]; then
            install -m 0644 "$config/ShopCam-Local-CA.cer" "$root/ShopCam-Local-CA.cer"
        fi
        if ! switch_release "$candidate" || ! wait_recorder ||
            ! install_maintenance_gateway "$target_gateway" ||
            { [[ $operation == update ]] && ! repair_local_hostname; } ||
            ! restart_release_admin; then
            systemctl stop voc-shopcam.service voc-shopcam-camera.service
            if ! switch_release "$previous" || ! wait_recorder ||
                ! install_maintenance_gateway "$recovery_gateway"; then
                phase=25
                die 'Prior release or gateway recovery requires review. The backup is retained.'
            fi
            die 'Activation failed. The previous release and gateway have been restored.'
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
