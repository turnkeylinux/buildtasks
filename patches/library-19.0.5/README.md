# Shared 19.0.5 maintenance patch

This TKLPatch builds on `library-19.0-hotfix`, the shared 19.0.4 patch. It
installs the resolved signed packages and available security updates, retains
the SSH and Webmin repairs, and changes the stock TurnKey SSH setting to
`MaxAuthTries 6`. Apply it to pristine TurnKey 19.0 image roots.

On a Debian 13 preparation system with the image's authenticated APT sources
and preferences, assemble the patch from the selected Buildtasks main commit:

```sh
bin/prepare-library-hotfix --revision "$MAIN" --patch library-19.0.5 \
    --sources /etc/apt/sources.list.d --preferences /etc/apt/preferences.d \
    --output library-19.0-hotfix.tar.gz > shared-packages.json
sudo tklpatch-apply "$ROOTFS" library-19.0-hotfix.tar.gz
```

Freeze the archive and package receipt for the release batch. The archive uses
the existing shared-patch name and layout. Follow the prerequisites, security
verification and format-specific steps in `patches/library-19.0-hotfix/README.md`.
The 19.0.4 image preparation and EC2 release controllers require separate
updates for 19.0.5 identities and inputs before using them for this release.

Verify the effective SSH setting and key and password access on representative
booted images, including an incorrect password after two unaccepted keys.
