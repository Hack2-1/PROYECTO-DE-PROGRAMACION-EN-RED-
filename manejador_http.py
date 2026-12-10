"""Manejador HTTP del sistema de bitacora de incidencias en red local.

Contiene utilidades compartidas, GET /salud, administracion dinamica de umbrales
(/umbrales), gestion de clientes conectados en la LAN (/nodos y /mitigar),
y las zonas de Rodrigo Garcia (F4, F5) y Fernanda (F7, F8).
"""

import json
import re
import ssl
import sys
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

TAMANO_MAXIMO_CUERPO = 1024 * 1024  # 1 MiB


class ManejadorBitacora(BaseHTTPRequestHandler):
    server_version = "BitacoraEquipo01/2.0"
    timeout = 30

    # ------------------------------------------------------------------
    # Acceso a colaboradores (inyectados por servidor_bitacora.py)
    # ------------------------------------------------------------------
    def _obtener_almacen(self):
        return getattr(self.server, "almacen", None)

    def _obtener_notificador(self):
        return getattr(self.server, "notificador", None)

    # ------------------------------------------------------------------
    # Utilidades compartidas
    # ------------------------------------------------------------------
    def _ruta_y_query(self):
        partes = urlparse(self.path)
        ruta = partes.path or "/"
        if len(ruta) > 1:
            ruta = ruta.rstrip("/") or "/"
        return ruta, parse_qs(partes.query)

    def _leer_json_cuerpo(self):
        longitud_txt = self.headers.get("Content-Length")
        if longitud_txt is None:
            return None, (400, "Se requiere cuerpo JSON (falta Content-Length)")
        try:
            longitud = int(longitud_txt)
        except ValueError:
            return None, (400, "Content-Length invalido")
        if longitud <= 0:
            return None, (400, "El cuerpo JSON no puede estar vacio")
        if longitud > TAMANO_MAXIMO_CUERPO:
            return None, (413, "Cuerpo demasiado grande")
        crudo = self.rfile.read(longitud)
        try:
            datos = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, (400, "JSON invalido")
        if not isinstance(datos, dict):
            return None, (400, "El cuerpo debe ser un objeto JSON")
        return datos, None

    def _extraer_id_incidencia(self, ruta):
        coincidencia = re.fullmatch(r"/incidencias/([^/]+)", ruta)
        if not coincidencia:
            return None, (400, "Ruta de incidencia invalida")
        texto = coincidencia.group(1)
        if not re.fullmatch(r"[0-9]+", texto) or int(texto) <= 0:
            return None, (400, "El ID debe ser un entero positivo")
        return int(texto), None

    def _extraer_id_nodo(self, ruta):
        coincidencia = re.fullmatch(r"/nodos/([a-zA-Z0-9._-]+)", ruta)
        return coincidencia.group(1) if coincidencia else None

    def _registrar_peticion(self, codigo):
        almacen = self._obtener_almacen()
        if almacen is None:
            return
        try:
            ruta = urlparse(self.path).path if getattr(self, "path", None) else "-"
            almacen.registrar_peticion(
                getattr(self, "command", None) or "DESCONOCIDO",
                ruta,
                codigo,
                self.client_address[0] if self.client_address else "-",
            )
        except Exception:
            traceback.print_exc(file=sys.stderr)

    def _enviar_json(self, codigo, payload):
        cuerpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._registrar_peticion(codigo)
        self._respuesta_enviada = True
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(cuerpo)

    def _enviar_sin_contenido(self, codigo=204):
        self._registrar_peticion(codigo)
        self._respuesta_enviada = True
        self.send_response(codigo)
        self.send_header("Connection", "close")
        self.end_headers()

    def _enviar_error_json(self, error):
        self._enviar_json(error[0], {"error": error[1]})

    def _verificar_api_key(self):
        api_keys = getattr(self.server, "api_keys", None)
        if not api_keys:
            return True
        clave = (self.headers.get("X-API-Key") or "").strip()
        if clave in api_keys:
            return True
        almacen = self._obtener_almacen()
        if almacen is not None:
            almacen.registrar_evento(
                "API_KEY_RECHAZADA",
                self.client_address[0] if self.client_address else "-",
                "Peticion sin X-API-Key valida",
            )
        self._enviar_json(401, {"error": "X-API-Key invalida o ausente"})
        return False

    # ------------------------------------------------------------------
    # Tolerancia a fallos y errores homogeneos en JSON
    # ------------------------------------------------------------------
    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        try:
            texto = message or self.responses.get(code, ("Error",))[0]
            self._enviar_json(code, {"error": texto})
        except OSError:
            pass

    def handle_one_request(self):
        self._respuesta_enviada = False
        try:
            super().handle_one_request()
        except OSError as exc:
            self.close_connection = True
            almacen = self._obtener_almacen()
            if almacen is not None:
                almacen.registrar_evento(
                    "CONEXION_INTERRUMPIDA",
                    self.client_address[0] if self.client_address else "-",
                    type(exc).__name__,
                )
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            if not self._respuesta_enviada:
                try:
                    self._enviar_json(500, {"error": "Error interno del servidor"})
                except OSError:
                    pass

    def log_message(self, formato, *args):
        sys.stderr.write(
            "[%s] %s %s\n"
            % (datetime.now().strftime("%H:%M:%S"), self.client_address[0], formato % args)
        )

    # ------------------------------------------------------------------
    # Enrutamiento principal
    # ------------------------------------------------------------------
    def do_GET(self):
        ruta, _ = self._ruta_y_query()
        if ruta == "/salud":
            self.manejar_salud()
        elif ruta == "/umbrales":
            self.manejar_get_umbrales()
        elif ruta == "/nodos":
            self.manejar_get_nodos()
        elif ruta == "/incidencias" or ruta.startswith("/incidencias/"):
            self.manejar_get_incidencias()
        elif ruta in ("/logs", "/contadores", "/alertas"):
            self.manejar_get_auditoria()
        else:
            self._enviar_json(404, {"error": "Ruta no encontrada"})

    def manejar_salud(self):
        conexion = self.connection
        cifrado = conexion.cipher() if isinstance(conexion, ssl.SSLSocket) else None
        almacen = self._obtener_almacen()
        payload = {
            "estado": "ok",
            "ip_lan": getattr(self.server, "ip_lan", "127.0.0.1"),
            "puerto": self.server.server_address[1],
            "tls": isinstance(conexion, ssl.SSLSocket),
            "version_tls": conexion.version() if cifrado else None,
            "cifrado": cifrado[0] if cifrado else None,
            "hora": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        obtener_metricas = getattr(self.server, "obtener_metricas", None)
        if callable(obtener_metricas):
            try:
                payload["recursos"] = obtener_metricas(intervalo_cpu=0.05)
            except Exception:
                pass
        if almacen is not None:
            payload["umbrales"] = almacen.obtener_umbrales()
        self._enviar_json(200, payload)

    def manejar_get_umbrales(self):
        if not self._verificar_api_key():
            return
        self._enviar_json(200, self._obtener_almacen().obtener_umbrales())

    def manejar_patch_umbrales(self):
        if not self._verificar_api_key():
            return
        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return
        almacen = self._obtener_almacen()
        origen = datos.get("origen") or (self.client_address[0] if self.client_address else "api")
        try:
            nuevos = almacen.actualizar_umbrales(datos, origen=origen)
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return
        notificador = self._obtener_notificador()
        if notificador is not None:
            notificador.umbral = nuevos["umbral_abiertas"]
        self._enviar_json(200, nuevos)

    def manejar_get_nodos(self):
        if not self._verificar_api_key():
            return
        self._enviar_json(200, self._obtener_almacen().listar_nodos())

    def manejar_latido_nodo(self):
        if not self._verificar_api_key():
            return
        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return
        ip_cliente = self.client_address[0] if self.client_address else "127.0.0.1"
        try:
            nodo, accion, umbrales = self._obtener_almacen().registrar_latido_nodo(
                datos, ip_remota=ip_cliente, consumir_accion=True
            )
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return
        self._enviar_json(
            200,
            {
                "nodo": nodo,
                "accion_pendiente": accion,
                "umbrales": umbrales,
            },
        )

    def manejar_patch_nodo(self, nodo_id):
        if not self._verificar_api_key():
            return
        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return
        almacen = self._obtener_almacen()
        origen = self.client_address[0] if self.client_address else "admin"
        if nodo_id == "servidor-central" and datos.get("accion") == "mitigar":
            mitigar_fn = getattr(self.server, "mitigar_servidor", None)
            if callable(mitigar_fn):
                res = mitigar_fn(origen=origen)
                nodos = {n["nodo_id"]: n for n in almacen.listar_nodos()}
                self._enviar_json(200, {"nodo": nodos.get("servidor-central"), "mitigacion": res})
                return
        try:
            actualizado = almacen.administrar_nodo(
                nodo_id,
                estado_admin=datos.get("estado_admin"),
                accion=datos.get("accion"),
                diagnostico=datos.get("diagnostico"),
                nombre=datos.get("nombre"),
                usuario=datos.get("usuario"),
                origen=origen,
            )
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return
        if actualizado is None:
            self._enviar_json(404, {"error": "Nodo no encontrado"})
            return
        self._enviar_json(200, actualizado)

    def manejar_mitigar(self):
        if not self._verificar_api_key():
            return
        datos, error = self._leer_json_cuerpo()
        if error is not None:
            datos = {}
        incidencia_id = datos.get("incidencia_id")
        nodo_id = datos.get("nodo_id")
        origen = self.client_address[0] if self.client_address else "admin"
        almacen = self._obtener_almacen()

        if nodo_id and nodo_id != "servidor-central":
            nodo = almacen.administrar_nodo(nodo_id, accion="mitigar", origen=origen)
            if nodo is None:
                self._enviar_json(404, {"error": "Nodo no encontrado"})
                return
            if incidencia_id:
                almacen.actualizar_estado(int(incidencia_id), "en_proceso")
            self._enviar_json(
                200,
                {
                    "mitigado": True,
                    "nodo": nodo,
                    "detalle": f"Orden de mitigacion enviada al nodo {nodo_id}",
                },
            )
            return

        mitigar_fn = getattr(self.server, "mitigar_servidor", None)
        if callable(mitigar_fn):
            res = mitigar_fn(inc_id=incidencia_id, origen=origen)
            self._enviar_json(200, res)
            return
        self._enviar_json(200, {"mitigado": True, "detalle": "Mitigacion registrada"})

    # ==================================================================
    # ZONA RODRIGO GARCIA (F4 y F5) - rama feature/registro-consultas-agente
    # ==================================================================
    def do_POST(self):
        ruta, _ = self._ruta_y_query()
        if ruta == "/nodos/latido":
            self.manejar_latido_nodo()
            return
        if ruta == "/mitigar":
            self.manejar_mitigar()
            return
        if ruta != "/incidencias":
            self._enviar_json(404, {"error": "Ruta no encontrada"})
            return

        if not self._verificar_api_key():
            return

        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return

        almacen = self._obtener_almacen()
        origen_cliente = datos.get("origen") or (
            self.client_address[0] if self.client_address else None
        )
        try:
            incidencia, lista = almacen.crear_incidencia(
                datos.get("tipo"),
                datos.get("descripcion"),
                datos.get("estado", "abierta"),
                origen=origen_cliente,
            )
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return

        notificador = self._obtener_notificador()
        if notificador is not None:
            notificador.evaluar_umbral_telegram(incidencia, lista)

        self._enviar_json(201, incidencia)

    def manejar_get_incidencias(self):
        # F5: GET /incidencias (?tipo=&estado=) y GET /incidencias/<id>.
        if not self._verificar_api_key():
            return

        ruta, query = self._ruta_y_query()
        almacen = self._obtener_almacen()

        if ruta == "/incidencias":
            tipo = query.get("tipo", [None])[0]
            estado = query.get("estado", [None])[0]
            lista = almacen.listar_incidencias(tipo=tipo, estado=estado)
            self._enviar_json(200, lista)
            return

        incidencia_id, error_id = self._extraer_id_incidencia(ruta)
        if error_id is not None:
            self._enviar_error_json(error_id)
            return

        incidencia = almacen.obtener_incidencia(incidencia_id)
        if incidencia is None:
            self._enviar_json(404, {"error": "Incidencia no encontrada"})
            return

        self._enviar_json(200, incidencia)

    # ==================================================================
    # ZONA FERNANDA (F7 y F8) - rama feature/gestion-auditoria-cliente
    # ==================================================================
    def do_PATCH(self):
        ruta, _ = self._ruta_y_query()
        if ruta == "/umbrales":
            self.manejar_patch_umbrales()
            return
        nodo_id = self._extraer_id_nodo(ruta)
        if nodo_id is not None:
            self.manejar_patch_nodo(nodo_id)
            return

        if not self._verificar_api_key():
            return

        incidencia_id, error_id = self._extraer_id_incidencia(ruta)
        if error_id is not None:
            self._enviar_error_json(error_id)
            return

        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return

        almacen = self._obtener_almacen()
        try:
            actualizada = almacen.actualizar_estado(
                incidencia_id, datos.get("estado")
            )
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return

        if actualizada is None:
            self._enviar_json(404, {"error": "Incidencia no encontrada"})
            return

        self._enviar_json(200, actualizada)

    def do_PUT(self):
        if not self._verificar_api_key():
            return

        ruta, _ = self._ruta_y_query()
        incidencia_id, error_id = self._extraer_id_incidencia(ruta)
        if error_id is not None:
            self._enviar_error_json(error_id)
            return

        datos, error = self._leer_json_cuerpo()
        if error is not None:
            self._enviar_error_json(error)
            return

        almacen = self._obtener_almacen()
        try:
            reemplazada = almacen.reemplazar_incidencia(
                incidencia_id,
                datos.get("tipo"),
                datos.get("descripcion"),
            )
        except ValueError as exc:
            self._enviar_json(400, {"error": str(exc)})
            return

        if reemplazada is None:
            self._enviar_json(404, {"error": "Incidencia no encontrada"})
            return

        self._enviar_json(200, reemplazada)

    def do_DELETE(self):
        if not self._verificar_api_key():
            return

        ruta, _ = self._ruta_y_query()
        nodo_id = self._extraer_id_nodo(ruta)
        if nodo_id is not None:
            if not self._obtener_almacen().eliminar_nodo(nodo_id):
                self._enviar_json(404, {"error": "Nodo no encontrado"})
                return
            self._enviar_sin_contenido(204)
            return

        incidencia_id, error_id = self._extraer_id_incidencia(ruta)
        if error_id is not None:
            self._enviar_error_json(error_id)
            return

        eliminada = self._obtener_almacen().eliminar_incidencia(incidencia_id)
        if not eliminada:
            self._enviar_json(404, {"error": "Incidencia no encontrada"})
            return

        self._enviar_sin_contenido(204)

    def manejar_get_auditoria(self):
        if not self._verificar_api_key():
            return

        ruta, _ = self._ruta_y_query()
        almacen = self._obtener_almacen()

        if ruta == "/logs":
            self._enviar_json(200, almacen.obtener_logs())
        elif ruta == "/contadores":
            self._enviar_json(200, almacen.obtener_contadores())
        elif ruta == "/alertas":
            self._enviar_json(200, almacen.cargar_alertas())
        else:
            self._enviar_json(404, {"error": "Ruta no encontrada"})
