# ShopCam operator guide

## First setup on an approved image

1. Verify the image SHA-256 and write it to a spare SD card in Raspberry Pi Imager. Keep the production card available for recovery.
2. Boot with the USB camera and Ethernet connected. For Wi-Fi, configure the network in Imager before writing.
3. Find the Pi in your router and open `http://<Pi IP>/`. Choose your administrator username and a password of at least eight characters. The first person to complete setup claims the device, so set it up promptly on a trusted LAN.
4. Select your camera and capture mode and apply the settings. Return to the recording page to capture a short test.

Local HTTP is unencrypted. Anyone who can observe or alter local traffic could intercept the password or session. Use private LAN access only.

## Recording and storage

Name the take, pick the capture interval and output rate, and select **Start recording**. Watch the elapsed time, captured frames and estimated video length. Select **Stop recording** when the supervised job is complete. The queue renders in the background. A ready entry allows playback, download, rename and confirmed deletion. Use **Recover clip** on an interrupted take after the camera or storage issue is resolved.

The Storage page shows finished video size, source frames, recovery data and available capacity. The reserve blocks capture when free space gets too low. Remove source frames once the finished video has been verified. Set retention to zero to keep automatic deletion off.

Under the live preview, enter an optional name and select **Take snapshot**. You can save a JPEG while a recording is running. The **Snapshots** link opens the snapshot library, where you can preview, rename, download or delete stills. The Storage page includes snapshot usage. Removing a recording or cleaning its source frames leaves saved snapshots available.

Choose **Appearance** on the dashboard. **System** follows the operating system’s appearance. **Light** and **Dark** override that preference for the browser and ShopCam address in use.

## System

The System page shows installed version, health, storage and sanitized diagnostics. Use it for signed updates, protected local backups, rollback, password changes and power controls. Confirm privileged actions with the current password. After an appliance restart or reboot, sign in again.

To switch to HTTPS, choose **Enable HTTPS**, open the certificate instructions, and verify the appliance CA through a trusted connection. Install that public CA, open the HTTPS link and confirm from the new signed-in session. At confirmation, HTTPS becomes the normal access path.

### Switch from Ethernet to Wi-Fi

In **System → Network Settings**, select your country and your Wi-Fi network. Enter its password and connect. Open the wireless address ShopCam displays in a second browser tab. Once live preview works there, unplug Ethernet. Keep Ethernet connected until the wireless connection is verified.

### Optional SSH administration

Normal setup, recording and backups use the browser. To administer Raspberry Pi OS, use the Linux username and SSH address shown in **System**. An upgraded appliance can offer **Set up Linux administrator**. Complete that step with your current ShopCam password. If SSH is off, use **Enable SSH**.

In Windows PowerShell or macOS Terminal, run `ssh <linux-username>@<Pi-IP>` and enter your password there. On first use, verify the host key before trusting it. If you reuse the Pi's IP after changing cards, compare the reported key with the key for that installation. Keep SSH on the trusted LAN. Set up a public key only if you want one.

### Update or roll back

Finish active recording and rendering. In **System**, select the approved release channel, check for updates, and review the offered version. Use **Install verified update** and confirm with the current password. The installer verifies the package and creates a local backup. The browser may disconnect while services recover.

Sign in again, confirm the new version, and check the camera and one existing recording. If the update causes a problem and System still opens, use **Roll back to previous release** and confirm with your password. Check the reported version and library after rollback. Contact the beta maintainer if your approved feed is unavailable or System does not open.

## Troubleshooting

- **Certificate warning after enabling HTTPS:** Check the appliance address and verified certificate trust before signing in.
- **Device discovery:** Confirm both devices are on the same private LAN and open the IPv4 address shown in your router.
- **Camera unavailable:** Confirm the USB cable, then check the Camera page for the model and supported modes. Use the accepted Logitech profile of 960 × 720 MJPEG at 5 fps as a conservative starting point.
- **Rendering fails:** Check free space and the library error. Preserve the take’s source frames and retry after correcting the issue.
- **iPhone Home Screen:** Use normal Safari and a Safari bookmark. A Home Screen launch can show a blank screen after authentication fails.

Submit sanitized diagnostics with a bug report when useful. Review them before sharing because device information and capacity measurements may be specific to your setup.
