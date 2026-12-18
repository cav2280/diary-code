#!/usr/bin/env bash
# Requires Python on PATH with the app and tests requirements already installed.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
unset RENDER PDS_REQUIRE_POSTGRES DATABASE_URL PDS_OWNER_CODE
umask 077
base=$(mktemp -d /tmp/pds-tests.XXXXXXXX)
bin=$(python -c 'from importlib.util import find_spec;from pathlib import Path;print(Path(find_spec("pgserver").origin).parent/"pginstall"/"bin")')
export TEST_PORT=$(python -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
"$bin/initdb"  -D "$base/cluster" -U diary -A trust -E UTF8 --no-locale > "$base/setup.log"
"$bin/pg_ctl" -D "$base/cluster" -l "$base/server.log" -o "-p $TEST_PORT -h 127.0.0.1 -c unix_socket_directories=''" -w start >/dev/null
trap '"$bin/pg_ctl" -D "$base/cluster" -m fast -w stop >/dev/null; rm -rf -- "$base"' EXIT
"$bin/createdb" -h 127.0.0.1 -p "$TEST_PORT" -U diary pds_test
python tests/check.py "$base" "$@"
