#!/bin/bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Usage: GH_PAT=ghp_xxx ./deploy_docker_to_rpis.sh <target_user@ip>[:runner_name] [...]
#   target_user@ip  SSH address of a Raspberry Pi to load the built image
#                   onto (e.g. rpi1@192.168.1.42).
#   :runner_name    Optional. The runner's name/label on GitHub. Defaults to
#                   the part before the @, but several nodes sharing the same
#                   SSH login user (e.g. all logging in as "rpi") need this
#                   to tell them apart, since otherwise they'd all register
#                   under the same name and fight over it.
#                   Example: rpi@192.168.50.251:rpi-gpio
#
# Cross-builds the gora-testing-tool image for linux/arm64 once, here, on
# this machine (an x86_64 PC), streams it into `docker load` on every target
# Pi over a single SSH pipe per target, then starts each one as a GitHub
# Actions self-hosted runner - workflow job steps (e.g.
# `run: python main.py -t scenarios/propadz/gateway.yml`) then execute inside that
# same container. See entrypoint.sh.
#
# Env vars:
#   GH_PAT     (required) GitHub PAT used to mint each node's runner
#              registration token. Needs "Administration" write access on
#              GH_REPO (fine-grained PAT) or the classic `repo` scope.
#   GH_REPO    (optional) "owner/repo" to register runners against. A runner
#              only sees workflows defined in that repo, so this should
#              normally be set to whichever repo's commits should trigger a
#              run (e.g. a firmware repo like gora-gateway), not left to its
#              default of this repo's own `origin` remote.
#   TZ         (optional) Passed into each container so its HTML reports use
#              local timestamps. Defaults to UTC.
#   EXTRA_DOCKER_RUN_ARGS (optional) Extra flags appended to every node's
#              `docker run`, e.g. '--device /dev/ttyUSB0' for a node that
#              also needs to drive serial scenarios. GPIO (/dev/gpiomem) and
#              BLE (the D-Bus socket) are already passed to every node by
#              default, since every Pi 4 test node has both; a serial
#              device path varies per node, so it isn't guessed for you.
#   UDEV_RULES_FILE (optional) Path, on this machine, to a udev rules file
#              installed on every target as /etc/udev/rules.d/<its name>,
#              e.g. a bench's stable /dev symlinks for its serial adapters
#              (a CP2102's by-id path is not unique - see README.md).
#
# Requires Docker Buildx. QEMU emulation for arm64 is registered automatically
# when the active builder doesn't already report it - which is most reboots on
# a plain Linux Docker install, since binfmt_misc registrations don't survive
# one. That step runs a privileged container (tonistiigi/binfmt). Docker
# Desktop (Mac/Windows) bundles the emulation already, so it never triggers
# there.
# ---------------------------------------------------------------------------

if [ "$#" -lt 1 ]; then
    echo "Usage: GH_PAT=ghp_xxx $0 <target_user@ip>[:runner_name] [...]" >&2
    exit 1
fi

TARGET_SSH_TARGETS=()
TARGET_LABELS=()
for raw_arg in "$@"; do
    TARGET_SSH_TARGETS+=("${raw_arg%%:*}")
    if [[ "$raw_arg" == *:* ]]; then
        TARGET_LABELS+=("${raw_arg#*:}")
    else
        TARGET_LABELS+=("${raw_arg%%@*}")
    fi
done

SSH_OPTS="-o ConnectTimeout=10 -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
IMAGE_NAME="gora-testing-tool"
CONTAINER_NAME="gora-node"
PLATFORM="linux/arm64"
REPO_DIR="$(cd "$(dirname "$0")" && pwd)"

GREEN="\033[0;32m"
YELLOW="\033[1;33m"
RED="\033[0;31m"
NC="\033[0m"

info()    { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }
section() { echo -e "\n${GREEN}=== $* ===${NC}"; }

derive_gh_repo() {
    local url
    url="$(git -C "$REPO_DIR" remote get-url origin 2>/dev/null || true)"
    url="${url%.git}"
    case "$url" in
        https://github.com/*) echo "${url#https://github.com/}" ;;
        git@github.com:*)     echo "${url#git@github.com:}" ;;
        *) return 1 ;;
    esac
}

# ---------------------------------------------------------------------------
# 1. Check local dependencies and required env vars
# ---------------------------------------------------------------------------
section "Checking local tools"

for tool in docker ssh git; do
    command -v "$tool" &>/dev/null || error "'$tool' not found on this machine. Please install it."
    info "$tool: OK"
done

docker buildx version &>/dev/null \
    || error "Docker Buildx is required to cross-build for ${PLATFORM}. Install/enable it, then re-run."
info "docker buildx: OK"

# Emulating arm64 on an x86_64 host needs QEMU handlers registered with the
# kernel's binfmt_misc. Those registrations are **lost on every reboot**, so
# despite reading like one-time setup this recurs - which is why it is done
# here rather than warned about. Re-registering is idempotent and takes a
# second; the alternative is a build that dies minutes in at the first RUN
# step with a bare "exec format error".
ensure_arm64_emulation() {
    if docker buildx inspect --bootstrap 2>&1 | grep -q "${PLATFORM}"; then
        info "QEMU emulation: ${PLATFORM} available"
        return
    fi

    warn "The active buildx builder doesn't report ${PLATFORM} support - registering QEMU emulation now."
    docker run --privileged --rm tonistiigi/binfmt --install arm64 >/dev/null 2>&1 || error \
        "Could not register QEMU emulation for arm64. Run it by hand, then re-run this script:
  docker run --privileged --rm tonistiigi/binfmt --install arm64"

    # Whether buildx now *reports* arm64 depends on when the daemon last
    # enumerated its workers, but binfmt_misc applies the registration at exec
    # time regardless - so a builder that still doesn't list it is logged and
    # built with anyway, rather than blocking a build that would have worked.
    if docker buildx inspect --bootstrap 2>&1 | grep -q "${PLATFORM}"; then
        info "QEMU emulation registered: ${PLATFORM} now available"
    else
        warn "QEMU emulation registered, but buildx still doesn't list ${PLATFORM}."
        warn "Continuing anyway - the kernel applies it at exec time. If the build below"
        warn "still fails with 'exec format error', restart Docker and re-run."
    fi
}

ensure_arm64_emulation

[ -n "${GH_PAT:-}" ] || error "GH_PAT env var must be set to a GitHub PAT (see the header of this script for required permissions)."

GH_REPO="${GH_REPO:-$(derive_gh_repo || true)}"
[ -n "${GH_REPO:-}" ] || error "Could not derive owner/repo from 'origin'; set GH_REPO=owner/repo explicitly."
info "Runners will register against: ${GH_REPO}"

RUN_TZ="${TZ:-UTC}"

# ---------------------------------------------------------------------------
# 2. Work out the image tag
# ---------------------------------------------------------------------------
section "Determining image tag"

TAG="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo "latest")"
if ! git -C "$REPO_DIR" diff --quiet 2>/dev/null || ! git -C "$REPO_DIR" diff --cached --quiet 2>/dev/null; then
    TAG="${TAG}-dirty"
    warn "Working tree has uncommitted changes; tagging as ${TAG}"
fi
info "Image tag: ${IMAGE_NAME}:${TAG}"

# ---------------------------------------------------------------------------
# 3. Test SSH connectivity to every target
# ---------------------------------------------------------------------------
section "Testing SSH connections"

for ssh_target in "${TARGET_SSH_TARGETS[@]}"; do
    ssh ${SSH_OPTS} "${ssh_target}" "exit 0" \
        || error "Cannot reach ${ssh_target}. Check the IP, SSH key, and that the Pi is online."
    info "${ssh_target}: OK"
done

# ---------------------------------------------------------------------------
# 4. Install Docker on any target node that doesn't have it yet
# ---------------------------------------------------------------------------
section "Checking Docker on target nodes"

for ssh_target in "${TARGET_SSH_TARGETS[@]}"; do
    if ssh ${SSH_OPTS} "${ssh_target}" "command -v docker" &>/dev/null; then
        info "${ssh_target}: docker already installed"
        continue
    fi

    warn "${ssh_target}: docker not found, installing (curl | sh get.docker.com)"

    ssh ${SSH_OPTS} "${ssh_target}" "sudo -n true" 2>/dev/null \
        || error "${ssh_target}: docker is missing and sudo needs a password on this account (can't supply one non-interactively). Install manually: ssh ${ssh_target}, then 'curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker \$USER', log out and back in, then re-run this script."

    ssh ${SSH_OPTS} "${ssh_target}" "curl -fsSL https://get.docker.com | sudo sh" \
        || error "${ssh_target}: Docker install failed. Check network access to get.docker.com on the Pi and re-run."
    ssh ${SSH_OPTS} "${ssh_target}" "sudo usermod -aG docker \$(whoami)"

    info "${ssh_target}: docker installed (group membership applies on the next SSH login, which every later step in this script already opens fresh)"
done

# ---------------------------------------------------------------------------
# 4b. Ensure each node's Bluetooth adapter auto-powers on, on this boot and
# every future one - the container only ever reaches bluetoothd over D-Bus
# (see README), so it can't fix an unpowered or rfkill-blocked adapter
# itself; that has to happen here, on the host.
# ---------------------------------------------------------------------------
section "Checking Bluetooth auto-power on target nodes"

for ssh_target in "${TARGET_SSH_TARGETS[@]}"; do
    if ! ssh ${SSH_OPTS} "${ssh_target}" "command -v bluetoothctl" &>/dev/null; then
        warn "${ssh_target}: bluetoothctl not found, skipping (no Bluetooth stack on this node?)"
        continue
    fi

    ssh ${SSH_OPTS} "${ssh_target}" '
        set -e
        sudo rfkill unblock bluetooth 2>/dev/null || true
        CONF=/etc/bluetooth/main.conf
        if [ -f "$CONF" ] && ! grep -q "^AutoEnable=true" "$CONF"; then
            sudo grep -q "^\[Policy\]" "$CONF" || echo "[Policy]" | sudo tee -a "$CONF" >/dev/null
            if sudo grep -q "^AutoEnable" "$CONF"; then
                sudo sed -i "s/^AutoEnable.*/AutoEnable=true/" "$CONF"
            else
                sudo sed -i "/^\[Policy\]/a AutoEnable=true" "$CONF"
            fi
            sudo systemctl restart bluetooth
        fi
        sudo systemctl enable bluetooth >/dev/null 2>&1 || true
        bluetoothctl power on >/dev/null 2>&1 || true
    ' || warn "${ssh_target}: could not configure Bluetooth auto-power - BLE scenarios on this node may need a manual 'rfkill unblock bluetooth && bluetoothctl power on' (see README troubleshooting)"

    info "${ssh_target}: Bluetooth adapter set to auto-power on boot"
done

# ---------------------------------------------------------------------------
# 4c. Keep the desktop automounter off DUT cards. udisks2 otherwise mounts
# every card a DUT exposes next to the tool's own mount; the tool's unmount
# then leaves that second mount holding unwritten FAT updates, which are lost
# when the tool ejects the card.
# ---------------------------------------------------------------------------
section "Disabling automount of DUT cards on target nodes"

UDISKS_RULE='SUBSYSTEM=="block", ATTRS{idVendor}=="303a", ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0"'
UDISKS_RULE_FILE="/etc/udev/rules.d/99-gora-dut-no-automount.rules"

for ssh_target in "${TARGET_SSH_TARGETS[@]}"; do
    if ssh ${SSH_OPTS} "${ssh_target}" "
        set -e
        echo '${UDISKS_RULE}' | sudo tee '${UDISKS_RULE_FILE}' >/dev/null
        sudo udevadm control --reload-rules
    "; then
        info "${ssh_target}: DUT cards (USB vendor 303a) excluded from automount"
    else
        warn "${ssh_target}: could not install ${UDISKS_RULE_FILE} - the desktop may automount DUT cards and lose writes when the tool ejects them (see README)"
    fi
done

# ---------------------------------------------------------------------------
# 4d. Optional bench udev rules (stable /dev symlinks for the DUT's adapters).
# Containers see them through -v /dev:/dev, and a symlink follows a device
# that re-enumerates, where /dev/ttyUSB<n> numbering does not.
# ---------------------------------------------------------------------------
if [ -n "${UDEV_RULES_FILE:-}" ]; then
    section "Installing udev rules ${UDEV_RULES_FILE}"
    [ -f "${UDEV_RULES_FILE}" ] || error "UDEV_RULES_FILE '${UDEV_RULES_FILE}' does not exist"
    UDEV_RULES_DEST="/etc/udev/rules.d/$(basename "${UDEV_RULES_FILE}")"

    for ssh_target in "${TARGET_SSH_TARGETS[@]}"; do
        if ssh ${SSH_OPTS} "${ssh_target}" "
            set -e
            sudo tee '${UDEV_RULES_DEST}' >/dev/null
            sudo udevadm control --reload-rules
            sudo udevadm trigger --subsystem-match=tty
        " < "${UDEV_RULES_FILE}"; then
            info "${ssh_target}: installed ${UDEV_RULES_DEST}"
        else
            warn "${ssh_target}: could not install ${UDEV_RULES_DEST} - scenarios using its symlinks will not find their ports"
        fi
    done
fi

# ---------------------------------------------------------------------------
# 5. Cross-build the image for arm64, here
# ---------------------------------------------------------------------------
section "Building ${IMAGE_NAME}:${TAG} for ${PLATFORM}"

if ! docker buildx build --platform "${PLATFORM}" -t "${IMAGE_NAME}:${TAG}" --load "${REPO_DIR}"; then
    error "The ${PLATFORM} build failed. If the failure above is 'exec format error' on a RUN
  step, QEMU emulation for arm64 is not active on this machine even though this script tried
  to register it. Restart Docker, then re-run:
  docker run --privileged --rm tonistiigi/binfmt --install arm64"
fi

info "Build complete (emulated arm64 build on this machine can take a while - this is expected)"

# ---------------------------------------------------------------------------
# 6. Stream the image to every target, then (re)start it as a runner
# ---------------------------------------------------------------------------
section "Distributing image and starting runners"

declare -A NODE_IPS

for i in "${!TARGET_SSH_TARGETS[@]}"; do
    ssh_target="${TARGET_SSH_TARGETS[$i]}"
    LABEL="${TARGET_LABELS[$i]}"
    REMOTE_DIR="/home/${ssh_target%%@*}/gora-testing-tool"

    info "Streaming ${IMAGE_NAME}:${TAG} to ${ssh_target}"
    docker save "${IMAGE_NAME}:${TAG}" | gzip -1 \
        | ssh ${SSH_OPTS} "${ssh_target}" "gunzip | docker load"
    info "${ssh_target}: image loaded"

    ssh ${SSH_OPTS} "${ssh_target}" "mkdir -p '${REMOTE_DIR}/firmware' '${REMOTE_DIR}/results'"

    # Env vars (including GH_PAT) go over stdin via --env-file rather than
    # on the command line, so the PAT doesn't end up in `ps` output or
    # shell history on either end.
    ENV_FILE_REMOTE="${REMOTE_DIR}/.runner.env"
    ssh ${SSH_OPTS} "${ssh_target}" "cat > '${ENV_FILE_REMOTE}'" <<EOF
GH_PAT=${GH_PAT}
GH_REPO=${GH_REPO}
RUNNER_NAME=${LABEL}
RUNNER_LABELS=${LABEL}
TZ=${RUN_TZ}
EOF
    ssh ${SSH_OPTS} "${ssh_target}" "chmod 600 '${ENV_FILE_REMOTE}'"

    info "Starting runner container on ${ssh_target} (label: ${LABEL})"
    ssh ${SSH_OPTS} "${ssh_target}" "
        docker rm -f '${CONTAINER_NAME}' >/dev/null 2>&1 || true
        docker run -d --name '${CONTAINER_NAME}' --restart unless-stopped \
            --env-file '${ENV_FILE_REMOTE}' \
            --network host \
            --device /dev/gpiomem \
            -v /var/run/dbus:/var/run/dbus \
            -v '${REMOTE_DIR}/firmware:/app/firmware:ro' \
            -v '${REMOTE_DIR}/results:/app/results' \
            ${EXTRA_DOCKER_RUN_ARGS:-} \
            '${IMAGE_NAME}:${TAG}'
        rm -f '${ENV_FILE_REMOTE}'
    " || error "${ssh_target}: failed to start the runner container - check 'docker logs ${CONTAINER_NAME}' there."

    NODE_IPS["${ssh_target}"]="$(ssh ${SSH_OPTS} "${ssh_target}" \
        "docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' '${CONTAINER_NAME}'" 2>/dev/null || true)"

    info "${ssh_target}: runner container started"
done

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
section "Deployment complete"

info "${IMAGE_NAME}:${TAG} is running as a self-hosted runner on:"
for i in "${!TARGET_SSH_TARGETS[@]}"; do
    ssh_target="${TARGET_SSH_TARGETS[$i]}"
    label="${TARGET_LABELS[$i]}"
    container_ip="${NODE_IPS[${ssh_target}]}"
    if [ -n "$container_ip" ]; then
        info "  - ${ssh_target}  (runner: ${label})  ->  container IP: ${container_ip}"
    else
        info "  - ${ssh_target}  (runner: ${label})  ->  container IP: unavailable (check 'docker inspect ${CONTAINER_NAME}' on the node)"
    fi
done

warn "scenarios/ is baked into the image - a scenario edit needs a rebuild + redeploy, not just a file copy."
warn "GH_PAT is written into ${CONTAINER_NAME}'s env on each node and visible via 'docker inspect' there - use a PAT scoped to just this repo's runner administration."
warn "Node-specific hardware access (e.g. --device /dev/gpiomem, /dev/ttyUSB0) is not added automatically - pass it via EXTRA_DOCKER_RUN_ARGS, matching the single-node instructions in README.md."
info "Containers run with --network host: Bluetooth sockets are scoped to a network namespace, so the !BleHrvSim* tags cannot reach the adapter from the default bridge network. !BleCentral works either way, since it only talks to bluetoothd over D-Bus."
warn "!UsbSwitch (MEGA4 hub) needs raw USB access: add EXTRA_DOCKER_RUN_ARGS='--privileged -v /dev/bus/usb:/dev/bus/usb' on any node with a hub, or every port change is only simulated."
