#!/usr/bin/env bash
# DATA-01 node-side tool (Moodle node A, run as root): backup, integrity metric, accidental-deletion fault and restore
# for ONE synthetic fixture namespace: config_plugins rows with plugin = local_rpo_hb (written by the RPO heartbeat).
# Every other table and namespace is out of scope; the PHP side re-checks the namespace before writing.
#
#   moodle-fixture-rpo backup                       snapshot -> $BACKUP_DIR/local_rpo_hb-<epoch>.json
#   moodle-fixture-rpo metrics                      textfile metrics for node_exporter (integrity check)
#   moodle-fixture-rpo restore merge|replace [BEFORE_EPOCH]
#   moodle-fixture-rpo inject --confirm-staging     the DATA-01 fault: delete the namespace
#   moodle-fixture-rpo reset                        purge namespace, archive backups (drill baseline)
#   moodle-fixture-rpo archive                      archive backups only (DATA-01 reset: the heartbeat still
#                                                   has to check which acknowledged rows survived)
#   moodle-fixture-rpo status | list
#
# Backup integrity guard (real-world practice: never rotate a good backup out with a damaged one): a backup whose row
# count is below half of the previous GOOD backup (which had >= 10 rows) is stored as suspect-*.json and is never a
# restore candidate. restore picks the newest GOOD backup taken before BEFORE_EPOCH (default: now).
# merge re-inserts missing rows only (keeps writes made after the incident); replace overwrites the namespace.
set -euo pipefail

backup_dir="${MOODLE_FIXTURE_BACKUP_DIR:-/var/lib/moodle-fixture-backups}"
container="${MOODLE_FIXTURE_CONTAINER:-release-moodle-web-1}"
metrics_dir="${MOODLE_FIXTURE_METRICS_DIR:-/var/lib/node_exporter/textfile_collector}"
ns=local_rpo_hb
keep=200
min_rows=10

usage() { sed -n '2,17p' "$0" >&2; exit 64; }

php() { docker exec -i -u 1000:1999 "$container" php -- "$@"; }

# A missing backup directory (no drill yet) is "no backups", not an error: find must not trip pipefail.
good_backups() { { find "$backup_dir" -maxdepth 1 -name "$ns-*.json" -printf '%f\n' 2>/dev/null || true; } | sort; }

stamp_of() { local s=${1#"$ns-"}; printf '%s' "${s%.json}"; }

rows_in() { { grep -o '"hb-[0-9]*"' "$1" || true; } | wc -l; }

current_rows() {
  php "$ns" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
echo $DB->count_records("config_plugins", ["plugin" => $argv[1]]), "\n";
PHP
}

cmd_backup() {
  install -d -o root -g root -m 0700 "$backup_dir"
  local stamp json file prev prev_rows rows
  stamp=$(date -u +%s.%N | cut -c1-14)
  json=$(php "$ns" "$stamp" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
$rows = $DB->get_records_menu("config_plugins", ["plugin" => $argv[1]], "", "name,value");
echo json_encode(["schema" => "moodle-fixture-backup-v1", "namespace" => $argv[1], "taken_at" => (float)$argv[2],
                  "rows" => (object)$rows]), "\n";
PHP
)
  [[ "$json" == '{"schema":"moodle-fixture-backup-v1"'* ]] || { echo "backup export failed" >&2; exit 1; }
  local tmp="$backup_dir/.incoming-$stamp.json"
  file="$backup_dir/$ns-$stamp.json"
  printf '%s\n' "$json" > "$tmp"
  chmod 0600 "$tmp"
  rows=$(rows_in "$tmp")
  prev=$(good_backups | tail -n 1)
  prev_rows=0
  [[ -n "$prev" ]] && prev_rows=$(rows_in "$backup_dir/$prev")
  if (( prev_rows >= min_rows && rows * 2 < prev_rows )); then
    file="$backup_dir/suspect-$ns-$stamp.json"
    mv "$tmp" "$file"
    echo "backup SUSPECT $file rows=$rows previous_good_rows=$prev_rows (kept, never restored from)"
  else
    mv "$tmp" "$file"
    echo "backup $file rows=$rows"
  fi
  good_backups | head -n -"$keep" | while read -r old; do rm -f -- "${backup_dir:?}/$old"; done
}

cmd_metrics() {
  [[ -d "$metrics_dir" && ! -L "$metrics_dir" ]] || { echo "metrics directory missing: $metrics_dir" >&2; exit 64; }
  local rows ok=1 last good_rows=0 age=0 loss=0 suspects now
  now=$(date -u +%s)
  rows=$(current_rows 2>/dev/null) || { rows=0; ok=0; }
  [[ "$rows" =~ ^[0-9]+$ ]] || { rows=0; ok=0; }
  last=$(good_backups | tail -n 1)
  if [[ -n "$last" ]]; then
    good_rows=$(rows_in "$backup_dir/$last")
    age=$(awk -v n="$now" -v s="$(stamp_of "$last")" 'BEGIN { printf "%d", n - s }')
  fi
  suspects=$({ find "$backup_dir" -maxdepth 1 -name "suspect-$ns-*.json" 2>/dev/null || true; } | wc -l)
  (( ok == 1 && good_rows >= min_rows && rows * 2 < good_rows )) && loss=1
  {
    echo '# HELP moodle_fixture_rpo_probe_success Whether the fixture namespace row count could be read.'
    echo '# TYPE moodle_fixture_rpo_probe_success gauge'
    echo "moodle_fixture_rpo_probe_success $ok"
    echo '# HELP moodle_fixture_rpo_rows Rows currently in the synthetic fixture namespace.'
    echo '# TYPE moodle_fixture_rpo_rows gauge'
    echo "moodle_fixture_rpo_rows $rows"
    echo '# HELP moodle_fixture_rpo_last_good_backup_rows Rows in the newest good backup on this node.'
    echo '# TYPE moodle_fixture_rpo_last_good_backup_rows gauge'
    echo "moodle_fixture_rpo_last_good_backup_rows $good_rows"
    echo '# HELP moodle_fixture_rpo_last_good_backup_age_seconds Age of the newest good backup (0 = none).'
    echo '# TYPE moodle_fixture_rpo_last_good_backup_age_seconds gauge'
    echo "moodle_fixture_rpo_last_good_backup_age_seconds $age"
    echo '# HELP moodle_fixture_rpo_suspect_backups Backups quarantined by the integrity guard.'
    echo '# TYPE moodle_fixture_rpo_suspect_backups gauge'
    echo "moodle_fixture_rpo_suspect_backups $suspects"
    echo '# HELP moodle_fixture_rpo_loss_detected Live rows fell below half of the newest good backup (>= 10 rows).'
    echo '# TYPE moodle_fixture_rpo_loss_detected gauge'
    echo "moodle_fixture_rpo_loss_detected $loss"
  } > "$metrics_dir/moodle_fixture_rpo.prom.tmp"
  mv "$metrics_dir/moodle_fixture_rpo.prom.tmp" "$metrics_dir/moodle_fixture_rpo.prom"
}

cmd_inject() {
  [[ "${1:-}" == --confirm-staging ]] || { echo "inject needs --confirm-staging" >&2; exit 77; }
  php "$ns" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
if ($argv[1] !== "local_rpo_hb") { fwrite(STDERR, "refusing namespace\n"); exit(64); }
$n = $DB->count_records("config_plugins", ["plugin" => $argv[1]]);
$DB->delete_records("config_plugins", ["plugin" => $argv[1]]);
printf("DATA-01 injected: deleted %d rows of %s at %.3f\n", $n, $argv[1], microtime(true));
PHP
}

cmd_restore() {
  local mode="${1:-merge}" before="${2:-$(date -u +%s)}" file="" name stamp payload
  [[ "$mode" == merge || "$mode" == replace ]] || usage
  [[ "$before" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "BEFORE_EPOCH must be a Unix timestamp" >&2; exit 64; }
  while read -r name; do
    stamp=$(stamp_of "$name")
    awk -v a="$stamp" -v b="$before" 'BEGIN { exit !(a + 0 < b + 0) }' && file="$backup_dir/$name"
  done < <(good_backups)
  [[ -n "$file" ]] || { echo "no good backup older than $before in $backup_dir" >&2; exit 66; }
  payload=$(base64 -w0 "$file")
  php "$ns" "$mode" "$payload" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
[$ns, $mode, $b64] = [$argv[1], $argv[2], $argv[3]];
$backup = json_decode(base64_decode($b64, true), true);
if (!is_array($backup) || ($backup["schema"] ?? "") !== "moodle-fixture-backup-v1" || ($backup["namespace"] ?? "") !== $ns
    || $ns !== "local_rpo_hb" || !in_array($mode, ["merge", "replace"], true)) { fwrite(STDERR, "backup rejected\n"); exit(65); }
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
}

cmd_archive() {
  if [[ -d "$backup_dir" ]]; then
    local archive
    archive="$backup_dir/archive/$(date -u +%Y%m%dT%H%M%SZ)"
    install -d -m 0700 "$archive"
    find "$backup_dir" -maxdepth 1 \( -name '*.json' -o -name '.incoming-*' \) -exec mv -t "$archive" {} +
    echo "backups archived to $archive"
  fi
}

cmd_reset() {
  php "$ns" <<'PHP'
<?php define("CLI_SCRIPT", true); require "/var/www/html/config.php";
if ($argv[1] !== "local_rpo_hb") { exit(64); }
$DB->delete_records("config_plugins", ["plugin" => $argv[1]]); echo "PURGED\n";
PHP
  cmd_archive
}

case "${1:-}" in
  backup) cmd_backup ;;
  metrics) cmd_metrics ;;
  restore) shift; cmd_restore "$@" ;;
  inject) shift; cmd_inject "$@" ;;
  reset) cmd_reset ;;
  archive) cmd_archive ;;
  status) echo "namespace=$ns rows=$(current_rows)"; echo "good_backups=$(good_backups | wc -l) newest=$(good_backups | tail -n 1)" ;;
  list) good_backups; { find "$backup_dir" -maxdepth 1 -name "suspect-$ns-*.json" -printf '%f\n' 2>/dev/null || true; } | sort ;;
  *) usage ;;
esac
