# TurnKey 19.0.5 patch

Apply this TKLPatch to a pristine 19.0.4 image root. It changes the TurnKey SSH
configuration from `MaxAuthTries 3` to `MaxAuthTries 6`, leaving the other
settings intact. The patch also accepts an existing value of 6 and stops on
other values so a custom setting is not silently replaced.

From a committed Buildtasks main revision, create and apply the archive:

```sh
git archive --format=tar --prefix=library-19.0.5/ \
    "$MAIN:patches/library-19.0.5" | gzip -n > library-19.0.5.tar.gz
sudo tklpatch-apply "$ROOTFS" library-19.0.5.tar.gz
```

The release workflow also installs available signed Debian and TurnKey security
updates, removes obsolete kernels where applicable, and generates the matching
image identity and backup profile. Verify the effective SSH setting and key and
password access on representative booted images, including an incorrect
password after two unaccepted keys. Account for the existing Fail2ban policy.
