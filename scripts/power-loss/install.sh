#!/usr/bin/env bash
# install.sh - put the power-loss drill on this machine, for the user who runs
# it. It prints what it will do before it does it, and running it again changes
# nothing that is already so.
#
#   install.sh           print the plan, then carry it out
#   install.sh --plan    print the plan and stop
#   install.sh --remove  stop the timer and take the two units away. The
#                        records, the downloads and the logs stay
#   install.sh --auto-update     install, and turn PL_AUTO_UPDATE on: the drill
#                        brings this checkout forward by itself (update.py)
#   install.sh --no-auto-update  turn it off, and nothing else
#
# update.py uses the same code for the files guest.lock pins:
#   install.sh --fetch LOCK  get what LOCK pins and is not here, beside its place
#   install.sh --settle      put what this checkout's guest.lock pins in place
#   install.sh --discard     drop what was fetched and not put in place
#
# It does not run as root and does not ask for it. What needs root is one
# package command, which it prints when a program is missing, for the owner to
# run. Everything it downloads is pinned by sha256 in guest.lock.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
STATE="${PL_STATE:-$HOME/.local/state/fleet-power-loss}"
BENCH_STATE="${ASB_STATE:-$HOME/.local/state/agent-security-benchmark}"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
NEEDS="qemu-system-x86_64 qemu-img slirp4netns nft unshare setpriv ip git python3 curl tar sha256sum systemctl"
# Where some distributions keep nft, and a user's own PATH does not look.
PATH="$PATH:/usr/sbin:/sbin"
mode="${1:-install}"
auto="" lockfile="$HERE/guest.lock"
case "$mode" in
  install | --plan | --remove | --settle | --discard) ;;
  --fetch) lockfile="${2:?usage: install.sh --fetch LOCK}" ;;
  --auto-update) mode=install auto=on ;;
  --no-auto-update) auto=off ;;
  *) echo "usage: install.sh [--plan | --remove | --auto-update | --no-auto-update]" >&2; exit 2 ;;
esac
# The user's own settings, where the service and pl.py read them
CONF="$HOME/.config/fleet-power-loss/conf"
# set_auto VALUE: one PL_AUTO_UPDATE line in it, or none. Every other line stays
set_auto() {
  mkdir -p "$(dirname "$CONF")"
  (
    umask 077
    # awk ends every line it prints, the last one too: a line added after a file
    # edited by hand with no last newline would be joined to it
    { [ ! -f "$CONF" ] || awk '!/^[[:space:]]*PL_AUTO_UPDATE=/' "$CONF"; [ -z "$1" ] || echo "PL_AUTO_UPDATE=$1"; } >"$CONF.new"
  )
  mv "$CONF.new" "$CONF"
}

[ "$(id -u)" != 0 ] || { echo "not as root: the timer and the guest are the user's own" >&2; exit 1; }
[[ "$ROOT" =~ ^[A-Za-z0-9/._-]+$ ]] || { echo "the checkout's path has a character a unit file would read as its own: $ROOT" >&2; exit 1; }

if [ "$auto" = off ]; then
  echo "taking PL_AUTO_UPDATE out of $CONF; every other line stays"
  set_auto ""
  echo "off: this machine runs the commit that is checked out, and nothing moves it"
  exit 0
fi

if [ "$mode" = --remove ]; then
  systemctl --user disable --now fleet-power-loss.timer 2>/dev/null || true
  systemctl --user stop fleet-power-loss.service 2>/dev/null || true
  rm -f "$UNITS/fleet-power-loss.timer" "$UNITS/fleet-power-loss.service"
  systemctl --user daemon-reload
  echo "the timer and the service are gone; $STATE stays"
  exit 0
fi

# The one line that needs root, for the package manager that is here.
root_line() {
  if command -v pacman >/dev/null; then echo "sudo pacman -S --needed qemu-base slirp4netns nftables git python curl"
  elif command -v apt-get >/dev/null; then echo "sudo apt-get install -y --no-install-recommends qemu-system-x86 qemu-utils slirp4netns nftables git python3 curl"
  elif command -v dnf >/dev/null; then echo "sudo dnf install -y qemu-system-x86-core qemu-img slirp4netns nftables git python3 curl"
  else echo "install these with this machine's package manager: $NEEDS"
  fi
}
missing=""
for c in $NEEDS; do command -v "$c" >/dev/null || missing="$missing $c"; done

# where one pinned file is kept
place() {
  case "$1" in
    image) echo "$STATE/image/guest.img" ;;
    deb) echo "$STATE/tools/debs/$2.deb" ;;
    wall | bin) echo "$STATE/tools/$2" ;;
    cache) echo "$STATE/tools/$2.tar.gz" ;;
    *) echo "guest.lock: an unknown kind $1" >&2; return 1 ;;
  esac
}
is_pinned() { [ -f "$1" ] && [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ]; }
pins() { grep -v '^#' "$lockfile"; }

# Get what is pinned and not here, each beside its place as NAME.next, so that
# what is in use stays whole until all of it is here.
fetch_pins() {
  local kind name url want to got
  mkdir -p "$STATE/image" "$STATE/tools/debs"
  while IFS=$'\t' read -r kind name url want; do
    to="$(place "$kind" "$name")"
    is_pinned "$to" "$want" && continue
    is_pinned "$to.next" "$want" && continue
    rm -f "$to.next" "$to.part"
    # The benchmark's runner keeps the same guest image: no reason to fetch it twice.
    if [ "$kind" = image ] && is_pinned "$BENCH_STATE/linux/image/$name.img" "$want"; then
      cp "$BENCH_STATE/linux/image/$name.img" "$to.part"
    else
      curl -fL --retry 3 -sS -o "$to.part" "$url"
    fi
    got="$(sha256sum "$to.part" | cut -d' ' -f1)"
    if [ "$got" != "$want" ]; then
      rm -f "$to.part"
      echo "$name is $got and guest.lock pins $want: not kept, nothing installed" >&2
      exit 1
    fi
    mv "$to.part" "$to.next"
  done < <(pins)
}

# Put every pinned file in its place and build what a guest reads. It ends by
# removing the mark update.py leaves before it moves the checkout, so a machine
# switched off in between is put right at the next start.
settle_pins() {
  local kind name url want to
  fetch_pins
  while IFS=$'\t' read -r kind name url want; do
    to="$(place "$kind" "$name")"
    if is_pinned "$to" "$want"; then rm -f "$to.next"; else mv "$to.next" "$to"; fi
  done < <(pins)
  tar -xzf "$STATE/tools/registry.tar.gz" -C "$STATE/tools" registry
  chmod 700 "$STATE/tools/registry" "$STATE/tools/jq"
  tar -cf "$STATE/tools/tools.tar.part" -C "$STATE/tools" debs jq
  mv "$STATE/tools/tools.tar.part" "$STATE/tools/tools.tar"
  rm -f "$STATE/update.pending" "$STATE/update.lock"
}

case "$mode" in
  --fetch) umask 077; fetch_pins; exit 0 ;;
  --settle) umask 077; settle_pins; exit 0 ;;
  --discard)
    rm -f "$STATE"/image/*.next "$STATE"/image/*.part "$STATE"/tools/*.next "$STATE"/tools/*.part \
      "$STATE"/tools/debs/*.next "$STATE"/tools/debs/*.part "$STATE/update.lock"
    exit 0 ;;
esac

unit() { sed -e "s#@ROOT@#$ROOT#g" "$HERE/$1"; }
same_unit() { [ -f "$UNITS/$1" ] && unit "$1" | cmp -s - "$UNITS/$1"; }

# What one round of the queue costs, before anything is downloaded. Added up on
# 2026-12-29 from the registries' manifests of the 43 templates that have a
# restore drill: 25.4 GB of images through the cache, and the guest's own files.
ROUND_GB=27
DISK_GB=80
on="$STATE"
while [ ! -d "$on" ]; do on="$(dirname "$on")"; done
free="$(df -Pk "$on" | awk 'NR == 2 { printf "%d", $4 * 1024 / 1000000000 }')"
echo "one round of the queue downloads about $ROUND_GB GB and needs about $DISK_GB GB of free disk; free here now: $free GB"
[ "$free" -ge "$DISK_GB" ] || echo "  that is less than a round needs: a unit starts only with 50 GiB free"

echo "what this does, as $(id -un), without root:"
if [ -n "$missing" ]; then echo "  0. nothing yet: missing here:$missing"; else echo "  0. every program it needs is here"; fi
while IFS=$'\t' read -r kind name url want; do
  if is_pinned "$(place "$kind" "$name")" "$want"; then echo "  1. $name is here and is the pinned one"
  else echo "  1. get $url and keep it only if its sha256 is $want"; fi
done < <(pins)
if same_unit fleet-power-loss.service && same_unit fleet-power-loss.timer; then echo "  2. the two user units are here and are this checkout's"
else echo "  2. write fleet-power-loss.service and fleet-power-loss.timer to $UNITS"; fi
echo "  3. enable the user timer: it looks every ten minutes and drills one template after another"
echo "     while the machine is on mains power, no other guest runs and the benchmark's queue is empty,"
echo "     and is out of the way when the benchmark asks at :05: a unit still running at :02 is stopped"
echo "  records and logs go to $STATE and nothing is sent anywhere"
if [ "$auto" = on ]; then
  cat <<EOF
  4. write PL_AUTO_UPDATE=1 to $CONF, every other line kept. From then on, without you:
       code   from the branch main of https://github.com/heyvaldemar/fleet-ops, into $ROOT
       when   between units, at most once an hour, only as a fast-forward, only to a commit whose checks are green
       files  what that commit's scripts/power-loss/guest.lock pins and is not here, each kept only by its sha256
       it runs on this machine as $(id -un), and nobody here has read it first
       not    no package is installed and no unit file written: such a change waits for install.sh by hand
     to turn it off: $HERE/install.sh --no-auto-update
EOF
fi

if [ -n "$missing" ]; then
  echo "the one command that needs root, to run by hand before this:"
  echo "  $(root_line)"
  [ "$mode" = --plan ] && exit 0
  exit 1
fi
if ! { [ -r /dev/kvm ] && [ -w /dev/kvm ]; }; then
  echo "note: this user cannot use /dev/kvm yet, and no unit starts until it can"
fi
if ! unshare --user --map-root-user --net true 2>/dev/null; then
  echo "note: this user cannot make a network namespace yet, and no unit starts without the wall that stands in one"
fi
if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || true)" = no ]; then
  echo "note: the timer stops when this user logs out; to keep it: sudo loginctl enable-linger $(id -un)"
fi
[ "$mode" = install ] || exit 0

umask 077
mkdir -p "$STATE/records" "$UNITS"
settle_pins
# Before PL_NO_UNITS ends the run, so that a run without the units sets it too
if [ "$auto" = on ]; then
  set_auto 1
  echo "PL_AUTO_UPDATE is on, in $CONF"
  [ "$(git -C "$ROOT" symbolic-ref --short -q HEAD)" = main ] || echo "note: $ROOT is not on main, and nothing moves it until it is"
fi
[ "${PL_NO_UNITS:-}" = 1 ] && { echo "done, without the units"; exit 0; }

changed=no
for u in fleet-power-loss.service fleet-power-loss.timer; do
  same_unit "$u" && continue
  unit "$u" >"$UNITS/$u"
  changed=yes
done
[ "$changed" = no ] || systemctl --user daemon-reload
systemctl --user enable --now fleet-power-loss.timer
echo "done. What the last start said: $STATE/status.json; the results: python3 -I $HERE/pl.py summary"
