#!/usr/bin/env bash
# Operator wrapper for DATA-01 on Moodle staging. The work is done on node A by the reviewed node tool
# /usr/local/sbin/moodle-fixture-rpo (ansible/files/moodle-monitoring/moodle-fixture-rpo.sh, installed by
# configure-moodle-monitoring.yml), scoped to the synthetic fixture namespace local_rpo_hb.
#
#   bash automation/moodle-fixture-backup.sh schedule start|stop    # the periodic backup timer (drill only)
#   bash automation/moodle-fixture-backup.sh backup | list | status
#   MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fixture-backup.sh inject     # the fault
#   MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fixture-backup.sh restore merge|replace [BEFORE_EPOCH]
#   MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fixture-backup.sh reset      # purge + archive backups
#
# In a drill the Agent proposes the restore and the Safe Executor runs `moodle-fixture-rpo restore merge` after the
# Operator signs; `restore` here is the manual/human path and the reset path.
set -euo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/moodle-fault-common.sh"

node=moodle-app-a
tool=/usr/local/sbin/moodle-fixture-rpo

usage() {
  sed -n '2,13p' "${BASH_SOURCE[0]}" >&2
  exit 64
}

require_confirm() {
  [[ "${MOODLE_FAULT_CONFIRM:-}" == staging ]] || { echo "Set MOODLE_FAULT_CONFIRM=staging for $1." >&2; exit 77; }
}

# Refuse before touching anything: unknown command, missing acknowledgement or a bad argument.
case "${1:-}" in
  inject|restore|reset) require_confirm "the DATA-01 $1" ;;
  backup|list|status) ;;
  schedule) [[ "${2:-}" == start || "${2:-}" == stop ]] || usage ;;
  *) usage ;;
esac
if [[ "${1:-}" == restore ]]; then
  [[ "${2:-merge}" == merge || "${2:-merge}" == replace ]] || usage
  [[ -z "${3:-}" || "${3:-}" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "BEFORE_EPOCH must be a Unix timestamp" >&2; exit 64; }
fi
load_moodle_environment

case "$1" in
  backup|list|status) remote "$node" "sudo $tool $1" ;;
  inject) remote "$node" "sudo $tool inject --confirm-staging" ;;
  reset) remote "$node" "sudo $tool reset" ;;
  restore) remote "$node" "sudo $tool restore ${2:-merge} ${3:-}" ;;
  schedule)
    if [[ "$2" == start ]]; then
      remote "$node" "sudo systemctl start moodle-fixture-rpo-backup.service && sudo systemctl start moodle-fixture-rpo-backup.timer && systemctl is-active moodle-fixture-rpo-backup.timer"
    else
      remote "$node" "sudo systemctl stop moodle-fixture-rpo-backup.timer; ! systemctl is-active --quiet moodle-fixture-rpo-backup.timer"
    fi
    ;;
esac
