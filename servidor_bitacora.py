"""F1 - Servidor concurrente sobre HTTPS/TLS, nodos LAN y monitor de 3 niveles (Eddi Michael).

- ThreadingHTTPServer con handshake TLS por hilo en IP del router (0.0.0.0:8443).
- MonitorRecursosServidor con 3 niveles escalonados dinamicos (Nivel 1 preventivo,
  Nivel 2 prioritario y Nivel 3 emergencia critica con diagnostico de procesos y mitigacion).
"""

import argparse
import errno
import gc
import os
import shutil
import socket
import ssl
import sys
import threading
import time
from http.server import ThreadingHTTPServer

import config
from almacen import AlmacenBitacora, clasificar_nivel
from manejador_http import ManejadorBitacora
from notificador_telegram import BotComandos, NotificadorTelegram


def _leer_tiempos_cpu():
    with open("/proc/stat", "r", encoding="utf-8") as archivo:
        partes = archivo.readline().split()
    valores = [int(v) for v in partes[1:]]
    idle = valores[3] + (valores[4] if len(valores) > 4 else 0)
    return sum(valores), idle


def _leer_memoria_linux():
    info = {}
    with open("/proc/meminfo", "r", encoding="utf-8") as archivo:
        for linea in archivo:
            clave, resto = linea.split(":", 1)
            info[clave] = int(resto.strip().split()[0])
    total_kb = info["MemTotal"]
    disponible_kb = info.get(
        "MemAvailable",
        info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0),
    )
    usada_kb = max(0, total_kb - disponible_kb)
    porcentaje = round(100.0 * usada_kb / total_kb, 1) if total_kb else 0.0
    return porcentaje, round(usada_kb / 1024.0, 1), round(total_kb / 1024.0, 1)


def obtener_procesos_top(limite=3):
    """Identifica los procesos locales con mayor consumo de memoria/CPU leyendo /proc."""
    procesos = []
    try:
        for entrada in os.listdir("/proc"):
            if not entrada.isdigit():
                continue
            ruta_status = os.path.join("/proc", entrada, "status")
            nombre = ""
            rss_kb = 0
            try:
                with open(ruta_status, "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        if ln.startswith("Name:"):
                            nombre = ln.split(":", 1)[1].strip()
                        elif ln.startswith("VmRSS:"):
                            partes = ln.split(":", 1)[1].strip().split()
                            if partes:
                                rss_kb = int(partes[0])
                            break
                if nombre and rss_kb > 0:
                    procesos.append((rss_kb, int(entrada), nombre))
            except (OSError, ValueError):
                continue
    except OSError:
        return []
    procesos.sort(reverse=True)
    return [
        {"pid": pid, "nombre": nombre, "ram_mb": round(rss / 1024.0, 1)}
        for rss, pid, nombre in procesos[:limite]
    ]


def formatear_diagnostico_procesos(limite=3):
    top = obtener_procesos_top(limite=limite)
    if not top:
        return "sin detalle de procesos"
    return ", ".join(f"{p['nombre']}(PID {p['pid']}: {p['ram_mb']}MB)" for p in top)


def obtener_metricas_sistema(intervalo_cpu=0.1, ruta_disco="/"):
    """Lee uso real de CPU (%), RAM (%) y disco (%) en Linux usando biblioteca estandar."""
    cpu_pct = 0.0
    try:
        total1, idle1 = _leer_tiempos_cpu()
        if intervalo_cpu > 0:
            time.sleep(intervalo_cpu)
        total2, idle2 = _leer_tiempos_cpu()
        delta_total = total2 - total1
        delta_idle = idle2 - idle1
        if delta_total > 0:
            cpu_pct = round(max(0.0, min(100.0, 100.0 * (1.0 - delta_idle / delta_total))), 1)
    except OSError:
        cpu_pct = 0.0

    ram_pct, ram_usada_mb, ram_total_mb = 0.0, 0.0, 0.0
    try:
        ram_pct, ram_usada_mb, ram_total_mb = _leer_memoria_linux()
    except (OSError, KeyError, ValueError):
        pass

    disco_pct = 0.0
    try:
        uso = shutil.disk_usage(ruta_disco)
        if uso.total:
            disco_pct = round(100.0 * uso.used / uso.total, 1)
    except OSError:
        pass

    return {
        "cpu_porcentaje": cpu_pct,
        "ram_porcentaje": ram_pct,
        "ram_usada_mb": ram_usada_mb,
        "ram_total_mb": ram_total_mb,
        "disco_porcentaje": disco_pct,
    }


def ejecutar_mitigacion_servidor(almacen, incidencia_id=None, origen="admin"):
    """Accion correctiva segura ante emergencia: recolecta basura, depura memoria y atiende caso."""
    objetos_liberados = gc.collect()
    diag = formatear_diagnostico_procesos(limite=3)
    atendidas = []
    if incidencia_id is not None:
        inc = almacen.actualizar_estado(int(incidencia_id), "en_proceso")
        if inc:
            atendidas.append(inc["id"])
    else:
        for inc in almacen.listar_incidencias(estado="abierta"):
            if inc.get("tipo") in ("incidente", "alerta_nivel2") and (
                "CPU" in inc.get("descripcion", "")
                or "RAM" in inc.get("descripcion", "")
                or "Nivel 3" in inc.get("descripcion", "")
            ):
                almacen.actualizar_estado(inc["id"], "en_proceso")
                atendidas.append(inc["id"])

    almacen.administrar_nodo(
        "servidor-central",
        accion="",
        diagnostico=f"Mitigacion aplicada ({objetos_liberados} obj GC). Top: {diag}",
        origen=origen,
    )
    almacen.registrar_evento(
        "MITIGACION_EJECUTADA",
        str(origen),
        f"GC={objetos_liberados} obj | Incidencias en_proceso={atendidas} | Procesos={diag}",
    )
    return {
        "mitigado": True,
        "objetos_gc_liberados": objetos_liberados,
        "procesos_top": obtener_procesos_top(3),
        "incidencias_en_proceso": atendidas,
        "detalle": f"Cache interna liberada ({objetos_liberados} objetos). Procesos principales: {diag}",
    }


class MonitorRecursosServidor:
    """Vigila recursos con 3 niveles dinamicos (o umbrales fijos si se inyectan en pruebas)."""

    EVENTOS_ALTERACION = ("TLS_RECHAZADO", "API_KEY_RECHAZADA")

    def __init__(
        self,
        almacen,
        notificador,
        umbral_cpu=None,
        umbral_ram=None,
        umbral_disco=None,
        intervalo=None,
        ip_servidor=None,
    ):
        self.almacen = almacen
        self.notificador = notificador
        self._modo_fijo = (
            umbral_cpu is not None or umbral_ram is not None or umbral_disco is not None
        )
        self.umbral_cpu = umbral_cpu
        self.umbral_ram = umbral_ram
        self.umbral_disco = umbral_disco
        self.intervalo = intervalo
        self.ip_servidor = ip_servidor or config.IP_LAN_DETECTADA
        self.nombre_servidor = socket.gethostname() or "Servidor-Central"
        self._ultimo_id_log = 0
        self._detener = threading.Event()
        self._hilo = None

    def _obtener_esquema_umbrales(self):
        base = self.almacen.obtener_umbrales()
        if not self._modo_fijo:
            return base
        # Compatibilidad con pruebas unitarias que inyectan umbral_cpu/ram/disco puntuales
        esquema = dict(base)
        if self.umbral_cpu is not None:
            u = float(self.umbral_cpu)
            esquema["cpu"] = {"nivel_1": max(1.0, u - 20.0), "nivel_2": max(2.0, u - 5.0), "nivel_3": u}
        if self.umbral_ram is not None:
            u = float(self.umbral_ram)
            esquema["ram"] = {"nivel_1": max(1.0, u - 20.0), "nivel_2": max(2.0, u - 5.0), "nivel_3": u}
        if self.umbral_disco is not None:
            u = float(self.umbral_disco)
            esquema["disco"] = {"nivel_1": max(1.0, u - 20.0), "nivel_2": max(2.0, u - 5.0), "nivel_3": u}
        return esquema

    def _hay_incidencia_abierta(self, clave_busqueda):
        for inc in self.almacen.listar_incidencias(estado="abierta"):
            if clave_busqueda in str(inc.get("descripcion", "")):
                return True
        return False

    def _registrar_y_alertar(self, tipo, descripcion):
        incidencia, lista = self.almacen.crear_incidencia(
            tipo, descripcion, origen="servidor-monitor"
        )
        if self.notificador is not None:
            self.notificador.evaluar_umbral_telegram(incidencia, lista)
        return incidencia

    def actualizar_latido_servidor(self, metricas=None):
        datos = metricas if metricas is not None else obtener_metricas_sistema(intervalo_cpu=0.05)
        self.almacen.registrar_latido_nodo(
            {
                "nodo_id": "servidor-central",
                "nombre": f"Servidor Central · Michael ({self.nombre_servidor})",
                "rol": "servidor",
                "ip": self.ip_servidor,
                "mac": config.MAC_LOCAL_DETECTADA,
                "usuario": "Michael",
                "cpu_porcentaje": datos.get("cpu_porcentaje", 0.0),
                "ram_porcentaje": datos.get("ram_porcentaje", 0.0),
                "disco_porcentaje": datos.get("disco_porcentaje", 0.0),
                "puertos_vigilados": [config.PUERTO, config.PUERTO_WEB],
                "puertos_expuestos": [],
                "diagnostico": formatear_diagnostico_procesos(limite=2),
            },
            ip_remota=self.ip_servidor,
            consumir_accion=False,
        )
        return datos

    def evaluar_una_vez(self, metricas=None):
        """Evalua CPU, RAM y disco en 3 niveles, actualiza padron de nodos y revisa seguridad."""
        datos = metricas if metricas is not None else obtener_metricas_sistema(intervalo_cpu=0.1)
        esquema = self._obtener_esquema_umbrales()
        if not self._modo_fijo:
            self.actualizar_latido_servidor(datos)
            nodos = {n["nodo_id"]: n for n in self.almacen.listar_nodos()}
            srv_nodo = nodos.get("servidor-central")
            if srv_nodo and srv_nodo.get("estado_admin") == "mantenimiento":
                return []

        creadas = []
        recursos_meta = (
            ("cpu_porcentaje", "cpu", "CPU en servidor"),
            ("ram_porcentaje", "ram", "memoria RAM en servidor"),
            ("disco_porcentaje", "disco", "disco en servidor"),
        )

        for campo_metrica, clave_umb, etiqueta_rec in recursos_meta:
            valor = datos.get(campo_metrica)
            if valor is None:
                continue
            niveles = esquema[clave_umb]
            if self._modo_fijo:
                umbral_ref = getattr(self, f"umbral_{clave_umb}")
                if umbral_ref is not None and float(valor) >= float(umbral_ref):
                    prefijo = {
                        "cpu": "Uso critico de CPU en servidor:",
                        "ram": "Uso critico de memoria RAM en servidor:",
                        "disco": "Espacio en disco critico en servidor:",
                    }[clave_umb]
                    tipo_fijo = "alerta" if clave_umb == "disco" else "incidente"
                    if not self._hay_incidencia_abierta(prefijo):
                        desc = "%s %.1f%% (supera umbral de %d%%)" % (
                            prefijo,
                            float(valor),
                            int(umbral_ref),
                        )
                        creadas.append(self._registrar_y_alertar(tipo_fijo, desc))
                continue

            nivel = clasificar_nivel(valor, niveles)
            if nivel == 0:
                continue

            clave_dedup = f"{etiqueta_rec} [Nivel {nivel}]"
            if self._hay_incidencia_abierta(clave_dedup):
                continue

            if nivel == 1:
                desc = (
                    f"Aviso preventivo de {etiqueta_rec} [Nivel 1]: "
                    f"{float(valor):.1f}% (umbral N1 >= {niveles['nivel_1']:g}%)"
                )
                creadas.append(self._registrar_y_alertar("alerta", desc))
            elif nivel == 2:
                desc = (
                    f"Alerta prioritaria de {etiqueta_rec} [Nivel 2]: "
                    f"{float(valor):.1f}% (umbral N2 >= {niveles['nivel_2']:g}%)"
                )
                creadas.append(self._registrar_y_alertar("alerta_nivel2", desc))
            else:
                gc.collect()
                top_txt = formatear_diagnostico_procesos(limite=2)
                desc = (
                    f"EMERGENCIA CRITICA de {etiqueta_rec} [Nivel 3]: "
                    f"{float(valor):.1f}% (supera {niveles['nivel_3']:g}%) | "
                    f"Mitigacion GC aplicada | Procesos: {top_txt}"
                )
                creadas.append(self._registrar_y_alertar("incidente", desc))

        logs = self.almacen.obtener_logs()
        nuevos_rechazos = 0
        max_id = self._ultimo_id_log
        for entrada in logs:
            id_log = entrada.get("id_log", 0)
            if id_log <= self._ultimo_id_log:
                continue
            if id_log > max_id:
                max_id = id_log
            if entrada.get("tipo") in self.EVENTOS_ALTERACION:
                nuevos_rechazos += 1
        self._ultimo_id_log = max_id

        if nuevos_rechazos > 0:
            descripcion = (
                "Alteracion de seguridad en servidor: %d intento(s) de acceso rechazados (TLS/API-Key)"
                % nuevos_rechazos
            )
            creadas.append(self._registrar_y_alertar("incidente", descripcion))

        return creadas

    def _espera_actual(self):
        if self.intervalo is not None:
            return self.intervalo
        return self.almacen.obtener_umbrales().get("intervalo_segundos", config.INTERVALO_MONITOR)

    def _bucle(self):
        while not self._detener.wait(self._espera_actual()):
            try:
                self.evaluar_una_vez()
            except Exception as exc:
                print("[monitor] Error en evaluacion (%s)" % type(exc).__name__, file=sys.stderr)

    def iniciar(self):
        try:
            self.actualizar_latido_servidor()
        except Exception:
            pass
        self._hilo = threading.Thread(target=self._bucle, name="monitor-recursos", daemon=True)
        self._hilo.start()

    def detener(self):
        self._detener.set()


def crear_contexto_tls(ruta_certificado, ruta_llave):
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.load_cert_chain(certfile=ruta_certificado, keyfile=ruta_llave)
    return contexto


class ServidorBitacoraHTTPS(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    timeout_handshake = 10

    def __init__(
        self,
        direccion,
        almacen,
        notificador,
        contexto_tls,
        manejador=ManejadorBitacora,
        api_keys=None,
        ip_lan=None,
    ):
        self.almacen = almacen
        self.notificador = notificador
        self.contexto_tls = contexto_tls
        self.api_keys = set(api_keys or ())
        self.ip_lan = ip_lan or config.IP_LAN_DETECTADA
        self.obtener_metricas = obtener_metricas_sistema
        self.mitigar_servidor = lambda inc_id=None, origen="admin": ejecutar_mitigacion_servidor(
            self.almacen, incidencia_id=inc_id, origen=origen
        )
        super().__init__(direccion, manejador)

    def process_request_thread(self, request, client_address):
        """Handshake TLS dentro del hilo del cliente (no bloquea el accept)."""
        try:
            request.settimeout(self.timeout_handshake)
            conexion = self.contexto_tls.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError) as exc:
            motivo = getattr(exc, "reason", None) or type(exc).__name__
            self.almacen.registrar_evento(
                "TLS_RECHAZADO", client_address[0], "Handshake TLS fallido (%s)" % motivo
            )
            self.shutdown_request(request)
            return
        super().process_request_thread(conexion, client_address)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (OSError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


def construir_parser():
    parser = argparse.ArgumentParser(
        description="F1 - Servidor concurrente HTTPS/TLS en red local con 3 niveles de umbral."
    )
    parser.add_argument(
        "--host",
        default=config.HOST,
        help="Interfaz de escucha (por defecto: %s)" % config.HOST,
    )
    parser.add_argument(
        "--puerto",
        "--port",
        dest="puerto",
        type=int,
        default=config.PUERTO,
        help="Puerto HTTPS/TLS de escucha (por defecto: %d)" % config.PUERTO,
    )
    parser.add_argument(
        "--regenerar-cert",
        action="store_true",
        help="Regenera certificado.pem incluyendo automaticamente la IP actual del router",
    )
    parser.add_argument(
        "--sin-web",
        action="store_true",
        help="Inicia solo el puerto :8443 sin levantar automaticamente la consola web :40000",
    )
    return parser


def main(argv=None):
    args = construir_parser().parse_args(argv)
    host = args.host
    puerto = args.puerto
    ip_lan = config.obtener_ip_lan()
    if not (1 <= puerto <= 65535):
        print("Puerto invalido (%d). Debe estar entre 1 y 65535." % puerto, file=sys.stderr)
        return 1

    if args.regenerar_cert:
        from scripts.generar_certificados import generar
        generar(config.BASE_DIR, ips_extra=[ip_lan], force=True)

    for ruta in (config.RUTA_CERTIFICADO, config.RUTA_LLAVE):
        try:
            open(ruta, "rb").close()
        except OSError:
            print("No se encontro %s. Ejecuta: python3 scripts/generar_certificados.py --force" % ruta, file=sys.stderr)
            return 1
    try:
        contexto = crear_contexto_tls(config.RUTA_CERTIFICADO, config.RUTA_LLAVE)
    except (ssl.SSLError, OSError) as exc:
        print("Certificado o llave invalidos: %s" % exc, file=sys.stderr)
        return 1

    almacen = AlmacenBitacora(config.RUTA_INCIDENCIAS, config.RUTA_ALERTAS)
    umbrales_ini = almacen.obtener_umbrales()
    notificador = NotificadorTelegram(
        config.TELEGRAM_BOT_TOKEN,
        config.TELEGRAM_CHAT_ID,
        almacen,
        umbral=umbrales_ini["umbral_abiertas"],
        timeout=config.TELEGRAM_TIMEOUT,
    )
    try:
        servidor = ServidorBitacoraHTTPS(
            (host, puerto),
            almacen,
            notificador,
            contexto,
            api_keys=config.API_KEYS,
            ip_lan=ip_lan,
        )
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            alternativo = puerto + 1 if puerto < 65535 else 8444
            print(
                "El puerto %d ya esta en uso (%s:%d).\n"
                "Opciones:\n"
                "  1. Conectate al servidor activo en https://%s:%d\n"
                "  2. Deten el proceso anterior: pkill -f servidor_bitacora.py\n"
                "  3. Usa otro puerto: python3 servidor_bitacora.py --puerto %d"
                % (puerto, host, puerto, ip_lan, puerto, alternativo),
                file=sys.stderr,
            )
        else:
            print("No se pudo abrir %s:%d (%s)" % (host, puerto, exc), file=sys.stderr)
        return 1

    credenciales = "activo" if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID else "SIN credenciales"
    bot = None
    if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID and config.BOT_COMANDOS:
        bot = BotComandos(
            config.TELEGRAM_BOT_TOKEN,
            config.ADMIN_CHAT_IDS,
            almacen,
            info_servidor={
                "puerto": puerto,
                "ip_lan": ip_lan,
                "tls": "HTTPS/TLS, minimo TLS 1.2",
                "obtener_metricas": obtener_metricas_sistema,
                "notificador": notificador,
                "mitigar_servidor": servidor.mitigar_servidor,
            },
        )
        bot.iniciar()

    monitor = None
    if config.MONITOR_SERVIDOR:
        monitor = MonitorRecursosServidor(almacen, notificador, ip_servidor=ip_lan)
        monitor.iniciar()

    srv_web_auto = None
    if not args.sin_web and host in ("0.0.0.0", "127.0.0.1", ip_lan):
        try:
            with socket.create_connection(("127.0.0.1", config.PUERTO_WEB), timeout=0.4):
                pass  # Ya hay una consola web corriendo en :40000
        except OSError:
            try:
                from web_tienda import ServidorWebTienda
                key_int = "equipo01-lan" if "equipo01-lan" in config.API_KEYS else (
                    sorted(config.API_KEYS)[0] if config.API_KEYS else None
                )
                srv_web_auto = ServidorWebTienda(
                    (host, config.PUERTO_WEB),
                    f"https://127.0.0.1:{puerto}",
                    config.RUTA_CERTIFICADO,
                    api_key=key_int,
                    ruta_llave=config.RUTA_LLAVE,
                    clave_web=config.WEB_CLAVE,
                    usuarios=config.USUARIOS_SISTEMA,
                )
                threading.Thread(
                    target=srv_web_auto.serve_forever, name="consola-web-https", daemon=True
                ).start()
            except OSError:
                srv_web_auto = None

    print(
        "====================================================================\n"
        " SERVIDOR CENTRAL + CONSOLA WEB HTTPS/TLS ACTIVOS EN RED\n"
        "  API Bitacora (TLS)    : https://%s:%d\n"
        "  Consola Web (TLS)     : https://%s:%d  (Usuario: michael / %s)\n"
        "  Telegram / Bot        : %s / %s\n"
        "  Umbrales CPU (N1/2/3) : %s%% | RAM: %s%%\n"
        "  Laptop Rodrigo        : python3 agente_puertos.py --servidor %s --nodo laptop-rodrigo\n"
        "  Laptop Fernanda       : python3 cliente_admin.py --servidor %s --nodo laptop-fernanda\n"
        "===================================================================="
        % (
            ip_lan,
            puerto,
            ip_lan,
            config.PUERTO_WEB,
            config.USUARIOS_SISTEMA["michael"]["clave"],
            credenciales,
            "activo" if bot else "inactivo",
            "/".join(str(int(v)) for v in umbrales_ini["cpu"].values()),
            "/".join(str(int(v)) for v in umbrales_ini["ram"].values()),
            ip_lan,
            ip_lan,
        )
    )
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nDeteniendo servidor...")
    finally:
        if srv_web_auto:
            srv_web_auto.server_close()
        if monitor:
            monitor.detener()
        if bot:
            bot.detener()
        servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
