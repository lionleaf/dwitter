#!/usr/bin/env bash
#
# Deploy dwitter on the server, with a database backup and a way back.
#
#   ./deploy.sh deploy                 Deploy the latest origin/master
#   ./deploy.sh rollback               Undo the last deploy (code and dependencies)
#   ./deploy.sh rollback --restore-db  ...and also restore the database backup
#   ./deploy.sh backup                 Only take a database backup
#   ./deploy.sh status                 Show what is deployed and what can be undone
#
# Settings live in deploy.conf, see deploy.conf.example.
#
# How it works: every deploy gets its own virtualenv (reused while
# requirements.txt is unchanged) and .deploy/venv is a symlink to the one in
# use, so going back is a matter of checking out the old commit, pointing the
# symlink back and restarting. Nothing is switched before the new virtualenv
# is built and the database is backed up, and a deploy that fails its health
# check is undone automatically.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="$ROOT/.deploy"

# Defaults, override in deploy.conf
BRANCH="master"
PYTHON="python3"
LEGACY_VENV="$ROOT/venv"
EXTRA_PACKAGES="gunicorn"
RESTART_CMD=""
HEALTH_URL=""
HEALTH_RETRIES=15
COLLECTSTATIC=0
KEEP_BACKUPS=10
# Tracked files that are allowed to have local changes on the server
LOCAL_CHANGES_OK="newrelic.ini"

ASSUME_YES=0

say() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
short() { git -C "$ROOT" rev-parse --short "$1"; }

load_config() {
    [ -f "$ROOT/deploy.conf" ] || die "deploy.conf not found. Copy deploy.conf.example and fill it in."
    # shellcheck disable=SC1091
    . "$ROOT/deploy.conf" || die "Could not read deploy.conf"
    [ -n "$RESTART_CMD" ] || die "RESTART_CMD is not set in deploy.conf"
    mkdir -p "$STATE/venvs" "$STATE/releases" || die "Could not create $STATE"
    chmod 700 "$STATE"
    # Kept for commits that don't have this script, see switch_to
    cp "$ROOT/deploy.sh" "$STATE/deploy.sh.copy" || die "Could not copy deploy.sh"
}

lock() {
    mkdir "$STATE/lock" 2>/dev/null || die "Another deploy is running (or crashed). If not, remove $STATE/lock"
    trap 'rmdir "$STATE/lock" 2>/dev/null' EXIT
}

confirm() {
    [ "$ASSUME_YES" = 1 ] && return 0
    printf '\n%s [y/N] ' "$1"
    read -r answer
    [ "$answer" = "y" ] || [ "$answer" = "Y" ] || die "Aborted"
}

sha256() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum | cut -c1-12; else shasum -a 256 | cut -c1-12; fi
}

require_clean_tree() {
    local dirty file
    dirty="$(git -C "$ROOT" status --porcelain --untracked-files=no | cut -c4-)"
    for file in $LOCAL_CHANGES_OK; do
        dirty="$(printf '%s\n' "$dirty" | grep -vxF "$file")"
    done
    [ -z "$dirty" ] && return 0
    printf '\nTracked files with local changes:\n%s\n' "$dirty" | sed 's/^/    /' >&2
    die "Commit these changes upstream or discard them first (see LOCAL_CHANGES_OK in deploy.conf.example)."
}

# --- release bookkeeping ----------------------------------------------------
# A release is a directory in .deploy/releases with an `info` file and the
# database backup that was taken right before it went live.

current_release() { cat "$STATE/current" 2>/dev/null; }

release_get() {  # release_get <release> <key>
    sed -n "s/^$2=//p" "$STATE/releases/$1/info" 2>/dev/null | head -1
}

release_set_status() {  # release_set_status <release> <status>
    local file="$STATE/releases/$1/info"
    sed "s/^status=.*/status=$2/" "$file" > "$file.tmp" && mv "$file.tmp" "$file"
}

current_venv() {
    if [ -L "$STATE/venv" ]; then (cd "$STATE/venv" && pwd -P); else echo "$LEGACY_VENV"; fi
}

manage() {  # manage <venv> <args...>
    local venv="$1"; shift
    (cd "$ROOT" && "$venv/bin/python" manage.py "$@")
}

# --- database ---------------------------------------------------------------
# Backups are made with the database's own tools, so that restoring one gives
# back exactly the database as it was, schema included.

load_db_settings() {  # sets DB_ENGINE, DB_NAME, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT
    local out
    out="$(cd "$ROOT" && "$(current_venv)/bin/python" - <<'EOF'
import os
import shlex
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'dwitter.settings')
from django.conf import settings
db = settings.DATABASES['default']
engine = db['ENGINE'].rsplit('.', 1)[-1]
engine = {'postgresql_psycopg2': 'postgresql'}.get(engine, engine)
name = str(db['NAME'])
if engine == 'sqlite3':
    name = os.path.abspath(name)
print('DB_ENGINE=%s' % shlex.quote(engine))
print('DB_NAME=%s' % shlex.quote(name))
for key in ('USER', 'PASSWORD', 'HOST', 'PORT'):
    print('DB_%s=%s' % (key, shlex.quote(str(db.get(key) or ''))))
EOF
    )" || die "Could not read the database settings from Django"
    eval "$out"
    case "$DB_ENGINE" in
        sqlite3|postgresql) ;;
        *) die "Don't know how to back up a '$DB_ENGINE' database" ;;
    esac
}

pg() {  # pg <command> <args...>: run a PostgreSQL tool with Django's credentials
    PGDATABASE="$DB_NAME" \
    PGUSER="${DB_USER:-${PGUSER:-$(id -un)}}" \
    PGPASSWORD="${DB_PASSWORD:-${PGPASSWORD:-}}" \
    PGHOST="${DB_HOST:-${PGHOST:-}}" \
    PGPORT="${DB_PORT:-${PGPORT:-}}" \
    "$@"
}

backup_db() {  # backup_db <file>
    local file="$1"
    load_db_settings
    rm -f "$file"
    if [ "$DB_ENGINE" = postgresql ]; then
        pg pg_dump --format=custom --no-owner --file "$file" || die "pg_dump failed, nothing was changed"
        pg pg_restore --list "$file" > /dev/null || die "The backup is not readable, nothing was changed"
    else
        "$(current_venv)/bin/python" - "$DB_NAME" "$file" <<'EOF' || die "sqlite backup failed, nothing was changed"
import shutil
import sqlite3
import sys
source, target = sys.argv[1:]
connection = sqlite3.connect(source)
if hasattr(connection, 'backup'):
    copy = sqlite3.connect(target)
    connection.backup(copy)
    copy.close()
else:
    shutil.copyfile(source, target)
EOF
    fi
    [ -s "$file" ] || die "Database backup is missing or empty: $file"
    chmod 600 "$file"
    info "Database ($DB_ENGINE) backed up to $file ($(du -h "$file" | cut -f1 | tr -d ' '))"
}

restore_db() {  # restore_db <file>
    local file="$1"
    load_db_settings
    if [ "$DB_ENGINE" = postgresql ]; then
        # One transaction: either everything is restored or nothing is touched
        pg pg_restore --clean --if-exists --no-owner --single-transaction --dbname "$DB_NAME" "$file" \
            || return 1
    else
        cp "$file" "$DB_NAME.restoring" && mv "$DB_NAME.restoring" "$DB_NAME" || return 1
        rm -f "$DB_NAME-wal" "$DB_NAME-shm"
    fi
}

# --- steps ------------------------------------------------------------------

build_venv() {  # build_venv <commit>: sets VENV to a ready virtualenv
    local commit="$1" key
    key="$( { git -C "$ROOT" show "$commit:requirements.txt"; "$PYTHON" --version; echo "$EXTRA_PACKAGES"; } 2>&1 | sha256)"
    VENV="$STATE/venvs/$key"
    if [ -f "$VENV/.complete" ]; then
        info "Reusing virtualenv $key (requirements unchanged)"
        return 0
    fi
    info "Building virtualenv $key with $("$PYTHON" --version 2>&1)"
    rm -rf "$VENV"
    "$PYTHON" -m venv "$VENV" || return 1
    "$VENV/bin/pip" install --quiet --upgrade pip || return 1
    git -C "$ROOT" show "$commit:requirements.txt" > "$VENV/requirements.txt" || return 1
    # shellcheck disable=SC2086
    "$VENV/bin/pip" install --quiet -r "$VENV/requirements.txt" $EXTRA_PACKAGES || return 1
    touch "$VENV/.complete"
}

switch_to() {  # switch_to <commit> <venv>: check out the code and point the symlink
    local commit="$1" venv="$2"
    # deploy.sh has to survive going back to a commit from before it existed,
    # and must not block the checkout of a commit that has it
    git -C "$ROOT" ls-files --error-unmatch deploy.sh >/dev/null 2>&1 || rm -f "$ROOT/deploy.sh"
    # Stay on the branch, but at exactly this commit
    git -C "$ROOT" checkout --quiet -B "$BRANCH" "$commit" || return 1
    if [ ! -f "$ROOT/deploy.sh" ]; then
        cp "$STATE/deploy.sh.copy" "$ROOT/deploy.sh" && chmod +x "$ROOT/deploy.sh"
    fi
    ln -sfn "$venv" "$STATE/venv" || return 1
}

restart() {
    info "Restarting: $RESTART_CMD"
    (cd "$ROOT" && eval "$RESTART_CMD")
}

healthy() {
    if [ -z "$HEALTH_URL" ]; then
        info "HEALTH_URL is not set, skipping the health check"
        return 0
    fi
    local i
    for i in $(seq 1 "$HEALTH_RETRIES"); do
        if curl --fail --silent --max-time 10 --output /dev/null "$HEALTH_URL"; then
            info "Health check passed: $HEALTH_URL"
            return 0
        fi
        sleep 2
    done
    return 1
}

prune_backups() {
    local old
    # shellcheck disable=SC2012
    ls -1 "$STATE/releases" | sort -r | tail -n +"$((KEEP_BACKUPS + 1))" | while read -r old; do
        rm -f "$STATE/releases/$old"/db*.backup
    done
}

# --- commands ---------------------------------------------------------------

cmd_deploy() {
    lock

    say "Checking the current state"
    require_clean_tree
    git -C "$ROOT" fetch --quiet origin || die "git fetch failed"
    local from_commit to_commit from_venv
    from_commit="$(git -C "$ROOT" rev-parse HEAD)"
    to_commit="$(git -C "$ROOT" rev-parse "origin/$BRANCH")" || die "No such branch: origin/$BRANCH"
    from_venv="$(current_venv)"
    [ -x "$from_venv/bin/python" ] || die "No virtualenv at $from_venv. Set LEGACY_VENV in deploy.conf."
    if [ "$from_commit" = "$to_commit" ]; then
        info "Already at $(short HEAD), nothing to deploy"
        return 0
    fi
    info "Deploying $(short "$from_commit") -> $(short "$to_commit")"
    git -C "$ROOT" --no-pager log --oneline "$from_commit..$to_commit" | sed 's/^/      /' | head -20
    confirm "Deploy these commits?"

    # Everything up to the switch leaves the running site untouched
    say "Preparing dependencies"
    build_venv "$to_commit" || die "Could not build the virtualenv, nothing was changed"
    local to_venv="$VENV"

    say "Backing up the database"
    local release dir
    release="$(date +%Y%m%d-%H%M%S)-$(short "$to_commit")"
    dir="$STATE/releases/$release"
    mkdir -p "$dir" || die "Could not create $dir"
    backup_db "$dir/db.backup"
    cp "$ROOT/dwitter/settings/local.py" "$dir/local.py"
    cat > "$dir/info" <<EOF
commit=$to_commit
venv=$to_venv
prev_commit=$from_commit
prev_venv=$from_venv
prev_release=$(current_release)
status=deploying
EOF

    say "Switching to the new code"
    local failed=""
    switch_to "$to_commit" "$to_venv" || failed="could not check out the new code"
    if [ -z "$failed" ]; then
        manage "$to_venv" check || failed="manage.py check failed"
    fi
    if [ -z "$failed" ]; then
        info "Running migrations"
        manage "$to_venv" migrate --noinput || failed="migrations failed"
    fi
    if [ -z "$failed" ] && [ "$COLLECTSTATIC" = 1 ]; then
        manage "$to_venv" collectstatic --noinput > /dev/null || failed="collectstatic failed"
    fi
    if [ -z "$failed" ]; then
        restart || failed="restart command failed"
    fi
    if [ -z "$failed" ]; then
        healthy || failed="health check failed: $HEALTH_URL"
    fi

    if [ -n "$failed" ]; then
        say "DEPLOY FAILED: $failed"
        info "Going back to $(short "$from_commit")"
        release_set_status "$release" failed
        switch_to "$from_commit" "$from_venv" || info "WARNING: could not check out $(short "$from_commit")!"
        restart
        if healthy; then
            info "The previous version is running again."
        else
            info "WARNING: the previous version does not pass the health check either!"
        fi
        info "The database was not restored. A backup from before this deploy is in"
        info "  $dir/db.backup"
        exit 1
    fi

    [ -n "$(current_release)" ] && release_set_status "$(current_release)" replaced
    release_set_status "$release" live
    echo "$release" > "$STATE/current"
    prune_backups
    say "Deployed $(short "$to_commit") as release $release"
    info "Undo with: ./deploy.sh rollback"
}

cmd_rollback() {
    local restore_db="$1" release
    lock
    release="$(current_release)"
    [ -n "$release" ] || die "Nothing to roll back: there is no live deploy made with this script"
    local dir="$STATE/releases/$release"
    local to_commit to_venv prev_release
    to_commit="$(release_get "$release" prev_commit)"
    to_venv="$(release_get "$release" prev_venv)"
    prev_release="$(release_get "$release" prev_release)"
    [ -n "$to_commit" ] || die "Release $release has no record of what came before it"
    [ -x "$to_venv/bin/python" ] || die "The previous virtualenv is gone: $to_venv"

    say "Rolling back release $release"
    info "Code:     $(short HEAD) -> $(short "$to_commit")"
    info "Venv:     $to_venv"
    if [ "$restore_db" = 1 ]; then
        [ -s "$dir/db.backup" ] || die "No database backup for this release: $dir/db.backup"
        info "Database: RESTORE the backup taken before this release."
        info "          Everything written since then is lost (a new backup is taken first)."
    else
        info "Database: left as it is (add --restore-db to restore the backup)"
    fi
    confirm "Roll back?"
    require_clean_tree

    if [ "$restore_db" = 1 ]; then
        say "Backing up the database as it is now"
        backup_db "$dir/db.before-rollback.backup"
    fi

    say "Switching back"
    switch_to "$to_commit" "$to_venv" || die "Could not check out $(short "$to_commit"). The site is still running the new version."
    if [ "$restore_db" = 1 ]; then
        info "Restoring the database"
        if ! restore_db "$dir/db.backup"; then
            info "WARNING: the database restore FAILED. The old code is checked out, the database"
            info "is as it was a moment ago ($dir/db.before-rollback.backup)."
        fi
    fi
    restart
    release_set_status "$release" rolled-back
    if [ -n "$prev_release" ]; then echo "$prev_release" > "$STATE/current"; else rm -f "$STATE/current"; fi

    healthy || die "Rolled back to $(short "$to_commit"), but the health check fails: $HEALTH_URL"
    say "Rolled back to $(short "$to_commit")"
}

cmd_backup() {
    lock
    say "Backing up the database"
    mkdir -p "$STATE/manual-backups"
    backup_db "$STATE/manual-backups/$(date +%Y%m%d-%H%M%S)-$(short HEAD).backup"
}

cmd_status() {
    local release current
    current="$(current_release)"
    say "Now running"
    info "Commit:  $(git -C "$ROOT" --no-pager log -1 --format='%h %s')"
    info "Venv:    $(current_venv)"
    info "Release: ${current:-none (nothing live was deployed with this script)}"
    if [ -n "$current" ]; then
        info "Rollback would go to commit $(short "$(release_get "$current" prev_commit)")"
    fi
    say "Releases (newest first)"
    # shellcheck disable=SC2012
    ls -1 "$STATE/releases" 2>/dev/null | sort -r | while read -r release; do
        local backup="no backup"
        [ -s "$STATE/releases/$release/db.backup" ] \
            && backup="backup $(du -h "$STATE/releases/$release/db.backup" | cut -f1 | tr -d ' ')"
        printf '    %-28s %-12s %s\n' "$release" "$(release_get "$release" status)" "$backup"
    done
}

usage() {
    sed -n '3,10p' "$ROOT/deploy.sh" | sed 's/^# \{0,1\}//'
    echo "Add --yes to skip the confirmation prompts."
}

main() {
    local command="${1:-}" restore_db=0
    [ $# -gt 0 ] && shift
    while [ $# -gt 0 ]; do
        case "$1" in
            --yes|-y) ASSUME_YES=1 ;;
            --restore-db) restore_db=1 ;;
            *) usage; die "Unknown option: $1" ;;
        esac
        shift
    done
    case "$command" in
        deploy) load_config; cmd_deploy ;;
        rollback) load_config; cmd_rollback "$restore_db" ;;
        backup) load_config; cmd_backup ;;
        status) load_config; cmd_status ;;
        ""|help|-h|--help) usage ;;
        *) usage; die "Unknown command: $command" ;;
    esac
}

# Keep this on one line: bash reads scripts as it goes, and a deploy replaces
# this very file. With everything parsed up front and an explicit exit, the
# new version is never read halfway through a run.
main "$@"; exit $?
