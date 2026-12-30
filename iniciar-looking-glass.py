#!/usr/bin/env python3
"""Inicia una VM con GPU passthrough y abre Looking Glass con SPICE."""

import argparse
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
import uuid
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parent
CONFIGURATOR = ROOT / "kvm-with-passthrough" / "configurar-looking-glass.py"
CONFIGURAR_VM = shlex.quote(str(CONFIGURATOR.with_name("clonar-vm-passthrough.py")))
CONFIGURAR_VFIO = shlex.quote(str(ROOT / "gpu-passthrough" / "gpu-passthrough.sh"))
CONFIGURAR_LG = shlex.quote(str(CONFIGURATOR))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consola", action="store_true",
                        help="mantiene Looking Glass en primer plano y muestra su registro en la terminal")
    args = parser.parse_args()

    client = shutil.which("looking-glass-client")
    if client is None:
        raise ValueError(f"Falta el cliente. Ejecuta {CONFIGURAR_LG} --solo-instalar.")
    if shutil.which("virsh") is None:
        raise ValueError("Instala virsh y comprueba el acceso a qemu:///system.")

    helpers = runpy.run_path(str(CONFIGURATOR))
    virsh = helpers["virsh"]
    choose = helpers["choose"]
    gpu_addresses = helpers["gpu_addresses"]

    candidates = []
    has_passthrough = False
    for name in virsh("list", "--all", "--persistent", "--name").splitlines():
        if not name:
            continue
        domain = ET.fromstring(virsh("dumpxml", "--inactive", "--", name))
        domain_uuid = str(uuid.UUID(domain.findtext("uuid")))
        shmem_name = f"looking-glass-{domain_uuid}"
        shmem = domain.find(f"devices/shmem[@name='{shmem_name}']/model[@type='ivshmem-plain']")
        if domain.get("type") != "kvm" or not any(gpu_addresses(domain)):
            continue
        has_passthrough = True
        if shmem is not None:
            candidates.append((name, domain_uuid, domain))

    if not candidates:
        if not has_passthrough:
            raise ValueError(
                f"No hay una VM KVM persistente con GPU passthrough. Ejecuta {CONFIGURAR_VM} "
                f"para crearla y después {CONFIGURAR_LG} para configurar Looking Glass."
            )
        raise ValueError(f"Falta configurar Looking Glass en una VM con passthrough. Ejecuta {CONFIGURAR_LG}.")
    index = 0
    if len(candidates) > 1:
        index = choose("Selecciona la VM", [name for name, _, _ in candidates])
    name, domain_uuid, domain = candidates[index]
    spice = domain.find("devices/graphics[@type='spice']")
    listen = spice.find("listen") if spice is not None else None
    if listen is not None and listen.get("type") == "address":
        address = listen.get("address")
    elif spice is not None and listen is None:
        address = spice.get("listen")
    else:
        address = None
    if address != "127.0.0.1":
        raise ValueError(f"Falta SPICE local en «{name}». Ejecuta {CONFIGURAR_LG} con la VM apagada.")

    shmem_file = Path("/dev/shm") / f"looking-glass-{domain_uuid}"
    if shmem_file.exists() and not os.access(shmem_file, os.R_OK | os.W_OK):
        raise ValueError(f"No se puede leer y escribir {shmem_file}. Ejecuta {CONFIGURAR_LG} con la VM apagada.")
    state = virsh("domstate", "--", domain_uuid).strip()
    for hostdev in domain.findall("devices/hostdev[@type='pci']"):
        if hostdev.get("managed") == "yes" and state == "shut off":
            continue
        address = hostdev.find("source/address")
        if address is None:
            continue
        bdf = "{:04x}:{:02x}:{:02x}.{:x}".format(
            *(int(address.get(field, "0"), 16) for field in ("domain", "bus", "slot", "function"))
        )
        driver = Path("/sys/bus/pci/devices", bdf, "driver")
        if not driver.is_symlink() or driver.resolve().name not in ("vfio-pci", "vfio_pci"):
            raise ValueError(f"El dispositivo PCI {bdf} de «{name}» no está vinculado a VFIO. "
                             f"Para preparar la GPU NVIDIA, consulta sudo {CONFIGURAR_VFIO} --help.")

    print(f"VM: {name}", flush=True)
    if state == "shut off":
        print(virsh("start", "--", domain_uuid).strip(), flush=True)
    elif state == "paused":
        print(virsh("resume", "--", domain_uuid).strip(), flush=True)
    elif state != "running":
        raise ValueError(f"«{name}» está en estado «{state}». Ejecuta el lanzador cuando pueda iniciarse.")

    endpoint = urlsplit(virsh("domdisplay", "--type", "spice", "--", domain_uuid).strip())
    if endpoint.scheme != "spice" or endpoint.hostname != "127.0.0.1" or not endpoint.port:
        raise ValueError(f"«{name}» no tiene un puerto SPICE activo en 127.0.0.1. "
                         f"Apágala y revisa la configuración con {CONFIGURAR_LG}.")

    deadline = time.monotonic() + 10
    while not shmem_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not os.access(shmem_file, os.R_OK | os.W_OK):
        raise ValueError(f"No se puede leer y escribir {shmem_file}. Ejecuta {CONFIGURAR_LG} con la VM apagada.")

    command = [
        client, f"app:shmFile={shmem_file}", "spice:enable=yes",
        f"spice:host={endpoint.hostname}", f"spice:port={endpoint.port}",
        "spice:input=yes", "spice:clipboard=yes", "spice:audio=yes",
    ]
    if args.consola:
        os.execv(client, command)
    else:
        subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit((error.stderr or str(error)).strip())
    except (ValueError, TypeError, OSError, ET.ParseError) as error:
        sys.exit(f"Error: {error}")
    except (EOFError, KeyboardInterrupt):
        sys.exit(130)
