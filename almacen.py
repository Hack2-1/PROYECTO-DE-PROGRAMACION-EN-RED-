"""F2 - Persistencia concurrente en SQLite indexado + JSON con candado (Eddi Michael).

Incluye:
- Tablas indexadas de incidencias y alertas_telegram (modo WAL) + espejo atomico JSON.
- Configuracion dinamica persistente de 3 niveles de umbrales (/umbrales).
- Padron en vivo de nodos/clientes conectados en la LAN del router (/nodos).
"""

from contextlib import closing
from collections import deque
from datetime import datetime
import copy
import json
import os
import sqlite3
import threading
import time

import config

ESTADOS_VALIDOS = ("abierta", "en_proceso", "resuelta")
ROLES_NODO_VALIDOS = (
    "servidor",
    "admin_central",
    "monitoreo",
    "agente",
    "soporte",
    "admin",
    "cajero",
    "caja",
    "cliente",
    "web",
)
ESTADOS_ADMIN_NODO = ("activo", "mantenimiento")
ACCIONES_NODO_VALIDAS = ("", "escanear_ahora", "mitigar")
MAX_LOGS = 1000


def _ahora():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _fecha_de_hora(hora):
    texto = str(hora or "").strip()
    return texto[:10] if len(texto) >= 10 else ""


def _familia(codigo):
    if 200 <= codigo < 300:
        return "2xx"
    if 400 <= codigo < 500:
        return "4xx"
    if 500 <= codigo < 600:
        return "5xx"
    return "otros"


def _texto_obligatorio(valor, campo):
    if not isinstance(valor, str) or not valor.strip():
        raise ValueError("El campo '%s' es obligatorio y no puede estar vacio" % campo)
    return valor.strip()


def _validar_estado(estado):
    if estado not in ESTADOS_VALIDOS:
        raise ValueError(
            "Estado invalido: debe ser uno de %s" % ", ".join(ESTADOS_VALIDOS)
        )
    return estado


def clasificar_nivel(valor, niveles):
    """Devuelve 0 (normal), 1 (preventivo), 2 (prioritario) o 3 (emergencia critica)."""
    if valor is None or not isinstance(niveles, dict):
        return 0
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return 0
    if v >= float(niveles.get("nivel_3", 98.0)):
        return 3
    if v >= float(niveles.get("nivel_2", 80.0)):
        return 2
    if v >= float(niveles.get("nivel_1", 60.0)):
        return 1
    return 0


def etiqueta_nivel(nivel_int):
    return {
        0: "normal",
        1: "nivel_1",
        2: "nivel_2",
        3: "nivel_3",
    }.get(nivel_int, "normal")


def _validar_trio_niveles(recurso, datos_recurso, base):
    fusion = dict(base)
    for clave in ("nivel_1", "nivel_2", "nivel_3"):
        if clave in datos_recurso and datos_recurso[clave] is not None:
            try:
                fusion[clave] = round(float(datos_recurso[clave]), 1)
            except (TypeError, ValueError):
                raise ValueError("Valor numerico invalido en %s.%s" % (recurso, clave))
    n1, n2, n3 = fusion["nivel_1"], fusion["nivel_2"], fusion["nivel_3"]
    if not (1.0 <= n1 < n2 < n3 <= 100.0):
        raise ValueError(
            "Umbrales de %s invalidos (%.1f, %.1f, %.1f): se requiere 1 <= nivel_1 < nivel_2 < nivel_3 <= 100"
            % (recurso, n1, n2, n3)
        )
    return fusion


class AlmacenBitacora:
    def __init__(
        self,
        ruta_incidencias="incidencias.json",
        ruta_alertas="alertas_telegram.json",
        ruta_db=None,
    ):
        self.ruta_incidencias = ruta_incidencias
        self.ruta_alertas = ruta_alertas
        if ruta_db is None:
            directorio = os.path.dirname(os.path.abspath(ruta_incidencias))
            self.ruta_db = os.path.join(directorio, "bitacora.db")
        else:
            self.ruta_db = ruta_db
        self._lock = threading.Lock()
        self._lock_alertas = threading.Lock()
        self._lock_auditoria = threading.Lock()
        self._lock_config = threading.Lock()
        self._lock_nodos = threading.Lock()
        self._lock_db = threading.Lock()
        self._incidencias = []
        self._siguiente_id = 1
        self._logs = deque(maxlen=MAX_LOGS)
        self._id_log = 0
        self._contadores = {
            "total": 0,
            "por_metodo": {},
            "por_familia": {},
            "por_metodo_familia": {},
        }
        self._umbrales = None
        self._inicializar_db()
        self.cargar()
        self._sincronizar_alertas_inicial()
        self._cargar_umbrales_inicial()

    # ------------------------------------------------------------------
    # SQLite indexado (bitacora.db)
    # ------------------------------------------------------------------
    def _conectar_db(self):
        conn = sqlite3.connect(self.ruta_db, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _inicializar_db(self):
        directorio = os.path.dirname(os.path.abspath(self.ruta_db))
        if directorio:
            os.makedirs(directorio, exist_ok=True)
        with self._lock_db, closing(self._conectar_db()) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS incidencias (
                    id INTEGER PRIMARY KEY,
                    tipo TEXT NOT NULL,
                    descripcion TEXT NOT NULL,
                    estado TEXT NOT NULL,
                    hora TEXT NOT NULL,
                    fecha TEXT NOT NULL,
                    origen TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_incidencias_fecha ON incidencias(fecha);
                CREATE INDEX IF NOT EXISTS idx_incidencias_estado ON incidencias(estado);
                CREATE INDEX IF NOT EXISTS idx_incidencias_tipo ON incidencias(tipo);

                CREATE TABLE IF NOT EXISTS alertas_telegram (
                    id_alerta INTEGER PRIMARY KEY,
                    hora TEXT NOT NULL,
                    fecha TEXT NOT NULL,
                    incidencia_id INTEGER,
                    tipo_incidencia TEXT,
                    motivo TEXT,
                    estado_envio TEXT,
                    codigo_http INTEGER,
                    detalle TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_alertas_fecha ON alertas_telegram(fecha);

                CREATE TABLE IF NOT EXISTS configuracion (
                    clave TEXT PRIMARY KEY,
                    valor_json TEXT NOT NULL,
                    actualizado_en TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS nodos (
                    nodo_id TEXT PRIMARY KEY,
                    nombre TEXT NOT NULL,
                    rol TEXT NOT NULL,
                    ip TEXT NOT NULL,
                    mac TEXT DEFAULT '',
                    usuario TEXT DEFAULT '',
                    cpu_porcentaje REAL DEFAULT 0.0,
                    ram_porcentaje REAL DEFAULT 0.0,
                    disco_porcentaje REAL DEFAULT 0.0,
                    nivel_alerta TEXT DEFAULT 'normal',
                    puertos_vigilados TEXT DEFAULT '[]',
                    puertos_expuestos TEXT DEFAULT '[]',
                    estado_admin TEXT DEFAULT 'activo',
                    accion_pendiente TEXT DEFAULT '',
                    diagnostico TEXT DEFAULT '',
                    ultima_conexion TEXT NOT NULL,
                    epoch REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dispositivos_mac (
                    mac TEXT PRIMARY KEY,
                    nombre_asociado TEXT NOT NULL,
                    nombre_fijo INTEGER DEFAULT 0,
                    usuario TEXT DEFAULT '',
                    rol TEXT DEFAULT '',
                    ultima_ip TEXT DEFAULT '',
                    actualizado_en TEXT NOT NULL
                );
                """
            )
            columnas_nodos = {
                f["name"] for f in conn.execute("PRAGMA table_info(nodos)").fetchall()
            }
            if "mac" not in columnas_nodos:
                conn.execute("ALTER TABLE nodos ADD COLUMN mac TEXT DEFAULT ''")
            if "usuario" not in columnas_nodos:
                conn.execute("ALTER TABLE nodos ADD COLUMN usuario TEXT DEFAULT ''")
            conn.commit()

    def _sincronizar_incidencias_db(self):
        filas = [
            (
                i["id"],
                i.get("tipo", ""),
                i.get("descripcion", ""),
                i.get("estado", "abierta"),
                i.get("hora", ""),
                _fecha_de_hora(i.get("hora", "")),
                i.get("origen"),
            )
            for i in self._incidencias
        ]
        with self._lock_db, closing(self._conectar_db()) as conn:
            conn.execute("DELETE FROM incidencias")
            conn.executemany(
                """
                INSERT INTO incidencias (id, tipo, descripcion, estado, hora, fecha, origen)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                filas,
            )
            conn.commit()

    def _cargar_incidencias_desde_db(self):
        with self._lock_db, closing(self._conectar_db()) as conn:
            filas = conn.execute(
                "SELECT id, tipo, descripcion, estado, hora, origen FROM incidencias ORDER BY id ASC"
            ).fetchall()
        resultado = []
        for fila in filas:
            item = {
                "id": fila["id"],
                "tipo": fila["tipo"],
                "descripcion": fila["descripcion"],
                "estado": fila["estado"],
                "hora": fila["hora"],
            }
            if fila["origen"]:
                item["origen"] = fila["origen"]
            resultado.append(item)
        return resultado

    def _sincronizar_alertas_inicial(self):
        with self._lock_alertas:
            datos = self._leer_json(self.ruta_alertas)
            if not isinstance(datos, list) or not datos:
                return
            filas = [
                (
                    a.get("id_alerta"),
                    a.get("hora", ""),
                    _fecha_de_hora(a.get("hora", "")),
                    a.get("incidencia_id"),
                    a.get("tipo_incidencia"),
                    a.get("motivo"),
                    a.get("estado_envio"),
                    a.get("codigo_http"),
                    a.get("detalle"),
                )
                for a in datos
                if isinstance(a, dict) and isinstance(a.get("id_alerta"), int)
            ]
            if not filas:
                return
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO alertas_telegram (
                        id_alerta, hora, fecha, incidencia_id, tipo_incidencia,
                        motivo, estado_envio, codigo_http, detalle
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    filas,
                )
                conn.commit()

    # ------------------------------------------------------------------
    # Configuracion dinamica de umbrales (3 niveles)
    # ------------------------------------------------------------------
    def _cargar_umbrales_inicial(self):
        por_defecto = config.umbrales_por_defecto()
        por_defecto["actualizado_en"] = _ahora()
        por_defecto["actualizado_por"] = "config_inicial"
        with self._lock_config:
            with self._lock_db, closing(self._conectar_db()) as conn:
                fila = conn.execute(
                    "SELECT valor_json FROM configuracion WHERE clave = 'umbrales'"
                ).fetchone()
            if fila:
                try:
                    guardado = json.loads(fila["valor_json"])
                    if isinstance(guardado, dict) and "cpu" in guardado and "ram" in guardado:
                        self._umbrales = guardado
                        return
                except ValueError:
                    pass
            self._umbrales = por_defecto
            self._guardar_umbrales_db(self._umbrales)

    def _guardar_umbrales_db(self, datos):
        hora = datos.get("actualizado_en") or _ahora()
        with self._lock_db, closing(self._conectar_db()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO configuracion (clave, valor_json, actualizado_en)
                VALUES ('umbrales', ?, ?)
                """,
                (json.dumps(datos, ensure_ascii=False), hora),
            )
            conn.commit()

    def obtener_umbrales(self):
        with self._lock_config:
            return copy.deepcopy(self._umbrales)

    def actualizar_umbrales(self, cambios, origen="admin"):
        if not isinstance(cambios, dict) or not cambios:
            raise ValueError("Se requiere un objeto JSON con los parametros a modificar")
        with self._lock_config:
            nuevo = copy.deepcopy(self._umbrales)
            modificados = False

            # Formato abreviado opcional: {"recurso": "cpu", "nivel_1": 60, "nivel_2": 80, "nivel_3": 98}
            if "recurso" in cambios:
                rec = str(cambios.get("recurso", "")).strip().lower()
                if rec not in ("cpu", "ram", "disco"):
                    raise ValueError("Recurso invalido: usa cpu, ram o disco")
                nuevo[rec] = _validar_trio_niveles(rec, cambios, nuevo[rec])
                modificados = True

            for rec in ("cpu", "ram", "disco"):
                if rec in cambios:
                    if not isinstance(cambios[rec], dict):
                        raise ValueError("El campo '%s' debe ser un objeto con nivel_1, nivel_2, nivel_3" % rec)
                    nuevo[rec] = _validar_trio_niveles(rec, cambios[rec], nuevo[rec])
                    modificados = True

            if "intervalo_segundos" in cambios and cambios["intervalo_segundos"] is not None:
                try:
                    interv = int(cambios["intervalo_segundos"])
                except (TypeError, ValueError):
                    raise ValueError("intervalo_segundos debe ser un entero")
                if not (2 <= interv <= 3600):
                    raise ValueError("intervalo_segundos debe estar entre 2 y 3600 segundos")
                nuevo["intervalo_segundos"] = interv
                modificados = True

            if "umbral_abiertas" in cambios and cambios["umbral_abiertas"] is not None:
                try:
                    abiertas = int(cambios["umbral_abiertas"])
                except (TypeError, ValueError):
                    raise ValueError("umbral_abiertas debe ser un entero")
                if not (1 <= abiertas <= 100):
                    raise ValueError("umbral_abiertas debe estar entre 1 y 100")
                nuevo["umbral_abiertas"] = abiertas
                modificados = True

            if not modificados:
                raise ValueError("No se incluyeron parametros de umbral reconocidos")

            nuevo["actualizado_en"] = _ahora()
            nuevo["actualizado_por"] = str(origen or "admin")
            self._umbrales = nuevo
            self._guardar_umbrales_db(nuevo)

        self.registrar_evento(
            "UMBRALES_ACTUALIZADOS",
            str(origen or "admin"),
            "CPU=%s RAM=%s Disco=%s (%ds)"
            % (
                list(nuevo["cpu"].values()),
                list(nuevo["ram"].values()),
                list(nuevo["disco"].values()),
                nuevo["intervalo_segundos"],
            ),
        )
        return copy.deepcopy(nuevo)

    # ------------------------------------------------------------------
    # Padron de nodos / clientes conectados en la LAN del router (IP + MAC)
    # ------------------------------------------------------------------
    def _fila_a_nodo(self, fila, ahora_epoch, ventana_linea):
        edad = max(0, int(round(ahora_epoch - float(fila["epoch"]))))
        try:
            vigilados = json.loads(fila["puertos_vigilados"] or "[]")
        except ValueError:
            vigilados = []
        try:
            expuestos = json.loads(fila["puertos_expuestos"] or "[]")
        except ValueError:
            expuestos = []
        claves = fila.keys()
        return {
            "nodo_id": fila["nodo_id"],
            "nombre": fila["nombre"],
            "rol": fila["rol"],
            "ip": fila["ip"],
            "mac": (fila["mac"] if "mac" in claves else "") or "",
            "usuario": (fila["usuario"] if "usuario" in claves else "") or "",
            "cpu_porcentaje": round(float(fila["cpu_porcentaje"] or 0.0), 1),
            "ram_porcentaje": round(float(fila["ram_porcentaje"] or 0.0), 1),
            "disco_porcentaje": round(float(fila["disco_porcentaje"] or 0.0), 1),
            "nivel_alerta": fila["nivel_alerta"] or "normal",
            "puertos_vigilados": vigilados,
            "puertos_expuestos": expuestos,
            "estado_admin": fila["estado_admin"] or "activo",
            "accion_pendiente": fila["accion_pendiente"] or "",
            "diagnostico": fila["diagnostico"] or "",
            "ultima_conexion": fila["ultima_conexion"],
            "segundos_sin_reporte": edad,
            "en_linea": edad <= ventana_linea,
        }

    def registrar_latido_nodo(self, datos, ip_remota=None, consumir_accion=True):
        if not isinstance(datos, dict):
            raise ValueError("Datos de nodo invalidos")
        nodo_id = _texto_obligatorio(datos.get("nodo_id"), "nodo_id").lower().replace(" ", "-")[:64]
        nombre = str(datos.get("nombre") or nodo_id).strip()[:80]
        rol = str(datos.get("rol") or "agente").strip().lower()
        if rol not in ROLES_NODO_VALIDOS:
            rol = "cliente"
        ip = str(datos.get("ip") or ip_remota or "127.0.0.1").strip()
        mac = config.normalizar_mac(datos.get("mac")) or config.obtener_mac_por_ip(ip)
        usuario = str(datos.get("usuario") or "").strip()[:40]
        es_servidor = bool(datos.get("es_servidor")) or rol == "servidor"
        forzar_nombre = bool(datos.get("forzar_nombre"))

        # Si proviene de un navegador y conocemos la MAC fisica (distinta del servidor local), unificar por MAC
        id_anterior_web = None
        if mac and nodo_id.startswith("web-"):
            id_anterior_web = nodo_id
            sufijo_local = "-local" if mac == config.MAC_LOCAL_DETECTADA else ""
            nodo_id = "mac-" + mac.replace(":", "") + sufijo_local

        cpu = round(float(datos.get("cpu_porcentaje") or 0.0), 1)
        ram = round(float(datos.get("ram_porcentaje") or 0.0), 1)
        disco = round(float(datos.get("disco_porcentaje") or 0.0), 1)

        umbrales = self.obtener_umbrales()
        nivel_max = max(
            clasificar_nivel(cpu, umbrales["cpu"]),
            clasificar_nivel(ram, umbrales["ram"]),
            clasificar_nivel(disco, umbrales["disco"]),
        )
        expuestos = datos.get("puertos_expuestos")
        if not isinstance(expuestos, list):
            expuestos = []
        vigilados = datos.get("puertos_vigilados")
        if not isinstance(vigilados, list):
            vigilados = []
        if expuestos and nivel_max < 2:
            nivel_max = 2
        nivel_txt = etiqueta_nivel(nivel_max)
        diagnostico = str(datos.get("diagnostico") or "").strip()[:300]

        hora = _ahora()
        ahora_ep = time.time()
        ventana = max(umbrales["intervalo_segundos"] * 3, 60)

        with self._lock_nodos:
            with self._lock_db, closing(self._conectar_db()) as conn:
                if id_anterior_web and id_anterior_web != nodo_id:
                    conn.execute("DELETE FROM nodos WHERE nodo_id = ?", (id_anterior_web,))

                # Consultar asociacion persistente por direccion MAC (sin que el demonio servidor pise clientes)
                if mac and not es_servidor:
                    reg_mac = conn.execute(
                        "SELECT nombre_asociado, nombre_fijo, usuario, rol FROM dispositivos_mac WHERE mac = ?",
                        (mac,),
                    ).fetchone()
                    fijo_actual = 1 if forzar_nombre else (reg_mac["nombre_fijo"] if reg_mac else 0)
                    if reg_mac and reg_mac["nombre_fijo"] and not forzar_nombre:
                        nombre = reg_mac["nombre_asociado"]
                    if not usuario and reg_mac and reg_mac["usuario"]:
                        usuario = reg_mac["usuario"]
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO dispositivos_mac (
                            mac, nombre_asociado, nombre_fijo, usuario, rol, ultima_ip, actualizado_en
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            mac,
                            nombre,
                            fijo_actual,
                            usuario,
                            rol,
                            ip,
                            hora,
                        ),
                    )

                existente = conn.execute(
                    "SELECT estado_admin, accion_pendiente, diagnostico, mac, usuario FROM nodos WHERE nodo_id = ?",
                    (nodo_id,),
                ).fetchone()
                estado_admin = existente["estado_admin"] if existente else "activo"
                accion_actual = existente["accion_pendiente"] if existente else ""
                if not diagnostico and existente:
                    diagnostico = existente["diagnostico"] or ""
                if not mac and existente:
                    mac = existente["mac"] or ""
                if not usuario and existente:
                    usuario = existente["usuario"] or ""
                nueva_accion = "" if consumir_accion else accion_actual

                conn.execute(
                    """
                    INSERT OR REPLACE INTO nodos (
                        nodo_id, nombre, rol, ip, mac, usuario, cpu_porcentaje, ram_porcentaje,
                        disco_porcentaje, nivel_alerta, puertos_vigilados, puertos_expuestos,
                        estado_admin, accion_pendiente, diagnostico, ultima_conexion, epoch
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        nodo_id,
                        nombre,
                        rol,
                        ip,
                        mac,
                        usuario,
                        cpu,
                        ram,
                        disco,
                        nivel_txt,
                        json.dumps(vigilados),
                        json.dumps(expuestos),
                        estado_admin,
                        nueva_accion,
                        diagnostico,
                        hora,
                        ahora_ep,
                    ),
                )
                conn.commit()
                fila = conn.execute("SELECT * FROM nodos WHERE nodo_id = ?", (nodo_id,)).fetchone()
                nodo = self._fila_a_nodo(fila, ahora_ep, ventana)
        return nodo, accion_actual, umbrales

    def listar_nodos(self):
        umbrales = self.obtener_umbrales()
        ventana = max(umbrales["intervalo_segundos"] * 3, 60)
        ahora_ep = time.time()
        with self._lock_nodos:
            with self._lock_db, closing(self._conectar_db()) as conn:
                filas = conn.execute(
                    "SELECT * FROM nodos ORDER BY CASE rol WHEN 'servidor' THEN 0 ELSE 1 END, nombre ASC"
                ).fetchall()
        return [self._fila_a_nodo(f, ahora_ep, ventana) for f in filas]

    def administrar_nodo(
        self,
        nodo_id,
        estado_admin=None,
        accion=None,
        diagnostico=None,
        nombre=None,
        usuario=None,
        origen="admin",
    ):
        umbrales = self.obtener_umbrales()
        ventana = max(umbrales["intervalo_segundos"] * 3, 60)
        ahora_ep = time.time()
        with self._lock_nodos:
            with self._lock_db, closing(self._conectar_db()) as conn:
                fila = conn.execute("SELECT * FROM nodos WHERE nodo_id = ?", (nodo_id,)).fetchone()
                if fila is None:
                    return None
                nuevo_estado = fila["estado_admin"]
                if estado_admin is not None:
                    if estado_admin not in ESTADOS_ADMIN_NODO:
                        raise ValueError("estado_admin invalido: usa activo o mantenimiento")
                    nuevo_estado = estado_admin
                nueva_accion = fila["accion_pendiente"]
                if accion is not None:
                    if accion not in ACCIONES_NODO_VALIDAS:
                        raise ValueError("accion invalida: usa escanear_ahora, mitigar o vacio")
                    nueva_accion = accion
                nuevo_diag = fila["diagnostico"] if diagnostico is None else str(diagnostico)[:300]
                nuevo_nombre = fila["nombre"] if not nombre else str(nombre).strip()[:80]
                nuevo_usuario = fila["usuario"] if usuario is None else str(usuario).strip()[:40]

                conn.execute(
                    """
                    UPDATE nodos
                    SET nombre = ?, usuario = ?, estado_admin = ?, accion_pendiente = ?, diagnostico = ?
                    WHERE nodo_id = ?
                    """,
                    (nuevo_nombre, nuevo_usuario, nuevo_estado, nueva_accion, nuevo_diag, nodo_id),
                )
                mac_nodo = fila["mac"] or ""
                if mac_nodo and (nombre or usuario is not None):
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO dispositivos_mac (
                            mac, nombre_asociado, nombre_fijo, usuario, rol, ultima_ip, actualizado_en
                        ) VALUES (?, ?, 1, ?, ?, ?, ?)
                        """,
                        (mac_nodo, nuevo_nombre, nuevo_usuario, fila["rol"], fila["ip"], _ahora()),
                    )
                conn.commit()
                actualizada = conn.execute("SELECT * FROM nodos WHERE nodo_id = ?", (nodo_id,)).fetchone()
                nodo = self._fila_a_nodo(actualizada, ahora_ep, ventana)
        self.registrar_evento(
            "NODO_ADMINISTRADO",
            str(origen),
            "%s -> nombre=%s estado=%s accion=%s" % (nodo_id, nuevo_nombre, nuevo_estado, nueva_accion or "ninguna"),
        )
        return nodo

    def eliminar_nodo(self, nodo_id):
        with self._lock_nodos:
            with self._lock_db, closing(self._conectar_db()) as conn:
                cur = conn.execute("DELETE FROM nodos WHERE nodo_id = ?", (nodo_id,))
                conn.commit()
                return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Persistencia JSON y carga inicial
    # ------------------------------------------------------------------
    @staticmethod
    def _escribir_atomico(ruta, datos):
        temporal = "%s.tmp.%d.%d" % (ruta, os.getpid(), threading.get_ident())
        try:
            with open(temporal, "w", encoding="utf-8") as archivo:
                json.dump(datos, archivo, ensure_ascii=False, indent=2)
                archivo.flush()
                os.fsync(archivo.fileno())
            os.replace(temporal, ruta)
        finally:
            if os.path.exists(temporal):
                os.remove(temporal)

    @staticmethod
    def _leer_json(ruta):
        if not os.path.exists(ruta):
            return None
        try:
            with open(ruta, "r", encoding="utf-8") as archivo:
                return json.load(archivo)
        except (json.JSONDecodeError, UnicodeDecodeError):
            os.replace(ruta, "%s.corrupto-%d" % (ruta, int(time.time())))
            return None

    def cargar(self):
        with self._lock:
            archivo_existia = os.path.exists(self.ruta_incidencias)
            datos = self._leer_json(self.ruta_incidencias)
            declarado = 1
            if isinstance(datos, dict):
                lista = datos.get("incidencias", [])
                declarado = datos.get("siguiente_id", 1)
            elif isinstance(datos, list):
                lista = datos
            elif not archivo_existia:
                lista = self._cargar_incidencias_desde_db()
            else:
                lista = []
            lista = [i for i in lista if isinstance(i, dict) and isinstance(i.get("id"), int)]
            maximo = max((i["id"] for i in lista), default=0)
            if not isinstance(declarado, int):
                declarado = 1
            self._incidencias = lista
            self._siguiente_id = max(declarado, maximo + 1)
            self._sincronizar_incidencias_db()
            if not archivo_existia and lista:
                self._escribir_atomico(
                    self.ruta_incidencias,
                    {"siguiente_id": self._siguiente_id, "incidencias": self._incidencias},
                )

    def _guardar_json_sin_lock(self):
        self._escribir_atomico(
            self.ruta_incidencias,
            {"siguiente_id": self._siguiente_id, "incidencias": self._incidencias},
        )

    def _guardar_sin_lock(self):
        self._sincronizar_incidencias_db()
        self._guardar_json_sin_lock()

    def guardar(self):
        with self._lock:
            self._guardar_sin_lock()

    # ------------------------------------------------------------------
    # Incidencias (contrato CRUD)
    # ------------------------------------------------------------------
    def crear_incidencia(self, tipo, descripcion, estado="abierta", origen=None):
        tipo = _texto_obligatorio(tipo, "tipo")
        descripcion = _texto_obligatorio(descripcion, "descripcion")
        estado = _validar_estado(estado)
        with self._lock:
            hora = _ahora()
            incidencia = {
                "id": self._siguiente_id,
                "tipo": tipo,
                "descripcion": descripcion,
                "estado": estado,
                "hora": hora,
            }
            if origen:
                incidencia["origen"] = str(origen)
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.execute(
                    """
                    INSERT INTO incidencias (id, tipo, descripcion, estado, hora, fecha, origen)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        incidencia["id"],
                        tipo,
                        descripcion,
                        estado,
                        hora,
                        _fecha_de_hora(hora),
                        incidencia.get("origen"),
                    ),
                )
                conn.commit()
            self._incidencias.append(incidencia)
            self._siguiente_id += 1
            self._guardar_json_sin_lock()
            return dict(incidencia), [dict(i) for i in self._incidencias]

    def listar_incidencias(self, tipo=None, estado=None):
        with self._lock:
            return [
                dict(i)
                for i in self._incidencias
                if (not tipo or i.get("tipo") == tipo)
                and (not estado or i.get("estado") == estado)
            ]

    def _buscar(self, incidencia_id):
        for incidencia in self._incidencias:
            if incidencia["id"] == incidencia_id:
                return incidencia
        return None

    def obtener_incidencia(self, incidencia_id):
        with self._lock:
            encontrada = self._buscar(incidencia_id)
            return dict(encontrada) if encontrada else None

    def actualizar_estado(self, incidencia_id, nuevo_estado):
        _validar_estado(nuevo_estado)
        with self._lock:
            encontrada = self._buscar(incidencia_id)
            if encontrada is None:
                return None
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.execute(
                    "UPDATE incidencias SET estado = ? WHERE id = ?",
                    (nuevo_estado, incidencia_id),
                )
                conn.commit()
            encontrada["estado"] = nuevo_estado
            self._guardar_json_sin_lock()
            return dict(encontrada)

    def reemplazar_incidencia(self, incidencia_id, tipo, descripcion):
        tipo = _texto_obligatorio(tipo, "tipo")
        descripcion = _texto_obligatorio(descripcion, "descripcion")
        with self._lock:
            encontrada = self._buscar(incidencia_id)
            if encontrada is None:
                return None
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.execute(
                    "UPDATE incidencias SET tipo = ?, descripcion = ?, estado = 'abierta' WHERE id = ?",
                    (tipo, descripcion, incidencia_id),
                )
                conn.commit()
            encontrada.update({"tipo": tipo, "descripcion": descripcion, "estado": "abierta"})
            self._guardar_json_sin_lock()
            return dict(encontrada)

    def eliminar_incidencia(self, incidencia_id):
        with self._lock:
            encontrada = self._buscar(incidencia_id)
            if encontrada is None:
                return False
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.execute("DELETE FROM incidencias WHERE id = ?", (incidencia_id,))
                conn.commit()
            self._incidencias.remove(encontrada)
            self._guardar_json_sin_lock()
            return True

    def resumen_por_fecha(self, fecha_iso):
        with self._lock_db, closing(self._conectar_db()) as conn:
            filas = conn.execute(
                """
                SELECT id, tipo, descripcion, estado, hora, origen
                FROM incidencias
                WHERE fecha = ?
                ORDER BY id DESC
                """,
                (fecha_iso,),
            ).fetchall()
            filas_estado = conn.execute(
                "SELECT estado, COUNT(*) AS total FROM incidencias WHERE fecha = ? GROUP BY estado",
                (fecha_iso,),
            ).fetchall()
            filas_tipo = conn.execute(
                "SELECT tipo, COUNT(*) AS total FROM incidencias WHERE fecha = ? GROUP BY tipo",
                (fecha_iso,),
            ).fetchall()
            fila_alertas = conn.execute(
                "SELECT COUNT(*) AS total FROM alertas_telegram WHERE fecha = ?",
                (fecha_iso,),
            ).fetchone()

        por_estado = {"abierta": 0, "en_proceso": 0, "resuelta": 0}
        for fila in filas_estado:
            por_estado[fila["estado"]] = fila["total"]
        por_tipo = {fila["tipo"]: fila["total"] for fila in filas_tipo}

        incidencias = []
        for fila in filas:
            item = {
                "id": fila["id"],
                "tipo": fila["tipo"],
                "descripcion": fila["descripcion"],
                "estado": fila["estado"],
                "hora": fila["hora"],
            }
            if fila["origen"]:
                item["origen"] = fila["origen"]
            incidencias.append(item)

        return {
            "fecha": fecha_iso,
            "total": len(incidencias),
            "por_estado": por_estado,
            "por_tipo": por_tipo,
            "total_alertas": fila_alertas["total"] if fila_alertas else 0,
            "incidencias": incidencias,
        }

    # ------------------------------------------------------------------
    # Bitacora de Telegram (alertas_telegram.json + SQLite)
    # ------------------------------------------------------------------
    def cargar_alertas(self):
        with self._lock_alertas:
            datos = self._leer_json(self.ruta_alertas)
            return datos if isinstance(datos, list) else []

    def registrar_alerta(self, evento):
        with self._lock_alertas:
            datos = self._leer_json(self.ruta_alertas)
            alertas = datos if isinstance(datos, list) else []
            hora = _ahora()
            registro = {
                "id_alerta": max((a.get("id_alerta", 0) for a in alertas), default=0) + 1,
                "hora": hora,
            }
            registro.update(evento)
            with self._lock_db, closing(self._conectar_db()) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO alertas_telegram (
                        id_alerta, hora, fecha, incidencia_id, tipo_incidencia,
                        motivo, estado_envio, codigo_http, detalle
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        registro["id_alerta"],
                        registro["hora"],
                        _fecha_de_hora(registro["hora"]),
                        registro.get("incidencia_id"),
                        registro.get("tipo_incidencia"),
                        registro.get("motivo"),
                        registro.get("estado_envio"),
                        registro.get("codigo_http"),
                        registro.get("detalle"),
                    ),
                )
                conn.commit()
            alertas.append(registro)
            self._escribir_atomico(self.ruta_alertas, alertas)
            return registro

    # ------------------------------------------------------------------
    # Auditoria en memoria (/logs y /contadores)
    # ------------------------------------------------------------------
    def registrar_peticion(self, metodo, ruta, codigo, cliente):
        familia = _familia(codigo)
        with self._lock_auditoria:
            self._id_log += 1
            self._logs.append(
                {
                    "id_log": self._id_log,
                    "hora": _ahora(),
                    "tipo": "HTTP",
                    "metodo": metodo,
                    "ruta": ruta,
                    "codigo": codigo,
                    "cliente": cliente,
                }
            )
            c = self._contadores
            c["total"] += 1
            c["por_metodo"][metodo] = c["por_metodo"].get(metodo, 0) + 1
            c["por_familia"][familia] = c["por_familia"].get(familia, 0) + 1
            fila = c["por_metodo_familia"].setdefault(metodo, {})
            fila[familia] = fila.get(familia, 0) + 1

    def registrar_evento(self, tipo, cliente, detalle):
        with self._lock_auditoria:
            self._id_log += 1
            self._logs.append(
                {
                    "id_log": self._id_log,
                    "hora": _ahora(),
                    "tipo": tipo,
                    "cliente": cliente,
                    "detalle": detalle,
                }
            )

    def obtener_logs(self):
        with self._lock_auditoria:
            return list(self._logs)

    def obtener_contadores(self):
        with self._lock_auditoria:
            c = self._contadores
            return {
                "total": c["total"],
                "por_metodo": dict(c["por_metodo"]),
                "por_familia": dict(c["por_familia"]),
                "por_metodo_familia": {m: dict(f) for m, f in c["por_metodo_familia"].items()},
            }
