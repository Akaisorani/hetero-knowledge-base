#!/usr/bin/env bash
# Run under an unprivileged account in a disposable PID + network namespace.
set -euo pipefail
[[ $EUID != 0 && $(ip -o link show | awk -F': ' '{print $2}') == lo ]] || exit 2
: "${GAUSSHOME:?}" "${PGBIN:?}"
umask 077
ulimit -c 0
root=$(mktemp -d "$PWD/trial.XXXXXXXX")
echo "$root"
export HOME="$root" LC_ALL=C
unset PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE PGSERVICE PGDATA PGOPTIONS
og() { LD_LIBRARY_PATH="$GAUSSHOME/lib:${OG_LIB:-}" PATH="$GAUSSHOME/bin:$PATH" "$@"; }
stop() {
    if [[ -s "$root/pg/postmaster.pid" ]]; then
        "$PGBIN/pg_ctl" stop -m immediate -D "$root/pg" >>"$root/ctl" 2>&1
    fi
    if [[ -s "$root/og/postmaster.pid" ]]; then
        og gs_ctl stop -m immediate -D "$root/og" >>"$root/ctl" 2>&1
    fi
}
trap stop EXIT
"$PGBIN/initdb" --locale=C -E UTF8 -D "$root/pg" -A trust >"$root/init"
cat >>"$root/pg/postgresql.conf" <<EOF
listen_addresses=''
unix_socket_directories='$root'
port=15431
max_prepared_transactions=4
wal_level=logical
log_error_verbosity=verbose
EOF
"$PGBIN/pg_ctl" start -D "$root/pg" -w -l "$root/pg.log" >"$root/ctl"
og gs_initdb -D "$root/og" --nodename=dntrial -E UTF-8 --locale=C -w "Az!9$(openssl rand -hex 12)" >>"$root/init" 2>&1
cat >>"$root/og/postgresql.conf" <<EOF
listen_addresses='127.0.0.1'
unix_socket_directory='$root'
port=15642
shared_buffers=32MB
max_connections=40
max_process_memory=2GB
backtrace_min_messages=error
EOF
og gs_ctl start -D "$root/og" -Z single_node -w -l "$root/og.log" >>"$root/ctl" 2>&1
printf "ALTER ROLE \"%s\" PASSWORD 'Az!9%s';\n" "$(id -un)" "$(openssl rand -hex 12)" | og gsql -X -h "$root" -p 15642 -d postgres -v ON_ERROR_STOP=1
python3 "$(dirname "$0")/trial.py" "$root" "$@"
