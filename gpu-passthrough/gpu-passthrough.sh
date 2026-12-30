#!/usr/bin/env bash
set -Eeuo pipefail
shopt -s nullglob

pci=/sys/bus/pci
declare -A initial_driver initial_override
declare -a changed=() loaded=() removed=() added=()
restore_loaded_base=false
load_order=(nvidia nvidia_modeset nvidia_uvm nvidia_drm)
unload_order=(nvidia_peermem nvidia_drm nvidia_uvm nvidia_modeset nvidia)

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

driver() {
    local path
    if [[ -L "$pci/devices/$1/driver" ]]; then
        path=$(readlink "$pci/devices/$1/driver") || return 1
        printf '%s\n' "${path##*/}"
    fi
}

override() {
    local value
    value=$(<"$pci/devices/$1/driver_override")
    if [[ $value != '(null)' ]]; then
        printf '%s\n' "$value"
    fi
}

bind() {
    local bdf=$1 target=$2 current
    current=$(driver "$bdf") || return 1
    [[ $current != "$target" ]] || return 0
    if [[ -n $current ]]; then
        printf 'Desvinculando %s de %s…\n' "$bdf" "$current" >&2
        printf '%s\n' "$bdf" > "$pci/drivers/$current/unbind" || return 1
    fi
    if [[ -n $target ]]; then
        printf 'Vinculando %s a %s…\n' "$bdf" "$target" >&2
        printf '%s\n' "$bdf" > "$pci/drivers/$target/bind" || return 1
    fi
    [[ $(driver "$bdf") == "$target" ]]
}

check_boot() {
    local arg key value module
    local -a args entries
    read -r -a args < /proc/cmdline
    for arg in "${args[@]}"; do
        key=${arg%%=*}
        case "$key" in
            module_blacklist|modprobe.blacklist|rd.driver.blacklist) ;;
            *) continue ;;
        esac
        IFS=, read -r -a entries <<< "${arg#*=}"
        for module in "${entries[@]}"; do
            case "${module//-/_}" in
                nvidia|nvidia_*)
                    printf 'Arranque: %s incluye %s.\n' "$key" "$module"
                    if [[ $key == module_blacklist ]]; then
                        blocked["${module//-/_}"]=1
                    fi
                    ;;
            esac
        done
    done
}

rollback() {
    local code=$? bdf index module
    trap - EXIT
    if (( code != 0 )); then
        # Recuperar el controlador base antes de restaurar el vínculo PCI.
        if [[ " ${removed[*]} " == *' nvidia '* ]] && ! modprobe nvidia; then
            printf 'No se pudo volver a cargar nvidia.\n' >&2
        fi
        for (( index=${#added[@]}-1; index>=0; index-- )); do
            module=${added[index]}
            if ! rmmod "$module"; then
                printf 'No se pudo descargar %s durante la recuperación.\n' "$module" >&2
            fi
        done
        for (( index=${#changed[@]}-1; index>=0; index-- )); do
            bdf=${changed[index]}
            printf 'Intentando recuperar el estado previo de %s…\n' "$bdf" >&2
            if ! { printf '%s\n' "${initial_driver[$bdf]}" > "$pci/devices/$bdf/driver_override" &&
                   bind "$bdf" "${initial_driver[$bdf]}"; }; then
                printf 'No se pudo recuperar el controlador de %s.\n' "$bdf" >&2
            fi
            if ! printf '%s\n' "${initial_override[$bdf]}" > "$pci/devices/$bdf/driver_override"; then
                printf 'No se pudo recuperar driver_override de %s.\n' "$bdf" >&2
            fi
        done
        if [[ $restore_loaded_base == true && -d /sys/module/nvidia ]] && ! rmmod nvidia; then
            printf 'No se pudo descargar nvidia durante la recuperación.\n' >&2
        fi
        for (( index=${#removed[@]}-1; index>=0; index-- )); do
            module=${removed[index]}
            if [[ ! -d /sys/module/$module ]] && ! modprobe "$module"; then
                printf 'No se pudo recuperar el módulo %s.\n' "$module" >&2
            fi
        done
    fi
    exit "$code"
}

usage() {
    printf '%s\n' "Uso: $0 {status|dispositivos|detach|restore} [--gpu BDF]"
    printf '%s\n' 'Opciones: detach --aceptar-perder-pantalla; restore --cargar-modulos'
}

action=${1:-}
case "$action" in
    status|dispositivos|detach|restore) shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

gpu=
allow_display_loss=false
load_modules=false
while (( $# )); do
    case "$1" in
        --gpu)
            [[ -z $gpu && ${2:-} =~ ^[[:xdigit:]]{4}:[[:xdigit:]]{2}:[[:xdigit:]]{2}\.[0-7]$ ]] ||
                fail 'Indica una dirección PCI completa con --gpu (DDDD:BB:SS.F).'
            gpu=${2,,}
            shift
            ;;
        --aceptar-perder-pantalla)
            [[ $action == detach ]] || fail 'Esta opción requiere detach.'
            allow_display_loss=true
            ;;
        --cargar-modulos)
            [[ $action == restore ]] || fail 'Esta opción requiere restore.'
            load_modules=true
            ;;
        *) fail "Argumento inválido: $1." ;;
    esac
    shift
done

candidates=()
for dev in "$pci/devices/"*; do
    if [[ $(<"$dev/vendor") == 0x10de && $(<"$dev/class") == 0x03* ]]; then
        candidates+=("${dev##*/}")
    fi
done
if [[ -z $gpu ]]; then
    (( ${#candidates[@]} )) || fail 'No se detectó ninguna GPU NVIDIA.'
    (( ${#candidates[@]} == 1 )) || fail "Selecciona una GPU con --gpu: ${candidates[*]}."
    gpu=${candidates[0]}
fi
dev="$pci/devices/$gpu"
[[ -d $dev && $(<"$dev/vendor") == 0x10de && $(<"$dev/class") == 0x03* ]] ||
    fail "$gpu no corresponde a una GPU NVIDIA."

devices=("$gpu")
declare -A host_driver=(["$gpu"]=nvidia)
for dev in "$pci/devices/${gpu%.*}."*; do
    if [[ $(<"$dev/vendor") == 0x10de && $(<"$dev/class") == 0x0403* ]]; then
        bdf=${dev##*/}
        devices+=("$bdf")
        host_driver[$bdf]=snd_hda_intel
    fi
done

check_groups() {
    local bdf group member
    for bdf in "${devices[@]}"; do
        group="$pci/devices/$bdf/iommu_group/devices"
        [[ -d $group ]] || fail "No hay grupo IOMMU para $bdf."
        for member in "$group"/*; do
            [[ ${host_driver[${member##*/}]+yes} ]] ||
                fail "El grupo IOMMU de $bdf también contiene ${member##*/}."
        done
    done
}

if [[ $action == dispositivos ]]; then
    check_groups
    printf '%s\n' "${devices[@]}"
    exit 0
fi

declare -A blocked=()
check_boot
for module in "${unload_order[@]}"; do
    if [[ -d /sys/module/$module ]]; then
        loaded+=("$module")
    fi
done

if [[ $action == status ]]; then
    printf 'Módulos NVIDIA cargados: %s\n' "${loaded[*]:-ninguno}"
    for bdf in "${devices[@]}"; do
        group=$(readlink "$pci/devices/$bdf/iommu_group" || true)
        current=$(driver "$bdf")
        printf '%s  controlador=%s  grupo IOMMU=%s\n' "$bdf" "${current:-sin controlador}" "${group##*/}"
    done
    exit 0
fi

(( EUID == 0 )) || fail "Ejecuta $action con sudo."
exec 9>/run/lock/gpu-passthrough.lock
flock -n 9 || fail 'Ya hay otra operación de GPU passthrough en curso.'

check_groups
for bdf in "${devices[@]}"; do
    initial_driver[$bdf]=$(driver "$bdf")
    initial_override[$bdf]=$(override "$bdf")
    case "${initial_driver[$bdf]}" in
        ''|vfio-pci|"${host_driver[$bdf]}") ;;
        *) fail "Controlador inesperado en $bdf: ${initial_driver[$bdf]}." ;;
    esac
    case "${initial_override[$bdf]}" in
        ''|vfio-pci|"${host_driver[$bdf]}") ;;
        *) fail "driver_override inesperado en $bdf: ${initial_override[$bdf]}." ;;
    esac
done

restore_modules=(nvidia)
if [[ $load_modules == true ]]; then
    restore_modules=("${load_order[@]}")
    if modinfo nvidia_peermem >/dev/null 2>&1; then
        restore_modules+=(nvidia_peermem)
    fi
fi
if [[ $action == restore ]]; then
    for module in "${restore_modules[@]}"; do
        [[ ! ${blocked[$module]+yes} ]] ||
            fail "El arranque bloquea $module. Reinicia con la entrada habitual para restaurar NVIDIA."
    done
fi

if [[ $action == detach ]]; then
    for other in "${candidates[@]}"; do
        if [[ $other != "$gpu" && $(driver "$other") == nvidia ]]; then
            fail "$other sigue usando nvidia. La descarga del módulo también la afectaría."
        fi
    done
    for connector in /sys/class/drm/card*-*/status; do
        name=${connector%/status}
        name=${name##*/}
        card=${name%%-*}
        if [[ /sys/class/drm/$card/device -ef "$pci/devices/$gpu" &&
              $(<"$connector") == connected && $allow_display_loss == false ]]; then
            fail "$name está conectado a la NVIDIA. Desconéctalo o usa --aceptar-perder-pantalla desde una sesión independiente de esa salida."
        fi
    done
    if (( ${#loaded[@]} )); then
        command -v fuser >/dev/null || fail 'Se necesita fuser (paquete psmisc) para comprobar el uso de la NVIDIA.'
        nodes=()
        for node in /dev/nvidia[0-9]* /dev/nvidiactl /dev/nvidia-modeset /dev/nvidia-uvm \
                    /dev/dri/by-path/pci-"$gpu"-{card,render}; do
            if [[ -c $node ]]; then
                nodes+=("$node")
            fi
        done
        if (( ${#nodes[@]} )) && fuser -v "${nodes[@]}"; then
            fail 'Hay procesos que usan la NVIDIA. Ciérralos antes de volver a ejecutar detach.'
        fi
    fi
    modprobe vfio-pci
elif (( ${#devices[@]} > 1 )); then
    modprobe snd_hda_intel
fi

trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ $action == detach ]]; then
    # Reservar las funciones seleccionadas antes de retirar los módulos del anfitrión.
    for bdf in "${devices[@]}"; do
        changed+=("$bdf")
        printf 'vfio-pci\n' > "$pci/devices/$bdf/driver_override"
    done
    for module in "${loaded[@]}"; do
        printf 'Descargando %s…\n' "$module" >&2
        rmmod "$module" || fail "No se pudo descargar $module. Comprueba qué procesos o módulos lo usan."
        removed+=("$module")
    done
else
    changed+=("$gpu")
    printf 'nvidia\n' > "$pci/devices/$gpu/driver_override"
    if [[ ! -d /sys/module/nvidia ]]; then
        modprobe nvidia
        restore_loaded_base=true
    fi
fi

for bdf in "${devices[@]}"; do
    target=vfio-pci
    if [[ $action == restore ]]; then
        target=${host_driver[$bdf]}
        if [[ $bdf != "$gpu" ]]; then
            changed+=("$bdf")
            printf '%s\n' "$target" > "$pci/devices/$bdf/driver_override"
        fi
    fi
    bind "$bdf" "$target" || fail "No se pudo vincular $bdf a $target."
    if [[ $action == restore ]]; then
        printf '\n' > "$pci/devices/$bdf/driver_override"
    fi
done

if [[ $action == restore ]]; then
    for module in "${restore_modules[@]}"; do
        if [[ ! -d /sys/module/$module ]]; then
            printf 'Cargando %s…\n' "$module" >&2
            modprobe "$module" || fail "No se pudo cargar $module."
            added+=("$module")
        fi
    done
else
    for module in "${unload_order[@]}"; do
        [[ ! -d /sys/module/$module ]] || fail "$module volvió a cargarse durante el desacople."
    done
fi

printf 'Operación completada.\n'
"$0" status --gpu "$gpu"
