#!/usr/bin/env bash
#
# init-firewall.sh - default-deny egress firewall for a (dev) container, using nftables
# and a local dnsmasq.
#
# Outbound traffic is allowed only to:
#   * the hosts in ALLOWED DESTINATIONS below, and their subdomains, on TCP
#     port 443 (HTTPS)
#   * loopback
# Everything else is rejected (not dropped), so blocked tools fail fast instead
# of hanging on timeouts. That includes other ports and UDP to allowed hosts:
# plain HTTP fails, and HTTP/3 clients fall back to HTTPS over TCP. IPv6 egress
# is blocked entirely; clients fall back to IPv4 automatically. Inbound traffic
# is dropped, except replies and loopback.
#
# How hosts are allowed: the container's DNS goes to a local dnsmasq that
# answers only for the listed hosts. Each IPv4 address it returns is added to
# the nftables set `allowed` before the answer reaches the program that asked,
# so a host whose addresses keep changing (CDNs) is always reachable at the
# address the program was just given. Names that are not listed do not resolve
# at all, and only dnsmasq may talk to the upstream DNS server, so DNS lookups
# can't be used to send data out either.
#
# Usage:
#   entrypoint.sh runs this as root at every container start. Inside the
#   container nothing else can, because vscode has no route to root. The list
#   below is baked into the image, so changing it means rebuilding the container.
#   From the host:
#     docker exec -u root <container> init-firewall.sh
#         run it again without restarting the container
#     docker exec -u root <container> nft list set inet firewall allowed
#         print the addresses allowed so far
#     docker exec -u root -e FIREWALL_LOG_QUERIES=1 <container> init-firewall.sh
#         run it again with every DNS lookup logged, to find blocked host names
#     docker exec -u root <container> tail -50 /var/log/dnsmasq.log
#         dnsmasq's log; with FIREWALL_LOG_QUERIES=1, names that are not
#         listed show up there as refused lookups. dnsmasq makes the log
#         readable only by root and itself, so vscode can't read it.
#
# The upstream DNS server is read from /etc/resolv.conf on the first run and
# kept in /etc/resolv.conf.upstream, because /etc/resolv.conf is then rewritten
# to point at dnsmasq. If the host's DNS server changes, edit that file from the
# host with `docker exec -u root` and run the script again the same way.
#
# Failing closed: the whole ruleset is loaded in one transaction, and if any
# step fails the script loads a ruleset that blocks everything but loopback
# before it exits. Only a successful run writes /run/firewall-ready, which
# devcontainer.json waits for. If nft itself can't work (no NET_ADMIN), the
# script exits with an error, and entrypoint.sh then stops the container.
#
# Requires: nftables, dnsmasq built with nftset support, dig (dnsutils), curl
# Container must run with: --cap-add=NET_ADMIN

# ============================================================================
# ALLOWED DESTINATIONS - edit this list.
#
# One hostname per line. Each entry also covers its subdomains (github.com
# allows api.github.com), so list hosts as specifically as you can.
# '#' starts a comment.
# ============================================================================
allowed_destinations() {
    cat <<'EOF'
# --- GitHub: clone/fetch/push over HTTPS (not SSH), API, releases, raw files ---
github.com                          # also api.github.com, codeload.github.com
raw.githubusercontent.com
objects.githubusercontent.com
release-assets.githubusercontent.com
# ghcr.io                          # uncomment if you pull/push container images

# --- Python / uv ---
pypi.org
files.pythonhosted.org
# uv itself is copied into the image at build time (see the Dockerfile), so its
# installer host astral.sh isn't needed. uv-managed CPython builds
# (`uv python install`) come from GitHub releases -> covered by the GitHub
# section above.
# downloads.python.org              # only needed for uv-managed PyPy

# --- Claude Code (per code.claude.com/docs/en/network-config) ---
api.anthropic.com                   # model API, feature flags, WebFetch safety check
claude.ai                           # claude.ai account login
claude.com                          # login redirect, docs lookups
platform.claude.com                 # OAuth token exchange/refresh (all account types)
downloads.claude.ai                 # native installer + auto-updater, plugin binaries
storage.googleapis.com              # /plugin metadata; auto-updater on versions < 2.1.116
registry.npmjs.org                  # plugins, npx-launched MCP servers, npm installs
mcp-proxy.anthropic.com             # MCP connectors configured on claude.ai
code.claude.com                     # built-in docs lookups (optional)
http-intake.logs.us5.datadoghq.com  # optional telemetry (off: CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1)
browser-intake-us5-datadoghq.com    # optional error reports

# --- OpenAI API ---
api.openai.com

# --- Google Gemini API ---
generativelanguage.googleapis.com
# oauth2.googleapis.com             # only for service-account / ADC auth
# aiplatform.googleapis.com         # only for Gemini via Vertex AI

# --- VS Code (server updates, extension marketplace) ---
update.code.visualstudio.com
marketplace.visualstudio.com

# Every extension publisher has its own <publisher>.gallerycdn.vsassets.io and
# <publisher>.gallery.vsassets.io host; these two entries cover all of them.
gallerycdn.vsassets.io
gallery.vsassets.io

vscode.download.prss.microsoft.com
main.vscode-cdn.net
vscode.blob.core.windows.net

# --- Eurostat ---
ec.europa.eu
EOF
}
# ============================================================================

set -euo pipefail

IPV4_RE='([0-9]{1,3}\.){3}[0-9]{1,3}'

UPSTREAM_FILE=/etc/resolv.conf.upstream
DNSMASQ_USER=dnsmasq
DNSMASQ_CONF=/etc/dnsmasq-firewall.conf
DNSMASQ_PID=/run/dnsmasq-firewall.pid
DNSMASQ_LOG=/var/log/dnsmasq.log
READY_FILE=/run/firewall-ready

log()  { printf '[firewall] %s\n' "$*" >&2; }
warn() { printf '[firewall] WARNING: %s\n' "$*" >&2; }
die()  { printf '[firewall] ERROR: %s\n' "$*" >&2; exit 1; }

# Block everything except loopback, so a half-done run never leaves the network
# open. It also drops established connections: a failed re-run should not leave
# old connections working. Errors are ignored, because if nft itself is what
# failed there is nothing more this script can do.
lockdown() {
    nft -f - <<'EOF' 2>/dev/null || true
table inet firewall
delete table inet firewall

table inet firewall {
    chain input {
        type filter hook input priority filter; policy drop;
        iif lo accept
    }

    chain forward {
        type filter hook forward priority filter; policy drop;
    }

    chain output {
        type filter hook output priority filter; policy drop;
        oif lo accept
    }
}
EOF
    rm -f "$READY_FILE"
    warn "all network traffic is blocked; fix the error above and run the script again"
}

# Runs on every exit, including `die` and commands failing under `set -e`.
on_exit() {
    local status=$?
    # Without root, nft can't change anything, so there is nothing to lock down.
    if [[ $status -ne 0 && $EUID -eq 0 ]]; then
        lockdown
    fi
}

# Print the hostnames in the allowlist, one per line.
allowed_hosts() {
    local entry
    # `read` without IFS= also trims the spaces left in front of a comment.
    while read -r entry; do
        case $entry in
            "")  ;;
            @*)  warn "directives are no longer supported, ignoring: $entry" ;;
            *)   printf '%s\n' "$entry" ;;
        esac
    done < <(allowed_destinations | sed 's/#.*//')
}

# Print the upstream DNS servers, comma-separated. The first run saves a copy of
# /etc/resolv.conf, because the script then points it at dnsmasq.
upstream_servers() {
    if [[ ! -f $UPSTREAM_FILE ]]; then
        if grep -qx 'nameserver 127\.0\.0\.1' /etc/resolv.conf; then
            die "/etc/resolv.conf already points at dnsmasq but $UPSTREAM_FILE is missing; write the real DNS server there as 'nameserver <ip>'"
        fi
        cp /etc/resolv.conf "$UPSTREAM_FILE"
    fi
    awk '/^nameserver/ {print $2}' "$UPSTREAM_FILE" \
        | grep -Ex "$IPV4_RE" | paste -sd, - || true
}

# Replace the whole ruleset. $1 is the comma-separated upstream DNS servers.
apply_rules() {
    local upstreams=$1 remote dns_rule=""

    # Only dnsmasq may reach the upstream servers. A loopback upstream (Docker's
    # embedded DNS, 127.0.0.11) is covered by the loopback rule instead, which
    # means any process can query it directly.
    remote=$(tr , '\n' <<<"$upstreams" | grep -v '^127\.' | paste -sd, - || true)
    if [[ -n $remote ]]; then
        dns_rule="meta skuid $DNSMASQ_USER ip daddr { $remote } meta l4proto { tcp, udp } th dport 53 accept"
    fi

    # `table` followed by `delete table` removes the old table whether or not
    # it existed. Only this table is touched; Docker's own rules are left alone.
    # The `inet` family covers IPv4 and IPv6. No rule accepts IPv6 beyond
    # loopback, so all other IPv6 egress falls through to the rejects.
    nft -f - <<EOF
table inet firewall
delete table inet firewall

table inet firewall {
    # Starts empty; dnsmasq adds each address it hands out for a listed host.
    set allowed {
        type ipv4_addr
    }

    chain input {
        type filter hook input priority filter; policy drop;
        iif lo accept
        ct state established,related accept
    }

    chain forward {
        type filter hook forward priority filter; policy drop;
    }

    chain output {
        type filter hook output priority filter; policy drop;
        oif lo accept
        ct state established,related accept
        $dns_rule
        # HTTPS only: an allowed address is not open on any other port or
        # protocol, which narrows what a shared CDN address lets through.
        ip daddr @allowed tcp dport 443 accept
        meta l4proto tcp reject with tcp reset
        reject with icmpx type admin-prohibited
    }
}
EOF
}

# Write the dnsmasq config. $1 is the comma-separated upstream DNS servers.
write_dnsmasq_config() {
    local upstreams=$1 host server
    {
        echo "# Written by init-firewall.sh; edits are lost on the next run."
        echo "listen-address=127.0.0.1"
        echo "bind-interfaces"
        # No default upstream: queries go only to the per-host server= lines
        # below, so names that are not listed don't resolve.
        echo "no-resolv"
        echo "user=$DNSMASQ_USER"
        echo "group=nogroup"
        echo "pid-file=$DNSMASQ_PID"
        echo "log-facility=$DNSMASQ_LOG"
        # Off by default because it logs every lookup; for debugging only.
        if [[ ${FIREWALL_LOG_QUERIES:-} == 1 ]]; then
            echo "log-queries"
        fi
        while read -r host; do
            for server in ${upstreams//,/ }; do
                echo "server=/$host/$server"
            done
            echo "nftset=/$host/4#inet#firewall#allowed"
        done < <(allowed_hosts)
    } > "$DNSMASQ_CONF"
}

# Stop the dnsmasq this script started last time, if it is still running, and
# start a new one with the current config. A restart also clears its cache,
# which matters because dnsmasq fills the nftables set only when an answer comes
# from upstream, not when it answers from cache.
restart_dnsmasq() {
    local pid
    if [[ -f $DNSMASQ_PID ]]; then
        pid=$(<"$DNSMASQ_PID")
        # After a container restart the old PID may belong to another process.
        if [[ $(cat "/proc/$pid/comm" 2>/dev/null || true) == dnsmasq ]]; then
            kill "$pid"
            # Wait for it to let go of port 53 before starting the new one.
            for _ in {1..50}; do
                if ! kill -0 "$pid" 2>/dev/null; then
                    break
                fi
                sleep 0.1
            done
        fi
        rm -f "$DNSMASQ_PID"
    fi

    # dnsmasq may write its log after switching to its own user.
    touch "$DNSMASQ_LOG"
    chown "$DNSMASQ_USER" "$DNSMASQ_LOG"

    dnsmasq --conf-file="$DNSMASQ_CONF" \
        || die "dnsmasq did not start, so nothing resolves; see $DNSMASQ_LOG"
}

# Point the container's DNS at dnsmasq, keeping the search and options lines.
point_resolv_conf_at_dnsmasq() {
    # Docker bind-mounts /etc/resolv.conf, so it must be overwritten in place:
    # replacing it with `mv` would fail.
    {
        echo "# Written by init-firewall.sh; the real DNS server is in $UPSTREAM_FILE."
        echo "nameserver 127.0.0.1"
        grep -E '^(search|options)' "$UPSTREAM_FILE" || true
    } > /etc/resolv.conf
}

# Any HTTP response (even 401/404) means the TCP+TLS connection worked.
reachable() {
    curl -s -o /dev/null --max-time 8 "$1"
}

verify() {
    local address url

    # A listed host must resolve through dnsmasq, and its address must be in
    # the set by the time the answer arrives.
    address=$(dig +short +time=3 +tries=2 @127.0.0.1 A pypi.org | grep -Ex "$IPV4_RE" | head -n 1 || true)
    if [[ -z $address ]]; then
        warn "pypi.org did not resolve through dnsmasq; check $DNSMASQ_LOG and the server in $UPSTREAM_FILE"
    elif ! nft get element inet firewall allowed "{ $address }" >/dev/null 2>&1; then
        die "dnsmasq resolved pypi.org to $address but did not add it to the allowed set"
    else
        log "verified: pypi.org resolved through dnsmasq and $address was allowed"
    fi

    # A name that is not listed must not resolve.
    if [[ -n $(dig +short +time=3 +tries=1 @127.0.0.1 A example.com | grep -Ex "$IPV4_RE" || true) ]]; then
        die "verification failed: example.com resolved but is not listed"
    fi
    log "verified unresolvable: example.com"

    # 1.1.1.1 is in no allowed set, so this tests the nftables rules, not DNS.
    if reachable http://1.1.1.1; then
        die "verification failed: http://1.1.1.1 is reachable but should be blocked"
    fi
    log "verified blocked: http://1.1.1.1"

    # pypi.org's address is allowed, but only on port 443, so plain HTTP to it
    # must be refused. This tests the port restriction.
    if reachable http://pypi.org/; then
        die "verification failed: http://pypi.org (port 80) is reachable but only port 443 should be"
    fi
    log "verified blocked: http://pypi.org (port 80)"

    for url in https://pypi.org/simple/ https://api.anthropic.com; do
        if reachable "$url"; then
            log "verified allowed: $url"
        else
            warn "expected to reach $url but could not"
        fi
    done
}

main() {
    local upstreams

    if [[ $EUID -ne 0 ]]; then
        die "must run as root (entrypoint.sh runs it at start; from the host use docker exec -u root)"
    fi
    trap on_exit EXIT
    rm -f "$READY_FILE"

    if ! command -v dnsmasq >/dev/null; then
        die "dnsmasq is not installed"
    fi
    # The compile options list `nftset`, or `no-nftset` when it was left out.
    if ! dnsmasq --version | grep -Eq '(^| )nftset( |$)'; then
        die "this dnsmasq was built without nftset support"
    fi

    upstreams=$(upstream_servers)
    if [[ -z $upstreams ]]; then
        die "no IPv4 nameserver in $UPSTREAM_FILE"
    fi

    apply_rules "$upstreams" \
        || die "could not load the rules - is the container running with --cap-add=NET_ADMIN?"
    log "rules applied; upstream DNS: $upstreams"

    write_dnsmasq_config "$upstreams"
    restart_dnsmasq
    point_resolv_conf_at_dnsmasq
    log "dnsmasq started: $(grep -c '^nftset=' "$DNSMASQ_CONF") hosts allowed"

    verify
    touch "$READY_FILE"
    log "firewall ready"
}

main "$@"
