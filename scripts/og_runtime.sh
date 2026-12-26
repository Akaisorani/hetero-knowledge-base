#!/usr/bin/env bash
# Run as a non-root user inside a disposable Linux network namespace.
set -euo pipefail
[[ $EUID != 0 && $(ip -o link show | awk -F': ' '{print $2}') == lo ]] || { echo 'require isolated loopback only' >&2; exit 2; }
: "${GAUSSHOME:?point GAUSSHOME to an unpacked server}"
export PATH="$GAUSSHOME/bin:$PATH" LD_LIBRARY_PATH="$GAUSSHOME/lib:${LD_LIBRARY_PATH:-}" LC_ALL=C
unset PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE PGSERVICE PGDATA
umask 077
ulimit -c 0
lab=$(mktemp -d "$PWD/og-run.XXXXXXXX")
export HOME="$lab"
cd "$lab"
echo "$lab"
gaussdb -V
cleanup() {
    for node in b a; do
        if [[ -s $node/postmaster.pid ]]; then
            gs_ctl stop -D "$lab/$node" -m immediate -t 30 >>ctl.log 2>&1 || echo "stop failed $node" >&2
        fi
    done
}
trap cleanup EXIT
password="Az!9$(openssl rand -hex 12)"
init_node() {
    local node=$1 port=$2 peer=$3
    gs_initdb -D "$lab/$node" --nodename="dn$node" -E UTF-8 --locale=C -w "$password" >>init.log 2>&1
    cat >>"$node/postgresql.conf" <<EOF
listen_addresses = '127.0.0.1'
port = $port
unix_socket_directory = '$lab'
shared_buffers = 32MB
max_connections = 40
max_process_memory = 2GB
remote_read_mode = non_authentication
replconninfo1 = 'localhost=127.0.0.1 localport=$((port+1)) localheartbeatport=$((port+5)) localservice=$((port+4)) remotehost=127.0.0.1 remoteport=$((peer+1)) remoteheartbeatport=$((peer+5)) remoteservice=$((peer+4))'
EOF
    echo 'host all all 127.0.0.1/32 trust' >>"$node/pg_hba.conf"
}
ctl() { gs_ctl "$@" >>ctl.log 2>&1; }
sql() { gsql -X -h "$lab" -p "$1" -d postgres -t -A -v ON_ERROR_STOP=1 -c "$2"; }
wait_for() {
    local value
    for ((i=0;i<60;i++)); do
        if value=$(sql "$1" "$2" 2>>query.log) && [[ $value == "$3" ]]; then
            echo "$1 $2 -> $value"
            return 0
        fi
        sleep 1
    done
    echo "timeout: $1 $2 last=$value" >&2
    return 1
}
init_node a 15432 15452
init_node b 15452 15432
unset password
ctl start -D "$lab/a" -M primary -l "$lab/a.log" -w
ctl build -D "$lab/b" -b full -l "$lab/b.log"
printf "ALTER ROLE \"%s\" PASSWORD 'Az!9%s';\n" "$(id -un)" "$(openssl rand -hex 12)" | gsql -X -h "$lab" -p 15432 -d postgres -v ON_ERROR_STOP=1
role='select pg_is_in_recovery()'
readback='select n from bench where id=1'
wait_for 15432 "$role" f
wait_for 15452 "$role" t
sql 15432 'create table bench(id int primary key, n int); insert into bench values(1,0);'
wait_for 15452 "$readback" 0
sql 15432 'checkpoint'
workers=4
iterations=25
if [[ ${1:-} == stress ]]; then
    workers=8
    iterations=250
fi
expected=$((workers * iterations))
pids=()
for ((worker=1;worker<=workers;worker++)); do
    # One connection per worker. Each line is an independent autocommit.
    (for ((txn=0;txn<iterations;txn++)); do echo 'update bench set n=n+1 where id=1;'; done |
        gsql -X -h "$lab" -p 15432 -d postgres -v ON_ERROR_STOP=1) >"worker$worker.log" 2>&1 &
    pids+=("$!")
done
for pid in "${pids[@]}"; do wait "$pid"; done
wait_for 15432 "$readback" "$expected"
wait_for 15452 "$readback" "$expected"
sql 15432 'begin; update bench set n=-1 where id=1; select pg_sleep(180);' >pending.log 2>&1 &
pending=$!
wait_for 15432 "select count(*) from pg_stat_activity where pid <> pg_backend_pid() and query like '%pg_sleep(180)%' and state='active'" 1
wait_for 15432 "$readback" "$expected"
ctl stop -D "$lab/a" -m immediate -w
if wait "$pending"; then echo 'expected client disconnect' >&2; exit 1; fi
ctl start -D "$lab/a" -M primary -l "$lab/a.log" -w
wait_for 15432 "$readback" "$expected"
sql 15432 'update bench set n=n+1 where id=1'
wait_for 15452 "$readback" "$((expected+1))"
ctl switchover -D "$lab/b" -w
wait_for 15452 "$role" f
wait_for 15432 "$role" t
sql 15452 'update bench set n=n+1 where id=1'
wait_for 15432 "$readback" "$((expected+2))"
echo PASS
