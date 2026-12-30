#!/usr/bin/env python3
"""Clona un dominio KVM y asigna la GPU discreta preparada por el proyecto."""

import argparse
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


PASSTHROUGH = Path(__file__).resolve().parents[1] / "gpu-passthrough" / "gpu-passthrough.sh"
CONNECTION = "qemu:///system"
ENV = {**os.environ, "LC_ALL": "C"}


def run(*command, capture=True):
    result = subprocess.run(
        command, check=True, text=True, stdout=subprocess.PIPE if capture else None, env=ENV
    )
    return result.stdout


def virsh(*args):
    return run("virsh", "--connect", CONNECTION, *args)


def select_vm(names):
    if len(names) == 1:
        return names[0]

    print("Selecciona la máquina virtual de origen:", file=sys.stderr)
    for number, name in enumerate(names, 1):
        print(f"  {number}. {name}", file=sys.stderr)
    while True:
        print("Número (Enter para cancelar): ", end="", flush=True, file=sys.stderr)
        choice = input().strip()
        if not choice:
            raise SystemExit("Operación cancelada.")
        try:
            index = int(choice)
        except ValueError:
            index = 0
        if 1 <= index <= len(names):
            return names[index - 1]
        print("Selecciona un número de la lista.", file=sys.stderr)


def pci_address(address):
    return tuple(int(part, 16) for part in address.replace(".", ":").split(":"))


def configure(xml, functions):
    domain = ET.fromstring(xml)
    if domain.get("type") != "kvm":
        raise ValueError("La máquina seleccionada no es un dominio KVM.")
    devices = domain.find("devices")
    if devices is None:
        raise ValueError("El dominio no tiene una sección de dispositivos.")

    for disk in devices.findall("disk"):
        shared = disk.find("shareable") is not None or disk.find("transient[@shareBacking='yes']") is not None
        if shared and disk.find("readonly") is None:
            target = disk.find("target")
            name = target.get("dev", "?") if target is not None else "?"
            raise ValueError(
                f"El disco compartido {name} admite escritura. No se puede clonar de forma independiente."
            )

    # Cada VM debe tener su propio archivo de memoria para Looking Glass.
    for shmem in devices.findall("shmem"):
        if shmem.get("name", "").startswith("looking-glass-"):
            devices.remove(shmem)

    for address in functions:
        values = pci_address(address)
        for hostdev in devices.findall("hostdev[@type='pci']"):
            source = hostdev.find("source/address")
            if source is not None and tuple(
                int(source.get(field, "0"), 16) for field in ("domain", "bus", "slot", "function")
            ) == values:
                devices.remove(hostdev)
        hostdev = ET.SubElement(devices, "hostdev", mode="subsystem", type="pci", managed="no")
        ET.SubElement(
            ET.SubElement(hostdev, "source"), "address",
            domain=f"0x{values[0]:04x}", bus=f"0x{values[1]:02x}",
            slot=f"0x{values[2]:02x}", function=f"0x{values[3]:x}",
        )

    genid = domain.find("genid")
    if genid is not None:
        genid.text = None

    if devices.find("tpm/backend[@type='emulator']") is not None:
        print(
            "El clon tendrá un TPM virtual nuevo. Si el invitado usa BitLocker, "
            "ten a mano su clave de recuperación.",
            file=sys.stderr,
        )
    return domain


def check_source(name):
    if virsh("domstate", "--", name).strip() != "shut off":
        raise ValueError(f"Apaga «{name}» por completo antes de clonarla.")
    if name in virsh("list", "--all", "--with-managed-save", "--name").splitlines():
        raise ValueError(f"«{name}» tiene un estado guardado. Reanúdala y apágala antes de clonarla.")


def clone(preview, gpu):
    command = [str(PASSTHROUGH), "dispositivos"]
    if gpu:
        command.extend(("--gpu", gpu))
    functions = run(*command).splitlines()
    gpu = functions[0]

    names = virsh("list", "--all", "--persistent", "--name").strip().splitlines()
    if not names:
        raise ValueError(f"No hay máquinas virtuales persistentes en {CONNECTION}.")

    source = select_vm(names)
    check_source(source)
    domain = configure(virsh("dumpxml", "--inactive", "--security-info", "--", source), functions)

    base = f"{source}-gpu-{gpu.replace(':', '-')}"
    name = base
    existing = set(virsh("list", "--all", "--name").splitlines())
    number = 2
    while name in existing:
        name = f"{base}-{number}"
        number += 1

    print(f"Origen: {source} | Copia: {name} | GPU: {gpu}", file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="clonar-vm-") as directory:
        xml = Path(directory) / "origen.xml"
        ET.ElementTree(domain).write(xml, encoding="utf-8", xml_declaration=True)
        command = [
            "virt-clone", "--connect", CONNECTION, "--original-xml", str(xml),
            "--auto-clone", f"--name={name}",
        ]
        if preview:
            command.append("--print-xml")
        else:
            check_source(source)
        run(*command, capture=False)

    if not preview:
        print(f"Copia creada: {name}")
        print("Antes de iniciarla, comprueba que las funciones PCI seleccionadas usen vfio-pci "
              f"con {PASSTHROUGH} status --gpu {gpu}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previsualizar", action="store_true",
                        help="muestra el XML de la copia sin crear la VM ni copiar discos")
    parser.add_argument("--gpu", metavar="BDF", help="dirección PCI completa de la GPU NVIDIA")
    args = parser.parse_args()
    try:
        for dependency in ("virsh", "virt-clone"):
            if shutil.which(dependency) is None:
                raise ValueError(f"Falta instalar {dependency}.")
        with Path(__file__).open("rb") as script:
            fcntl.flock(script, fcntl.LOCK_EX | fcntl.LOCK_NB)
            clone(args.previsualizar, args.gpu)
    except BlockingIOError:
        parser.exit(1, "Ya hay otra ejecución del script en curso.\n")
    except (OSError, ValueError, ET.ParseError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Error: {error}\n")
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, "\nOperación cancelada.\n")


if __name__ == "__main__":
    main()
