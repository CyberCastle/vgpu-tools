#!/usr/bin/env python3
"""Instala el cliente Looking Glass y prepara una VM KVM con GPU PCI."""

import argparse
import fcntl
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET


VIRSH = ("virsh", "--connect", "qemu:///system")
PCI = Path("/sys/bus/pci/devices")
ENV = {**os.environ, "LC_ALL": "C"}
SIZES = (32, 64, 128, 256)
RESOLUTIONS = ("1080p SDR", "1440p SDR o 1080p HDR", "4K SDR o 1440p HDR", "4K HDR")
SPICE_HOST = "127.0.0.1"
SPICE_PORT = 5900


def run(*command, capture=False):
    return subprocess.run(command, check=True, text=True, capture_output=capture, env=ENV).stdout


def virsh(*args):
    return run(*VIRSH, *args, capture=True)


def choose(prompt, labels, default=None):
    for index, label in enumerate(labels, 1):
        print(f"  {index}. {label}", file=sys.stderr)
    options = {str(index): index for index in range(1, len(labels) + 1)}
    while True:
        suffix = f"Enter para usar {default}" if default is not None else "Enter para cancelar"
        print(f"{prompt} ({suffix}): ", end="", flush=True, file=sys.stderr)
        choice = input().strip()
        if not choice:
            if default is not None:
                return default - 1
            raise SystemExit("Operación cancelada.")
        if choice in options:
            return options[choice] - 1
        print("Selecciona un número de la lista.", file=sys.stderr)


def choose_memory(default):
    labels = [f"{size} MiB — {resolution}" for size, resolution in zip(SIZES, RESOLUTIONS)]
    return SIZES[choose("Selecciona la memoria compartida", labels, SIZES.index(default) + 1)]


def gpu_addresses(domain):
    for address in domain.findall("devices/hostdev[@type='pci']/source/address"):
        bdf = "{:04x}:{:02x}:{:02x}.{:x}".format(
            *(int(address.get(field, "0"), 16) for field in ("domain", "bus", "slot", "function"))
        )
        try:
            pci_class = int((PCI / bdf / "class").read_text(), 16)
        except FileNotFoundError:
            continue
        if pci_class >> 16 == 0x03:
            yield bdf


def select_domain(maintenance=False):
    candidates = []
    for name in virsh("list", "--all", "--persistent", "--name").strip().splitlines():
        domain = ET.fromstring(virsh("dumpxml", "--inactive", "--", name))
        if domain.get("type") == "kvm":
            addresses = list(gpu_addresses(domain))
            shmem_name = f"looking-glass-{uuid.UUID(domain.findtext('uuid'))}"
            configured = domain.find(f"devices/shmem[@name='{shmem_name}']") is not None
            pending = Path("/etc/tmpfiles.d", f"{shmem_name}.conf").exists()
            eligible = (configured or pending) if maintenance else bool(addresses)
            if eligible:
                candidates.append((name, domain, addresses))

    if not candidates:
        if maintenance:
            raise ValueError("No hay VMs con Looking Glass configurado por este script.")
        raise ValueError("No hay VMs KVM persistentes con una GPU PCI configurada en qemu:///system.")
    if len(candidates) == 1:
        return candidates[0]

    labels = [f"{name} ({', '.join(addresses)})" if addresses else name
              for name, _, addresses in candidates]
    return candidates[choose("Selecciona la VM", labels)]


def ensure_client():
    if shutil.which("looking-glass-client"):
        return
    if not shutil.which("zypper"):
        raise ValueError("Instala Looking Glass para tu distribución y asegúrate de que looking-glass-client esté en PATH.")
    run("sudo", "zypper", "install", "--", "looking-glass-client")
    if not shutil.which("looking-glass-client"):
        raise ValueError("El cliente no está disponible en PATH después de la instalación.")


def check_off(domain_uuid):
    if virsh("domstate", "--", domain_uuid).strip() != "shut off":
        raise ValueError("Apaga por completo la VM seleccionada antes de configurarla.")
    saved = virsh("list", "--all", "--with-managed-save", "--uuid").splitlines()
    if domain_uuid in saved:
        raise ValueError("La VM tiene un estado guardado. Reanúdala y apágala antes de configurarla.")


def shared_memory(domain, name, size):
    existing = domain.findall("devices/shmem")
    qemu_args = domain.findall("{http://libvirt.org/schemas/domain/qemu/1.0}commandline/"
                               "{http://libvirt.org/schemas/domain/qemu/1.0}arg")
    if any("ivshmem" in arg.get("value", "") for arg in qemu_args):
        raise ValueError("El dominio ya configura IVSHMEM mediante argumentos de QEMU.")
    if existing:
        device = existing[0]
        model = device.find("model")
        capacity = device.find("size")
        if (len(existing) != 1 or device.get("name") != name or model is None
                or model.get("type") != "ivshmem-plain" or capacity is None):
            raise ValueError("El dominio ya tiene un dispositivo de memoria compartida distinto.")
        # Libvirt normaliza el tamaño en MiB al guardar el XML.
        if capacity.get("unit") not in ("M", "MiB") or int(capacity.text) not in SIZES:
            raise ValueError("El tamaño IVSHMEM existente está fuera de los valores del configurador.")
        if size is not None and int(capacity.text) != size:
            raise ValueError("La VM ya usa otro tamaño IVSHMEM. Consulta el README para cambiarlo.")
        return device, False

    device = ET.Element("shmem", name=name)
    ET.SubElement(device, "model", type="ivshmem-plain")
    ET.SubElement(device, "size", unit="M").text = str(size or 32)
    return device, True


def configure_spice(devices, port):
    graphics = devices.find("graphics[@type='spice']")
    if graphics is None:
        graphics = ET.SubElement(devices, "graphics", type="spice")
    graphics.set("port", str(port))
    graphics.set("autoport", "no")
    graphics.set("listen", SPICE_HOST)
    graphics.attrib.pop("socket", None)
    for listen in graphics.findall("listen"):
        graphics.remove(listen)
    graphics.insert(0, ET.Element("listen", type="address", address=SPICE_HOST))

    # El modo GL de SPICE requiere un socket Unix.
    gl = graphics.find("gl")
    if gl is not None:
        graphics.remove(gl)
    clipboard = graphics.find("clipboard")
    if clipboard is None:
        clipboard = ET.SubElement(graphics, "clipboard")
    clipboard.set("copypaste", "yes")

    channel = devices.find("channel/target[@name='com.redhat.spice.0']/..")
    if channel is None:
        channel = ET.SubElement(devices, "channel", type="spicevmc")
        ET.SubElement(channel, "target", type="virtio", name="com.redhat.spice.0")
    elif channel.get("type") != "spicevmc":
        raise ValueError("El canal com.redhat.spice.0 ya está en uso por otro tipo de dispositivo.")

    audio = devices.find("audio[@type='spice']")
    if audio is None:
        audio = devices.find("audio[@type='none']")
    if audio is None:
        audio_id = max((int(node.attrib["id"]) for node in devices.findall("audio")), default=0) + 1
        audio = ET.SubElement(devices, "audio", id=str(audio_id))
    audio.set("type", "spice")
    sound = devices.find(f"sound/audio[@id='{audio.attrib['id']}']/..")
    if sound is None:
        sound = devices.find("sound")
    if sound is None:
        sound = ET.SubElement(devices, "sound", model="ich9")
    sound_audio = sound.find("audio")
    if sound_audio is None:
        sound_audio = ET.SubElement(sound, "audio")
    sound_audio.set("id", audio.attrib["id"])

    return graphics, channel, audio, sound


def tmpfiles_rules(shmem_file):
    capabilities = ET.fromstring(virsh("capabilities"))
    dac_label = capabilities.findtext("host/secmodel[model='dac']/baselabel[@type='kvm']")
    if dac_label is None:
        raise ValueError("Libvirt no informó el usuario con el que ejecuta QEMU/KVM.")
    qemu_uid = int(dac_label.split(":", 1)[0])
    authorized = sorted({os.getuid(), qemu_uid} - {0})
    acl = ",".join(["u::rw-", "g::---", "o::---", "m::rw-"] +
                   [f"u:{uid}:rw-" for uid in authorized])
    # En el directorio sticky /dev/shm, QEMU puede abrir con O_CREAT
    # un archivo cuyo propietario coincide con el del directorio.
    rules = [f"f {shmem_file} 0600 root root - -",
             f"a {shmem_file} - - - - {acl}"]
    if Path("/sys/fs/selinux/enforce").exists():
        context_file = Path("/etc/selinux/targeted/contexts/virtual_image_context")
        context = context_file.read_text().splitlines()[0].strip()
        rules.append(f"t {shmem_file} - - - - security.selinux={context}")
    return "\n".join(rules) + "\n"


def configure_cpu(domain):
    cpu = domain.find("cpu")
    if cpu is None:
        cpu = ET.SubElement(domain, "cpu")
    cpu.set("mode", "host-passthrough")
    cpu.set("check", "none")
    cpu.set("migratable", "off")
    cpu.attrib.pop("match", None)
    for element in list(cpu):
        if element.tag in ("model", "vendor"):
            cpu.remove(element)
    return cpu


def configure(args):
    name, domain, addresses = select_domain()
    domain_uuid = str(uuid.UUID(domain.findtext("uuid")))
    if not args.previsualizar:
        check_off(domain_uuid)
    shmem_name = f"looking-glass-{domain_uuid}"
    shmem_file = Path("/dev/shm") / shmem_name
    device, needs_attach = shared_memory(domain, shmem_name, args.memoria)
    port = args.puerto_spice or SPICE_PORT
    client = shlex.join([
        "looking-glass-client", f"app:shmFile={shmem_file}", "spice:enable=yes",
        f"spice:host={SPICE_HOST}", f"spice:port={port}", "spice:input=yes",
        "spice:clipboard=yes", "spice:audio=yes",
    ])
    print(f"VM: {name} | GPU PCI: {', '.join(addresses)}", file=sys.stderr, flush=True)
    if needs_attach and args.interactivo:
        args.memoria = choose_memory(32)
        device.find("size").text = str(args.memoria)
    if args.previsualizar:
        for element in (configure_cpu(domain), device, *configure_spice(domain.find("devices"), port)):
            ET.indent(element)
            print(ET.tostring(element, encoding="unicode"))
        print(client)
        return

    if os.getuid() == 0:
        raise ValueError("Ejecuta el configurador desde tu usuario de escritorio. El script pide sudo cuando lo necesita.")
    ensure_client()

    with tempfile.TemporaryDirectory(prefix="looking-glass-") as directory:
        xml = Path(directory) / "dominio.xml"
        rule = Path(directory) / f"{shmem_name}.conf"
        rule.write_text(tmpfiles_rules(shmem_file), encoding="ascii")
        installed_rule = Path("/etc/tmpfiles.d") / rule.name

        check_off(domain_uuid)
        current = ET.fromstring(virsh("dumpxml", "--inactive", "--security-info", "--", domain_uuid))
        if list(gpu_addresses(current)) != addresses:
            raise ValueError("Cambió la configuración PCI de la VM. Ejecuta de nuevo el configurador.")
        device, still_needs_attach = shared_memory(current, shmem_name, args.memoria)
        if still_needs_attach != needs_attach:
            raise ValueError("Cambió la configuración IVSHMEM de la VM. Ejecuta de nuevo el configurador.")
        devices = current.find("devices")
        if needs_attach:
            devices.append(device)
        configure_spice(devices, port)
        configure_cpu(current)
        ET.ElementTree(current).write(xml, encoding="utf-8", xml_declaration=True)

        run("sudo", "install", "-m", "0644", "--", str(rule), str(installed_rule))
        if shmem_file.exists() and shmem_file.stat().st_uid != 0:
            run("sudo", "unlink", "--", str(shmem_file))
        run("sudo", "systemd-tmpfiles", "--create", str(installed_rule))
        check_off(domain_uuid)
        run("sudo", *VIRSH, "define", "--validate", "--", str(xml))

    print("CPU configurada en modo host-passthrough.")
    print("Instala o actualiza Looking Glass Host dentro de Windows y usa esta orden en Linux:")
    print(client)


def maintain(args):
    name, selected, _ = select_domain(maintenance=True)
    domain_uuid = str(uuid.UUID(selected.findtext("uuid")))
    check_off(domain_uuid)
    shmem_name = f"looking-glass-{domain_uuid}"
    shmem_file = Path("/dev/shm") / shmem_name
    rule = Path("/etc/tmpfiles.d", f"{shmem_name}.conf")
    domain = ET.fromstring(virsh("dumpxml", "--inactive", "--security-info", "--", domain_uuid))
    device, absent = shared_memory(domain, shmem_name, None)

    if args.retirar:
        if args.previsualizar:
            print(f"Se retirará Looking Glass de «{name}» y se eliminarán {rule} y {shmem_file}.")
            return
        if args.interactivo and choose(f"¿Retirar Looking Glass de «{name}»?", ("Sí", "Cancelar"), 2):
            raise SystemExit("Operación cancelada.")
        if not absent:
            with tempfile.TemporaryDirectory(prefix="looking-glass-") as directory:
                fragment = Path(directory) / "shmem.xml"
                ET.ElementTree(device).write(fragment, encoding="utf-8")
                check_off(domain_uuid)
                run("sudo", *VIRSH, "detach-device", "--config", "--", domain_uuid, str(fragment))
        # Conserva la regla si falla el borrado del archivo para que se pueda reintentar.
        for path in (shmem_file, rule):
            if os.path.lexists(path):
                run("sudo", "unlink", "--", str(path))
        print(f"Looking Glass retirado de «{name}».")
        return

    if absent:
        raise ValueError("La VM no tiene un dispositivo Looking Glass que se pueda redimensionar.")
    capacity = device.find("size")
    old_size = int(capacity.text)
    if args.interactivo:
        print(f"VM: {name} | Memoria actual: {old_size} MiB", file=sys.stderr)
        new_size = choose_memory(old_size)
    else:
        new_size = args.redimensionar
    if old_size == new_size:
        print(f"«{name}» ya usa {new_size} MiB para Looking Glass.")
        return
    if args.previsualizar:
        print(f"«{name}»: {old_size} → {new_size} MiB. Se recreará {shmem_file}.")
        return
    capacity.text = str(new_size)
    with tempfile.TemporaryDirectory(prefix="looking-glass-") as directory:
        xml = Path(directory) / "dominio.xml"
        ET.ElementTree(domain).write(xml, encoding="utf-8", xml_declaration=True)
        new_rule = Path(directory) / rule.name
        new_rule.write_text(tmpfiles_rules(shmem_file), encoding="ascii")
        check_off(domain_uuid)
        run("sudo", "install", "-m", "0644", "--", str(new_rule), str(rule))
        if os.path.lexists(shmem_file):
            run("sudo", "unlink", "--", str(shmem_file))
        run("sudo", "systemd-tmpfiles", "--create", str(rule))
        run("sudo", *VIRSH, "define", "--validate", "--", str(xml))
    print(f"Looking Glass en «{name}»: {old_size} → {new_size} MiB.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--solo-instalar", action="store_true", help="instala el cliente sin seleccionar una VM")
    mode.add_argument("--redimensionar", type=int, choices=SIZES, metavar="MiB",
                      help="cambia el tamaño de Looking Glass en una VM configurada")
    mode.add_argument("--retirar", action="store_true", help="retira Looking Glass de la VM seleccionada")
    mode.add_argument("--memoria", type=int, choices=SIZES, metavar="MiB",
                        help="tamaño de memoria compartida (32, 64, 128 o 256 MiB; inicial: 32)")
    parser.add_argument("--previsualizar", action="store_true", help="muestra los cambios sin aplicarlos")
    parser.add_argument("--puerto-spice", type=int, metavar="PUERTO",
                        help=f"puerto TCP local de SPICE al configurar una VM (por defecto: {SPICE_PORT})")
    args = parser.parse_args()
    args.interactivo = len(sys.argv) == 1
    if args.solo_instalar and args.previsualizar:
        parser.error("--previsualizar requiere una operación sobre una VM")
    if args.puerto_spice is not None:
        if args.solo_instalar or args.retirar or args.redimensionar is not None:
            parser.error("--puerto-spice solo se aplica al configurar una VM")
        if not 1024 <= args.puerto_spice <= 65535:
            parser.error("--puerto-spice debe estar entre 1024 y 65535")
    try:
        if args.interactivo:
            actions = ("Configurar una VM", "Cambiar la memoria de una VM",
                       "Retirar Looking Glass de una VM", "Instalar solo el cliente")
            action = choose("Selecciona una operación", actions)
            args.retirar = action == 2
            args.solo_instalar = action == 3
            resize = action == 1
        else:
            resize = args.redimensionar is not None
        if args.solo_instalar:
            ensure_client()
            print("looking-glass-client está disponible en PATH.")
        else:
            with Path(__file__).open("rb") as script:
                fcntl.flock(script, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args.retirar or resize:
                    maintain(args)
                else:
                    configure(args)
    except BlockingIOError:
        parser.exit(1, "Ya hay otra ejecución del configurador en curso.\n")
    except subprocess.CalledProcessError as error:
        diagnostic = (error.stderr or "").strip()
        if diagnostic:
            print(diagnostic, file=sys.stderr)
        parser.exit(1, f"Error al ejecutar {shlex.join(error.cmd)} (código {error.returncode}).\n")
    except (ValueError, TypeError, OSError, KeyError, ET.ParseError) as error:
        parser.exit(1, f"Error: {error}\n")
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, "\nOperación cancelada.\n")


if __name__ == "__main__":
    main()
