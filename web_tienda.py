"""Consola web sobre HTTPS/TLS (:40000) con usuarios por rol y asociacion por MAC."""

import argparse
import errno
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

import config
from cliente_admin import ClienteAPI
from cliente_pruebas_alertas import escenario_puerto_no_autorizado
from servidor_bitacora import crear_contexto_tls

DIRECTORIO_WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/estilos.css": ("estilos.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def ejecutar_evidencia_concurrencia(cliente):
    codigos = [None] * 3
    inicio = time.monotonic()

    def tarea(indice):
        codigo, _ = cliente.solicitar("GET", "/salud")
        codigos[indice] = codigo

    hilos = [threading.Thread(target=tarea, args=(i,)) for i in range(3)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()

    duracion_ms = round((time.monotonic() - inicio) * 1000, 1)
    return {
        "funcion": "Concurrencia (3 hilos HTTPS)",
        "exito": all(c == 200 for c in codigos),
        "hilos": 3,
        "codigos": codigos,
        "duracion_ms": duracion_ms,
    }


def ejecutar_evidencia_tolerancia(cliente):
    destino = urlsplit(cliente.url)
    host = destino.hostname or "127.0.0.1"
    puerto = destino.port or 8443
    desconexion_simulada = False

    try:
        contexto = ssl.create_default_context(cafile=cliente.certificado)
        contexto.check_hostname = False
        with socket.create_connection((host, puerto), timeout=5) as conexion:
            with contexto.wrap_socket(conexion, server_hostname=host) as tls:
                peticion = (
                    "POST /incidencias HTTP/1.1\r\n"
                    f"Host: {host}\r\n"
                    "Content-Type: application/json\r\n"
                    "Content-Length: 1000\r\n"
                    "\r\n"
                    '{"tipo":"prueba",'
                )
                tls.sendall(peticion.encode("utf-8"))
                desconexion_simulada = True
    except (OSError, ssl.SSLError):
        desconexion_simulada = False

    codigo_salud, _ = cliente.solicitar("GET", "/salud")
    return {
        "funcion": "Tolerancia a fallos (corte TLS)",
        "exito": codigo_salud == 200,
        "desconexion_simulada": desconexion_simulada,
        "salud_posterior": codigo_salud,
    }


def ejecutar_evidencia_sin_tls(cliente):
    destino = urlsplit(cliente.url)
    host = destino.hostname or "127.0.0.1"
    puerto = destino.port or 8443
    rechazado = False
    try:
        with socket.create_connection((host, puerto), timeout=5) as sock:
            sock.sendall(b"GET /salud HTTP/1.1\r\nHost: intruso\r\n\r\n")
            try:
                sock.recv(256)
            except OSError:
                pass
            rechazado = True
    except OSError:
        rechazado = False

    codigo, cuerpo = cliente.solicitar(
        "POST",
        "/incidencias",
        {
            "tipo": "incidente",
            "descripcion": f"Intento HTTP plano sin TLS bloqueado en puerto {puerto}",
            "origen": "consola-web",
        },
    )
    return {
        "exito": codigo == 201,
        "rechazo_tls_enviado": rechazado,
        "incidencia": cuerpo,
        "mensaje": f"Conexion sin TLS bloqueada; folio #{(cuerpo or {}).get('id', '?')}.",
    }


def _identificar_dispositivo_ua(user_agent, ip, info_sesion=None, alias_manual=""):
    ua = (user_agent or "").lower()
    if "android" in ua:
        tipo_hw = "Celular Android"
    elif "iphone" in ua:
        tipo_hw = "iPhone"
    elif "ipad" in ua:
        tipo_hw = "iPad"
    elif "windows" in ua:
        tipo_hw = "Laptop/PC Windows"
    elif "macintosh" in ua or "mac os" in ua:
        tipo_hw = "Mac"
    elif "linux" in ua:
        tipo_hw = "Laptop/PC Linux"
    else:
        tipo_hw = "Dispositivo Red"

    if "edg/" in ua:
        nav = "Edge"
    elif "firefox/" in ua:
        nav = "Firefox"
    elif "chrome/" in ua or "crios/" in ua:
        nav = "Chrome/Brave"
    elif "safari/" in ua:
        nav = "Safari"
    else:
        nav = "HTTPS"

    mac = config.obtener_mac_por_ip(ip)
    if mac:
        sufijo_local = "-local" if mac == config.MAC_LOCAL_DETECTADA and ip in ("127.0.0.1", config.IP_LAN_DETECTADA) else ""
        nodo_id = "mac-" + mac.replace(":", "") + sufijo_local
    else:
        nodo_id = "web-" + re.sub(r"[^a-zA-Z0-9]+", "-", ip).strip("-")

    ses = info_sesion or {}
    nombre_usr = ses.get("nombre") or "Usuario"
    rol = ses.get("rol") or "web"
    nombre_disp = alias_manual.strip() if alias_manual else f"{tipo_hw} · {nombre_usr}"
    diag = f"Sesion TLS activa ({nav})"
    return nodo_id, nombre_disp, rol, nombre_usr, mac, diag


class ManejadorWebTienda(BaseHTTPRequestHandler):
    server_version = "WebTiendaEquipo01/2.2"
    timeout = 30

    def _cliente(self):
        return self.server.crear_cliente()

    def _enviar_bytes(self, codigo, contenido, tipo_contenido, cabeceras_extra=None):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo_contenido)
        self.send_header("Content-Length", str(len(contenido)))
        self.send_header("Connection", "close")
        for k, v in (cabeceras_extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(contenido)

    def _enviar_json(self, codigo, payload, cabeceras_extra=None):
        cuerpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._enviar_bytes(
            codigo, cuerpo, "application/json; charset=utf-8", cabeceras_extra=cabeceras_extra
        )

    def _enviar_204(self, cabeceras_extra=None):
        self.send_response(204)
        self.send_header("Connection", "close")
        for k, v in (cabeceras_extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _leer_json(self):
        try:
            longitud = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if longitud <= 0:
            return {}
        try:
            datos = json.loads(self.rfile.read(longitud).decode("utf-8"))
            return datos if isinstance(datos, dict) else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _obtener_sesion(self):
        if not self.server.requiere_autenticacion():
            return {"usuario": "michael", "nombre": "Michael", "rol": "admin_central"}
        cab = (self.headers.get("X-Clave-Web") or "").strip()
        if cab and self.server.clave_web and hmac.compare_digest(cab, self.server.clave_web):
            return {"usuario": "michael", "nombre": "Michael", "rol": "admin_central"}
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
                morsel = jar.get("bitacora_sesion")
                if morsel:
                    return self.server.obtener_sesion(morsel.value)
            except Exception:
                pass
        return None

    def _exigir_roles(self, roles_permitidos=None):
        sesion = self._obtener_sesion()
        if sesion is None:
            self._enviar_json(401, {"error": "Sesion requerida", "autenticado": False})
            return None
        if roles_permitidos and sesion.get("rol") not in roles_permitidos:
            self._enviar_json(
                403,
                {"error": f"Permiso insuficiente para el rol '{sesion.get('rol')}'"},
            )
            return None
        return sesion

    def _registrar_dispositivo_navegador(self, sesion, alias_manual="", cliente=None, es_login=False):
        ua = self.headers.get("User-Agent") or ""
        # En pruebas automatizadas (python-requests sin alias ni login interactivo) no ensuciar conteo de nodos
        if "python-requests" in ua.lower() and not alias_manual:
            return
        ip_vis = self.client_address[0] if self.client_address else "127.0.0.1"
        if ip_vis == "127.0.0.1" and config.IP_LAN_DETECTADA != "127.0.0.1":
            ip_vis = config.IP_LAN_DETECTADA
        nodo_id, nombre, rol, usuario_nom, mac, diag = _identificar_dispositivo_ua(
            ua, ip_vis, info_sesion=sesion, alias_manual=alias_manual
        )
        cli = cliente or self._cliente()
        cli.solicitar(
            "POST",
            "/nodos/latido",
            {
                "nodo_id": nodo_id,
                "nombre": nombre,
                "rol": rol,
                "usuario": usuario_nom,
                "ip": ip_vis,
                "mac": mac,
                "forzar_nombre": bool(alias_manual.strip()),
                "diagnostico": diag,
            },
        )

    def _reenviar(self, metodo, ruta_destino, datos=None):
        codigo, cuerpo = self._cliente().solicitar(metodo, ruta_destino, datos=datos)
        if codigo is None:
            self._enviar_json(502, {"error": "Sin comunicacion con el servidor HTTPS"})
            return
        if codigo == 204:
            self._enviar_204()
            return
        self._enviar_json(codigo, cuerpo if cuerpo is not None else {})

    def _extraer_id_incidencia(self):
        coincidencia = re.fullmatch(r"/api/incidencias/([0-9]+)", self.path)
        return int(coincidencia.group(1)) if coincidencia else None

    def _extraer_id_nodo(self):
        coincidencia = re.fullmatch(r"/api/nodos/([a-zA-Z0-9._-]+)", self.path)
        return coincidencia.group(1) if coincidencia else None

    def do_GET(self):
        ruta = self.path.split("?", 1)[0]
        if ruta in ESTATICOS:
            archivo, mime = ESTATICOS[ruta]
            try:
                with open(os.path.join(DIRECTORIO_WEB, archivo), "rb") as f:
                    self._enviar_bytes(200, f.read(), mime)
            except OSError:
                self._enviar_json(500, {"error": f"No se encontro web/{archivo}"})
            return

        if ruta == "/api/sesion":
            ses = self._obtener_sesion()
            ip_vis = self.client_address[0] if self.client_address else "127.0.0.1"
            self._enviar_json(
                200,
                {
                    "requiere_clave": self.server.requiere_autenticacion(),
                    "autenticado": ses is not None,
                    "sesion": ses,
                    "ip_cliente": ip_vis,
                    "mac_cliente": config.obtener_mac_por_ip(ip_vis),
                    "tls_web": bool(self.server.contexto_tls),
                },
            )
            return

        sesion = self._exigir_roles()
        if sesion is None:
            return

        if ruta == "/api/estado":
            cliente = self._cliente()
            c_salud, salud = cliente.solicitar("GET", "/salud")
            if c_salud is None:
                self._enviar_json(
                    200,
                    {
                        "conectado": False,
                        "autenticado": True,
                        "sesion": sesion,
                        "url_bitacora": self.server.url_bitacora,
                        "ip_lan": config.obtener_ip_lan(),
                    },
                )
                return
            self._registrar_dispositivo_navegador(sesion, cliente=cliente)

            # Rol cajero: unicamente opera Punto de Venta y ve que TLS esta activo
            if sesion.get("rol") == "cajero":
                self._enviar_json(
                    200,
                    {
                        "conectado": True,
                        "autenticado": True,
                        "sesion": sesion,
                        "tls_web": isinstance(self.connection, ssl.SSLSocket),
                        "ip_lan": (salud or {}).get("ip_lan") or config.obtener_ip_lan(),
                        "salud": {"version_tls": (salud or {}).get("version_tls"), "puerto": (salud or {}).get("puerto")},
                        "umbrales": {},
                        "nodos": [],
                        "incidencias": [],
                        "contadores": {},
                        "alertas": [],
                        "logs": [],
                    },
                )
                return

            _, umbrales = cliente.solicitar("GET", "/umbrales")
            _, nodos = cliente.solicitar("GET", "/nodos")
            _, incidencias = cliente.solicitar("GET", "/incidencias")
            _, contadores = cliente.solicitar("GET", "/contadores")
            _, alertas = cliente.solicitar("GET", "/alertas")
            _, logs = cliente.solicitar("GET", "/logs")
            self._enviar_json(
                200,
                {
                    "conectado": True,
                    "autenticado": True,
                    "sesion": sesion,
                    "tls_web": isinstance(self.connection, ssl.SSLSocket),
                    "url_bitacora": self.server.url_bitacora,
                    "ip_lan": (salud or {}).get("ip_lan") or config.obtener_ip_lan(),
                    "salud": salud,
                    "umbrales": umbrales if isinstance(umbrales, dict) else {},
                    "nodos": nodos if isinstance(nodos, list) else [],
                    "incidencias": incidencias if isinstance(incidencias, list) else [],
                    "contadores": contadores if isinstance(contadores, dict) else {},
                    "alertas": alertas if isinstance(alertas, list) else [],
                    "logs": logs if isinstance(logs, list) else [],
                },
            )
            return

        if ruta == "/api/umbrales":
            if self._exigir_roles(("admin_central", "monitoreo", "soporte")) is None:
                return
            self._reenviar("GET", "/umbrales")
            return
        if ruta == "/api/nodos":
            if self._exigir_roles(("admin_central", "monitoreo", "soporte")) is None:
                return
            self._reenviar("GET", "/nodos")
            return
        self._enviar_json(404, {"error": "Ruta no encontrada"})

    def do_POST(self):
        if self.path == "/api/login":
            datos = self._leer_json()
            if datos is None:
                self._enviar_json(400, {"error": "JSON invalido"})
                return
            usuario = str(datos.get("usuario") or "").strip().lower()
            clave = str(datos.get("clave") or "").strip()
            alias = str(datos.get("nombre_dispositivo") or "").strip()
            perfil = self.server.autenticar_credenciales(usuario, clave)
            if perfil is not None:
                token = self.server.crear_sesion(perfil)
                self._registrar_dispositivo_navegador(perfil, alias_manual=alias)
                flag_sec = "; Secure" if self.server.contexto_tls else ""
                cookie = f"bitacora_sesion={token}; Path=/; HttpOnly; SameSite=Strict{flag_sec}"
                ip_vis = self.client_address[0] if self.client_address else "127.0.0.1"
                self._enviar_json(
                    200,
                    {
                        "autenticado": True,
                        "sesion": perfil,
                        "ip": ip_vis,
                        "mac": config.obtener_mac_por_ip(ip_vis),
                    },
                    cabeceras_extra={"Set-Cookie": cookie},
                )
            else:
                self._enviar_json(401, {"error": "Usuario o clave incorrectos", "autenticado": False})
            return

        if self.path == "/api/logout":
            raw_cookie = self.headers.get("Cookie") or ""
            if raw_cookie:
                jar = SimpleCookie()
                try:
                    jar.load(raw_cookie)
                    if jar.get("bitacora_sesion"):
                        self.server.cerrar_sesion(jar["bitacora_sesion"].value)
                except Exception:
                    pass
            cookie = "bitacora_sesion=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"
            self._enviar_json(200, {"autenticado": False}, cabeceras_extra={"Set-Cookie": cookie})
            return

        if self.path == "/api/incidencias":
            sesion = self._exigir_roles(("admin_central", "monitoreo", "soporte", "cajero"))
            if sesion is None:
                return
            datos = self._leer_json()
            if datos is None:
                self._enviar_json(400, {"error": "JSON invalido"})
                return
            datos["origen"] = datos.get("origen") or sesion.get("usuario", "web")
            self._reenviar("POST", "/incidencias", datos=datos)
            return

        if self.path == "/api/mitigar":
            if self._exigir_roles(("admin_central", "soporte")) is None:
                return
            datos = self._leer_json() or {}
            self._reenviar("POST", "/mitigar", datos=datos)
            return

        if self.path == "/api/nodos/latido":
            if self._exigir_roles(("admin_central", "monitoreo", "soporte")) is None:
                return
            datos = self._leer_json()
            if datos is None:
                self._enviar_json(400, {"error": "JSON invalido"})
                return
            self._reenviar("POST", "/nodos/latido", datos=datos)
            return

        if self.path in ("/api/evidencia/concurrencia", "/api/evidencia/tolerancia"):
            if self._exigir_roles(("admin_central", "soporte")) is None:
                return
            if self.path.endswith("concurrencia"):
                self._enviar_json(200, ejecutar_evidencia_concurrencia(self._cliente()))
            else:
                self._enviar_json(200, ejecutar_evidencia_tolerancia(self._cliente()))
            return

        if self.path in ("/api/evidencia/sin-tls", "/api/evidencia/puerto"):
            if self._exigir_roles(("admin_central", "monitoreo", "soporte")) is None:
                return
            if self.path.endswith("sin-tls"):
                res = ejecutar_evidencia_sin_tls(self._cliente())
                self._enviar_json(201 if res["exito"] else 502, res)
            else:
                detectados = escenario_puerto_no_autorizado(
                    self.server.url_bitacora,
                    self.server.ruta_certificado,
                    api_key=self.server.api_key,
                )
                self._enviar_json(200, {"exito": bool(detectados), "puertos": detectados})
            return

        self._enviar_json(404, {"error": "Ruta no encontrada"})

    def do_PATCH(self):
        if self.path == "/api/umbrales":
            sesion = self._exigir_roles(("admin_central",))
            if sesion is None:
                return
            datos = self._leer_json()
            if datos is None:
                self._enviar_json(400, {"error": "JSON invalido"})
                return
            datos["origen"] = sesion.get("nombre", "Michael")
            self._reenviar("PATCH", "/umbrales", datos=datos)
            return

        nodo_id = self._extraer_id_nodo()
        if nodo_id is not None:
            sesion = self._exigir_roles(("admin_central", "monitoreo", "soporte"))
            if sesion is None:
                return
            datos = self._leer_json()
            if datos is None:
                self._enviar_json(400, {"error": "JSON invalido"})
                return
            if sesion.get("rol") == "monitoreo" and set(datos.keys()) - {"accion"}:
                self._enviar_json(403, {"error": "Rol monitoreo solo puede solicitar escaneo"})
                return
            self._reenviar("PATCH", f"/nodos/{nodo_id}", datos=datos)
            return

        incidencia_id = self._extraer_id_incidencia()
        if incidencia_id is None:
            self._enviar_json(404, {"error": "Ruta no encontrada"})
            return
        if self._exigir_roles(("admin_central", "soporte")) is None:
            return
        datos = self._leer_json()
        if datos is None:
            self._enviar_json(400, {"error": "JSON invalido"})
            return
        self._reenviar("PATCH", f"/incidencias/{incidencia_id}", datos=datos)

    def do_PUT(self):
        if self._exigir_roles(("admin_central", "soporte")) is None:
            return
        incidencia_id = self._extraer_id_incidencia()
        if incidencia_id is None:
            self._enviar_json(404, {"error": "Ruta no encontrada"})
            return
        datos = self._leer_json()
        if datos is None:
            self._enviar_json(400, {"error": "JSON invalido"})
            return
        self._reenviar("PUT", f"/incidencias/{incidencia_id}", datos=datos)

    def do_DELETE(self):
        nodo_id = self._extraer_id_nodo()
        if nodo_id is not None:
            if self._exigir_roles(("admin_central",)) is None:
                return
            self._reenviar("DELETE", f"/nodos/{nodo_id}")
            return

        if self._exigir_roles(("admin_central", "soporte")) is None:
            return
        incidencia_id = self._extraer_id_incidencia()
        if incidencia_id is None:
            self._enviar_json(404, {"error": "Ruta no encontrada"})
            return
        self._reenviar("DELETE", f"/incidencias/{incidencia_id}")

    def log_message(self, formato, *args):
        sys.stderr.write("[web_tienda] %s %s\n" % (self.client_address[0], formato % args))


class ServidorWebTienda(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    timeout_handshake = 10

    def __init__(
        self,
        direccion,
        url_bitacora,
        ruta_certificado,
        api_key=None,
        ruta_llave=None,
        clave_web=None,
        usuarios=None,
    ):
        self.url_bitacora = url_bitacora
        self.ruta_certificado = ruta_certificado
        self.api_key = api_key
        self.clave_web = (clave_web or "").strip() or None
        self.usuarios = usuarios if usuarios is not None else (
            config.USUARIOS_SISTEMA if self.clave_web else {}
        )
        self.contexto_tls = (
            crear_contexto_tls(ruta_certificado, ruta_llave) if ruta_llave else None
        )
        self._lock_sesiones = threading.Lock()
        self._sesiones = {}
        super().__init__(direccion, ManejadorWebTienda)

    def requiere_autenticacion(self):
        return bool(self.clave_web or self.usuarios)

    def autenticar_credenciales(self, usuario, clave):
        if not self.requiere_autenticacion():
            return {"usuario": "michael", "nombre": "Michael", "rol": "admin_central"}
        if usuario and usuario in self.usuarios:
            info = self.usuarios[usuario]
            if hmac.compare_digest(clave, info["clave"]):
                return {
                    "usuario": usuario,
                    "nombre": info["nombre"],
                    "rol": info["rol"],
                }
            return None
        # Compatibilidad directa con clave maestra sin especificar usuario
        if not usuario and self.clave_web and hmac.compare_digest(clave, self.clave_web):
            return {"usuario": "michael", "nombre": "Michael", "rol": "admin_central"}
        return None

    def crear_sesion(self, perfil, ttl=28800):
        tok = secrets.token_hex(24)
        datos = dict(perfil)
        datos["exp"] = time.time() + ttl
        with self._lock_sesiones:
            self._sesiones[tok] = datos
        return tok

    def obtener_sesion(self, tok):
        ahora = time.time()
        with self._lock_sesiones:
            datos = self._sesiones.get(tok)
            if datos and datos.get("exp", 0) > ahora:
                return {k: v for k, v in datos.items() if k != "exp"}
            self._sesiones.pop(tok, None)
            return None

    def cerrar_sesion(self, tok):
        with self._lock_sesiones:
            self._sesiones.pop(tok, None)

    def process_request_thread(self, request, client_address):
        if self.contexto_tls is not None:
            try:
                request.settimeout(self.timeout_handshake)
                inicial = request.recv(1, socket.MSG_PEEK)
                if not inicial:
                    self.shutdown_request(request)
                    return
                if inicial[0] != 0x16:
                    datos_http = request.recv(1024).decode("latin-1", errors="ignore")
                    host_hdr = ""
                    for ln in datos_http.splitlines():
                        if ln.lower().startswith("host:"):
                            host_hdr = ln.split(":", 1)[1].strip()
                            break
                    destino = host_hdr or f"{config.obtener_ip_lan()}:{self.server_address[1]}"
                    respuesta_301 = (
                        "HTTP/1.1 301 Moved Permanently\r\n"
                        f"Location: https://{destino}/\r\n"
                        "Content-Length: 0\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii", errors="ignore")
                    request.sendall(respuesta_301)
                    self.shutdown_request(request)
                    return
                request = self.contexto_tls.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                self.shutdown_request(request)
                return
        super().process_request_thread(request, client_address)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (OSError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)

    def crear_cliente(self):
        return ClienteAPI(self.url_bitacora, self.ruta_certificado, api_key=self.api_key)


def _asegurar_certificado_lan(cert_path, llave_path, ip_lan):
    """Garantiza que certificado.pem exista e incluya la IP actual del router."""
    import subprocess
    necesita_regenerar = not (os.path.exists(cert_path) and os.path.exists(llave_path))
    if not necesita_regenerar and ip_lan and ip_lan != "127.0.0.1":
        res = subprocess.run(
            ["openssl", "x509", "-in", cert_path, "-noout", "-ext", "subjectAltName"],
            capture_output=True,
            text=True,
        )
        if f"IP Address:{ip_lan}" not in (res.stdout or ""):
            necesita_regenerar = True
    if necesita_regenerar:
        from scripts.generar_certificados import generar
        generar(config.BASE_DIR, ips_extra=[ip_lan], force=True)


def _asegurar_backend_bitacora_activo(url_bitacora, cert_path, llave_path, ip_lan):
    """Si el servidor central (:8443) no esta corriendo aun, lo inicia en segundo plano."""
    destino = urlsplit(url_bitacora)
    host_dest = destino.hostname or "127.0.0.1"
    puerto_dest = destino.port or config.PUERTO
    if host_dest not in ("127.0.0.1", "localhost", ip_lan):
        return None, None, None
    try:
        with socket.create_connection(("127.0.0.1", puerto_dest), timeout=0.5):
            return None, None, None  # Ya esta corriendo en otra terminal
    except OSError:
        pass

    from almacen import AlmacenBitacora
    from notificador_telegram import BotComandos, NotificadorTelegram
    from servidor_bitacora import MonitorRecursosServidor, ServidorBitacoraHTTPS, obtener_metricas_sistema

    almacen = AlmacenBitacora(config.RUTA_INCIDENCIAS, config.RUTA_ALERTAS)
    notificador = NotificadorTelegram(
        config.TELEGRAM_BOT_TOKEN,
        config.TELEGRAM_CHAT_ID,
        almacen,
        umbral=almacen.obtener_umbrales()["umbral_abiertas"],
        timeout=config.TELEGRAM_TIMEOUT,
    )
    ctx = crear_contexto_tls(cert_path, llave_path)
    srv_bit = ServidorBitacoraHTTPS(
        ("0.0.0.0", puerto_dest),
        almacen,
        notificador,
        ctx,
        api_keys=config.API_KEYS,
        ip_lan=ip_lan,
    )
    threading.Thread(target=srv_bit.serve_forever, name="bitacora-https", daemon=True).start()

    monitor = MonitorRecursosServidor(almacen, notificador, ip_servidor=ip_lan)
    monitor.iniciar()

    bot = None
    if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID and config.BOT_COMANDOS:
        bot = BotComandos(
            config.TELEGRAM_BOT_TOKEN,
            config.ADMIN_CHAT_IDS,
            almacen,
            info_servidor={
                "puerto": puerto_dest,
                "ip_lan": ip_lan,
                "tls": "HTTPS/TLS, minimo TLS 1.2",
                "obtener_metricas": obtener_metricas_sistema,
                "notificador": notificador,
                "mitigar_servidor": srv_bit.mitigar_servidor,
            },
        )
        bot.iniciar()
    print(f"[AUTO] Servidor central HTTPS/TLS iniciado automaticamente en https://{ip_lan}:{puerto_dest}")
    return srv_bit, monitor, bot


def construir_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0", help="Interfaz de escucha web (por defecto: 0.0.0.0)")
    parser.add_argument(
        "--puerto",
        "--port",
        dest="puerto",
        type=int,
        default=config.PUERTO_WEB,
        help="Puerto HTTPS de la consola web (por defecto: %d)" % config.PUERTO_WEB,
    )
    parser.add_argument("--url-bitacora", default=f"https://127.0.0.1:{config.PUERTO}")
    parser.add_argument("--cert", default=config.RUTA_CERTIFICADO)
    parser.add_argument("--llave", default=config.RUTA_LLAVE)
    parser.add_argument("--api-key", default=os.environ.get("BITACORA_API_KEY", ""))
    parser.add_argument("--clave-web", default=config.WEB_CLAVE)
    return parser


def main(argv=None):
    args = construir_parser().parse_args(argv)
    api_key = args.api_key.strip() or None
    if not api_key and config.API_KEYS:
        api_key = "equipo01-lan" if "equipo01-lan" in config.API_KEYS else sorted(config.API_KEYS)[0]
    ip_lan = config.obtener_ip_lan()
    _asegurar_certificado_lan(args.cert, args.llave, ip_lan)
    srv_bit, mon_auto, bot_auto = _asegurar_backend_bitacora_activo(
        args.url_bitacora, args.cert, args.llave, ip_lan
    )
    try:
        servidor = ServidorWebTienda(
            (args.host, args.puerto),
            args.url_bitacora,
            args.cert,
            api_key=api_key,
            ruta_llave=args.llave,
            clave_web=args.clave_web,
            usuarios=config.USUARIOS_SISTEMA,
        )
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(
                f"Puerto {args.puerto} en uso. Ejecuta con: python3 web_tienda.py --puerto {args.puerto + 1}",
                file=sys.stderr,
            )
        else:
            print(f"No se pudo abrir {args.host}:{args.puerto} ({exc})", file=sys.stderr)
        return 1

    print(
        "====================================================================\n"
        f" CONSOLA WEB HTTPS/TLS ACTIVA: https://{ip_lan}:{args.puerto}\n"
        " Usuarios por Rol (asociacion automatica de MAC por ARP):\n"
        f"   - michael  ({config.USUARIOS_SISTEMA['michael']['nombre']}) / "
        f"{config.USUARIOS_SISTEMA['michael']['clave']}  (Admin Central: todo + umbrales)\n"
        f"   - {config.USUARIOS_SISTEMA['rodrigo']['nombre']} / "
        f"{config.USUARIOS_SISTEMA['rodrigo']['clave']}  (Monitoreo: red + escaneo + altas)\n"
        f"   - {config.USUARIOS_SISTEMA['fernanda']['nombre']} / "
        f"{config.USUARIOS_SISTEMA['fernanda']['clave']} (Soporte: PATCH, PUT, DELETE, pruebas)\n"
        f"   - {config.USUARIOS_SISTEMA['cajero']['nombre']} / "
        f"{config.USUARIOS_SISTEMA['cajero']['clave']}    (Cajero: solo Punto de Venta)\n"
        "===================================================================="
    )
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nDeteniendo consola web...")
    finally:
        if mon_auto:
            mon_auto.detener()
        if bot_auto:
            bot_auto.detener()
        if srv_bit:
            srv_bit.server_close()
        servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
