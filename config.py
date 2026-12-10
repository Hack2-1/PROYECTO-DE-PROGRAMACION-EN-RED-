"""Configuracion central: variables de entorno, IP/MAC en LAN, roles y umbrales."""

import os
import re
import socket
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _cargar_env(ruta):
    if not os.path.exists(ruta):
        return
    with open(ruta, "r", encoding="utf-8") as archivo:
        for linea in archivo:
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            clave = clave.strip()
            valor = valor.strip().strip('"').strip("'")
            os.environ.setdefault(clave, valor)


_cargar_env(os.path.join(BASE_DIR, ".env"))


def normalizar_mac(texto):
    """Normaliza una direccion MAC a formato aa:bb:cc:dd:ee:ff o devuelve cadena vacia."""
    if not texto:
        return ""
    limpia = re.sub(r"[^0-9a-fA-F]", "", str(texto)).lower()
    if len(limpia) != 12 or limpia == "000000000000":
        return ""
    return ":".join(limpia[i : i + 2] for i in range(0, 12, 2))


def obtener_mac_local():
    """Obtiene la direccion MAC fisica principal de esta computadora (Linux/Windows/Mac)."""
    try:
        red_sys = "/sys/class/net"
        if os.path.isdir(red_sys):
            ifaces = sorted(
                os.listdir(red_sys),
                key=lambda n: (
                    0 if n.startswith(("wl", "en", "eth")) else 1,
                    n,
                ),
            )
            for iface in ifaces:
                if iface.startswith(("lo", "virbr", "docker", "veth", "br-", "tun")):
                    continue
                ruta_addr = os.path.join(red_sys, iface, "address")
                if os.path.exists(ruta_addr):
                    with open(ruta_addr, "r", encoding="utf-8") as f:
                        mac = normalizar_mac(f.read().strip())
                    if mac:
                        return mac
    except OSError:
        pass

    nodo_hw = uuid.getnode()
    mac_uuid = ":".join(f"{(nodo_hw >> shift) & 0xff:02x}" for shift in range(40, -1, -8))
    return normalizar_mac(mac_uuid)


def obtener_ips_lan():
    """Devuelve todas las IPs privadas reales de esta PC (Wi-Fi / Ethernet / Hotspot)."""
    ips = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            ips.append(ip)
    except OSError:
        pass
    finally:
        sock.close()

    try:
        with open("/proc/net/fib_trie", "r", encoding="utf-8") as f:
            lineas = [ln.strip() for ln in f]
        for idx, ln in enumerate(lineas):
            if ln == "/32 host LOCAL" and idx > 0 and lineas[idx - 1].startswith("|-- "):
                cand = lineas[idx - 1][4:].strip()
                if (
                    cand
                    and not cand.startswith("127.")
                    and not cand.startswith("192.168.122.")
                    and cand not in ips
                ):
                    ips.append(cand)
    except OSError:
        pass
    ips.sort(key=lambda x: (0 if x.startswith("192.168.") else 1, x))
    return ips


def obtener_ip_lan():
    ips = obtener_ips_lan()
    return ips[0] if ips else "127.0.0.1"


def obtener_mac_por_ip(ip):
    """Consulta la tabla ARP del kernel (/proc/net/arp) para obtener la MAC real de una IP en la LAN."""
    ip_txt = str(ip or "").strip()
    if not ip_txt:
        return ""
    if ip_txt == "127.0.0.1" or ip_txt in obtener_ips_lan():
        return obtener_mac_local()
    try:
        with open("/proc/net/arp", "r", encoding="utf-8") as archivo:
            next(archivo, None)  # saltar cabecera
            for linea in archivo:
                partes = linea.split()
                if len(partes) >= 4 and partes[0] == ip_txt:
                    mac = normalizar_mac(partes[3])
                    if mac:
                        return mac
    except OSError:
        pass
    return ""


def _entero(nombre, defecto):
    try:
        return int(os.environ.get(nombre, defecto))
    except ValueError:
        return defecto


def _flotante(nombre, defecto):
    try:
        return float(os.environ.get(nombre, defecto))
    except ValueError:
        return float(defecto)


def _ruta(nombre, defecto):
    ruta = os.environ.get(nombre, defecto)
    return ruta if os.path.isabs(ruta) else os.path.join(BASE_DIR, ruta)


IP_LAN_DETECTADA = obtener_ip_lan()
MAC_LOCAL_DETECTADA = obtener_mac_local()
HOST = os.environ.get("BITACORA_HOST", "0.0.0.0")
PUERTO = _entero("BITACORA_PORT", 8443)
PUERTO_WEB = _entero("WEB_PORT", 40000)
URL_SERVIDOR_DEFECTO = os.environ.get("BITACORA_URL", f"https://{IP_LAN_DETECTADA}:{PUERTO}")

RUTA_CERTIFICADO = _ruta("RUTA_CERTIFICADO", "certificado.pem")
RUTA_LLAVE = _ruta("RUTA_LLAVE", "llave.pem")
RUTA_INCIDENCIAS = _ruta("RUTA_INCIDENCIAS", "incidencias.json")
RUTA_ALERTAS = _ruta("RUTA_ALERTAS", "alertas_telegram.json")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_TIMEOUT = _entero("TELEGRAM_TIMEOUT", 5)
_crudos_admins = (
    os.environ.get("ADMIN_CHAT_IDS", "")
    + ","
    + os.environ.get("TELEGRAM_ADMIN_IDS", "")
    + ","
    + TELEGRAM_CHAT_ID
)
ADMIN_CHAT_IDS = {i.strip() for i in _crudos_admins.split(",") if i.strip()}
TELEGRAM_ADMIN_IDS = ADMIN_CHAT_IDS

# Claves API y Usuarios por Rol del Equipo 01
USUARIOS_SISTEMA = {
    "michael": {
        "clave": os.environ.get("CLAVE_MICHAEL", os.environ.get("CLAVE_EDDI", "michael123")),
        "nombre": "Michael",
        "rol": "admin_central",
        "api_key": "michael-admin-key",
    },
    "rodrigo": {
        "clave": os.environ.get("CLAVE_RODRIGO", "rodrigo123"),
        "nombre": "Rodrigo García",
        "rol": "monitoreo",
        "api_key": "rodrigo-agente-key",
    },
    "fernanda": {
        "clave": os.environ.get("CLAVE_FERNANDA", "fernanda123"),
        "nombre": "Fernanda",
        "rol": "soporte",
        "api_key": "fernanda-soporte-key",
    },
    "cajero": {
        "clave": os.environ.get("CLAVE_CAJERO", "caja123"),
        "nombre": "Cajero Mostrador",
        "rol": "cajero",
        "api_key": "caja-pos-key",
    },
}

_api_keys_base = "equipo01-lan,michael-admin-key,rodrigo-agente-key,fernanda-soporte-key,caja-pos-key"
_api_keys_env = os.environ.get("API_KEYS", _api_keys_base)
API_KEYS = {
    k.strip()
    for k in (_api_keys_env + "," + _api_keys_base).split(",")
    if k.strip() and k.strip().lower() != "ninguna"
}
WEB_CLAVE = os.environ.get("WEB_CLAVE", "equipo01").strip()

BOT_COMANDOS = os.environ.get("BOT_COMANDOS", "1").strip() not in ("0", "false", "no")
UMBRAL_ABIERTAS = _entero("UMBRAL_ABIERTAS", 3)

# Sistema de 3 niveles de umbrales realistas (Preventivo / Prioritario / Emergencia Critica)
UMBRAL_CPU_N1 = _flotante("UMBRAL_CPU_N1", 60.0)
UMBRAL_CPU_N2 = _flotante("UMBRAL_CPU_N2", 80.0)
UMBRAL_CPU_N3 = _flotante("UMBRAL_CPU_N3", 98.0)

UMBRAL_RAM_N1 = _flotante("UMBRAL_RAM_N1", 65.0)
UMBRAL_RAM_N2 = _flotante("UMBRAL_RAM_N2", 80.0)
UMBRAL_RAM_N3 = _flotante("UMBRAL_RAM_N3", 98.0)

UMBRAL_DISCO_N1 = _flotante("UMBRAL_DISCO_N1", 70.0)
UMBRAL_DISCO_N2 = _flotante("UMBRAL_DISCO_N2", 85.0)
UMBRAL_DISCO_N3 = _flotante("UMBRAL_DISCO_N3", 95.0)

UMBRAL_CPU = UMBRAL_CPU_N2
UMBRAL_RAM = UMBRAL_RAM_N2
UMBRAL_DISCO = UMBRAL_DISCO_N2

INTERVALO_MONITOR = _entero("INTERVALO_MONITOR", 15)
MONITOR_SERVIDOR = os.environ.get("MONITOR_SERVIDOR", "1").strip() not in ("0", "false", "no")


def umbrales_por_defecto():
    return {
        "cpu": {"nivel_1": UMBRAL_CPU_N1, "nivel_2": UMBRAL_CPU_N2, "nivel_3": UMBRAL_CPU_N3},
        "ram": {"nivel_1": UMBRAL_RAM_N1, "nivel_2": UMBRAL_RAM_N2, "nivel_3": UMBRAL_RAM_N3},
        "disco": {"nivel_1": UMBRAL_DISCO_N1, "nivel_2": UMBRAL_DISCO_N2, "nivel_3": UMBRAL_DISCO_N3},
        "intervalo_segundos": INTERVALO_MONITOR,
        "umbral_abiertas": UMBRAL_ABIERTAS,
    }
