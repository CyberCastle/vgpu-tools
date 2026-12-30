#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

usage() {
    printf 'Uso: sudo %s [install|remove] [--directorio-bls RUTA] [--entrada ID]\n' "$0"
}

action=${1:-install}
case "$action" in
    -h|--help) usage; exit 0 ;;
    install|remove) if (( $# )); then shift; fi ;;
    *) usage >&2; exit 2 ;;
esac

(( EUID == 0 )) || fail 'Este comando requiere sudo para escribir en la partición de arranque.'
entries=
current=
while (( $# )); do
    [[ -n ${2:-} ]] || fail "Falta el valor de $1."
    case "$1" in
        --directorio-bls) entries=$2 ;;
        --entrada)
            [[ $action == install ]] || fail '--entrada requiere install.'
            current=$2
            ;;
        *) fail "Argumento inválido: $1." ;;
    esac
    shift 2
done
if [[ -z $entries ]]; then
    boot=$(bootctl --print-boot-path) || fail 'Indica el directorio con --directorio-bls.'
    entries="$boot/loader/entries"
fi
[[ -d $entries ]] || fail "No se encontró el directorio de entradas BLS: $entries."

exec 9>/run/lock/grub-sin-nvidia.lock
flock -n 9 || fail 'Ya hay otra operación sobre la entrada sin NVIDIA en curso.'

entry_id=00-local-gpu-passthrough-sin-nvidia
destination="$entries/$entry_id.conf"
marker='# Administrado por grub-sin-nvidia.sh'
if [[ -e $destination || -L $destination ]]; then
    [[ -f $destination && ! -L $destination ]] ||
        fail "El destino no es un archivo BLS regular: $destination."
    [[ $(head -n 1 "$destination") == "$marker" ]] ||
        fail "Ya existe una entrada ajena al script en $destination."
fi

if [[ $action == remove ]]; then
    if [[ ! -f $destination ]]; then
        printf 'La entrada %s no existe.\n' "$entry_id"
        exit 0
    fi
    rm -- "$destination"
    printf 'Entrada retirada: %s\n' "$entry_id"
    exit 0
fi

if [[ -z $current ]]; then
    status=$(LC_ALL=C bootctl status --no-pager) || fail 'Indica la entrada BLS habitual con --entrada.'
    current=$(awk '/Current Entry:/ {print $NF; exit}' <<< "$status")
fi
current=${current%.conf}
current=${current%%+*}
[[ $current =~ ^[[:alnum:]_.-]+$ ]] || fail 'Indica el identificador de la entrada BLS habitual con --entrada.'
[[ $current != "$entry_id" ]] || fail 'Arranca primero con la entrada habitual para actualizar la copia.'

source_entry="$entries/$current.conf"
if [[ ! -f $source_entry ]]; then
    candidates=("$entries/$current"+*.conf)
    (( ${#candidates[@]} == 1 )) || fail "No se encontró una única entrada BLS para $current."
    source_entry=${candidates[0]}
fi
if ! awk '$1 == "linux" {linux=1} $1 == "options" {options++} END {exit !(linux && options == 1)}' "$source_entry"; then
    fail 'La entrada activa debe contener una ruta linux y una sola línea options.'
fi

temporary=$(mktemp "$entries/.sin-nvidia.XXXXXXXX")
trap 'rm -f -- "$temporary"' EXIT
printf '%s\n' "$marker" > "$temporary"
awk '
    $1 == "title" {
        print $0 " (sin NVIDIA)"
        next
    }
    $1 == "options" {
        blocked = "nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm,nvidia_peermem,nouveau"
        line = "options"
        for (i = 2; i <= NF; i++) {
            if ($i ~ /^module_blacklist=/) {
                value = substr($i, length("module_blacklist=") + 1)
                if (value != "") blocked = blocked "," value
            } else {
                line = line " " $i
            }
        }
        print line " module_blacklist=" blocked
        next
    }
    { print }
' "$source_entry" >> "$temporary"
if [[ -f $destination ]] && cmp -s -- "$temporary" "$destination"; then
    printf 'La entrada ya está al día: %s\n' "$destination"
    exit 0
fi
result=creada
if [[ -f $destination ]]; then
    result=actualizada
fi
mv -f -- "$temporary" "$destination"
printf 'Entrada %s: %s\nReinicia y elige la entrada «(sin NVIDIA)» en GRUB.\n' "$result" "$destination"
