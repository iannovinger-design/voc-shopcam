# ShopCam 0.7.0 · Public Beta 3

ShopCam is a free, open-source workshop time-lapse recorder for Raspberry Pi 4. It runs locally without a cloud account or subscription.

## What changed

- Use up to two USB cameras, local HTTP MJPEG cameras, or a mix. Record independently or link the views on one capture schedule and save separate MP4s. USB assignments remain saved when you select a network source.
- Upload a signed update bundle directly in System. ShopCam verifies the installed trust, verifies a backup, and provides browser rollback. The existing Beta feed remains the simplest update path for public installs.
- PiLight can display both ShopCam previews through the existing integration route. New tokens are preview-only. Previously enabled private recording-control grants retain their configured access.
- Updates recognize the qualified public and private gateway layouts. Recorder startup can be checked with the primary camera unavailable. Recording and reboot lockouts remain in place.

## New installations

Verify the [Raspberry Pi 4 image](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/ShopCam-0.7.0-Pi4.img.zst) against [SHA-256 checksums](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/SHA256SUMS.txt). In Raspberry Pi Imager, choose Raspberry Pi 4 → Use custom, select the downloaded image and your intended microSD card. **Flashing erases that card.** Boot with Ethernet and USB camera connected. Open the Pi’s IP address, create the administrator account, and use System → Network Settings for Wi-Fi. Finish recording and rendering before opening Network Settings. Select your country, save it, then scan and connect. If the page reports no adapter during capture or rendering, wait for Render queue idle and reopen Network Settings.

## Existing installations

Keep the existing card. With capture and rendering idle, select System → Beta → Check for updates → Install verified update when available. Public Beta 1 requires the [one-time signing trust setup](PUBLIC-BETA-1-UPGRADE.md) if it has not already been completed. The signed beta upload bundle is for installations that already have Upload signed update and the established production verification key. For private 0.6.1207 installations, the installer migration was rehearsed in an ARM64 guest. The browser upload path requires that installation to already trust the production key. Before updating, save a copy of important recordings. After the update, open About and confirm 0.7.0, then play an existing clip. To revert, wait for recording and rendering to finish, then choose Roll back to previous release in System.

## Camera notes

Network cameras use local HTTP MJPEG with private IPv4 addresses. Keep other direct readers closed if the camera accepts only one upstream connection. ShopCam browser clients and PiLight use the same acquired frames. Linked network capture uses the arrival time on the Pi, so the resulting timelines are aligned to shared slots and do not guarantee simultaneous camera exposures. Serial-less USB identification was verified in simulation only. Simultaneous recording was tested for one hour. Continuous 24-hour recording has not been qualified.

The representative 0.6.12 physical upgrade passed browser installation, rollback, reinstall, settings and media preservation, linked Logitech/FlashForge hardware rendering and browser playback, and recovery of both linked tracks after a controlled recorder process interruption. A clean Pi 4 installation passed first-run setup, Wi-Fi configuration, USB camera operation and FlashForge recording, rendering and playback. The clean image passed reboot and sign-in over Wi-Fi with Ethernet unplugged, retained camera settings and clips, and verified the production Beta feed. The controlled recorder interruption does not qualify abrupt power loss.

## Source and notices

The matching ShopCam source companion is included. ShopCam-owned code remains under AGPL-3.0-only under the established release policy. The factory build uses the frozen Raspberry Pi OS base and retained OS and firmware companion set. [Public Beta 1 OS source and notices](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1)

[Report a problem](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml)
