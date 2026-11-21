# TurnKey 19.0.5 patch

Apply this TKLPatch to a pristine 19.0.4 image root. It changes the TurnKey SSH
configuration from `MaxAuthTries 3` to `MaxAuthTries 6`, leaving the other
settings intact. The patch also accepts an existing value of 6 and stops on
other values so a custom setting is not silently replaced.

The patch refreshes authenticated APT metadata, installs available Debian and
TurnKey security updates and verifies that none remain pending. It then purges
superseded kernel packages and verifies the selected kernel, initramfs and
modules. Kernel-free image roots remain kernel-free. The caller provides
working DNS, proc, dev, sys and run mounts and a `policy-rc.d` returning 101.

The Inithooks update changes the Webmin login destination to the dashboard
during Hub first boot. Other installations retain Backup and Migration as
the default.

The patch installs these packages from signed APT using
[`conf/packages.json`](conf/packages.json). Stage the builds from each
component's local `main` before applying the patch. Use matching builds for
packages that share a source and record their source revisions and hashes
in the release manifest.

* `inithooks` 2.3.11 or later
* `turnkey-hub` at the matching version, on images that include it
* `confconsole` 2.2.8 or later
* `webmin-tklbam` 1.2.8 or later and `webmin-turnkey` at the matching
  version, on images that include Webmin and `turnkey-hub`

The patch also updates either Webmin module if it is already installed.

On a representative Hub launch, verify that TKLBAM initializes through the
launch connection and that signing in to Webmin with a password opens the
dashboard. Repeat the login with backup initialization unavailable and verify
that Backup and Migration remains accessible from the menu. On a fresh
installation outside the Hub, verify that Webmin still opens Backup and
Migration after sign-in.

On both installations, open **System → Hub Services** to check Hub status,
the Hub-managed hostname when DNS is enabled, and delivery of a test email.
Open **Networking → Free HTTPS certificate** to test certificate setup with the
staging service. Confirm that the server and Webmin serve the certificate
and that the renewal preference survives a package upgrade.

Check the logo on the login page and in the sidebar. Verify that a package
upgrade replaces stock logos and preserves custom ones. Open the Webmin
terminal, follow the `sudo confconsole` tip, and find **Free HTTPS certificate** between
**Network adapters** and **Proxy settings** under **Networking**. Exit back
to the original Webmin page.

From a committed Buildtasks main revision, create and apply the archive:

```sh
git archive --format=tar --prefix=library-19.0.5/ \
    "$MAIN:patches/library-19.0.5" | gzip -n > library-19.0.5.tar.gz
sudo tklpatch-apply "$ROOTFS" library-19.0.5.tar.gz
```

The release workflow generates the matching image identity and backup profile.
Publish the profile and verify that the Hub serves it for the exact image
identity before enabling launches. TKLBAM loads the profile during first boot
before it saves the backup authorization.
Check the security and kernel verification markers and boot representative
images to verify the retained kernel. Verify the effective SSH setting and key and
password access on representative booted images, including an incorrect
password after two unaccepted keys. Account for the existing Fail2ban policy.
