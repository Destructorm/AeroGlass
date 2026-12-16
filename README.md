<p align="center">
  <img src="logo.png" alt="AeroGlass Logo" width="160" />
</p>

<h1 align="center">AeroGlass</h1>

<p align="center">
  HUD flotante minimalista para <strong>Windows 11</strong> con efecto cristal translúcido, controles multimedia en tiempo real y ocultación inteligente en juegos.
</p>

---

## Sobre el proyecto

**AeroGlass** es un proyecto personal creado por gusto y aprendizaje. Está en desarrollo activo y **se irá mejorando y ampliando poco a poco** con nuevas funciones y ajustes visuales.

## Características

- **Efecto cristal (*Acrylic Blur*):** Desenfoque translúcido nativo en Windows 11.
- **Control multimedia:** Muestra la canción y el artista actuales con controles de reproducción.
- **Color adaptativo:** El botón de reproducción, la barra de progreso y los deslizadores de volumen se tiñen gradualmente con el color dominante de la carátula.
- **Modo compacto:** Cuando no se reproduce música, el HUD se reduce a una píldora de una línea con la hora y el rendimiento del sistema. El botón «—» permite mantenerlo compacto y volver a expandirlo cuando quieras.
- **Cambio rápido de audio:** Selecciona la salida y la entrada de audio desde el botón superior, sin abrir la configuración de Windows.
- **Ajustes rápidos:** Abre el engranaje para elegir tema, mostrar el rendimiento del hardware, configurar métricas, opacidad y visibilidad del HUD; el clic derecho sigue disponible.
- **Ocultación inteligente:** El HUD compacto permanece visible fuera de aplicaciones a pantalla completa. Puedes ocultarlo desde Ajustes y mostrarlo acercando el ratón al centro del borde superior.
- **Monitor del sistema:** Activa «Mostrar rendimiento del hardware» en Ajustes para consultar uso y temperatura de CPU/GPU, memoria, disco, red y tiempo de actividad. Las temperaturas se leen desde LibreHardwareMonitor/OpenHardwareMonitor; también se intenta ACPI para CPU y `nvidia-smi` para GPU NVIDIA. Si HWiNFO está abierto con *Shared Memory Support* habilitado, AeroGlass puede leer de ahí la temperatura de CPU sin iniciar HWiNFO. AeroGlass no solicita permisos de administrador automáticamente; si una temperatura requiere elevación y no hay otra fuente disponible, se indica como no disponible.
- **Ligero:** Ocupa solo 32MB de RAM (Win11) en uso.

## Idioma

La interfaz detecta el idioma configurado en Windows al iniciar. Actualmente se
traduce automáticamente al español o al inglés; si el idioma del sistema no es
compatible, se muestra en inglés.

## Licencias de terceros

El lector integrado de temperaturas utiliza LibreHardwareMonitor 0.9.6,
distribuido bajo MPL-2.0. El ejecutable incluye la licencia y los avisos de sus
dependencias en `licenses/`; el código fuente del lector está en
[`TemperatureReader/`](./TemperatureReader/) y el del proveedor en
[LibreHardwareMonitor v0.9.6](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/tree/v0.9.6).
El lector auxiliar se ejecuta sin elevación; AeroGlass no solicita permisos de
administrador automáticamente. HWiNFO Shared Memory es una fuente opcional;
AeroGlass no instala ni inicia HWiNFO. Si no hay un sensor compatible accesible
sin elevación, la temperatura se indica como no disponible. Para compilar desde
`AeroGlass.spec`, se requiere el SDK de .NET y
se necesita el .NET Framework 4.7.2 o posterior en el sistema de destino.

## Uso

### Ejecutable (`.exe`)
1. Descarga `AeroGlass.exe` desde la sección [**Releases**](https://github.com/Destructorm/AeroGlass/releases).
2. Ejecútalo directamente (opcional: añade un acceso directo en `shell:startup` para iniciarlo con Windows).
