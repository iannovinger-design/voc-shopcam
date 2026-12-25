# ShopCam releases

## Public Beta 2 maintenance update · 0.6.12

- Fixed reinstall after rollback when a directory for the incoming version is already retained. The installer prepares a fresh copy from the verified package and keeps the rollback target available.
- Update failure messages identify the failed phase and suggest what to check. Older versions may still show a generic error during the first upgrade.

The physical spare passed signed upgrade, rollback and reinstall with existing recordings and settings retained. The factory image passed clean setup, linked recording and playback, and Wi-Fi-only reboot. [Download 0.6.12](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.6.12)

## Public Beta 2 · 0.6.11

- Preview and record two USB cameras on a Raspberry Pi 4. Start and stop each track independently, or use a linked time-lapse with a common name and capture schedule. Each track exports its own MP4.
- Save camera assignments and settings across reconnects and reboots. The two tested cameras kept their assignments when moved between ports or connected in reverse order. Serial-less identification was tested in simulation only.
- Keep recording on the connected camera when the other drops out. Linked exports mark missing slots, and interrupted takes can be recovered after reboot.
- Follow backup and rollback on a browser maintenance page while ShopCam pauses capture and prevents conflicting actions.

The one-hour linked test saved 3,600 real frames per camera with zero missed slots. Simultaneous recording was tested for one hour. Continuous 24-hour recording has not been qualified. The clean factory image passed offline ARM64 tests, filesystem verification, and fresh-card acceptance. The production-signed update and rollback passed with a private on-device feed. The live feed signature and archive were subsequently verified.

See [installation](QUICK-START.md) and [tested hardware and limitations](HARDWARE.md).

## USB Public Beta 1

The first public beta targets Raspberry Pi 4 Model B with a USB webcam. The ready-to-flash image supports Ethernet-first browser enrollment, Wi-Fi setup, live preview, JPEG snapshots, time-lapse recording, and local hardware H.264 MP4 rendering.

Final physical acceptance passed on December 21, 2026. It covered fresh setup, Wi-Fi-only reboot, settings persistence, both tested USB cameras, switching, playback, downloads, and offline recording and rendering.

See [installation](QUICK-START.md), [tested hardware and known limitations](HARDWARE.md), and [licensing and corresponding source](LICENSING.md). Preserve your previous SD card and back up anything you want to keep before testing the beta.
