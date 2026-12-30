# KVM con GPU passthrough y Looking Glass

Esta carpeta contiene dos scripts para las máquinas virtuales persistentes de la conexión de libvirt `qemu:///system`. El primero clona una VM y le asigna una GPU NVIDIA seleccionada del anfitrión. El segundo instala el cliente Looking Glass en Linux y configura la memoria compartida y SPICE local para una VM que ya tenga una GPU PCI asignada.

## Clonar una VM con GPU passthrough

Necesitas Python 3, `virsh`, `virt-clone` y acceso de lectura y escritura al almacenamiento de libvirt. Apaga por completo la VM de origen. Si tiene un estado guardado, reanúdala y apágala desde el invitado antes de clonarla.

Desde la raíz del proyecto, revisa primero cómo quedaría la copia:

```bash
./kvm-with-passthrough/clonar-vm-passthrough.py --previsualizar
```

Si hay una sola VM persistente, el script la selecciona directamente. Si hay varias, muestra una lista numerada. La previsualización imprime el XML que generaría `virt-clone`.

Si el almacenamiento de origen requiere privilegios de administrador, ejecuta el clonador con `sudo`:

```bash
sudo ./kvm-with-passthrough/clonar-vm-passthrough.py
```

El nombre de la copia incluye un sufijo con la dirección PCI de la GPU. Si ya existe, el script añade un número. La copia obtiene discos escribibles propios, un UUID y direcciones MAC nuevos, y su propio archivo de variables UEFI si la VM original lo tiene. Los medios de solo lectura, como un ISO, pueden seguir apuntando al mismo archivo.

El clonador usa la misma detección PCI que el script de VFIO. Si hay varias GPU NVIDIA, añade `--gpu BDF` con la dirección PCI completa que muestra `lspci -Dnn`. Se añade el audio HDMI/DisplayPort NVIDIA de la misma ranura si está presente. El script comprueba los grupos IOMMU y conserva la consola virtual para instalar los controladores y diagnosticar el arranque.

Antes de iniciar la copia, prepara la GPU y comprueba que las funciones seleccionadas estén vinculadas a `vfio-pci`. La VM usa la asignación manual del controlador descrita en la [guía de GPU passthrough](../gpu-passthrough/README.md). Si el invitado usa BitLocker con un TPM virtual, ten a mano la clave de recuperación. La copia obtiene un TPM virtual nuevo.

## Instalar y configurar Looking Glass

Ejecuta el configurador desde tu usuario de escritorio. Pedirá `sudo` para instalar el paquete y aplicar la configuración de libvirt y del sistema. Si el cliente falta y `zypper` está disponible, lo instala desde los repositorios habilitados. En otras distribuciones, instala el cliente con el método disponible en tu sistema y comprueba que `looking-glass-client` esté en `PATH`.

Para instalar solamente el cliente:

```bash
./kvm-with-passthrough/configurar-looking-glass.py --solo-instalar
```

Para usar el menú interactivo, apaga por completo la VM y ejecuta el script sin argumentos:

```bash
./kvm-with-passthrough/configurar-looking-glass.py
```

La opción **Configurar una VM** aplica también `<cpu mode="host-passthrough" check="none" migratable="off"/>`. Conserva la topología, NUMA y las políticas de extensiones existentes. Así Windows puede acceder a las características de CPU que el anfitrión y KVM exponen, lo que puede ayudar a diagnosticar el aviso «Unsupported CPU» de Autodesk Fusion. Puedes comprobar las extensiones visibles en el invitado con `Coreinfo64.exe -f`. Este modo limita la migración entre anfitriones con procesadores distintos.

El menú permite configurar una VM, cambiar la memoria de una VM configurada, retirar Looking Glass o instalar solo el cliente. Si hay varias VMs aptas para la operación, muestra un selector. Al configurar una VM nueva o cambiar la memoria, puedes elegir 32, 64, 128 o 256 MiB. Pulsa Enter en el selector de memoria para aceptar 32 MiB en una configuración nueva o conservar el tamaño actual en un ajuste.

Para la configuración inicial, el script identifica la GPU de cada VM a partir de la clase de sus dispositivos PCI asignados en Linux. Si el cliente aún falta, lo instala antes de aplicar los cambios.

La configuración añade un dispositivo `ivshmem-plain` y crea una regla de `systemd-tmpfiles` en `/etc/tmpfiles.d/`. Cada VM usa su propio archivo `/dev/shm/looking-glass-<UUID>`, propiedad de `root` y con acceso para el usuario de escritorio y la cuenta con la que libvirt ejecuta QEMU. Si SELinux está activo, la regla también aplica la etiqueta de almacenamiento compartido de QEMU. [Memoria compartida de Looking Glass](https://looking-glass.io/docs/B7/ivshmem_shm/)

Si QEMU muestra `can't open backing store … Permission denied` después de usar una versión anterior del script, apaga la VM y vuelve a elegir **Configurar una VM**. El script reutiliza su dispositivo IVSHMEM y actualiza los permisos del archivo.

Puedes revisar el XML de CPU, memoria compartida y SPICE, junto con el comando del cliente sin instalar ni cambiar nada:

```bash
./kvm-with-passthrough/configurar-looking-glass.py --previsualizar --memoria 64
```

Para configurar la memoria directamente desde la línea de comandos, usa `--memoria 32` para 1080p SDR, `--memoria 64` para 1440p SDR o `--memoria 128` para 4K SDR. También se admiten 256 MiB para 4K HDR. [Tabla de tamaños de Looking Glass](https://looking-glass.io/docs/B7/install_libvirt/#determining-memory)

### Instalar los controladores y Looking Glass Host en Windows

Inicia la VM con passthrough y abre PowerShell como administrador dentro de Windows.

**Controlador gráfico.** Descarga el instalador oficial que corresponda a la GPU asignada y a la versión de Windows del invitado. El siguiente ejemplo usa el instalador de NVIDIA. [Descargas de NVIDIA](https://www.nvidia.com/en-us/drivers/)

```powershell
$nvidiaInstaller = Read-Host 'Ruta completa del instalador .exe de NVIDIA'
Start-Process -FilePath $nvidiaInstaller.Trim('"') -Wait
```

**Controladores VirtIO, si faltan.** Monta `virtio-win.iso` en el CD/DVD virtual con virt-manager. Cambia `D:` si Windows le asignó otra letra. El MSI instala los controladores VirtIO del invitado, como los de red y almacenamiento. [Distribución oficial de VirtIO para Windows](https://github.com/virtio-win/virtio-win-pkg-scripts)

```powershell
Start-Process msiexec.exe -ArgumentList '/i "D:\virtio-win-gt-x64.msi"' -Wait
```

**Looking Glass Host e IVSHMEM.** Si el cliente Linux es **B7**, instala **B7** también en Windows. El paquete de WinGet instala Looking Glass Host con su controlador IVSHMEM incluido. Para otra versión del cliente Linux, usa la versión correspondiente del Host en las descargas oficiales. [Manifiesto WinGet de B7](https://github.com/microsoft/winget-pkgs/blob/master/manifests/g/gnif/LookingGlass/B7/gnif.LookingGlass.installer.yaml) · [Instalación del Host en Windows](https://looking-glass.io/docs/B7/install_host/) · [Descargas de Looking Glass](https://looking-glass.io/downloads)

```powershell
winget install --id gnif.LookingGlass --exact --version B7 --source winget
```

### Abrir Looking Glass con teclado, ratón, portapapeles y audio

1. Apaga Windows normalmente y ejecuta el configurador. Elige **Configurar una VM** aunque ya hayas configurado su memoria compartida. El script habilita SPICE en `127.0.0.1:5900`, el canal para el agente del portapapeles y el audio SPICE. Si varias VMs van a funcionar a la vez, asigna un puerto diferente a cada una con `--puerto-spice 5901` u otro puerto libre.
2. Inicia la VM. En Windows, instala [SPICE Guest Tools](https://www.spice-space.org/download.html) para el portapapeles y selecciona el dispositivo de sonido virtual como salida de audio. Asegúrate de que Looking Glass Host tenga una pantalla capturable.
3. **Cierra la ventana de la consola SPICE de la VM en virt-manager y deja la VM encendida.** Puedes mantener abierta la lista de máquinas de virt-manager. Si la consola y Looking Glass están conectados a la vez, Looking Glass puede mostrar imagen pero quedarse sin teclado ni ratón. Con la consola cerrada, ejecuta en Linux el comando que imprimió el configurador. Para obtener la ruta de memoria compartida a partir del nombre de tu VM:

   ```bash
   vm='NOMBRE-DE-LA-VM'
   vm_uuid=$(virsh -c qemu:///system domuuid "$vm")
   looking-glass-client \
     "app:shmFile=/dev/shm/looking-glass-${vm_uuid}" \
     spice:enable=yes \
     spice:host=127.0.0.1 \
     spice:port=5900 \
     spice:input=yes \
     spice:clipboard=yes \
     spice:audio=yes
   ```

4. Pulsa **Bloq Despl (Scroll Lock)** en Looking Glass para alternar la captura del teclado y el ratón. [Uso del cliente](https://looking-glass.io/docs/B7/usage/) · [Configuración de SPICE](https://looking-glass.io/docs/B7/install_libvirt/#keyboard-mouse-display-audio)

Si ya tenías ambos clientes abiertos y perdiste el control, cierra la consola de virt-manager y vuelve a abrir Looking Glass. Busca `INPUTS channel connected` en la terminal desde la que iniciaste el cliente para comprobar que el canal de entrada de SPICE está conectado.

Puedes comprobar la dirección y el puerto de la VM en ejecución con `virsh -c qemu:///system domdisplay "$vm" --type spice`.

### Looking Glass B7 sin monitor físico con Virtual Display Driver

Looking Glass Host B7 puede capturar un monitor de Virtual Display Driver (VDD) si Windows lo expone como una salida activa compatible con DXGI Desktop Duplication. Hay reportes de uso de este VDD con el Host B7. Comprueba la captura en tu VM antes de quitar VirtIO, porque depende del controlador gráfico y de la salida que Windows exponga. Usa el cliente y el Host B7 para este procedimiento. [Captura en B7](https://looking-glass.io/docs/B7/usage/#capture-interface) · [Reporte de uso con B7](https://forum.level1techs.com/t/idd-driver-builds-are-available/253115)

1. Dentro de Windows, abre PowerShell como administrador e instala la aplicación de control con WinGet.

   ```powershell
   winget install --id VirtualDrivers.Virtual-Display-Driver --exact --source winget
   ```

   El paquete WinGet 25.7.23 instala la aplicación portátil **VDD Control** y registra su alias. Cierra la terminal, abre una nueva sesión de PowerShell como administrador con el mismo usuario y ejecuta:

   ```powershell
   & 'VDD Control.exe'
   ```

   En VDD Control, usa la opción de instalación del controlador firmado. También puedes abrir **Virtual Driver Control** desde las publicaciones oficiales e instalar el controlador desde **Dashboard**. Comprueba que el adaptador virtual aparezca en **Administrador de dispositivos → Adaptadores de pantalla** antes de buscar el XML. Si solo ejecutaste WinGet, la carpeta `C:\VirtualDisplayDriver` todavía puede faltar. [Manifiesto WinGet](https://github.com/microsoft/winget-pkgs/blob/master/manifests/v/VirtualDrivers/Virtual-Display-Driver/25.7.23/VirtualDrivers.Virtual-Display-Driver.installer.yaml) · [Publicaciones de VDD](https://github.com/VirtualDrivers/Virtual-Display-Driver/releases)

2. Copia el nombre exacto de la GPU asignada desde **Administrador de dispositivos → Adaptadores de pantalla**. En el cuadro inferior de Virtual Driver Control, escribe este comando y pulsa **Enter**. Conserva las comillas si el nombre contiene espacios.

   ```text
   SETGPU "NOMBRE EXACTO DE LA GPU"
   ```

   Si todavía necesitas crear un monitor virtual, escribe `SETCOUNT 1` en el mismo cuadro. Puedes consultar los comandos de tu versión con `HELP`. La aplicación guarda la configuración en `vdd_settings.xml`. [Configuración de VDD](https://github.com/VirtualDrivers/Virtual-Display-Driver/wiki/How-to-configure-the-driver)

3. En **Configuración → Sistema → Pantalla** de Windows, extiende el escritorio a ese monitor y márcalo como pantalla principal. Empieza con 1920×1080 a 60 Hz en SDR. Reinicia Looking Glass Host y abre el cliente en Linux para comprobar que la imagen corresponde al monitor virtual.

4. Si B7 no captura el monitor, prueba el modo DXGI explícito. Crea o edita `C:\Program Files\Looking Glass (host)\looking-glass-host.ini`, agrega `capture=dxgi` a la sección `[app]` y reinicia el Host.

   ```ini
   [app]
   capture=dxgi
   ```

   Revisa `%ProgramData%\Looking Glass (host)\looking-glass-host.txt` para identificar el adaptador y la salida que B7 enumera. Si hace falta seleccionar una salida específica, usa `adapter` y `output` en la sección `[dxgi]` con los nombres del registro. Deja `adapter` sin fijar en la primera prueba, porque el nombre del adaptador de captura que ve DXGI puede diferir de la GPU de renderizado que elegiste en VDD. Si el Host sigue indicando `Failed to locate a valid output device`, conserva VirtIO mientras revisas que el monitor virtual esté activo. [Opciones DXGI de B7](https://looking-glass.io/docs/B7/usage/#dxgi-configuration-options) · [Registro del Host](https://looking-glass.io/docs/B7/faq/#where-is-the-log)

### Desactivar el adaptador de vídeo virtual

Cuando Looking Glass ya muestre el escritorio de Windows desde una pantalla que seguirá disponible sin VirtIO, puedes desactivar el adaptador de vídeo virtual. Esto evita mantener un segundo adaptador gráfico cuando la VM ya usa la GPU asignada.

1. Apaga Windows por completo. En virt-manager, abre los detalles de la VM y sustituye el bloque `<video>` del XML por:

   ```xml
   <video>
     <model type="none"/>
   </video>
   ```

2. Inicia la VM y comprueba que Looking Glass siga mostrando el escritorio. Conserva SPICE para el teclado, el ratón, el portapapeles y el audio.

La mejora de rendimiento depende de la carga y de cómo Windows utilizaba el adaptador virtual.

### Cambiar el tamaño o retirar Looking Glass de una VM

Apaga por completo la VM y elige **Cambiar la memoria de una VM** o **Retirar Looking Glass de una VM** en el menú. El script muestra un selector si hay varias VMs configuradas con Looking Glass.

El script actualiza el dispositivo IVSHMEM y recrea el archivo de memoria para que QEMU lo dimensione en el siguiente arranque. También puedes indicar el tamaño directamente con `--redimensionar`:

```bash
./kvm-with-passthrough/configurar-looking-glass.py --redimensionar 64
```

Para retirar Looking Glass de la VM, usa `--retirar`. El script elimina el dispositivo IVSHMEM y los archivos de memoria y de `systemd-tmpfiles` asociados a esa VM. El cliente Linux sigue disponible para las demás máquinas.

```bash
./kvm-with-passthrough/configurar-looking-glass.py --retirar
```

Añade `--previsualizar` a cualquiera de estos comandos para revisar el cambio antes de aplicarlo.
