# TurnKey 19.0.4 TKLPatch

**Apply to an uninitialized TurnKey 19.0.3 image root to build 19.0.4.**
The release used published Debian 13 (Trixie) amd64 19.0.3 ISO, Proxmox and
Hub images as inputs. Verify the source image against its release inventory
before extracting or mounting it.

## How the release was built

Buildtasks ran [`prepare-library-hotfix`](../../bin/prepare-library-hotfix)
at commit `dbcaef0458ce229c62a7da6ed7d5738cbaa1b5ae`. It archived
[`patches/library-19.0-hotfix`](../library-19.0-hotfix), resolved nine package
versions and SHA-256 hashes from the signed APT sources and preferences of
Core 19.0.3, and inserted them into `conf/packages.json`. The release saved
the archive as `inputs/library-19.0-hotfix.tar.gz` and the package receipt as
`inputs/packages.json` under `library-19.0.4-20261119` in TurnKey release state.
The original archive SHA-256 is
`5e16d9e91d844e33897dd07ed514dc1c5c30199aa8f3246cffee985a1f597236`.

This directory preserves the hooks, overlay and frozen package pins from
that archive. The hooks install the pinned packages, repair Webmin's SSH
configuration handling, migrate the legacy EC2 SSH policy filename and check
root sudo and the Webmin certificate chain.

The native and Hub builders applied the patch with TKLPatch 0.95, then set
the new image identity and generated a backup profile from the finished root.
ISO and Hub builds used the separate [`clean-old-kernels`](../clean-old-kernels)
patch. Native builds whose source omitted `webmin-sshd` used a derived patch
that skipped the Webmin module repair and retained the EC2 policy migration.
Hub repair batches record their own exact archive hashes and Buildtasks
revisions in their manifests.

## Apply the preserved patch

From Buildtasks, package the checked-in 19.0.4 payload and apply it to the
verified 19.0.3 root. Use an isolated mount namespace with working DNS,
`proc`, `dev`, `sys` and `run` mounts, and a `policy-rc.d` that returns 101
to suppress service starts during the build.

```sh
git archive --format=tar.gz --prefix=library-19.0.4/ \
    main:patches/library-19.0.4 > library-19.0.4.tar.gz
sudo tklpatch-apply "$ROOTFS" library-19.0.4.tar.gz
```

This repack uses a versioned archive name and README, so use the historical
archive and receipt for exact hash checks against old build manifests. The
hook requires the original package versions and hashes to be available from
authenticated APT sources. Preserve those pins when reproducing the release.
