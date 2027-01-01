# ShopCam 0.7.4 · LAN camera sharing

ShopCam turns a Raspberry Pi 4 and up to two USB or local HTTP MJPEG cameras into a browser-operated workshop time-lapse recorder. It is free and open source, runs locally, and needs no cloud account or subscription.

**[ShopCam releases](https://github.com/iannovinger-design/voc-shopcam/releases)** · [Quick start](QUICK-START.md) · [Hardware](HARDWARE.md) · [0.7.4 release notes](RELEASE-NOTES-0.7.4.md)

![ShopCam 0.6.12 with two live USB camera previews](screenshots/shopcam-0.6.12-dual-preview.png)

## What ShopCam does

- Preview up to two USB or local HTTP MJPEG cameras. Record independently or link the cameras on a shared time-lapse schedule, with a separate MP4 for each view.
- Take JPEG snapshots and render, play, or download MP4s locally.
- Keep camera assignments across supported reconnects and recover interrupted recordings.
- Install signed updates from the browser and use verified backups and rollback.

## Install or upgrade

- **New installation:** Start with the [0.7.0 Raspberry Pi 4 image](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.7.0), then apply the signed 0.7.4 update. Flashing erases the selected microSD card.
- **Existing installation with production trust:** Open **System → Maintenance and updates**. Check the **Beta** channel or use **Upload signed update** with the signed 0.7.4 browser bundle.
- **Public Beta 1 (0.6.7):** Follow the [one-time trust setup](PUBLIC-BETA-1-UPGRADE.md) before checking for updates.

## LAN camera sharing

Sharing is on by default. Copy the MJPEG or JPEG URL for either configured camera in **System → LAN camera sharing**. ShopCam allows two live streams across both cameras. JPEG snapshots do not occupy a live stream slot. Anyone who can reach the shared URLs can view the cameras without signing in. Use a trusted private LAN, keep the URLs off the internet, and turn sharing off in System if you do not need it.

[Public Beta 1](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1) and [Public Beta 2 version 0.6.11](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-2) remain available.

## Recording library and administration

![ShopCam recording library with two finished linked time-lapse tracks](screenshots/shopcam-0.6.12-recording-library.png)

![ShopCam System Administration with resource readings and maintenance controls](screenshots/shopcam-0.6.12-system.png)

## Help improve ShopCam

[Share install results](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml), [report a bug](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml), or read the [contribution guide](CONTRIBUTING.md). Remove credentials, network details, and private recordings from attachments.

Release downloads include their matching source companion. See [licensing and corresponding source](LICENSING.md).

## Acknowledgments

- Ian Novinger leads ShopCam for Valley Oak Customs and owns the product and release decisions.
- Dex (OpenAI Codex) assisted with implementation, testing, and release preparation.
- Sparky (ChatGPT) helped plan the project presentation and organize the documentation.
