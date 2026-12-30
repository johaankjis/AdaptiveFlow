#!/usr/bin/env bash
# MapleLeaf M2B — Ubuntu 24.04.5 LTS Emulation Environment Setup Script
#
# Verified target Ubuntu experimental environment:
#   - OS: Ubuntu 24.04.5 LTS, amd64
#   - Kernel: 7.0.0-44-generic
#   - RAM: 15 GiB total, 12 GiB available
#   - Required kernel modules: openvswitch, sch_htb, sch_netem, veth
#   - Verified APT candidate versions:
#       mininet: 2.3.0-1.1
#       openvswitch-switch / openvswitch-common: 3.3.9-0ubuntu0.24.04.1
#       iperf3: 3.16-1build2
#
# Safety & Isolation Rules:
#   - Keeps all experimental traffic strictly inside Mininet host namespaces
#     and OVS bridges (s1-s4).
#   - NEVER modifies physical host network interfaces, /etc/netplan, or host
#     routing tables.
#   - Does NOT use --force flags on apt-get.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REQ_FILE="${REPO_ROOT}/requirements-emulation.txt"
VENV_DIR="${REPO_ROOT}/.venv"
FREEZE_FILE="${VENV_DIR}/emulation-versions.txt"

DRY_RUN=0
ALLOW_NON_UBUNTU=0

REQUIRED_MODULES=("openvswitch" "sch_htb" "sch_netem" "veth")
APT_PACKAGES=(
    "mininet"
    "openvswitch-switch"
    "openvswitch-common"
    "iperf3"
    "iproute2"
    "iputils-ping"
    "python3-venv"
    "git"
)

usage() {
    cat <<'EOF'
Usage: bash scripts/setup_ubuntu.sh [OPTIONS]

Prepare an Ubuntu 24.04.5 LTS (amd64) host for MapleLeaf M2B live Mininet +
Open vSwitch (OpenFlow 1.3) + OS-Ken emulation experiments.

Options:
  --dry-run             Print verification and installation commands without
                        installing packages, starting services, or modifying
                        files.
  --allow-non-ubuntu    Override the Ubuntu 24.04 OS release check (not
                        recommended outside approved Ubuntu 24.04 environments).
  -h, --help            Show this help message and exit.

Verified Target Environment:
  - OS: Ubuntu 24.04.5 LTS (amd64)
  - Kernel: 7.0.0-44-generic (modules: openvswitch, sch_htb, sch_netem, veth)
  - Memory: 15 GiB total (12 GiB available)
  - APT candidates:
      mininet=2.3.0-1.1
      openvswitch-switch=3.3.9-0ubuntu0.24.04.1
      openvswitch-common=3.3.9-0ubuntu0.24.04.1
      iperf3=3.16-1build2

Safety Guarantees:
  - Does NOT modify physical network interfaces, /etc/netplan, or host routes.
  - Creates a local virtualenv with --system-site-packages at .venv/ so APT
    mininet and venv os-ken coexist without mutating PEP 668 system Python.
EOF
}

log_info() {
    printf '[setup_ubuntu] %s\n' "$*"
}

log_warn() {
    printf '[setup_ubuntu] WARNING: %s\n' "$*" >&2
}

log_error() {
    printf '[setup_ubuntu] ERROR: %s\n' "$*" >&2
}

run_cmd() {
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        printf '[dry-run] %s\n' "$*"
    else
        log_info "Running: $*"
        "$@"
    fi
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --allow-non-ubuntu)
            ALLOW_NON_UBUNTU=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            log_error "Unknown argument: $1"
            usage >&2
            exit 2
            ;;
    esac
done

check_os_release() {
    local os_id=""
    local version_id=""
    local pretty_name="unknown"

    if [[ -r /etc/os-release ]]; then
        # shellcheck disable=SC1091
        source /etc/os-release
        os_id="${ID:-}"
        version_id="${VERSION_ID:-}"
        pretty_name="${PRETTY_NAME:-unknown}"
    fi

    log_info "Detected OS: ${pretty_name} (ID=${os_id}, VERSION_ID=${version_id}, arch=$(uname -m), kernel=$(uname -r))"

    if [[ "${os_id}" != "ubuntu" || "${version_id}" != "24.04" ]]; then
        if [[ "${DRY_RUN}" -eq 1 ]]; then
            log_warn "Non-Ubuntu 24.04 host detected (${pretty_name}); continuing because --dry-run is active."
            return 0
        fi
        if [[ "${ALLOW_NON_UBUNTU}" -eq 1 ]]; then
            log_warn "Non-Ubuntu 24.04 host detected (${pretty_name}); proceeding due to --allow-non-ubuntu."
            return 0
        fi
        log_error "MapleLeaf M2B setup requires Ubuntu 24.04 LTS (detected: ${pretty_name})."
        log_error "Run on the target Ubuntu 24.04.5 LTS machine or pass --dry-run to preview actions."
        exit 1
    fi
}

check_kernel_modules() {
    log_info "Checking required kernel modules (${REQUIRED_MODULES[*]}) without touching physical NICs..."
    local missing=0
    local mod

    if [[ "${DRY_RUN}" -eq 1 ]]; then
        for mod in "${REQUIRED_MODULES[@]}"; do
            printf '[dry-run] modinfo %s || grep -qw %s /proc/modules || test -d /sys/module/%s\n' "${mod}" "${mod}" "${mod}"
        done
        return 0
    fi

    for mod in "${REQUIRED_MODULES[@]}"; do
        if [[ -d "/sys/module/${mod}" ]]; then
            log_info "Kernel module '${mod}': loaded (/sys/module/${mod})"
        elif [[ -r /proc/modules ]] && grep -Eq "^${mod}[[:space:]]" /proc/modules; then
            log_info "Kernel module '${mod}': loaded (/proc/modules)"
        elif command -v modinfo >/dev/null 2>&1 && modinfo "${mod}" >/dev/null 2>&1; then
            log_info "Kernel module '${mod}': available via modinfo"
        else
            log_error "Kernel module '${mod}' is neither loaded nor found via modinfo."
            missing=1
        fi
    done

    if [[ "${missing}" -ne 0 ]]; then
        log_error "One or more required kernel modules are unavailable on kernel $(uname -r)."
        exit 1
    fi
}

install_apt_packages() {
    local sudo_cmd=()
    if [[ "$(id -u)" -ne 0 ]]; then
        sudo_cmd=("sudo")
    fi

    log_info "Verified Ubuntu 24.04.5 LTS APT candidate targets:"
    log_info "  - mininet: 2.3.0-1.1"
    log_info "  - openvswitch-switch / openvswitch-common: 3.3.9-0ubuntu0.24.04.1"
    log_info "  - iperf3: 3.16-1build2"
    log_info "Physical network interfaces and /etc/netplan will NOT be modified."

    run_cmd "${sudo_cmd[@]}" apt-get update
    run_cmd "${sudo_cmd[@]}" apt-get install -y "${APT_PACKAGES[@]}"
}

ensure_ovs_service() {
    local sudo_cmd=()
    if [[ "$(id -u)" -ne 0 ]]; then
        sudo_cmd=("sudo")
    fi

    log_info "Ensuring openvswitch-switch systemd service is enabled and active..."
    run_cmd "${sudo_cmd[@]}" systemctl enable --now openvswitch-switch
    run_cmd "${sudo_cmd[@]}" systemctl is-active --quiet openvswitch-switch
}

setup_virtualenv() {
    if [[ ! -f "${REQ_FILE}" ]]; then
        log_error "Missing requirements file at ${REQ_FILE}"
        exit 1
    fi

    log_info "Creating project-local virtualenv at ${VENV_DIR} with --system-site-packages..."
    run_cmd python3 -m venv --system-site-packages "${VENV_DIR}"
    run_cmd "${VENV_DIR}/bin/python3" -m pip install --upgrade pip
    run_cmd "${VENV_DIR}/bin/python3" -m pip install -r "${REQ_FILE}"

    if [[ "${DRY_RUN}" -eq 1 ]]; then
        printf '[dry-run] %s/bin/python3 -m pip freeze > %s\n' "${VENV_DIR}" "${FREEZE_FILE}"
    else
        log_info "Freezing installed virtualenv package versions to ${FREEZE_FILE}..."
        "${VENV_DIR}/bin/python3" -m pip freeze > "${FREEZE_FILE}"
        log_info "Recorded virtualenv package lock at ${FREEZE_FILE}."
    fi
}

main() {
    log_info "MapleLeaf M2B Ubuntu 24.04.5 LTS setup starting (repo: ${REPO_ROOT})"
    check_os_release
    check_kernel_modules
    install_apt_packages
    ensure_ovs_service
    setup_virtualenv
    log_info "Setup complete. Next step: run 'python3 scripts/verify_ubuntu_env.py' to verify readiness."
}

main "$@"
