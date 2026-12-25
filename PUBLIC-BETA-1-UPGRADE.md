# Upgrade an existing Public Beta 1 appliance

Use this once on the original Public Beta 1 install (ShopCam 0.6.7). Keep a copy of recordings you want to retain. Finish recording and rendering before starting. New Public Beta 2 image installs already have update trust configured.

1. Download `install_beta1_release_trust.py` and `public-key.pem` from the [0.6.12 release](https://github.com/iannovinger-design/voc-shopcam/releases/tag/v0.6.12). Obtain the helper SHA-256 and production public key fingerprint from the [independently published Valley Oak Customs verification notice](https://valleyoakcustoms.com/software#shopcam-signing). Compare the full values. Use the independent notice for initial trust.
2. In ShopCam **System**, enable the Linux administrator and SSH if needed. Transfer those two files to your Linux administrator's home folder. Use the SSH address shown in System. This is the only update step that uses SSH. On Windows, replace the example user and address with those shown by ShopCam.

   ```powershell
   scp.exe .\install_beta1_release_trust.py .\public-key.pem your-user@your-pi-address:
   ssh.exe your-user@your-pi-address
   ```

3. On the Pi, verify the helper checksum against the independent notice before running it. Paste the public fingerprint from that notice when prompted. Use your Linux administrator password for `sudo`.

   ```bash
   sha256sum install_beta1_release_trust.py
   read -r -p 'ShopCam release key fingerprint: ' shopcam_release_fingerprint
   sudo python3 -B install_beta1_release_trust.py public-key.pem "$shopcam_release_fingerprint"
   ```

4. In ShopCam, select **System → Maintenance and updates → Beta → Check for updates**. Select **Install verified update**, confirm with your ShopCam password and wait for **Maintenance in progress** to finish. Confirm **About** shows 0.6.12, then open an existing recording and snapshot.
5. To return to Beta 1, wait for the renderer to become idle, then select **Roll back to previous release** under **Maintenance and updates**. The one-time update trust stays installed so you can check again from the browser.
