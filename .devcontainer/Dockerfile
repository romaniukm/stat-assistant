# Tag is <image version>-<python version>-<debian release>; the leading 3 is the
# devcontainer image version, not Python. The tag fixes those three, but the
# image behind it floats on purpose: a rebuild picks up its security updates.
FROM mcr.microsoft.com/devcontainers/python:3-3.14-trixie

ARG TZ
ENV TZ="$TZ"

# "latest", "stable", or an exact version like "2.1.89"
# Left at latest on purpose: Claude Code updates itself at runtime, so pinning
# the build would only fix the version at the first start. To pin it for real,
# set an exact version in devcontainer.json's build.args (it overrides this
# default) and set DISABLE_AUTOUPDATER=1 in containerEnv.
ARG CLAUDE_CODE_VERSION=latest

# dnsmasq-base is the dnsmasq binary without a system service or default config:
# init-firewall.sh writes the config and starts it.
# Versions are not pinned: Debian drops old versions from its mirrors, so exact
# pins break builds, and unpinned packages pick up security fixes on rebuild.
RUN apt-get update && apt-get install -y --no-install-recommends \
  nftables \
  dnsmasq-base \
  dnsutils \
  curl \
  jq \
  ca-certificates \
  fzf \
  vim \
  && apt-get clean && rm -rf /var/lib/apt/lists/*

# dnsmasq drops to this user after starting, and the firewall lets only this
# user reach the upstream DNS server. The package may already have created it.
RUN id -u dnsmasq >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin dnsmasq

# Shell history survives rebuilds via the /commandhistory volume. history -a
# flushes after every command, since containers rarely exit cleanly.
RUN mkdir -p /commandhistory \
  && touch /commandhistory/.bash_history \
  && chown -R vscode:vscode /commandhistory \
  && echo "export PROMPT_COMMAND='history -a' && export HISTFILE=/commandhistory/.bash_history" \
     >> /home/vscode/.bashrc \
  && echo "export HISTFILE=/commandhistory/.zsh_history" >> /home/vscode/.zshrc

# Must exist before the config volume mounts over it: Docker seeds a new volume
# from the image path with its ownership, but creates a missing path as root.
RUN mkdir -p /home/vscode/.claude \
  && chown -R vscode:vscode /home/vscode/.claude

COPY init-firewall.sh entrypoint.sh /usr/local/bin/
RUN chmod 0755 /usr/local/bin/init-firewall.sh /usr/local/bin/entrypoint.sh

# vscode gets no root access inside the container: the base image's
# NOPASSWD:ALL rule would let any process delete the firewall. Root work is
# done from the host with `docker exec -u root <container> ...`.
RUN rm -f /etc/sudoers.d/vscode

# uv is copied from Astral's image instead of piping their installer into bash.
# It lands root-owned in /usr/local/bin, so nothing in the container can
# replace it, and `uv self update` doesn't apply. The `latest` tag gets a new
# uv when the image is pulled again: use "Rebuild Without Cache", or run
# `docker pull ghcr.io/astral-sh/uv:latest` on the host before rebuilding.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

# The image defaults to root, so switch first to install under /home/vscode.
USER vscode
ENV PATH=/home/vscode/.local/bin:$PATH

RUN curl -fsSL https://claude.ai/install.sh | bash -s "$CLAUDE_CODE_VERSION" \
  && claude --version

# The firewall is applied by the container's main process, so the container
# stops if it can't be applied. devcontainer.json sets overrideCommand to false
# so that VS Code runs this instead of its own keep-alive loop.
# The entrypoint starts as root, because the firewall needs it, and then
# switches to vscode. VS Code still runs everything else as vscode (remoteUser).
USER root
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
