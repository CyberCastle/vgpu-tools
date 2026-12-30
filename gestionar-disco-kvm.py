#!/usr/bin/env python3
"""Traslada o amplía un disco de una máquina KVM en qemu:///system."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET


VIRSH = ("virsh", "--connect", "qemu:///system")
DEFAULT_DIRECTORY = Path("/var/lib/libvirt/images")
GIB = 1024 ** 3
ENV = {**os.environ, "LC_ALL": "C"}


def run(*command, capture=True):
    result = subprocess.run(
        command, check=True, text=True, env=ENV,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout


def virsh(*args):
    return run(*VIRSH, *args)


def select(prompt, options):
    if not options:
        raise ValueError(f"{prompt}: no hay opciones disponibles.")
    if len(options) == 1:
        print(f"{prompt}: {options[0]}")
        return 0
    for number, option in enumerate(options, 1):
        print(f"  {number}. {option}")
    choices = {str(number): number - 1 for number in range(1, len(options) + 1)}
    while True:
        choice = input(f"{prompt} (Enter para cancelar): ").strip()
        if not choice:
            raise SystemExit("Operación cancelada.")
        if choice in choices:
            return choices[choice]
        print("Selecciona un número de la lista.")


def confirm(prompt):
    return input(f"{prompt} [s/N]: ").strip().lower() in {"s", "sí", "si"}


def domain_xml(name, *flags):
    return ET.fromstring(virsh("dumpxml", *flags, "--", name))


def file_disks(domain):
    return domain.findall("devices/disk[@type='file'][@device='disk']")


def disk_path(disk):
    return Path(disk.find("source").attrib["file"])


def select_disk():
    names = virsh("list", "--all", "--persistent", "--name").strip().splitlines()
    name = names[select("Selecciona la VM", names)]
    domain = domain_xml(name, "--inactive")
    if domain.get("type") != "kvm":
        raise ValueError(f"«{name}» no es un dominio KVM.")
    disks = [
        disk for disk in file_disks(domain)
        if disk.find("source[@file]") is not None and disk.find("target[@dev]") is not None
        and disk.find("readonly") is None and disk.find("shareable") is None
    ]
    labels = [f"{disk.find('target').get('dev')} | {disk_path(disk)}" for disk in disks]
    disk = disks[select("Selecciona el disco", labels)]
    return name, disk


def capacity_bytes(name, target):
    details = virsh("domblkinfo", "--", name, target)
    return int(next(line.partition(":")[2] for line in details.splitlines() if line.startswith("Capacity:")))


def select_size(current):
    while True:
        answer = input("Tamaño total en GiB (por ejemplo 100, Enter para conservarlo): ").strip()
        if not answer:
            return current
        if answer.isascii() and answer.isdecimal() and len(answer) <= 9:
            requested = int(answer) * GIB
            if requested >= current:
                return requested
        print(f"Indica un entero en GiB que no sea menor que {current / GIB:.2f}.")


def ensure_shut_off(name):
    state = virsh("domstate", "--", name).strip()
    if state == "shut off":
        return
    if state not in {"running", "idle", "in shutdown"}:
        raise ValueError(f"«{name}» está en estado {state!r}. Apágala normalmente antes de continuar.")
    if state != "in shutdown":
        virsh("shutdown", "--", name)
    print(f"Esperando a que «{name}» termine de apagarse…", flush=True)
    for _ in range(60):
        if virsh("domstate", "--", name).strip() == "shut off":
            return
        time.sleep(2)
    raise ValueError("La VM sigue encendida. Apágala desde el invitado y vuelve a ejecutar el script.")


def image_info(path, *flags):
    return json.loads(run("qemu-img", "info", *flags, "--output=json", str(path)))


def check_domain_state(name):
    if virsh("domstate", "--", name).strip() != "shut off":
        raise ValueError(f"«{name}» debe estar apagada.")
    saved = virsh("list", "--all", "--with-managed-save", "--name").splitlines()
    if name in saved:
        raise ValueError("La VM tiene un estado guardado. Reanúdala y apágala antes de modificar el disco.")
    if virsh("checkpoint-list", "--name", "--", name).strip():
        raise ValueError("La VM tiene puntos de control de libvirt que referencian su almacenamiento.")


def check_image(path, driver):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"El origen debe ser un archivo regular: {path}")
    chain = image_info(path, "--backing-chain")
    if chain[0]["format"] != driver or driver not in {"qcow2", "raw"}:
        raise ValueError("Se admiten imágenes QCOW2 y raw que coincidan con el formato configurado en libvirt.")
    for image in chain:
        if image.get("format-specific", {}).get("data", {}).get("data-file"):
            raise ValueError("La imagen usa un archivo de datos externo, además de su cadena de respaldo.")
        if image["format"] not in {"qcow2", "raw"} or not Path(image["filename"]).is_file():
            raise ValueError("La cadena debe contener únicamente archivos locales QCOW2 o raw.")
    return chain


def snapshot_metadata(name):
    names = virsh("snapshot-list", "--name", "--topological", "--", name).strip().splitlines()
    if not names:
        return [], None
    current = virsh("snapshot-current", "--name", "--", name).strip()
    snapshots = [virsh("snapshot-dumpxml", "--security-info", "--", name, snapshot) for snapshot in names]
    return snapshots, current


def replace_paths(root, paths):
    for entry in root.iter("source"):
        path = entry.get("file")
        if path is not None and Path(path).resolve() in paths:
            entry.set("file", str(paths[Path(path).resolve()]))


def define_snapshots(name, snapshots, current, paths, directory):
    for index, snapshot in enumerate(snapshots):
        root = ET.fromstring(snapshot)
        replace_paths(root, paths)
        xml = Path(directory) / f"snapshot-{index}.xml"
        ET.ElementTree(root).write(xml, encoding="utf-8")
        flags = ["--current"] if root.findtext("name") == current else []
        run(*VIRSH, "snapshot-create", "--redefine", *flags, "--", name, str(xml), capture=False)


def check_references(source, selected_name=None, selected_target=None):
    persistent = set(virsh("list", "--all", "--persistent", "--name").splitlines())
    for name in virsh("list", "--all", "--name").strip().splitlines():
        # El XML activo incluye la cadena de respaldo cuando libvirt la conoce.
        domains = [domain_xml(name)]
        if name in persistent and virsh("domstate", "--", name).strip() != "shut off":
            domains.append(domain_xml(name, "--inactive"))
        for domain in domains:
            for disk in file_disks(domain):
                target = disk.find("target")
                if name == selected_name and target is not None and target.get("dev") == selected_target:
                    continue
                entry = disk.find("source[@file]")
                if entry is None:
                    continue
                path = Path(entry.get("file"))
                if path.exists() and os.path.samefile(source, path):
                    raise ValueError(f"El disco también está asignado a «{name}».")
                if not path.is_file() or disk.find("driver[@type='qcow2']") is None:
                    continue
                for layer in image_info(path, "--force-share", "--backing-chain"):
                    backing_path = Path(layer["filename"])
                    if backing_path.exists() and os.path.samefile(source, backing_path):
                        raise ValueError(f"El disco es parte de la cadena de almacenamiento de «{name}».")
        if selected_name is None:
            snapshots, _ = snapshot_metadata(name)
            for snapshot in snapshots:
                root = ET.fromstring(snapshot)
                for entry in root.iter("source"):
                    filename = entry.get("file")
                    if filename and Path(filename).exists() and os.path.samefile(source, filename):
                        raise ValueError(f"Un snapshot de «{name}» todavía referencia {source}.")
                for disk in root.iter("disk"):
                    entry = disk.find("source[@file]")
                    if entry is None or disk.find("driver[@type='qcow2']") is None:
                        continue
                    path = Path(entry.get("file"))
                    if not path.is_file():
                        continue
                    for layer in image_info(path, "--force-share", "--backing-chain"):
                        backing_path = Path(layer["filename"])
                        if backing_path.exists() and os.path.samefile(source, backing_path):
                            raise ValueError(f"Un snapshot de «{name}» depende de {source}.")


def qemu_identity():
    capabilities = ET.fromstring(virsh("capabilities"))
    label = capabilities.findtext("host/secmodel[model='dac']/baselabel[@type='kvm']")
    if not label:
        raise ValueError("Libvirt no informó el usuario y grupo del proceso QEMU.")
    uid, gid = label.split(":", 1)
    return int(uid), int(gid)


def grow(path, driver, size):
    run("qemu-img", "resize", "-f", driver, str(path), str(size), capture=False)
    if image_info(path)["virtual-size"] != size:
        raise ValueError(f"No se pudo verificar el nuevo tamaño de {path}.")


def selected_source(domain, target):
    for disk in file_disks(domain):
        device = disk.find("target")
        if device is not None and device.get("dev") == target:
            return disk.find("source[@file]")
    return None


def check_selected_source(domain, target, source):
    entry = selected_source(domain, target)
    if entry is None or Path(entry.get("file")).resolve() != source:
        raise ValueError("Cambió la ruta del disco en libvirt. Ejecuta de nuevo el script.")
    return entry


def relocate(name, target, chain, destination, size):
    uid, gid = qemu_identity()
    sources = [Path(image["filename"]).resolve(strict=True) for image in chain]
    paths = {source: destination.parent / source.name for source in sources}
    if len(set(paths.values())) != len(paths) or set(paths.values()) & set(sources):
        raise ValueError("Las rutas de la cadena colisionan en el destino.")
    for path in paths.values():
        if os.path.lexists(path):
            raise ValueError(f"Ya existe un archivo con ese nombre: {path}")
    required = sum(source.stat().st_blocks * 512 for source in sources)
    available = shutil.disk_usage(destination.parent).free
    if available < required:
        raise ValueError(
            f"Falta espacio en {destination.parent}: se necesitan {required / GIB:.2f} GiB "
            f"y hay {available / GIB:.2f} GiB. Elige otro directorio."
        )
    snapshots, current_snapshot = snapshot_metadata(name)
    with tempfile.TemporaryDirectory(prefix=".migrar-kvm-", dir=destination.parent) as directory:
        print("Copiando y verificando el disco…", flush=True)
        staging = {source: Path(directory) / source.name for source in sources}
        for source, staged in staging.items():
            run("cp", "--sparse=always", "--", str(source), str(staged), capture=False)
            run("cmp", "--", str(source), str(staged), capture=False)
            os.chown(staged, uid, gid)
            staged.chmod(0o600)
        for index in range(len(sources) - 2, -1, -1):
            overlay = staging[sources[index]]
            backing = staging[sources[index + 1]]
            # Las copias de cada capa ya se verificaron byte a byte. Cambia
            # solo la referencia a su respaldo, ahora relativo al destino.
            run("qemu-img", "rebase", "-u", "-f", chain[index]["format"],
                "-F", chain[index + 1]["format"], "-b", backing.name, str(overlay), capture=False)
        top = staging[sources[0]]
        if len(chain) > 1:
            run("qemu-img", "compare", str(sources[0]), str(top), capture=False)
        if size > chain[0]["virtual-size"]:
            grow(top, chain[0]["format"], size)
        check_domain_state(name)
        domain = domain_xml(name, "--inactive", "--security-info")
        check_selected_source(domain, target, sources[0])
        original_xml = Path(directory) / "original.xml"
        ET.ElementTree(domain).write(original_xml, encoding="utf-8")
        replace_paths(domain, paths)
        xml = Path(directory) / "dominio.xml"
        ET.ElementTree(domain).write(xml, encoding="utf-8", xml_declaration=True)

        for source in reversed(sources):
            published = paths[source]
            os.link(staging[source], published)
            if Path("/sys/fs/selinux/enforce").exists():
                run("restorecon", str(published), capture=False)
        run(*VIRSH, "define", "--validate", "--", str(xml), capture=False)
        try:
            define_snapshots(name, snapshots, current_snapshot, paths, directory)
        except (OSError, ET.ParseError, subprocess.CalledProcessError, KeyboardInterrupt):
            print("No se actualizaron todos los snapshots. Restaurando las referencias originales.")
            run(*VIRSH, "define", "--validate", "--", str(original_xml), capture=False)
            define_snapshots(name, snapshots, current_snapshot, {}, directory)
            raise

    updated = domain_xml(name, "--inactive")
    entry = selected_source(updated, target)
    if entry is None or Path(entry.get("file")) != destination:
        raise ValueError("No se pudo verificar la nueva ruta en libvirt. Se conservaron ambas imágenes.")
    actual_chain = image_info(destination, "--backing-chain")
    if [Path(image["filename"]).resolve() for image in actual_chain] != list(paths.values()):
        raise ValueError("No se pudo verificar la cadena trasladada. Se conservaron las imágenes originales.")
    return sources


def manage(default_directory):
    name, disk = select_disk()
    target = disk.find("target").get("dev")
    source = disk_path(disk).resolve(strict=True)
    if disk_path(disk).is_symlink():
        raise ValueError("El disco configurado usa un enlace simbólico. Selecciona una imagen con ruta directa.")
    driver = disk.find("driver")
    if driver is None or driver.get("type") not in {"qcow2", "raw"}:
        raise ValueError("Selecciona un disco QCOW2 o raw con formato explícito en libvirt.")
    driver = driver.get("type")
    current = capacity_bytes(name, target)
    print(f"Capacidad actual: {current / GIB:.2f} GiB")
    mode = select("Selecciona la operación", ["Trasladar y ampliar", "Solo trasladar", "Solo ampliar"])
    destination = source
    size = current
    if mode != 2:
        prompt = "Directorio de destino"
        if default_directory.is_dir():
            free = shutil.disk_usage(default_directory).free / GIB
            prompt += f" (Enter para {default_directory}, {free:.1f} GiB libres)"
        directory = input(f"{prompt}: ").strip()
        directory = Path(directory or default_directory).expanduser().resolve(strict=True)
        if not directory.is_dir():
            raise ValueError(f"El destino no es un directorio: {directory}")
        destination = directory / source.name
        if destination == source:
            raise ValueError("El disco ya está en ese directorio. Para ampliarlo, elige Solo ampliar.")
        if os.path.lexists(destination):
            raise ValueError(f"Ya existe un archivo con ese nombre: {destination}")
    if mode != 1:
        size = select_size(current)
    if destination == source and size == current:
        print("El disco ya tiene ese tamaño.")
        return

    print(f"VM: {name} | Disco: {target}")
    print(f"Origen: {source}")
    print(f"Destino: {destination}")
    print(f"Capacidad: {current / GIB:.2f} → {size / GIB:.2f} GiB")
    if not confirm("¿Aplicar los cambios? Si la VM está encendida, se solicitará su apagado normal"):
        raise SystemExit("Operación cancelada.")

    ensure_shut_off(name)
    check_domain_state(name)
    check_selected_source(domain_xml(name, "--inactive"), target, source)
    chain = check_image(source, driver)
    if chain[0]["virtual-size"] != current:
        raise ValueError("La capacidad cambió después de seleccionar el disco. Ejecuta de nuevo el script.")
    check_references(source, name, target)

    if destination == source:
        grow(source, driver, size)
    else:
        originals = relocate(name, target, chain, destination, size)
        print(f"Libvirt usa ahora {destination}.")
        print("Archivos originales:")
        for original in originals:
            print(f"  {original}")
        if confirm("¿Eliminar esos archivos originales para recuperar espacio?"):
            for original in originals:
                check_references(original)
            for original in originals:
                original.unlink()
            print("Archivos originales eliminados.")
        else:
            print(f"Imagen original conservada en {source}.")

    print(f"Capacidad del disco virtual: {size / GIB:.2f} GiB.")
    if size > current:
        print("Amplía la partición dentro del invitado para que pueda usar el espacio nuevo.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directorio", type=Path, default=DEFAULT_DIRECTORY,
                        help="directorio de destino sugerido para trasladar imágenes")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Ejecuta el script con sudo: sudo ./gestionar-disco-kvm.py\n")
    try:
        with Path(__file__).open("rb") as script:
            fcntl.flock(script, fcntl.LOCK_EX | fcntl.LOCK_NB)
            manage(args.directorio.expanduser())
    except BlockingIOError:
        parser.exit(1, "Ya hay otra ejecución del script en curso.\n")
    except (ValueError, OSError, KeyError, StopIteration, ET.ParseError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Error: {error}\n")
    except (EOFError, KeyboardInterrupt):
        parser.exit(130, "\nOperación cancelada.\n")


if __name__ == "__main__":
    main()
