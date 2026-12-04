#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
ansible_playbook="${MONARC_ANSIBLE_PLAYBOOK:-ansible-playbook}"

maintenance() {
    local state=$1
    shift
    "$ansible_playbook" "$@" monarc-maintenance.yaml \
        -e _monarc_maintenance_automatic=true \
        -e "monarc_maintenance_state=$state"
}

cleanup() {
    local result=$?
    trap - EXIT
    if ! maintenance disabled "$@"; then
        echo 'Maintenance cleanup failed; use monarc-maintenance.yaml to restore routing.' >&2
        if [ "$result" -eq 0 ]; then
            result=1
        fi
    fi
    if [ "$result" -ne 0 ]; then
        echo "MONARC deployment failed (exit $result)." >&2
    fi
    exit "$result"
}

trap 'cleanup "$@"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Ansible evaluates the flag, including JSON extra vars and encrypted vars files.
# Without monarc_maintenance=true, both maintenance calls skip their actions.
maintenance enabled "$@"
"$ansible_playbook" "$@" monarc.yaml
