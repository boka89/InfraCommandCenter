#!/bin/sh
# FreeRADIUS wrapper for Infra Command Center: waits for the agent's files, runs the server in the foreground,
# and restarts it (after a config check) when NAS clients, the CA chain or the server certificate change.
export ICC_RADIUS_RUN_DIR="${ICC_RADIUS_RUN_DIR:-/icc}"
export ICC_RADIUS_AGENT_URL="${ICC_RADIUS_AGENT_URL:-http://127.0.0.1:8099}"
export ICC_RADIUS_AUTH_PORT="${ICC_RADIUS_AUTH_PORT:-1812}"
export ICC_RADIUS_ACCT_PORT="${ICC_RADIUS_ACCT_PORT:-1813}"
R=$ICC_RADIUS_RUN_DIR
D=${ICC_RADIUS_RADDB:-$(dirname "$0")}
BIN=$(command -v freeradius || command -v radiusd)
FILES="$R/clients.conf $R/ca.pem $R/server.pem $R/server.key"
[ -n "$BIN" ] || { echo "no freeradius/radiusd binary in this image"; exit 1; }

until [ -s "$R/clients.conf" ] && [ -s "$R/ca.pem" ] && [ -s "$R/server.pem" ] && [ -s "$R/server.key" ]; do
	echo "waiting for the ICC RADIUS agent to write $R"
	sleep 2
done

# Kubernetes mounts the ConfigMap volume dir 0777, and radiusd refuses a globally writable raddb: run from a private copy
PRIV=${ICC_RADIUS_PRIV_RADDB:-/tmp/raddb}
private() {
	rm -rf "$1"; mkdir -p "$1" && cp -L "$D"/* "$1"/ 2>/dev/null
	echo "$1"
}
sum() { cat $FILES 2>/dev/null | md5sum; }
# Requests from an unknown NAS or with a wrong shared secret are dropped before any policy runs: tell the agent, so ICC
# can show them. Everything still goes to the container log. Without bash the log is just passed on.
tell_agent() {
	a=${ICC_RADIUS_AGENT_URL#http://}
	exec bash -c '
	h=${1%%:*} p=${1##*:}
	while IFS= read -r l; do
		printf "%s\n" "$l"
		case $l in *"unknown client "*|*"with invalid "*uthenticator*) ;; *) continue ;; esac
		l=${l//[^a-zA-Z0-9 .:()!-]/ }; b="{\"line\":\"$l\"}"
		(exec 3<>"/dev/tcp/$h/$p" && printf "POST /log HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: %s\r\n\r\n%s" "${#b}" "$b" >&3 && read -r -t 2 _ <&3) 2>/dev/null
	done' tell_agent "$a"
}
LOGPIPE=""
if command -v bash >/dev/null 2>&1; then
	LOGPIPE=${ICC_RADIUS_PRIV_RADDB:-/tmp/raddb}.log
	rm -f "$LOGPIPE"
	if mkfifo "$LOGPIPE" 2>/dev/null; then
		tell_agent <"$LOGPIPE" &
		exec 4>"$LOGPIPE"   # keeps the reader alive while radiusd restarts
	else
		LOGPIPE=""
	fi
fi
pid=""
start() {
	cur=$(sum)
	"$BIN" -d "$(private "$PRIV")" -f -l stdout $ICC_RADIUS_ARGS >"${LOGPIPE:-/dev/stdout}" 2>&1 &
	pid=$!
}
stop() {
	[ -n "$pid" ] && kill "$pid" 2>/dev/null && wait "$pid" 2>/dev/null
}
trap 'stop; exit 0' TERM INT

start
while :; do
	sleep 5
	if ! kill -0 "$pid" 2>/dev/null; then
		echo "radiusd exited; restarting in 2 s"
		sleep 2
		start
		continue
	fi
	new=$(sum)
	if [ "$new" != "$cur" ]; then
		# also from a private copy: on the 0777 mount the check itself is refused and no change would ever be applied
		if err=$("$BIN" -d "$(private "$PRIV.check")" -C 2>&1); then
			echo "NAS clients, CA chain or server certificate changed; restarting radiusd"
			stop
			start
		else
			echo "new files fail the config check (radiusd -C); keeping the running server"
			echo "$err" | grep -v '^$' | tail -n 5
			cur=$new
		fi
	fi
done
