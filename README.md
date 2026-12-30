# GPU passthrough para máquinas virtuales KVM

Este proyecto reúne herramientas para que una máquina virtual KVM/QEMU use una GPU física de forma «nativa». VFIO asigna el dispositivo PCI completo a la VM y el invitado lo controla con su propio controlador gráfico. Mientras la GPU está asignada, el anfitrión debe usar otra GPU, una consola independiente o acceso remoto. Esta modalidad dedica la tarjeta a una sola VM a la vez.

**Este proyecto fue hecho íntegramente con IA y probado en un MSI Raider GE66 12UHS** con openSUSE Slowroll y una NVIDIA GeForce RTX 3080 Ti Laptop. El passthrough se validó en una VM KVM con Windows 11 como invitado y los controladores NVIDIA más recientes disponibles al momento de la prueba, instalados dentro de la VM. Los scripts de asignación automática están orientados a NVIDIA con el controlador `nvidia` y, cuando existe, audio HDMI/DisplayPort con `snd_hda_intel`. El modelo validado es el del MSI. La selección PCI es configurable para probar otros equipos NVIDIA.

## Herramientas

| Script | Función |
| --- | --- |
| [detectar-pantalla.sh](gpu-passthrough/detectar-pantalla.sh) | Identifica a qué GPU está conectada cada pantalla mediante DRM y muestra su dirección PCI. |
| [gpu-passthrough.sh](gpu-passthrough/gpu-passthrough.sh) | Consulta el estado PCI, vincula la GPU y su audio a `vfio-pci` y los devuelve a sus controladores del anfitrión. |
| [grub-sin-nvidia.sh](gpu-passthrough/grub-sin-nvidia.sh) | Crea o retira una entrada de arranque BLS que bloquea los módulos gráficos NVIDIA y Nouveau. Es opcional. |
| [clonar-vm-passthrough.py](kvm-with-passthrough/clonar-vm-passthrough.py) | Clona una VM apagada con `virt-clone` y añade las funciones PCI seleccionadas al clon. |
| [configurar-looking-glass.py](kvm-with-passthrough/configurar-looking-glass.py) | Configura la memoria compartida entre invitado y anfitrión y SPICE local para entrada, portapapeles y audio. También permite redimensionar o retirar la configuración. |
| [iniciar-looking-glass.py](iniciar-looking-glass.py) | Inicia o reanuda una VM configurada y abre el cliente Looking Glass. Usa `--consola` para ver su registro. |
| [gestionar-disco-kvm.py](gestionar-disco-kvm.py) | Traslada o amplía imágenes QCOW2 o raw de libvirt. Usa `--directorio` para sugerir una ruta de destino y amplía la partición desde el invitado si cambiaste la capacidad. |

## Flujo de uso

1. Prepara un anfitrión Linux con KVM/QEMU, libvirt en `qemu:///system`, acceso a `virsh` y virtualización e IOMMU habilitadas en el firmware. Los scripts usan Bash o Python 3. El clonador requiere `virt-clone`, el gestor de discos requiere `qemu-img` y el desacople usa `fuser` cuando NVIDIA está cargado.
2. Ejecuta `./gpu-passthrough/detectar-pantalla.sh` y `./gpu-passthrough/gpu-passthrough.sh status`. Si hay varias GPU NVIDIA, añade `--gpu BDF` con la dirección completa de la tarjeta elegida. Usa la misma dirección al clonar, desacoplar y restaurar.
3. Con la VM apagada, revisa la copia con `./kvm-with-passthrough/clonar-vm-passthrough.py --previsualizar`. Ejecuta el clonador sin esa opción para crearla. También puedes agregar los dispositivos PCI manualmente mediante virt-manager.
4. Cierra las aplicaciones del anfitrión que usan la tarjeta. Desde una consola independiente de esa GPU, ejecuta `sudo ./gpu-passthrough/gpu-passthrough.sh detach`. Comprueba que las funciones seleccionadas aparezcan bajo `vfio-pci`. Luego arranca la VM e instala el controlador correspondiente en el invitado.
5. Si quieres ver el escritorio del invitado desde el anfitrión, configura [Looking Glass](kvm-with-passthrough/README.md#instalar-y-configurar-looking-glass) y usa `./iniciar-looking-glass.py`. Para recuperar la tarjeta en Linux, apaga la VM por completo y ejecuta `sudo ./gpu-passthrough/gpu-passthrough.sh restore` desde un arranque que permita cargar NVIDIA.

Consulta la [guía de VFIO](gpu-passthrough/README.md) para el desacople, la recuperación y el arranque BLS. La [guía de KVM y Looking Glass](kvm-with-passthrough/README.md) describe la configuración de libvirt y del invitado. El [estudio de Open-IOV](RTX3080TI-patch/README.md) documenta una propuesta experimental para la RTX 3080 Ti Laptop y sus pruebas pendientes.
