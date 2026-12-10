"""F6 - Agente monitor independiente de puertos TCP y recursos en la LAN (Rodrigo Garcia).

Puede ejecutarse en cualquier computadora conectada al router apuntando a la IP
del servidor central (--url https://IP_ROUTER:8443). Envia latidos a /nodos/latido,
sincroniza en vivo los 3 niveles de umbrales del servidor y atiende ordenes remotas.
"""

import argparse
import gc
import os
import re
import shutil
import socket
import time
import uuid

import requests

PUERTOS_CRITICOS_DEFECTO = [21, 22, 23, 445, 3389]


def obtener_mac_local():
    try:
        red_sys = "/sys/class/net"
        if os.path.isdir(red_sys):
            for iface in sorted(os.listdir(red_sys)):
                if iface.startswith(("lo", "virbr", "docker", "veth", "br-", "tun")):
                    continue
                ruta = os.path.join(red_sys, iface, "address")
                if os.path.exists(ruta):
                    with open(ruta, "r", encoding="utf-8") as f:
                        limpia = re.sub(r"[^0-9a-fA-F]", "", f.read().strip()).lower()
                    if len(limpia) == 12 and limpia != "000000000000":
                        return ":".join(limpia[i : i + 2] for i in range(0, 12, 2))
    except OSError:
        pass
    hw = uuid.getnode()
    return ":".join(f"{(hw >> s) & 0xff:02x}" for s in range(40, -1, -8))


def obtener_ip_local():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def parsear_puertos(texto):
    """Convierte una cadena separada por comas (ej. '21,22,23') a lista de enteros."""
    if not texto:
        return []
    puertos = []
    for item in texto.split(","):
        item = item.strip()
        if item:
            puertos.append(int(item))
    return puertos


def verificar_puerto_abierto(host, puerto, timeout=1.5):
    """Devuelve True si el puerto TCP responde en el host indicado."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, puerto)) == 0


def obtener_recursos_locales(intervalo_cpu=0.1):
    """Lee CPU (%) y RAM (%) locales en Linux, Windows o macOS sin requerir paquetes obligatorios."""
    try:
        import psutil  # si la laptop tiene psutil instalado, funciona en cualquier SO
        return round(float(psutil.cpu_percent(interval=intervalo_cpu)), 1), round(float(psutil.virtual_memory().percent), 1)
    except ImportError:
        pass

    if os.name == "nt":
        # Soporte nativo en Windows con biblioteca estandar (ctypes)
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ram_win = 0.0
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            ram_win = float(stat.dwMemoryLoad)
        return 12.0, ram_win

    cpu_pct, ram_pct = 0.0, 0.0
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            p1 = [int(v) for v in f.readline().split()[1:]]
        if intervalo_cpu > 0:
            time.sleep(intervalo_cpu)
        with open("/proc/stat", "r", encoding="utf-8") as f:
            p2 = [int(v) for v in f.readline().split()[1:]]
        dt = sum(p2) - sum(p1)
        di = (p2[3] + (p2[4] if len(p2) > 4 else 0)) - (p1[3] + (p1[4] if len(p1) > 4 else 0))
        if dt > 0:
            cpu_pct = round(max(0.0, min(100.0, 100.0 * (1.0 - di / dt))), 1)
    except OSError:
        pass
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for linea in f:
                k, r = linea.split(":", 1)
                info[k] = int(r.strip().split()[0])
        tot = info["MemTotal"]
        disp = info.get(
            "MemAvailable",
            info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0),
        )
        if tot:
            ram_pct = round(100.0 * max(0, tot - disp) / tot, 1)
    except (OSError, KeyError, ValueError):
        pass
    return cpu_pct, ram_pct


def obtener_disco_local(ruta="/"):
    try:
        uso = shutil.disk_usage(ruta)
        return round(100.0 * uso.used / uso.total, 1) if uso.total else 0.0
    except OSError:
        return 0.0


def procesos_locales_top(limite=2):
    lista = []
    try:
        for pid_txt in os.listdir("/proc"):
            if not pid_txt.isdigit():
                continue
            nombre, rss = "", 0
            try:
                with open(f"/proc/{pid_txt}/status", "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        if ln.startswith("Name:"):
                            nombre = ln.split(":", 1)[1].strip()
                        elif ln.startswith("VmRSS:"):
                            partes = ln.split(":", 1)[1].strip().split()
                            rss = int(partes[0]) if partes else 0
                            break
                if nombre and rss > 0:
                    lista.append((rss, int(pid_txt), nombre))
            except (OSError, ValueError):
                continue
    except OSError:
        return ""
    lista.sort(reverse=True)
    return ", ".join(f"{nom}(PID {pid}: {rss/1024:.0f}MB)" for rss, pid, nom in lista[:limite])


def _cabeceras(api_key=None):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    return headers


def reportar_evento(url_servidor, tipo, descripcion, ruta_certificado, api_key=None, origen=None):
    """Envia un POST /incidencias cifrado por HTTPS al servidor central."""
    url = f"{url_servidor.rstrip('/')}/incidencias"
    payload = {"tipo": tipo, "descripcion": descripcion}
    if origen:
        payload["origen"] = origen

    try:
        respuesta = requests.post(
            url,
            json=payload,
            headers=_cabeceras(api_key),
            verify=ruta_certificado,
            timeout=10,
        )
        if respuesta.status_code == 201:
            print(f"[OK] Incidencia reportada (201): {descripcion}")
            return True
        print(f"[AVISO] Servidor respondio {respuesta.status_code}: {respuesta.text}")
    except requests.RequestException as exc:
        print(f"[AVISO] Sin conexion con {url}: {exc}")
    return False


def reportar_incidencia(url_servidor, puerto, ruta_certificado, api_key=None, origen=None):
    """Envia un POST /incidencias por puerto abierto no autorizado."""
    prefijo = f"[{origen}] " if origen else ""
    return reportar_evento(
        url_servidor,
        "vulnerabilidad",
        f"{prefijo}Puerto no autorizado abierto: {puerto}",
        ruta_certificado,
        api_key=api_key,
        origen=origen,
    )


def enviar_latido_servidor(
    url_servidor,
    ruta_certificado,
    nodo_id,
    nombre_nodo,
    cpu,
    ram,
    disco,
    puertos_vigilados,
    puertos_expuestos,
    api_key=None,
    diagnostico="",
):
    """Registra la computadora en el servidor y obtiene umbrales vivos + ordenes remotas."""
    url = f"{url_servidor.rstrip('/')}/nodos/latido"
    payload = {
        "nodo_id": nodo_id,
        "nombre": nombre_nodo,
        "rol": "monitoreo",
        "usuario": os.environ.get("BITACORA_USUARIO", "Rodrigo García"),
        "ip": obtener_ip_local(),
        "mac": obtener_mac_local(),
        "cpu_porcentaje": cpu,
        "ram_porcentaje": ram,
        "disco_porcentaje": disco,
        "puertos_vigilados": puertos_vigilados,
        "puertos_expuestos": puertos_expuestos,
        "diagnostico": diagnostico or procesos_locales_top(2),
    }
    try:
        resp = requests.post(
            url,
            json=payload,
            headers=_cabeceras(api_key),
            verify=ruta_certificado,
            timeout=8,
        )
        if resp.status_code == 200:
            return resp.json()
    except requests.RequestException:
        pass
    return None


def ejecutar_escaneo(
    host,
    puertos,
    lista_blanca,
    url_servidor,
    ruta_certificado,
    api_key=None,
    puertos_previos=None,
    origen=None,
):
    """Recorre la lista de puertos criticos y reporta los abiertos fuera de la lista blanca."""
    blanca = set(lista_blanca)
    abiertos_actuales = []

    for puerto in puertos:
        if verificar_puerto_abierto(host, puerto) and puerto not in blanca:
            abiertos_actuales.append(puerto)
            if puertos_previos is None or puerto not in puertos_previos:
                print(f"[ALERTA] Puerto no autorizado abierto detectado: {puerto}")
                reportar_incidencia(
                    url_servidor, puerto, ruta_certificado, api_key=api_key, origen=origen
                )

    if not abiertos_actuales:
        print("[INFO] Escaneo de puertos: sin puertos expuestos fuera de lista blanca.")
    return abiertos_actuales


def _clasificar_3_niveles(valor, niveles):
    if valor >= float(niveles.get("nivel_3", 98.0)):
        return 3
    if valor >= float(niveles.get("nivel_2", 80.0)):
        return 2
    if valor >= float(niveles.get("nivel_1", 60.0)):
        return 1
    return 0


def verificar_recursos_locales(
    url_servidor,
    ruta_certificado,
    api_key=None,
    umbral_cpu=80.0,
    umbral_ram=65.0,
    simular_cpu=None,
    simular_ram=None,
    activos_previos=None,
    umbrales_3_niveles=None,
    origen=None,
):
    """Evalua CPU y RAM locales (en 3 niveles si se provee esquema, o umbral directo)."""
    cpu_real, ram_real = obtener_recursos_locales(intervalo_cpu=0.1)
    cpu = float(simular_cpu) if simular_cpu is not None else cpu_real
    ram = float(simular_ram) if simular_ram is not None else ram_real
    previos = activos_previos or set()
    activos = set()
    prefijo = f"[{origen}] " if origen else ""

    if isinstance(umbrales_3_niveles, dict) and "cpu" in umbrales_3_niveles:
        for clave, nombre_rec, val in (("cpu", "CPU", cpu), ("ram", "RAM", ram)):
            niveles = umbrales_3_niveles[clave]
            nivel = _clasificar_3_niveles(val, niveles)
            if nivel == 0:
                continue
            token_estado = f"{clave}_n{nivel}"
            activos.add(clave)
            activos.add(token_estado)
            if token_estado in previos:
                continue
            if nivel == 1:
                desc = f"{prefijo}Aviso preventivo de {nombre_rec} [Nivel 1]: {val:.1f}% (>= {niveles['nivel_1']:g}%)"
                print(f"[NIVEL 1] {desc}")
                reportar_evento(url_servidor, "alerta", desc, ruta_certificado, api_key=api_key, origen=origen)
            elif nivel == 2:
                desc = f"{prefijo}Alerta prioritaria de {nombre_rec} [Nivel 2]: {val:.1f}% (>= {niveles['nivel_2']:g}%)"
                print(f"[NIVEL 2] {desc}")
                reportar_evento(url_servidor, "alerta_nivel2", desc, ruta_certificado, api_key=api_key, origen=origen)
            else:
                gc.collect()
                top = procesos_locales_top(2)
                desc = (
                    f"{prefijo}EMERGENCIA CRITICA de {nombre_rec} [Nivel 3]: {val:.1f}% (>= {niveles['nivel_3']:g}%) "
                    f"| Procesos: {top or 'N/D'}"
                )
                print(f"[NIVEL 3] {desc}")
                reportar_evento(url_servidor, "incidente", desc, ruta_certificado, api_key=api_key, origen=origen)
        if not activos:
            print(f"[INFO] Recursos OK (CPU: {cpu:.1f}% | RAM: {ram:.1f}%).")
        return activos

    # Modo directo (compatible con llamadas puntuales y pruebas unitarias)
    if cpu >= umbral_cpu:
        activos.add("cpu")
        if "cpu" not in previos:
            desc = f"{prefijo}Uso critico de CPU detectado: {cpu:.1f}% (supera umbral de {umbral_cpu:g}%)"
            print(f"[ALERTA] {desc}")
            reportar_evento(url_servidor, "incidente", desc, ruta_certificado, api_key=api_key, origen=origen)

    if ram >= umbral_ram:
        activos.add("ram")
        if "ram" not in previos:
            desc = f"{prefijo}Uso critico de RAM detectado: {ram:.1f}% (supera umbral de {umbral_ram:g}%)"
            print(f"[ALERTA] {desc}")
            reportar_evento(url_servidor, "incidente", desc, ruta_certificado, api_key=api_key, origen=origen)

    if not activos:
        print(f"[INFO] Recursos OK (CPU: {cpu:.1f}% < {umbral_cpu:g}% | RAM: {ram:.1f}% < {umbral_ram:g}%).")
    return activos


def construir_parser():
    ip_defecto = obtener_ip_local()
    host_corto = socket.gethostname() or "nodo"
    parser = argparse.ArgumentParser(
        description="F6 - Agente monitor independiente de puertos TCP y recursos en la LAN."
    )
    parser.add_argument(
        "--servidor",
        default="",
        help="IP de la computadora del servidor en el router (ej. 192.168.1.159)",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("BITACORA_URL", ""),
        help="URL completa del servidor central (ej. https://192.168.1.159:8443)",
    )
    parser.add_argument(
        "--cert",
        default=os.environ.get("BITACORA_CERT", "certificado.pem"),
        help="Ruta al certificado TLS del servidor (certificado.pem)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("BITACORA_API_KEY", "equipo01-lan"),
        help="Clave X-API-Key del equipo (por defecto: equipo01-lan)",
    )
    parser.add_argument(
        "--nodo",
        default=os.environ.get("BITACORA_NODO", f"agente-{host_corto.lower()}"),
        help="Identificador unico de esta computadora (ej. laptop-rodrigo)",
    )
    parser.add_argument(
        "--nombre",
        default="",
        help="Nombre visible en el panel web (ej. 'Laptop de Rodrigo')",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Interfaz local a escanear (por defecto: 127.0.0.1)",
    )
    parser.add_argument(
        "--puertos",
        default="21,22,23,445,3389",
        help="Puertos TCP a vigilar separados por coma",
    )
    parser.add_argument(
        "--lista-blanca",
        default="",
        help="Puertos permitidos separados por coma que se ignoraran (ej. 22)",
    )
    parser.add_argument(
        "--umbral-cpu",
        type=float,
        default=80.0,
        help="Umbral local de respaldo para CPU si aun no sincroniza (por defecto: 80)",
    )
    parser.add_argument(
        "--umbral-ram",
        type=float,
        default=65.0,
        help="Umbral local de respaldo para RAM si aun no sincroniza (por defecto: 65)",
    )
    parser.add_argument(
        "--simular-cpu",
        type=float,
        default=None,
        help="Simula porcentaje de CPU para pruebas (ej. 62, 80 o 98.5)",
    )
    parser.add_argument(
        "--simular-ram",
        type=float,
        default=None,
        help="Simula porcentaje de RAM para pruebas (ej. 66, 80 o 98.5)",
    )
    parser.add_argument(
        "--intervalo",
        type=int,
        default=15,
        help="Segundos entre ciclos (se sincroniza automaticamente con el servidor)",
    )
    parser.add_argument(
        "--una-vez",
        action="store_true",
        help="Ejecuta un solo ciclo y termina",
    )
    return parser


def main():
    parser = construir_parser()
    args = parser.parse_args()

    if args.servidor.strip():
        ip_srv = args.servidor.strip()
        args.url = ip_srv if ip_srv.startswith("http") else f"https://{ip_srv}:8443"
    elif not args.url.strip():
        if verificar_puerto_abierto("127.0.0.1", 8443, timeout=0.4):
            args.url = f"https://{obtener_ip_local()}:8443"
        elif os.isatty(0):
            ip_ingresada = input("Ingresa la IP del servidor central en el router (ej. 192.168.1.159): ").strip()
            args.url = f"https://{ip_ingresada or '127.0.0.1'}:8443"
        else:
            args.url = "https://127.0.0.1:8443"

    puertos = parsear_puertos(args.puertos) if args.puertos else PUERTOS_CRITICOS_DEFECTO
    lista_blanca = parsear_puertos(args.lista_blanca)
    api_key = args.api_key.strip() or None
    nombre_visible = args.nombre.strip() or args.nodo

    umbrales_remotos = {
        "cpu": {"nivel_1": 60.0, "nivel_2": args.umbral_cpu, "nivel_3": 98.0},
        "ram": {"nivel_1": args.umbral_ram, "nivel_2": 80.0, "nivel_3": 98.0},
        "intervalo_segundos": args.intervalo,
    }

    print(
        f"[AGENTE LAN] Nodo={args.nodo} ({obtener_ip_local()}) -> Servidor={args.url} | Puertos={puertos}"
    )

    puertos_previos = set()
    recursos_previos = set()
    intervalo_actual = args.intervalo

    try:
        while True:
            cpu_real, ram_real = obtener_recursos_locales(intervalo_cpu=0.1)
            cpu_val = float(args.simular_cpu) if args.simular_cpu is not None else cpu_real
            ram_val = float(args.simular_ram) if args.simular_ram is not None else ram_real
            disco_val = obtener_disco_local()

            abiertos_sin_blanca = [
                p for p in puertos if verificar_puerto_abierto(args.host, p) and p not in set(lista_blanca)
            ]

            respuesta_latido = enviar_latido_servidor(
                url_servidor=args.url,
                ruta_certificado=args.cert,
                nodo_id=args.nodo,
                nombre_nodo=nombre_visible,
                cpu=cpu_val,
                ram=ram_val,
                disco=disco_val,
                puertos_vigilados=puertos,
                puertos_expuestos=abiertos_sin_blanca,
                api_key=api_key,
            )

            en_mantenimiento = False
            if isinstance(respuesta_latido, dict):
                if isinstance(respuesta_latido.get("umbrales"), dict):
                    umbrales_remotos = respuesta_latido["umbrales"]
                    intervalo_actual = int(
                        umbrales_remotos.get("intervalo_segundos", intervalo_actual)
                    )
                info_nodo = respuesta_latido.get("nodo") or {}
                en_mantenimiento = info_nodo.get("estado_admin") == "mantenimiento"
                accion = respuesta_latido.get("accion_pendiente") or ""
                if accion == "escanear_ahora":
                    print("[ORDEN REMOTA] Escaneo inmediato solicitado desde el panel central.")
                    puertos_previos = set()
                    recursos_previos = set()
                elif accion == "mitigar":
                    liberados = gc.collect()
                    top_txt = procesos_locales_top(3)
                    print(f"[ORDEN REMOTA] Mitigacion ejecutada localmente (GC={liberados} obj).")
                    enviar_latido_servidor(
                        url_servidor=args.url,
                        ruta_certificado=args.cert,
                        nodo_id=args.nodo,
                        nombre_nodo=nombre_visible,
                        cpu=cpu_val,
                        ram=ram_val,
                        disco=disco_val,
                        puertos_vigilados=puertos,
                        puertos_expuestos=abiertos_sin_blanca,
                        api_key=api_key,
                        diagnostico=f"Mitigado ({liberados} obj). Top: {top_txt}",
                    )

            if en_mantenimiento:
                print(f"[MANTENIMIENTO] Nodo {args.nodo} en mantenimiento; alertas pausadas.")
            else:
                for p in abiertos_sin_blanca:
                    if p not in puertos_previos:
                        print(f"[ALERTA] Puerto no autorizado abierto: {p}")
                        reportar_incidencia(
                            args.url, p, args.cert, api_key=api_key, origen=args.nodo
                        )
                puertos_previos = set(abiertos_sin_blanca)

                recursos_previos = verificar_recursos_locales(
                    url_servidor=args.url,
                    ruta_certificado=args.cert,
                    api_key=api_key,
                    simular_cpu=cpu_val,
                    simular_ram=ram_val,
                    activos_previos=recursos_previos,
                    umbrales_3_niveles=umbrales_remotos,
                    origen=args.nodo,
                )

            if args.una_vez:
                break
            time.sleep(intervalo_actual)
    except KeyboardInterrupt:
        print("\n[FIN] Agente detenido.")


if __name__ == "__main__":
    main()
