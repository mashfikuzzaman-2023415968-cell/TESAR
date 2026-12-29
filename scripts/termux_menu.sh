#!/bin/sh
# Menu and home-screen button for a worker on a phone (Termux). Same worker, same security as
# typing the commands of docs/DEPLOYMENT_TERMUX.md by hand; use whichever you prefer.
#   sh scripts/termux_menu.sh            open the menu
#   sh scripts/termux_menu.sh connect    connect at once if this phone was added (the button)
#   sh scripts/termux_menu.sh install    create the button for the Termux:Widget app
umask 077 # the join code is a password: only this app may read it
here=$(cd "$(dirname "$0")/.." && pwd) && cd "$here" || exit 1
state="$HOME/.mdc-worker"
saved="$state/phone.join"
address="$state/laptop"
mkdir -p "$state"

have() { command -v "$1" >/dev/null 2>&1; }

pause() {
    printf '\nPress Enter for the menu. '
    read -r _
}

# The code added in this menu, else a single *.join file put here by hand.
join_file() {
    if [ -f "$saved" ]; then
        echo "$saved"
        return
    fi
    set -- "$here"/*.join
    if [ $# -eq 1 ] && [ -f "$1" ]; then echo "$1"; fi
}

device_name() {
    python -c 'import sys
from pathlib import Path
from mdc.common.credentials import read_join_file
print(read_join_file(Path(sys.argv[1])).name)' "$1" 2>/dev/null
}

add_phone() {
    echo "On the laptop:   python -m mdc.cli enroll --name NAME --qr"
    echo "On this phone:   scan the QR code with a scanner app and copy the text."
    printf '\nPress Enter when it is copied. '
    read -r _
    if ! have termux-clipboard-get; then
        echo "Cannot read the clipboard: install Termux:API (app and package)."
        return 1
    fi
    termux-clipboard-get >"$saved.new"
    name=$(device_name "$saved.new")
    if [ -z "$name" ]; then
        rm -f "$saved.new"
        echo "That is not a join code. Copy the whole text of the QR code and try again."
        return 1
    fi
    mv -f "$saved.new" "$saved"
    termux-clipboard-set "" # do not leave the password in the clipboard
    echo "Added: this phone is now \"$name\"."
}

set_address() {
    echo "Only needed if the laptop is not found by itself. Example: 192.168.0.10"
    printf 'Address (empty = find it automatically): '
    read -r typed
    if [ -z "$typed" ]; then
        rm -f "$address"
        return
    fi
    case $typed in *:*) ;; *) typed="$typed:50010" ;; esac
    if python -c 'import sys
from mdc.worker.__main__ import parse_hostport
parse_hostport(sys.argv[1])' "$typed" 2>/dev/null; then
        echo "$typed" >"$address"
    else
        echo "That is not an address. Nothing changed."
        return 1
    fi
}

# run_worker [extra options]: the command of the guide, with the saved code and address.
run_worker() {
    file=$(join_file)
    if [ -z "$file" ]; then
        echo "Add this phone first (2)."
        return 1
    fi
    if [ -f "$address" ]; then set -- "$@" --coordinator "$(cat "$address")"; fi
    python -m mdc.worker --join-file "$file" --device-class phone --battery auto "$@"
}

connect() {
    # Two workers with one join code would keep replacing each other: the newest tap wins.
    file=$(join_file)
    if [ -n "$file" ] && have pkill && pkill -f "mdc.worker --join-file $file"; then
        echo "Stopping the worker that was already running."
        sleep 2 # until its window has released the wake lock
    fi
    echo "Connecting. To stop: CTRL, then C."
    if have termux-wake-lock; then termux-wake-lock; fi
    trap : INT # CTRL+C stops the worker, not this menu
    run_worker
    trap - INT
    if have termux-wake-unlock; then termux-wake-unlock; fi
    echo "The worker has stopped."
}

install_button() {
    mkdir -p "$HOME/.shortcuts"
    printf '#!%s/bin/sh\nexec sh "%s/scripts/termux_menu.sh" connect\n' "${PREFIX:-/usr}" "$here" \
        >"$HOME/.shortcuts/TESAR"
    chmod 700 "$HOME/.shortcuts" "$HOME/.shortcuts/TESAR"
    echo "Button created. Install the Termux:Widget app from F-Droid, then long-press the home"
    echo "screen, choose Widgets, Termux:Widget, and tap TESAR."
}

menu() {
    while :; do
        file=$(join_file)
        name=""
        if [ -n "$file" ]; then name=$(device_name "$file"); fi
        laptop="found automatically"
        if [ -f "$address" ]; then laptop=$(cat "$address"); fi
        clear 2>/dev/null
        cat <<EOF
  ==============================
    TESAR-Live worker
  ==============================
    Phone:   ${name:-not added yet}
    Laptop:  $laptop

    1  Connect
    2  Add this phone (QR code)
    3  Set the laptop's address
    4  Check the connection
    5  Exit

EOF
        printf '  Choose 1 to 5: '
        read -r choice || return 0
        echo
        case $choice in
        1) connect ;;
        2) add_phone ;;
        3) set_address ;;
        4) run_worker --diag ;;
        5) return 0 ;;
        *) continue ;;
        esac
        pause
    done
}

case ${1:-} in
install) install_button ;;
connect)
    if [ -n "$(join_file)" ]; then
        connect
        pause
    fi
    menu
    ;;
"") menu ;;
*)
    echo "usage: sh scripts/termux_menu.sh [connect|install]" >&2
    exit 2
    ;;
esac
