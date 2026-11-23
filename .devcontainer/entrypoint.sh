#!/usr/bin/env bash
#
# entrypoint.sh - the container's main process. Starts as root.
#
# Applies the firewall before anything else runs. If that fails, this script
# exits and the container stops, so nothing ever runs with an open network.
# This also covers the case the firewall script can't handle by itself: nft not
# working at all, e.g. when the container lacks NET_ADMIN.

set -euo pipefail

/usr/local/bin/init-firewall.sh

# Keep the container alive even if it is started without a command.
if [[ $# -eq 0 ]]; then
    set -- sleep infinity
fi

# The firewall needed root; nothing after it does.
exec setpriv --reuid=vscode --regid=vscode --init-groups -- "$@"
