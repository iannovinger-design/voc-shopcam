#!/bin/bash
set -euo pipefail
[[ $(id -u) == 0 ]]
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
version=$(bash "$source_dir/shopcam-appliance.sh" check-version)
[[ $(readlink -f /opt/voc-shopcam/current) == "/opt/voc-shopcam/releases/$version" ]]
install -d -m 0755 /usr/lib/voc-shopcam-admin /var/lib/voc-shopcam-releases
install -m 0644 "$source_dir"/admin/{daemon,releases,passwords,local_access,network}.py /usr/lib/voc-shopcam-admin/
install -m 0644 "$source_dir/units/voc-shopcam-admin.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now voc-shopcam-admin.service
