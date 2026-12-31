# ShopCam 0.7.0 · Public Beta 3

ShopCam turns a Raspberry Pi 4 and up to two cameras into a browser-operated workshop time-lapse recorder. It is free and open source, runs locally, and needs no cloud account or subscription.

**[Download the Raspberry Pi 4 image (1.15 GB)](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/ShopCam-0.7.0-Pi4.img.zst)** · [Release notes and install guide](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.7.0) · [SHA-256 checksums](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/SHA256SUMS.txt)

![ShopCam 0.6.12 with two live USB camera previews](screenshots/shopcam-0.6.12-dual-preview.png)

## What ShopCam does

- **Network MJPEG:** Use USB webcams, compatible local HTTP MJPEG cameras, or one of each. Enter the network camera’s stream URL in **Camera settings**.
- **Two camera views:** Preview and record independently, or link the cameras on a shared time-lapse schedule. Each camera produces a separate MP4.
- **Signed browser updates:** Check for and install verified releases from **System**. Beta 3 also supports uploading a signed update bundle. Verified backups and rollback are available in the same interface.
- Take JPEG snapshots and render, play, or download MP4s locally. Keep camera assignments across supported reconnects and recover interrupted recordings.

## Install or upgrade

- **New installation:** Download the Pi 4 image above, verify its SHA-256, and flash it with Raspberry Pi Imager using **Use custom**. **Flashing erases the selected microSD card.** Boot with Ethernet and complete setup in your browser.
- **Existing installation with production signing trust:** Keep your card. Finish recording and rendering, then open **System → Maintenance and updates**, select **Beta**, click **Check for updates**, and choose **Install verified update** when 0.7.0 is offered.
- **Public Beta 1 (0.6.7) without production signing trust:** Complete the [one-time Beta 1 trust setup](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/PUBLIC-BETA-1-UPGRADE.md), then use the same browser update steps.

Earlier releases remain available: [Public Beta 1](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1), [Public Beta 2 (0.6.11)](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-2), and [Public Beta 2 maintenance update (0.6.12)](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.6.12).

## Recording library and administration

![ShopCam recording library with two finished linked time-lapse tracks](screenshots/shopcam-0.6.12-recording-library.png)

![ShopCam System Administration with resource readings and maintenance controls](screenshots/shopcam-0.6.12-system.png)

## Help improve ShopCam

[Share install results](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml), [report a bug](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml), or read the [contribution guide](CONTRIBUTING.md). Remove credentials, network details, and private recordings from attachments.

The [0.7.0 release](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.7.0) includes its matching source companion. See [licensing and corresponding source](LICENSING.md).

## Acknowledgments

- Ian Novinger leads ShopCam for Valley Oak Customs and owns the product and release decisions.
- Dex (OpenAI Codex) assisted with implementation, testing, and release preparation.
- Sparky (ChatGPT) helped plan the project presentation and organize the documentation.
