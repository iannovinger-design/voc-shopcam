# Tested hardware

| Hardware | Public Beta 1 results |
| --- | --- |
| Raspberry Pi 4 Model B | Ethernet-first browser setup and built-in Wi-Fi, including Wi-Fi-only reboot |
| Logitech QuickCam Pro 9000 | Snapshot and MP4 export at 960 × 720 |
| Tested 8MP USB camera | Snapshot and MP4 export at 1280 × 960. Its 1920 × 1080 preview can visibly flicker. |

ShopCam uses one USB UVC camera at a time. Other cameras and modes may work and have not been qualified. Raspberry Pi CSI ribbon cameras and other Pi models are outside this release. Use a spare microSD card and keep your working card for recovery.

## Public Beta 2 limits

- The Raspberry Pi 4 bench ran the Logitech QuickCam Pro 9000 and the tested 8 MP UVC webcam together. ShopCam supports up to two simultaneous cameras and renders one MP4 at a time.
- Both tested cameras reported USB serial numbers and kept their assignments after port changes and reversed connection order. Serial-less camera identification was tested in simulation only. Keep a serial-less camera on its assigned port and verify its preview after reconnecting or moving it.
- Linked recordings share capture slots. Camera exposures can occur at different instants. Missing slots are marked in the affected track so the exported timelines remain aligned.
- One linked track failed the frame-count check during rendering. ShopCam kept the source frames, and selecting **Render again** produced a complete MP4. If the retry also fails, keep the source frames and report the issue with sanitized diagnostics.
- Simultaneous recording was tested for one hour. Continuous 24-hour recording has not been qualified.
