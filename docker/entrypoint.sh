#!/bin/sh
# Maps an arbitrary runtime UID/GID (configured at deployment time via Docker `user:` / `--user`)
# into synthetic passwd/group files in /tmp via libnss_wrapper so Python user/home lookups (`getpass`,
# `pwd.getpwuid`, `libpq`) succeed without ever running as root inside the container. When running as
# the default build-time `bearpond` system user (or any UID/GID already present in /etc/passwd and
# /etc/group), this is a zero-overhead pass-through.
set -eu

uid="$(id -u)"
gid="$(id -g)"

needs_passwd=0
needs_group=0

if ! getent passwd "$uid" >/dev/null 2>&1; then
    needs_passwd=1
fi
if ! getent group "$gid" >/dev/null 2>&1; then
    needs_group=1
fi

if [ "$needs_passwd" -eq 1 ] || [ "$needs_group" -eq 1 ]; then
    passwd_file="/tmp/nss_passwd.$$"
    group_file="/tmp/nss_group.$$"

    if [ "$needs_passwd" -eq 1 ]; then
        grep -v '^bearpond:' /etc/passwd > "$passwd_file"
        printf 'bearpond:x:%s:%s:BearPond:/tmp:/usr/sbin/nologin\n' "$uid" "$gid" >> "$passwd_file"
    else
        cp /etc/passwd "$passwd_file"
    fi

    if [ "$needs_group" -eq 1 ]; then
        grep -v '^bearpond:' /etc/group > "$group_file"
        printf 'bearpond:x:%s:\n' "$gid" >> "$group_file"
    else
        cp /etc/group "$group_file"
    fi

    chmod 0644 "$passwd_file" "$group_file"
    export LD_PRELOAD=/usr/local/lib/libnss_wrapper.so
    export NSS_WRAPPER_PASSWD="$passwd_file"
    export NSS_WRAPPER_GROUP="$group_file"
fi

exec "$@"
