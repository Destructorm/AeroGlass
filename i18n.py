from PyQt6.QtCore import QLocale


_TRANSLATIONS = {
    "es": {
        "ARCTIC": "ÁRTICO",
        "VIOLET": "VIOLETA",
        "EMERALD": "ESMERALDA",
        "AMBER": "ÁMBAR",
        "PINK": "ROSA",
        "NEON": "NEÓN",
        "Change color theme": "Cambiar diseño de color",
        "Show system information": "Mostrar información del sistema",
        "Audio devices": "Dispositivos de audio",
        "Output": "Salida",
        "Input": "Entrada",
        "Searching for audio devices…": "Buscando dispositivos de audio…",
        "No active devices found": "No se encontraron dispositivos activos",
        "Could not load audio devices: {error}": "No se pudieron cargar los dispositivos de audio: {error}",
        "Nothing playing": "Nada reproduciéndose",
        "Ready to control media": "Listo para controlar medios",
        "No title": "Sin título",
        "Unknown": "Desconocido",
        "Windows": "Windows",
        "General Windows volume": "Volumen general de Windows",
        "Volume of {name}": "Volumen de {name}",
        "Windows did not respond to media controls; retrying.": "Windows no respondió a los controles multimedia; reintentando.",
        "Could not start media controls: {error}": "No se pudo iniciar el control multimedia: {error}",
        "Media connection lost: {error}": "Se perdió la conexión multimedia: {error}",
        "No active audio session for {source}.": "No hay una sesión activa de audio para {source}.",
        "Windows did not detect an audio output device.": "Windows no detecta un dispositivo de salida de audio.",
        "Could not start Core Audio: {error}": "No se pudo iniciar Core Audio: {error}",
        "Error querying volume: {error}": "Error al consultar el volumen: {error}",
        "CPU": "CPU",
        "GPU": "GPU",
        "TEMP": "TEMP",
        "MEMORY": "MEMORIA",
        "DISK {drive}": "DISCO {drive}",
        "NETWORK": "RED",
        "UPTIME": "ENCENDIDO",
        "Measuring…": "Midiendo…",
        "N/A": "N/D",
        "{usage:.0f}% usage": "{usage:.0f}% uso",
        "No GPU detected.": "No se detectó una GPU.",
        "No GPU usage counters are available.": "No hay contadores de uso GPU disponibles.",
        "Usage of the busiest graphics engine.": "Uso del motor gráfico más ocupado.",
        "GPU usage is unavailable.": "Uso de GPU no disponible.",
        "Temperature sensor unavailable": "Sensor de temperatura no disponible",
        "CPU temperature sensor unavailable; a compatible sensor may be absent, require administrator privileges, or HWiNFO Shared Memory Support may be disabled.": "Sensor de temperatura de CPU no disponible; puede que no exista un sensor compatible, requiera permisos de administrador o que HWiNFO Shared Memory Support esté desactivado.",
        "Temperature: {temperature:.0f}°C": "Temperatura: {temperature:.0f}°C",
        "Settings": "Ajustes",
        "Exit AeroGlass": "Salir de AeroGlass",
        "Start with Windows": "Iniciar con Windows",
        "Hide compact HUD (show on top-center hover)": "Ocultar HUD compacto (mostrar al acercar el cursor arriba, al centro)",
        "Color theme": "Tema de color",
        "Show hardware performance": "Mostrar rendimiento del hardware",
        "Keep HUD compact": "Mantener HUD compacto",
        "Allow HUD expansion": "Permitir expandir el HUD",
        "Visible metrics": "Métricas visibles",
        "Glass opacity": "Opacidad del cristal",
        "Could not read startup setting: {error}": "No se pudo leer el inicio con Windows: {error}",
        "Could not update startup setting: {error}": "No se pudo actualizar el inicio con Windows: {error}",
        "{free} free ({percent:.0f}% used)": "{free} libres ({percent:.0f}% usado)",
        "Used: {used} of {total}": "Usado: {used} de {total}",
        "{days} d {hours} h": "{days} d {hours} h",
        "{hours} h {minutes} min": "{hours} h {minutes} min",
        "{minutes} min": "{minutes} min",
    }
}


def detect_language(locale_name: str | None = None) -> str:
    """Return the supported language matching a Qt locale, defaulting to English."""
    system_locale = locale_name if locale_name is not None else QLocale.system().name()
    language = system_locale.replace("-", "_").split("_", 1)[0].lower()
    return language if language in {"en", *_TRANSLATIONS} else "en"


LANGUAGE = detect_language()


def tr(message: str, **values: object) -> str:
    translated = _TRANSLATIONS.get(LANGUAGE, {}).get(message, message)
    return translated.format(**values) if values else translated
