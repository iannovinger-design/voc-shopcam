# ShopCam 0.6.6 RC5 private dependency candidate

- Updates Flask from 3.1.2 to 3.1.3 and the JPEG-focused Pillow build from 12.1.1 to 13.0.0.
- Appliance installation verifies hashes for all nine locked Python wheels and installs from the signed package without fetching additional Python dependencies.
- Retains the RC4 clock correction, hostname provisioning, recording, snapshot and administration workflows.

## 0.6.5 RC4 private candidate

- Match the camera timestamp clock throughout startup checks, preview and capture. Keep the existing freshness and watchdog thresholds.
- Correct the Pi's local hostname mapping during an appliance update or first boot. Preserve existing aliases and account settings.

## 0.6.4 RC3 private baseline

- Fresh installations create a Linux administrator from the browser setup account. SSH on port 22 supports password and public-key sign-in, standard password-confirmed sudo, and a browser control for the SSH service.
- System Administration shows frame age and camera recovery activity, with a bounded sanitized view of relevant persistent events. The recorder and preview now enforce the existing two-second camera-source freshness threshold through frame delivery.

- Take a JPEG snapshot from the live camera, including during a time-lapse. Use the Snapshot library to preview, rename, download or delete saved stills. Downloads use UTC timestamps and include the snapshot name when supplied.
- Choose Light, Dark or System appearance on the dashboard. ShopCam remembers the choice in the current browser for the address or hostname used to open it.
- Storage lists space used by snapshots. Recording retention and source-frame cleanup apply to recordings. Manage snapshots from their library.
- RC2 preserves the accepted workflow and adds bounded restart of stalled camera capture, persistent size-limited diagnostics, and the corrected password visibility checkbox. The ARM64 image uses the qualified JPEG-focused Pillow build and its matching notices.

The physical RC2-to-RC3 upgrade passed on Pi 4 over Wi-Fi. Existing media, settings and owner access survived. The camera, SSH and four ShopCam services recovered after reboot. The local hostname correction is in the development image recipe for the next build. The installed RC3 image retains its original contents.

The permanent hosted feed and separate public-image acceptance remain pending. Built-in Wi-Fi, the Logitech QuickCam Pro 9000 and Windows Chrome are the physical RC3 upgrade baseline. See [supported hardware](HARDWARE.md) and [troubleshooting](TROUBLESHOOTING.md).

For a fresh installation, start with Raspberry Pi Imager and a wired connection. Create the administrator account and configure the camera in your browser. Use System → Network Settings to switch to Wi-Fi. HTTPS remains optional on a trusted local network. See [Quick start](QUICK-START.md) and the [Operator guide](docs/Operator-Guide.md).
