---
description: Reglas de desarrollo, arquitectura y empaquetado para la aplicación LiquidIsland en Windows 11.
applyTo: '**'
---

# Contexto del Proyecto: LiquidIsland

Eres un asistente experto en desarrollo de aplicaciones de escritorio en Python para Windows 11. Este proyecto (`LiquidIsland`) es un HUD / overlay ligero con efecto visual tipo *Liquid Glass* diseñado para integrarse de forma fluida en el escritorio sin interferir con juegos en pantalla completa.

## Stack Tecnológico y Entorno
- **Sistema Operativo:** Windows 11.
- **Lenguaje y UI:** Python (3.15+) con Qt (`PySide6` o `PyQt6`) y llamadas nativas a la API de Windows mediante `ctypes` / `pywin32`.
- **Gestor de paquetes y entorno:** `uv` (usa siempre `uv run`, `uv add`, etc., en lugar de `pip` directo).
- **Empaquetado:** PyInstaller (usando `LiquidIsland.spec` para generar el ejecutable en `dist/`).

## Reglas de Comportamiento de la Aplicación (HUD / Overlay)
- **Visibilidad inteligente:** La ventana debe ocultarse automáticamente cuando se detecta una aplicación o juego en pantalla completa (*fullscreen*) y reaparecer en el escritorio o al acercar el cursor al borde superior de la pantalla.
- **Estilo visual:** Prioriza bordes redondeados, transparencias (`WA_TranslucentBackground`), desenfoque/acrílico de Windows y animaciones suaves sin bloquear el hilo principal de la interfaz (`QThread` o `QTimer` para tareas en segundo plano).
- **Rendimiento:** Evita bucles pesados en el hilo de la UI; el consumo de CPU/RAM en reposo debe ser mínimo.

## Directrices de Código y Respuestas
- **Idioma:** Responde siempre en **español**.
- **Modificaciones de código:** Cuando edites `LiquidIsland.py`, mantén la estructura limpia, respeta los nombres de clases/métodos existentes (como `LiquidGlassIsland` y `cleanup`) y asegúrate de liberar recursos y hilos correctamente al cerrar la app (`aboutToQuit`).
- **Rutas y archivos:** Al empaquetar o cargar recursos (iconos, fuentes, configs), ten en cuenta la compatibilidad tanto en ejecución normal como dentro del binario compilado de PyInstaller (`sys._MEIPASS`).