#!/usr/bin/env bash
# DATA-01 support on Moodle staging: periodic backup, accidental-deletion fault and restore of ONE synthetic fixture
# namespace (config_plugins rows with plugin = local_rpo_hb, written by the RPO heartbeat). Never touches other data.
#
#   bash automation/moodle-fixture-backup.sh backup                 # one snapshot -> /var/lib/moodle-fixture-backups (node A)
#   bash automation/moodle-fixture-backup.sh loop SECONDS           # backup every SECONDS until stopped (the "backup job")
#   bash automation/moodle-fixture-backup.sh list | status
#   MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fixture-backup.sh inject       # the fault: delete the namespace
#   MOODLE_FAULT_CONFIRM=staging bash automation/moodle-fixture-backup.sh restore merge|replace [BEFORE_EPOCH]
#
# restore picks the newest backup taken strictly before BEFORE_EPOCH (default: now). Choose the incident start, so a
# backup that already contains the damage is never used. merge re-inserts missing rows only (default, keeps writes made
# after the incident); replace overwrites the namespace with the backup (classic full restore, loses later writes too).
set -euo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/moodle-fault-common.sh"

node=moodle-app-a
container=release-moodle-web-1
backup_dir=/var/lib/moodle-fixture-backups
namespace=local_rpo_hb
keep=200

usage() {
  sed -n '2,13p' "${BASH_SOURCE[0]}" >&2
  exit 64
}

require_confirm() {
  [[ "${MOODLE_FAULT_CONFIRM:-}" == staging ]] || { echo "Set MOODLE_FAULT_CONFIRM=staging for $1." >&2; exit 77; }
}

# Run a bash program on node A; the program arrives on stdin so no PHP or JSON is ever quoted into the ssh command line.
on_node() {
  local args=() a
  for a in "$@"; do args+=("$(printf '%q' "$a")"); done
  remote "$node" "bash -s -- ${args[*]}"
}

cmd_backup() {
  on_node "$backup_dir" "$container" "$namespace" "$keep" <<'REMOTE'
set -euo pipefail
dir=$1 container=$2 ns=$3 keep=$4
sudo install -d -o root -g root -m 0700 "$dir"
stamp=$(date -u +%s.%N | cut -c1-14)
json=$(sudo docker exec -i -u 1000:1999 "$container" php -- "$ns" "$stamp" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
$rows = $DB->get_records_menu("config_plugins", ["plugin" => $argv[1]], "", "name,value");
echo json_encode(["schema" => "moodle-fixture-backup-v1", "namespace" => $argv[1], "taken_at" => (float)$argv[2],
                  "rows" => (object)$rows]), "\n";
PHP
)
[[ "$json" == '{"schema":"moodle-fixture-backup-v1"'* ]] || { echo "backup export failed" >&2; exit 1; }
file="$dir/$ns-$stamp.json"
printf '%s\n' "$json" | sudo tee "$file.tmp" >/dev/null
sudo chmod 0600 "$file.tmp" && sudo mv "$file.tmp" "$file"
sudo find "$dir" -maxdepth 1 -name "$ns-*.json" -printf '%f\n' | sort | head -n -"$keep" | while read -r old; do
  sudo rm -f -- "$dir/$old"
done
rows=$(printf '%s' "$json" | grep -o '"hb-[0-9]*"' | wc -l)
echo "backup $file rows=$rows"
REMOTE
}

cmd_list() {
  on_node "$backup_dir" "$namespace" <<'REMOTE'
set -euo pipefail
sudo find "$1" -maxdepth 1 -name "$2-*.json" -printf '%f\n' 2>/dev/null | sort
REMOTE
}

cmd_status() {
  on_node "$container" "$namespace" <<'REMOTE'
set -euo pipefail
sudo docker exec -i -u 1000:1999 "$1" php -- "$2" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
echo "namespace=", $argv[1], " rows=", $DB->count_records("config_plugins", ["plugin" => $argv[1]]), "\n";
PHP
REMOTE
}

cmd_inject() {
  require_confirm "the DATA-01 deletion"
  on_node "$container" "$namespace" <<'REMOTE'
set -euo pipefail
sudo docker exec -i -u 1000:1999 "$1" php -- "$2" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
if ($argv[1] !== "local_rpo_hb") { fwrite(STDERR, "refusing namespace\n"); exit(64); }
$n = $DB->count_records("config_plugins", ["plugin" => $argv[1]]);
$DB->delete_records("config_plugins", ["plugin" => $argv[1]]);
echo "DATA-01 injected: deleted ", $n, " rows of ", $argv[1], " at ", sprintf("%.3f", microtime(true)), "\n";
PHP
REMOTE
}

cmd_restore() {
  require_confirm "the DATA-01 restore"
  local mode="${1:-merge}" before="${2:-$(date -u +%s)}"
  [[ "$mode" == merge || "$mode" == replace ]] || usage
  [[ "$before" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "BEFORE_EPOCH must be a Unix timestamp" >&2; exit 64; }
  on_node "$backup_dir" "$container" "$namespace" "$mode" "$before" <<'REMOTE'
set -euo pipefail
dir=$1 container=$2 ns=$3 mode=$4 before=$5
file=""
while read -r name; do
  stamp=${name#"$ns-"}; stamp=${stamp%.json}
  awk -v a="$stamp" -v b="$before" 'BEGIN { exit !(a + 0 < b + 0) }' && file="$dir/$name"
done < <(sudo find "$dir" -maxdepth 1 -name "$ns-*.json" -printf '%f\n' | sort)
[[ -n "$file" ]] || { echo "no backup older than $before in $dir" >&2; exit 66; }
payload=$(sudo base64 -w0 "$file")
sudo docker exec -i -u 1000:1999 "$container" php -- "$ns" "$mode" "$payload" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
[$ns, $mode, $b64] = [$argv[1], $argv[2], $argv[3]];
$backup = json_decode(base64_decode($b64, true), true);
if (!is_array($backup) || ($backup["schema"] ?? "") !== "moodle-fixture-backup-v1" || $backup["namespace"] !== $ns
    || $ns !== "local_rpo_hb") { fwrite(STDERR, "backup rejected\n"); exit(65); }
$tx = $DB->start_delegated_transaction();
if ($mode === "replace") { $DB->delete_records("config_plugins", ["plugin" => $ns]); }
$present = $DB->get_records_menu("config_plugins", ["plugin" => $ns], "", "name,value");
$added = 0;
foreach ($backup["rows"] as $name => $value) {
    if (!array_key_exists($name, $present)) {
        $DB->insert_record("config_plugins", (object)["plugin" => $ns, "name" => $name, "value" => $value]);
        $added++;
    }
}
$tx->allow_commit();
printf("restored mode=%s restore_point=%.3f added=%d at=%.3f\n", $mode, $backup["taken_at"], $added, microtime(true));
PHP
echo "from $file"
REMOTE
}

# Refuse before touching anything: unknown command, missing acknowledgement or a bad restore mode.
case "${1:-}" in
  inject|restore) require_confirm "the DATA-01 $1" ;;
  backup|loop|list|status) ;;
  *) usage ;;
esac
[[ "${1:-}" != restore || "${2:-merge}" == merge || "${2:-merge}" == replace ]] || usage
load_moodle_environment
case "${1:-}" in
  backup) cmd_backup ;;
  loop)
    interval="${2:-}"
    [[ "$interval" =~ ^[0-9]+$ && "$interval" -ge 10 ]] || { echo "loop needs SECONDS >= 10" >&2; exit 64; }
    while true; do cmd_backup || echo "backup failed at $(date -u +%FT%TZ)" >&2; sleep "$interval"; done
    ;;
  list) cmd_list ;;
  status) cmd_status ;;
  inject) cmd_inject ;;
  restore) shift; cmd_restore "$@" ;;
  *) usage ;;
esac
