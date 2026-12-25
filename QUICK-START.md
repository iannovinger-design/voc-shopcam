# Install ShopCam Public Beta 1

You need a Raspberry Pi 4 Model B, a compatible USB webcam, Ethernet for first boot, and a spare microSD card. A 32 GB card was used in testing. Flashing the microSD card erases its existing contents. Keep your current working card intact.

1. From [Public Beta 1](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-1), download `ShopCam-Public-Beta-1-Pi4.img.zst` and `GitHub-Prerelease-SHA256SUMS.txt`. Compare the downloaded image's SHA-256 to the image entry. On Windows, use `Get-FileHash ShopCam-Public-Beta-1-Pi4.img.zst` in PowerShell if you want to verify the download yourself. On macOS, use `shasum -a 256 ShopCam-Public-Beta-1-Pi4.img.zst`.
2. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/), choose **Raspberry Pi 4**, then **Use custom** and select the compressed image. Choose the spare microSD card carefully. Imager erases the selected drive. Skip Imager customization and wait for write verification.
3. With the Pi powered off, insert the card and connect the USB webcam and Ethernet. Power it on. Find the Pi's address in your router's connected-device list and open it from a browser on the same trusted network. Create the ShopCam owner account.
4. Open **System → Network Settings**, set your country, and join Wi-Fi. Open the wireless address shown in ShopCam, unplug Ethernet, and reboot from **System**. Reopen the wireless address and sign in.
5. Confirm the camera is **Ready**, take a snapshot, and make a short recording. When rendering completes, play and download the MP4.

Use ShopCam on a trusted local network. Keep independent copies of recordings you want to retain. See [hardware and limitations](HARDWARE.md), [troubleshooting](TROUBLESHOOTING.md), and [report an installation result](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml).

## Moving to Public Beta 2

For a fresh Pi 4 install, download the Public Beta 2 image from the [versioned release](https://github.com/iannovinger-design/voc-shopcam/releases/tag/public-beta-2) and follow the same Imager steps. Existing installations can use the [one-time upgrade guide](PUBLIC-BETA-1-UPGRADE.md).
