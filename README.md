# ShopCam

ShopCam turns a Raspberry Pi 4 and a USB webcam into a browser-operated workshop time-lapse recorder. Preview your work, save JPEG snapshots, and download finished MP4 videos. ShopCam operates locally without a cloud account or subscription. Capture and rendering run on the Pi.

**[Get Public Beta 2](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-2)** | [Public Beta 1](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1)** · [Install ShopCam](QUICK-START.md) · [Supported hardware](HARDWARE.md) · [Release notes](RELEASE-NOTES.md) · [Report a problem](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml)

![ShopCam dashboard showing live preview and recording controls](screenshots/beta-dashboard.png)

*The ShopCam dashboard running with a demo camera. [See the mobile view](screenshots/beta-mobile.png).*

## Get started

Use Raspberry Pi Imager to write the single ShopCam image to a spare microSD card. Boot with Ethernet and your USB camera connected, create the owner account in your browser, then configure Wi-Fi and reboot. Setup requires no keyboard, display, SSH, or first-boot downloads. [Follow the quick start](QUICK-START.md).

## What works in this beta

- View one USB camera at a time, save native-resolution JPEG snapshots, and record workshop time-lapses.
- Render and play MP4 recordings locally, including with internet access disconnected. The Pi 4 hardware encoder handles H.264 rendering.
- Use the Logitech QuickCam Pro 9000 or the tested 8MP USB camera. See the [hardware notes](HARDWARE.md) for tested modes and limitations. Ribbon-connected CSI cameras are outside this beta.

## Public Beta 2

ShopCam 0.6.11 adds two simultaneous USB previews and independent recording controls. Linked time-lapses share a schedule and produce a separate MP4 for each camera. ShopCam restores saved assignments and settings for the tested cameras, keeps the other track recording when one camera disconnects, and recovers interrupted takes after reboot. Backup and rollback now show a maintenance page while capture is paused.

Public Beta 1 remains available. See the [candidate release notes](RELEASE-NOTES.md#public-beta-2--0611) for qualification details and the [installation guide](QUICK-START.md) for the supported install path.

## Help improve ShopCam

[Share install results](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml), [report a bug](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=bug.yml), or read the [contribution guide](CONTRIBUTING.md). Keep credentials, network details, and private recordings out of issue attachments.

See [licensing and corresponding source](LICENSING.md).

For the exact code and build inputs used in Public Beta 1, download the corresponding-source assets from the release page. The application source here comes from the matching Public Beta 1 source archive.

## Acknowledgments

- Ian Novinger leads ShopCam for Valley Oak Customs and owns the product and release decisions.
- Dex (OpenAI Codex) assisted with implementation, testing, and release preparation.
- Sparky (ChatGPT) helped plan the project presentation and organize the documentation.
