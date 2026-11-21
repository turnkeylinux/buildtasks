# TurnKey 19.0.3 TKLPatch

**Apply to an uninitialized TurnKey 19.0-series image root to build 19.0.3.**
The release used verified Debian 13 (Trixie) amd64 inputs for each app and
format. For example, the native builds used the Core 19.0 ISO and the Matomo
19.0-2 Proxmox template. Select the source from the app's release inventory
and verify its checksum before extracting or mounting it.

## How the release was built

The native builders used `library-19.0-hotfix.tar.gz`, archived from
Buildtasks commit `219d3950d1c98e7b34a4079891181aee3232a633`. Its SHA-256 is
`db0ce6f2c63cbebb272ed7f18b51ef98a16d2be7a2b87ba1c692a930c58c146f`.
The [signed public TKLPatch release][release] was archived from
`cb58cfe24f2a60324613795295d0749e14706a46` with the same hook and package
manifest and an updated README. Its archive SHA-256 is
`2628e3531dfc94f4785650b530879acc7be9b84b591140bbbb59b96f12ad6f92`.

This directory preserves that hook and manifest. The patch installs five
exact package versions and enforces three minimum versions from authenticated
APT for shared Hub connection, HTTPS and backup fixes. The native runner
applied Debian security updates before the shared patch. The release runners
handled app-specific overlays and installer updates, set the technical
identities (`19.0.3.10` ISO, `19.0.3.11` Proxmox, `19.0.3.12` EC2), and
generated backup profiles from the finished roots. EC2 build manifests bind
each batch to its archived patch and controller revision.

## Apply the preserved patch

Use TKLPatch 0.95 and an isolated mount namespace with working DNS, `proc`,
`dev`, `sys` and `run` mounts, and a `policy-rc.d` that returns 101 to
suppress service starts. From Buildtasks, package and apply the shared
payload to the verified source root.

```sh
git archive --format=tar.gz --prefix=library-19.0.3/ \
    main:patches/library-19.0.3 > library-19.0.3.tar.gz
sudo tklpatch-apply "$ROOTFS" library-19.0.3.tar.gz
```

This repack uses versioned archive and member paths. Use the original
archives for exact hash checks against their receipts. Reproducing the
release requires authenticated APT sources with the recorded package bytes.

[release]: https://github.com/turnkeylinux/buildtasks/releases/tag/library-19.0.3-hotfix
