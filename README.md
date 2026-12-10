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
- **Ocultación inteligente:** Visible en el escritorio o al deslizar el ratón por el borde superior central; se oculta automáticamente al abrir juegos o apps a pantalla completa.
- **Monitor del sistema:** Activa «PC» en el panel superior para consultar uso y temperatura de CPU/GPU, memoria, disco, red y tiempo de actividad. Las temperaturas se leen desde LibreHardwareMonitor/OpenHardwareMonitor; también se intenta ACPI para CPU y `nvidia-smi` para GPU NVIDIA. Si no hay sensores compatibles, se indica como no disponible.
- **Ligero:** Ocupa solo 32MB de RAM (Win11) en uso.

## Idioma

La interfaz detecta el idioma configurado en Windows al iniciar. Actualmente se
traduce automáticamente al español o al inglés; si el idioma del sistema no es
compatible, se muestra en inglés.

## Uso

### Ejecutable (`.exe`)
1. Descarga `AeroGlass.exe` desde la sección [**Releases**](https://github.com/Destructorm/AeroGlass/releases).
2. Ejecútalo directamente (opcional: añade un acceso directo en `shell:startup` para iniciarlo con Windows).
