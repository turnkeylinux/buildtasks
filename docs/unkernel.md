# Build Core for UNKernel

On an ARM64 TKLDev host with Core checked out under
`$FAB_PATH/products/core`, install the EROFS tools and run the buildtasks target
as root:

```sh
apt-get install erofs-utils
bt-unkernel core
```

Use `NO_PROXY=1 bt-unkernel core` on a build host that fetches packages
directly without the TKLDev APT proxy.

The target verifies and caches the pinned UNKernel Debian 13 guest image, then
uses it as Fab's bootstrap. It installs the browser package plan and runs
Fab's normal root configuration with selected shared Webmin settings and
Core's own overlay. The final overlay describes how to open Webmin from the
browser and binds Webmin to guest loopback. The output directory under
`${BT_BUILDS:-/mnt/builds}/unkernel` contains the EROFS image, SHA-256 checksum,
package spec and build log.

Serve the EROFS image over HTTP with range support and pass its URL as
`distro` to the matching UNKernel SDK, currently `0.2.0-261127-3b71fa5`.
The browser launcher creates a guest-only credential and starts Webmin with
`sudo -n perl /usr/share/webmin/miniserv.pl /etc/webmin/miniserv.conf`. Use
UNKernel's guest connection to access port 12321 with networking disabled.

The target supports Core on Debian 13 ARM64. The package plan includes
Confconsole, its `route` dependency from net-tools, and Inithooks.
Use Common's local main for factory Webmin branding. UNKernel handles guest init, and the browser
launcher handles demo setup. The first browser build omits TKLBAM while the
Python 3 migration is underway.
