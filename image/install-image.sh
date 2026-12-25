#!/bin/bash
set -euo pipefail
payload=${2:-/tmp/shopcam-image-input}
mode=${1:-image}
[[ $mode == image || $mode == --official-os ]]
version=$(bash "$payload/appliance/shopcam-appliance.sh" check-version)
release="/opt/voc-shopcam/releases/$version"
id vocshopcam >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vocshopcam
install -d -m 0755 "$release/units" /etc/voc-shopcam /usr/lib/voc-shopcam-image /usr/lib/voc-shopcam-admin /var/lib/voc-shopcam-releases
cp -a "$payload/shopcam" "$release/"
printf "%s  %s\n" b981c3bcf3250d352bcdb568ab028ef3dfe9140897d8d3d95a3a2a09b44fc7a4 "$payload/appliance/bin/ffmpeg" | sha256sum -c -
install -D -m 0755 "$payload/appliance/bin/ffmpeg" "$release/bin/ffmpeg"
install -d -m 0755 "$release/codec-notices"
install -m 0644 "$payload/appliance/codec-notices/"* "$release/codec-notices/"
install -m 0644 "$payload/appliance/VERSION" "$release/VERSION"
install -m 0644 "$payload/appliance/shopcam-maintenance.caddy" /etc/voc-shopcam/
install -m 0644 "$payload/appliance/RELEASE.json" "$release/RELEASE.json"
install -m 0644 "$payload/appliance/units/"*.service "$release/units/"
python3 -m venv "$release/.venv"
requirements="$payload/requirements.txt"
lock_options=()
if [[ -f $payload/appliance/requirements-arm64.lock ]]; then
    install -m 0644 "$payload/appliance/requirements-arm64.lock" "$release/requirements-arm64.lock"
    requirements="$release/requirements-arm64.lock"
    lock_options=(--require-hashes)
fi
"$release/.venv/bin/python" -m pip --disable-pip-version-check install --no-index --find-links "$payload/wheels" \
    --only-binary=:all: "${lock_options[@]}" -r "$requirements"
ln -s "$release" /opt/voc-shopcam/current
install -m 0644 /dev/null /opt/voc-shopcam/first-setup-required
install -m 0644 /dev/null /opt/voc-shopcam/local-install
install -m 0644 "$payload/appliance/units/"*.service /etc/systemd/system/
install -m 0644 "$payload/appliance/admin/"*.py /usr/lib/voc-shopcam-admin/
trust="$payload/image/release-trust"
if [[ -d $trust ]]; then
    if [[ -f $trust/feed.url ]]; then
        PYTHONPATH=/usr/lib/voc-shopcam-admin python3 - "$trust/feed.url" <<'PY'
from pathlib import Path
import sys
from releases import validate_feed_url

validate_feed_url(Path(sys.argv[1]).read_text(encoding="ascii").strip())
PY
    fi
    expected=$(cat "$trust/public-key.sha256")
    [[ $expected =~ ^[a-f0-9]{64}$ ]]
    actual=$(openssl pkey -pubin -in "$trust/public-key.pem" -pubout -outform DER | sha256sum)
    [[ ${actual%% *} == "$expected" ]]
    openssl pkey -pubin -in "$trust/public-key.pem" -pubout -out /etc/voc-shopcam/release-key.pem
    if [[ -f $trust/feed.url ]]; then
        install -m 0644 "$trust/feed.url" /etc/voc-shopcam/release-feed.url
    fi
fi
install -d -m 0755 "$release/maintenance/admin" /etc/systemd/system/voc-shopcam-admin.service.d
install -m 0644 "$payload/appliance/"{shopcam-appliance.sh,verify-backup.py,VERSION,admin-release.conf,shopcam-maintenance.caddy} "$release/maintenance/"
install -m 0644 "$payload/appliance/90-voc-shopcam-journal.conf" "$release/maintenance/"
install -D -m 0644 "$payload/appliance/90-voc-shopcam-journal.conf" /etc/systemd/journald.conf.d/90-voc-shopcam-journal.conf
install -m 0644 "$payload/appliance/admin/"*.py "$release/maintenance/admin/"
install -m 0644 "$payload/appliance/admin-release.conf" /etc/systemd/system/voc-shopcam-admin.service.d/10-release.conf
install -m 0644 "$payload/image/"{Caddyfile.local,first-boot.sh,gateway-sync.py,configure-discovery.py} /usr/lib/voc-shopcam-image/
validation_key="$payload/image/private-validation-owner.pub"
if [[ -f $validation_key ]]; then
    [[ $mode == image ]]
    [[ $(wc -l < "$validation_key") == 1 ]]
    grep -Eq '^ssh-ed25519 [A-Za-z0-9+/]+(={0,2})$' "$validation_key"
    ssh-keygen -l -f "$validation_key"
    install -m 0644 "$validation_key" /usr/lib/voc-shopcam-image/private-validation-owner.pub
    install -D -m 0644 "$payload/image/private-validation-ssh.conf" /etc/ssh/sshd_config.d/10-voc-shopcam-private.conf
fi
install -D -m 0644 "$payload/appliance/00-voc-shopcam.conf" /etc/ssh/sshd_config.d/00-voc-shopcam.conf
install -m 0644 "$payload/appliance/00-voc-shopcam.conf" "$release/maintenance/"
if [[ $mode == image ]]; then
    systemctl disable ssh.service
fi
install -m 0644 "$payload/image/"{voc-shopcam-first-boot.service,voc-shopcam-gateway-sync.service,voc-shopcam-gateway-sync.timer} /etc/systemd/system/
python3 /usr/lib/voc-shopcam-image/configure-discovery.py /etc/avahi/avahi-daemon.conf
install -d /etc/avahi/services
install -m 0644 "$payload/image/shopcam-avahi.service.xml" /etc/avahi/services/voc-shopcam.service
for unit in voc-shopcam-camera voc-shopcam voc-shopcam-admin voc-shopcam-https; do
    install -d "/etc/systemd/system/$unit.service.d"
    printf '[Unit]\nConditionPathExists=/etc/voc-shopcam/Caddyfile\n' > "/etc/systemd/system/$unit.service.d/first-boot.conf"
done
if [[ $mode == image ]]; then
    systemctl disable caddy.service || true
else
    systemctl disable --now caddy.service
fi
systemctl enable voc-shopcam-first-boot.service voc-shopcam-camera.service voc-shopcam.service \
    voc-shopcam-admin.service voc-shopcam-https.service voc-shopcam-gateway-sync.timer avahi-daemon.service
# Remove build-time SSH identity if a base package post-install generated it.
if [[ $mode == image ]]; then
    find /etc/ssh -maxdepth 1 -type f -name 'ssh_host_*key*' -delete
fi
test ! -e /etc/voc-shopcam/Caddyfile
test ! -e /var/lib/voc-shopcam/recordings.sqlite3
test ! -e /var/lib/voc-shopcam-proxy
