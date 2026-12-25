# ShopCam 0.6.12 · Public Beta 2

ShopCam turns a Raspberry Pi 4 and up to two USB webcams into a browser-operated workshop time-lapse recorder. It is free and open source, runs locally, and needs no cloud account or subscription.

**[Download ShopCam 0.6.12 on GitHub](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.6.12)** · [Quick start](QUICK-START.md) · [Hardware](HARDWARE.md) · [Release notes](RELEASE-NOTES.md)

![ShopCam 0.6.12 with two live USB camera previews](screenshots/shopcam-0.6.12-dual-preview.png)

## What ShopCam does

- Preview up to two USB cameras. Record independently or link the cameras on a shared time-lapse schedule, with a separate MP4 for each view.
- Take JPEG snapshots and render, play, or download MP4s locally.
- Keep camera assignments across supported reconnects and recover interrupted recordings.
- Install signed updates from the browser and use verified backups and rollback.

## Install or upgrade

- **New installation:** Download the ready-to-flash Raspberry Pi 4 image from the release and follow the [quick start](QUICK-START.md). Flashing erases the selected microSD card.
- **Existing Public Beta 1 (0.6.7):** Keep your card and follow the [one-time signing trust setup](PUBLIC-BETA-1-UPGRADE.md). Then check the Beta channel for the signed browser update.
- **Existing Public Beta 2 with production trust:** Open **System → Maintenance and updates**, select **Beta**, and check for updates. Version 0.6.12 fixes reinstall after rollback and gives clearer update failure messages.

[Public Beta 1](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1) and [Public Beta 2 version 0.6.11](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-2) remain available.

## Recording library and administration

![ShopCam recording library with two finished linked time-lapse tracks](screenshots/shopcam-0.6.12-recording-library.png)

![ShopCam System Administration with resource readings and maintenance controls](screenshots/shopcam-0.6.12-system.png)

## Help improve ShopCam

[Share install results](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml), [report a bug](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml), or read the [contribution guide](CONTRIBUTING.md). Remove credentials, network details, and private recordings from attachments.

The [0.6.12 release](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.6.12) includes its matching source companion. See [licensing and corresponding source](LICENSING.md).

## Acknowledgments

- Ian Novinger leads ShopCam for Valley Oak Customs and owns the product and release decisions.
- Dex (OpenAI Codex) assisted with implementation, testing, and release preparation.
- Sparky (ChatGPT) helped plan the project presentation and organize the documentation.
