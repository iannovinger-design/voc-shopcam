# Install ShopCam 0.7.0 · Public Beta 3

You need a Raspberry Pi 4 Model B, at least one USB webcam or compatible local HTTP MJPEG camera, Ethernet for first boot, and a spare microSD card. A 32 GB card was used in testing. Flashing the microSD card erases its existing contents. Keep your current working card intact.

1. Download the [Raspberry Pi 4 image](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/ShopCam-0.7.0-Pi4.img.zst) and [SHA-256 checksums](https://github.com/iannovinger-design/voc-shopcam/releases/download/v0.7.0/SHA256SUMS.txt). Compare the downloaded image's SHA-256 to the image entry. On Windows, use `Get-FileHash ShopCam-0.7.0-Pi4.img.zst` in PowerShell if you want to verify the download yourself. On macOS, use `shasum -a 256 ShopCam-0.7.0-Pi4.img.zst`.
2. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/), choose **Raspberry Pi 4**, then **Use custom** and select the compressed image. Choose the spare microSD card carefully. Imager erases the selected drive. Skip Imager customization and wait for write verification.
3. With the Pi powered off, insert the card and connect Ethernet and any USB webcam. Power it on. Find the Pi's address in your router's connected-device list and open it from a browser on the same trusted network. Create the ShopCam owner account.
4. While the recorder and render queue are idle, open **System → Network Settings**, set your country, and join Wi-Fi. Open the wireless address shown in ShopCam, unplug Ethernet, and reboot from **System**. Reopen the wireless address and sign in.
5. For a network camera, open **Camera settings**, choose Network MJPEG, give it a name, and enter the camera’s local HTTP MJPEG stream URL. Confirm the camera is **Ready**, take a snapshot, and make a short recording. When rendering completes, play and download the MP4.

Use ShopCam on a trusted local network. Keep independent copies of recordings you want to retain. See [hardware and limitations](HARDWARE.md), [troubleshooting](TROUBLESHOOTING.md), and [report an installation result](https://github.com/iannovinger-design/voc-shopcam/issues/new?template=installation.yml).

## Already running ShopCam?

Keep your existing card. If you run Public Beta 1 and have never configured production signing trust, follow the [one-time trust setup](PUBLIC-BETA-1-UPGRADE.md). On an installation with production trust, finish recording and rendering, then choose **System → Maintenance and updates → Beta → Check for updates → Install verified update**. After updating, confirm **About** shows 0.7.0 and play an existing clip. On 0.7.0 you can also use **Upload signed update** with the signed bundle. Use **Roll back to previous release** in System if needed.
