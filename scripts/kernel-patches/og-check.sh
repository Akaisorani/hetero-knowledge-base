#!/usr/bin/env bash
# Run only in a disposable network, PID and IPC namespace with a private HOME.
set -euo pipefail
[[ $EUID != 0 && $(ip -o link show | awk -F': ' '{print $2}') == lo ]] || exit 2
umask 077
ulimit -c 0
here=$(cd "$(dirname "$0")" && pwd)
export HOME=$(mktemp -d "$PWD/og.XXXXXX")
cd "$HOME"
gs_initdb -D "$HOME/og" --nodename=dntrial -E UTF-8 --locale=C -w "Az!9$(openssl rand -hex 12)" >init.log 2>&1
cat >>og/postgresql.conf <<EOF
listen_addresses='127.0.0.1'
unix_socket_directory='$HOME'
port=15642
shared_buffers=32MB
max_connections=40
max_process_memory=2GB
EOF
trap 'gs_ctl stop -m immediate -D "$HOME/og" >ctl 2>&1 || true' EXIT
gs_ctl start -D "$HOME/og" -Z single_node -w -l "$HOME/og.log" >ctl 2>&1 || { tail ctl; exit 1; }
printf "ALTER ROLE \"%s\" PASSWORD 'Az!9%s';\n" "$(id -un)" "$(openssl rand -hex 12)" | gsql -X -h "$HOME" -p 15642 -d postgres -v ON_ERROR_STOP=1 >role.log

python3 "$here/og_check.py" "$here"
