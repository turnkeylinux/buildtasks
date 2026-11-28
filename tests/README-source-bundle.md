# Verify app source bundles

Run `source-bundle-build-paths.sh` as root in a disposable TKLDev worker. It
builds Core from clean, modified and exported sources through the ISO
controller, checks the source and provenance in each finished image, and
inspects ISO-derived Proxmox and EC2 root filesystem archives. The three image
builds and conversions require enough time and disk space for their retained
logs and outputs.

Prepare a disposable workspace with a `.source-bundle-disposable` marker and
a configured Fab tree inside it. The Fab tree must contain the candidate
`common/mk/turnkey.mk` and `common/tools/bundle-app-source.py`, and its
bootstrap and other build inputs must already be available. Supply a clean
local Core Git checkout. The workspace path uses only letters, digits, `/`,
`.`, `_` and `-` so mount cleanup can identify the exact tree.

```bash
GATE_WORKDIR=/work/source-test \
GATE_FAB_PATH=/work/source-test/fab \
GATE_CORE_SOURCE=/work/core \
./tests/source-bundle-build-paths.sh
```

The gate requires the ordinary TKLDev build tools, `xorriso`, `unsquashfs`,
TKLPatch, `findmnt` and mount namespace support. It runs actual controller and
Make paths in private copies. It substitutes local release-metadata steps to
avoid signing and publication, and skips ISO setup to avoid checkout updates.
The EC2 conversion runs in a private mount namespace with a synthetic,
unreadable boot-disk node. It retains its temporary directory, input manifests,
controller logs and output hashes for inspection. If a deck cannot be
detached or any mount remains under the run directory, it stops and preserves
the tree for recovery.

The EC2 result is a pre-population root filesystem archive; it has not been
written to an EBS volume or registered as an AMI. Boot and deployment-channel
acceptance require separate checks.

The private mount namespace isolates device paths during the EC2 conversion.
The worker's `/proc` and `/sys` remain visible, so use a disposable worker with
credentials scoped to the test and trusted build inputs.
