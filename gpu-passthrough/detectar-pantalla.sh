#!/usr/bin/env bash
set -eu
shopt -s nullglob

case "${1:-}" in
    -h|--help) printf 'Uso: %s\n' "$0"; exit 0 ;;
    '') ;;
    *) printf 'Uso: %s\n' "$0" >&2; exit 2 ;;
esac

found=false
for status in /sys/class/drm/card*-*/status; do
    if ! read -r state < "$status" || [[ $state != connected ]]; then
        continue
    fi

    path=${status%/status}
    name=${path##*/}
    card=${name%%-*}
    connector=${name#*-}
    device=$(readlink -f "/sys/class/drm/$card/device" || true)
    address=${device##*/}
    gpu='GPU sin identificar'
    if [[ -r $device/vendor && -r $device/device ]]; then
        gpu="$(<"$device/vendor"):$(<"$device/device")"
        if command -v lspci >/dev/null; then
            description=$(LC_ALL=C lspci -D -s "$address" -nn 2>/dev/null || true)
            if [[ -n $description ]]; then
                gpu=${description#"$address "}
            fi
        fi
    fi

    case "$connector" in
        eDP-*|LVDS-*|DSI-*) kind=interna ;;
        *)
            kind=externa
            found=true
            ;;
    esac
    printf 'Pantalla %s · %s · %s (%s)\n' "$kind" "$connector" "$gpu" "${address:-sin dirección PCI}"
done

if [[ $found == false ]]; then
    printf '%s\n' 'Linux no detecta ninguna pantalla externa conectada en DRM.'
fi
