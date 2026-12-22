#!/bin/bash
set -euo pipefail
umask 077
config=/etc/voc-shopcam
install -d -m 0750 -o root -g caddy "$config"
previous_name=$(hostname -s)
name=$previous_name
if [[ $name == raspberrypi || $name == shopcam || $name == localhost ]]; then
    if [[ -f /usr/lib/voc-shopcam-image/private-validation-owner.pub ]]; then
        name=shopcam-rc5-test
    else
        name=shopcam-$(python3 -c 'import secrets; print(secrets.token_hex(3))')
    fi
    hostnamectl set-hostname "$name"
fi
python3 /usr/lib/voc-shopcam-admin/hostname_config.py /etc/hosts "$previous_name" "$name"
printf 'preserve_hostname: true\n' > /etc/cloud/cloud.cfg.d/91-voc-shopcam-hostname.cfg
install -m 0640 -o root -g caddy /usr/lib/voc-shopcam-image/Caddyfile.local "$config/Caddyfile"
printf 'SHOPCAM_DEVICE=/dev/video0\n' > "$config/camera.env"
python3 /usr/lib/voc-shopcam-image/gateway-sync.py --no-restart
ssh-keygen -A
if [[ -f /usr/lib/voc-shopcam-image/private-validation-owner.pub ]]; then
    mountpoint -q /boot/firmware
    ssh-keygen -l -E sha256 -f /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}' \
        > /boot/firmware/shopcam-rc5-ssh-fingerprint.txt
fi
systemctl enable --now ssh.service
systemctl start voc-shopcam-camera.service voc-shopcam.service voc-shopcam-admin.service voc-shopcam-https.service
touch "$config/provisioned"
systemctl start voc-shopcam-gateway-sync.timer
