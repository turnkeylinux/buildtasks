# Build a Proxmox template for QA from a root filesystem

To test a source build without creating an ISO, run `bt-container` in TKLDev
with the path to the completed, merged appliance root filesystem and the
version recorded in its `etc/turnkey_version` file:

```sh
bt-container --rootfs /path/to/merged/root core-19.0-trixie-amd64
```

Use the mounted merged build tree if the build uses an overlay. The input
must be a completed build, with any intended changes already included. The
command copies it into a separate workspace and applies the same headless and
container patches used for ISO-based templates. Contents of nested mounts,
including bind mounts, are excluded from the copy. Keep the input mount layout
stable during the copy. The template and checksums are written in a new directory
under `$BT_BUILDS/container`; the command prints its path.

This mode produces local QA artifacts. Its build environment file records the
input path and version, but does not verify the source revision. Publication
requires the existing ISO-based release path and its release provenance.
The command detaches workspace mounts before packaging and cleanup. If a mount
cannot be detached, it reports the retained workspace for cleanup.
