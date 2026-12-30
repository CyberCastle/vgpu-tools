# GPU passthrough para NVIDIA

El script vincula una GPU NVIDIA y las funciones de audio HDMI/DisplayPort NVIDIA de la misma ranura PCI a `vfio-pci`. Los cambios se aplican en la sesión actual. Al restaurar, la GPU vuelve a `nvidia` y el audio a `snd_hda_intel`.

Si hay una sola GPU NVIDIA, el script la selecciona automáticamente. Si hay varias, usa `lspci -Dnn` o el detector de pantallas para identificarla. Añade `--gpu BDF` a cada comando, sustituyendo `BDF` por su dirección PCI completa. Por ejemplo, en el equipo de pruebas se usó `--gpu 0000:01:00.0`. Usa `./gpu-passthrough.sh dispositivos` para listar las funciones que se asignarán. El script exige que sus grupos IOMMU contengan únicamente las funciones seleccionadas. Si otra GPU sigue usando el módulo `nvidia`, `detach` se detiene para evitar descargar el controlador que la atiende.

## Identificar la GPU de la pantalla externa

Desde la carpeta `gpu-passthrough/`, ejecuta:

```bash
./detectar-pantalla.sh
```

El script consulta los conectores DRM de Linux sin `sudo`. Muestra las pantallas conectadas, el nombre del conector y la GPU que lo controla. Los conectores eDP, LVDS y DSI se identifican como salidas internas. Si aparecen varias pantallas externas, desconecta y vuelve a conectar la que quieres identificar y compara las salidas del script.

Haz la comprobación antes de ejecutar `detach`. Cuando la NVIDIA está asignada a `vfio-pci`, sus conectores dejan de estar disponibles para el diagnóstico del anfitrión.

## Preparar el anfitrión

1. Desde esta carpeta, consulta los controladores actuales:

    ```bash
    ./gpu-passthrough.sh status
    ```

2. Usa una pantalla conectada a otra GPU o ejecuta el script desde una sesión SSH ya probada. Usa `./detectar-pantalla.sh` para comprobar a qué GPU está conectada la pantalla externa. Al desacoplar la GPU, las salidas que dependan de ella dejarán de mostrar el escritorio del anfitrión.
3. Cierra aplicaciones que estén usando la NVIDIA, incluidas tareas CUDA y juegos. El script usa `fuser` (paquete `psmisc`) para detectar procesos con nodos de la NVIDIA abiertos antes del desacople. Si el escritorio sigue usando la NVIDIA, cierra la sesión gráfica antes de continuar y ejecuta el desacople desde SSH o desde una consola que use otra GPU.
4. Si el script no encuentra el grupo IOMMU, comprueba que la IOMMU esté habilitada en el firmware, por ejemplo mediante Intel VT-d o AMD-Vi.

## Asignar la GPU a la máquina virtual

Con la máquina virtual apagada, ejecuta:

```bash
sudo ./gpu-passthrough.sh detach
./gpu-passthrough.sh status
```

El estado debe mostrar `vfio-pci` en las funciones seleccionadas y ningún módulo NVIDIA cargado. `detach` descarga los módulos en orden de dependencia, sin forzar la retirada de módulos ocupados. Si dejas un monitor conectado a la NVIDIA y ya tienes acceso por otra GPU o por SSH, puedes autorizar la pérdida de esa salida con:

```bash
sudo ./gpu-passthrough.sh detach --aceptar-perder-pantalla
```

En virt-manager, abre los detalles de la máquina virtual, selecciona **Añadir hardware → Dispositivo host PCI** y agrega cada dirección que informó `./gpu-passthrough.sh dispositivos`. Para la asignación manual mediante estos scripts, comprueba que los dispositivos PCI en el XML usen `managed="no"`. Inicia la máquina virtual e instala en el invitado el controlador NVIDIA que corresponda.

## Devolver la GPU al anfitrión

Apaga por completo la máquina virtual y espera a que QEMU libere los dispositivos seleccionados. Luego ejecuta:

```bash
sudo ./gpu-passthrough.sh restore
./gpu-passthrough.sh status
```

Para cargar también los módulos gráficos y CUDA, usa `sudo ./gpu-passthrough.sh restore --cargar-modulos`. Esta opción carga `nvidia`, `nvidia_modeset`, `nvidia_uvm`, `nvidia_drm` y, si está instalado para el kernel en uso, `nvidia_peermem` para RDMA.

`status` distingue los módulos cargados en ese momento de los filtros que aparecen en la línea de arranque. Si `module_blacklist` bloquea alguno de los módulos solicitados, `restore` se detiene antes de cambiar los vínculos PCI. En ese caso, reinicia con la entrada habitual.

El estado debe mostrar `nvidia` para la GPU y `snd_hda_intel` para el audio. Si el escritorio no vuelve a detectar una salida de la NVIDIA, vuelve a iniciar la sesión gráfica. Si el cambio de controlador falla, el script intenta restaurar el estado previo. Puedes consultar los mensajes del kernel con `sudo journalctl -k -b -n 100`. Un reinicio del anfitrión vuelve a aplicar su configuración de arranque.

## Si el cambio de controlador se queda detenido

El script indica qué dispositivo está desvinculando o vinculando. Desde otra consola, ejecuta `./gpu-passthrough.sh status` y consulta los registros con `sudo journalctl -kf`. Una función puede aparecer sin controlador mientras el kernel procesa la operación. Evita ejecutar otro `detach` o `restore` mientras siga activo el primero.

Pulsa `Ctrl+C` una vez en la consola original para solicitar la cancelación. Si la llamada al kernel sigue pendiente, Bash puede tardar en iniciar la recuperación. Cuando termine el proceso, revisa `status`. Si alguna función sigue sin su controlador habitual, puedes ejecutar `sudo ./gpu-passthrough.sh restore` con la máquina virtual apagada.

Si el registro contiene `Attempting to remove device ... with non-zero usage count`, NVIDIA recibió la orden de retirada mientras aún tenía referencias activas. Si el intento anterior sigue bloqueado tras solicitar su cancelación, reinicia el anfitrión de forma normal antes de reintentar. Desde una TTY o por SSH, detén el gestor gráfico con `sudo systemctl stop display-manager.service` antes de ejecutar `detach`. Esto cierra las sesiones gráficas abiertas.

## Añadir una entrada de GRUB sin NVIDIA

En instalaciones de GRUB con entradas BLS, el script `grub-sin-nvidia.sh`
copia la entrada del arranque actual y añade el bloqueo de los módulos
NVIDIA y Nouveau a la copia. Conserva la entrada habitual y no cambia
la selección predeterminada guardada, el initramfs ni `/etc/kernel/cmdline`.

Desde esta carpeta y con el equipo arrancado con la entrada habitual:

```bash
sudo ./grub-sin-nvidia.sh install
```

Si el script no puede localizar las entradas o detectar la entrada activa mediante `bootctl`, indica el directorio BLS de tu sistema y el nombre del archivo de la entrada habitual:

```bash
sudo ./grub-sin-nvidia.sh install --directorio-bls /ruta/a/loader/entries --entrada ID-ENTRADA.conf
```

Usa el mismo directorio para `remove` si lo especificaste al instalar. Reinicia y selecciona la entrada cuyo título termina en **(sin NVIDIA)**.
Después consulta `./gpu-passthrough.sh status` y ejecuta
`sudo ./gpu-passthrough.sh detach` para vincular la GPU y su audio a VFIO.
Para volver a usar NVIDIA en el anfitrión, reinicia con la entrada habitual.
El kernel impide cargar los módulos NVIDIA durante el arranque alternativo.

La copia referencia el kernel, el initramfs y el snapshot del que se creó.
Tras actualizar el sistema, arranca primero con la nueva entrada habitual
y vuelve a ejecutar `install` para actualizar la copia. Si ya coincide con la entrada del arranque actual, el script lo indica y conserva el archivo.

Para quitar la entrada creada por el script, ejecuta el comando siguiente. Si la entrada ya no existe, el script lo indica y termina sin error.

```bash
sudo ./grub-sin-nvidia.sh remove
```
