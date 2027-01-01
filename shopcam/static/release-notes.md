# ShopCam 0.7.4 · LAN camera sharing

This is an incremental update for ShopCam on Raspberry Pi 4. Keep your existing card. New users can start from the [0.7.0 image](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.7.0) and then apply the 0.7.4 update.

- Open **System → LAN camera sharing** to copy the MJPEG stream or JPEG snapshot URL for either configured camera.
- Sharing is on by default, including after an upgrade. Anyone who can reach the shared URLs can view the cameras without signing in. Use a trusted local network and do not expose the URLs to the internet through forwarding, proxies, or tunnels. Turn sharing off in System to end shared streams and block new requests. The preference persists across reboot and updates.
- Two continuous MJPEG connections are allowed in total across both cameras. A third request explains that both slots are in use. An unresponsive viewer can lose its slot after sustained write backpressure. JPEG snapshots use neither live stream slot.
- Use the MJPEG URL in LightBurn or a browser. Use the JPEG URL in PiLight's native **Network camera** setup for snapshots. Calibration and overlay accuracy depend on camera placement and are separate from snapshot compatibility.
- ShopCam reuses cached frames for USB and network MJPEG sources. Recording controls, recordings, downloads, and System still require sign-in. Existing authenticated integration endpoints are unchanged.

## Update

Finish recording and rendering. Back up any recording you want to retain and create and verify a ShopCam backup. Open **System → Maintenance and updates**. Use the **Beta** channel after the offer is available, or choose **Upload signed update** and select `ShopCam-Beta-0.7.4-signed-update.zip`. Confirm 0.7.4, camera assignments and playback of an existing recording. If needed, use **Roll back to previous release** from System while idle.