import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import requests  # noqa: E402

from almacen import AlmacenBitacora  # noqa: E402
from agente_puertos import ejecutar_escaneo, verificar_recursos_locales  # noqa: E402
from cliente_admin import ClienteAPI  # noqa: E402
from cliente_pruebas_alertas import (  # noqa: E402
    escenario_acumulacion_tres_abiertas,
    escenario_puerto_no_autorizado,
    escenario_umbral_cpu,
    obtener_evidencia_alertas,
)
from generar_certificados import generar  # noqa: E402
from manejador_http import ManejadorBitacora  # noqa: E402
from notificador_telegram import BotComandos, NotificadorTelegram  # noqa: E402
from servidor_bitacora import (  # noqa: E402
    MonitorRecursosServidor,
    ServidorBitacoraHTTPS,
    construir_parser,
    crear_contexto_tls,
    main as servidor_main,
)
from web_tienda import ServidorWebTienda  # noqa: E402


class PruebasServidorTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.cert, cls.llave, _ = generar(cls.dir.name)
        cls.almacen = AlmacenBitacora(
            os.path.join(cls.dir.name, "i.json"), os.path.join(cls.dir.name, "a.json")
        )
        notificador = NotificadorTelegram("", "", cls.almacen)
        cls.servidor = ServidorBitacoraHTTPS(
            ("127.0.0.1", 0), cls.almacen, notificador, crear_contexto_tls(cls.cert, cls.llave)
        )
        cls.puerto = cls.servidor.server_address[1]
        cls.hilo = threading.Thread(target=cls.servidor.serve_forever, daemon=True)
        cls.hilo.start()
        cls.base = "https://127.0.0.1:%d" % cls.puerto

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()
        cls.dir.cleanup()

    def test_salud_por_https_con_certificado_verificado(self):
        r = requests.get(self.base + "/salud", verify=self.cert, timeout=10)
        self.assertEqual(r.status_code, 200)
        cuerpo = r.json()
        self.assertTrue(cuerpo["tls"])
        self.assertTrue(cuerpo["version_tls"].startswith("TLS"))
        self.assertIn("recursos", cuerpo)
        for campo in ("cpu_porcentaje", "ram_porcentaje", "disco_porcentaje"):
            self.assertIn(campo, cuerpo["recursos"])

    def test_http_plano_es_rechazado_y_registrado(self):
        antes = len([l for l in self.almacen.obtener_logs() if l["tipo"] == "TLS_RECHAZADO"])
        with socket.create_connection(("127.0.0.1", self.puerto), timeout=5) as s:
            s.sendall(b"GET /salud HTTP/1.1\r\nHost: x\r\n\r\n")
            try:
                s.recv(1024)
            except OSError:
                pass
        for _ in range(30):
            ahora = len([l for l in self.almacen.obtener_logs() if l["tipo"] == "TLS_RECHAZADO"])
            if ahora > antes:
                break
            time.sleep(0.1)
        self.assertGreater(ahora, antes)

    def test_ruta_inexistente_404(self):
        self.assertEqual(requests.get(self.base + "/nada", verify=self.cert, timeout=10).status_code, 404)
        self.assertEqual(requests.post(self.base + "/nada", json={}, verify=self.cert, timeout=10).status_code, 404)

    def test_flujo_crud_y_auditoria_completo(self):
        # F4: POST invalido -> 400; valido -> 201 (incidente dispara umbral -> SIN_CREDENCIALES)
        self.assertEqual(
            requests.post(self.base + "/incidencias", json={}, verify=self.cert, timeout=10).status_code,
            400,
        )
        r1 = requests.post(
            self.base + "/incidencias",
            json={"tipo": "vulnerabilidad", "descripcion": "Puerto 23 abierto"},
            verify=self.cert,
            timeout=10,
        )
        self.assertEqual(r1.status_code, 201)
        id1 = r1.json()["id"]

        r2 = requests.post(
            self.base + "/incidencias",
            json={"tipo": "incidente", "descripcion": "Acceso no autorizado"},
            verify=self.cert,
            timeout=10,
        )
        self.assertEqual(r2.status_code, 201)
        id2 = r2.json()["id"]

        # F5: GET con filtros y detalle por ID
        r_list = requests.get(
            self.base + "/incidencias?tipo=vulnerabilidad&estado=abierta",
            verify=self.cert,
            timeout=10,
        )
        self.assertEqual(r_list.status_code, 200)
        self.assertTrue(any(i["id"] == id1 for i in r_list.json()))
        self.assertEqual(
            requests.get(f"{self.base}/incidencias/{id2}", verify=self.cert, timeout=10).status_code,
            200,
        )
        self.assertEqual(
            requests.get(self.base + "/incidencias/abc", verify=self.cert, timeout=10).status_code,
            400,
        )
        self.assertEqual(
            requests.get(self.base + "/incidencias/99999", verify=self.cert, timeout=10).status_code,
            404,
        )

        # F7: PATCH estado y PUT reemplazo completo
        self.assertEqual(
            requests.patch(
                f"{self.base}/incidencias/{id1}",
                json={"estado": "invalido"},
                verify=self.cert,
                timeout=10,
            ).status_code,
            400,
        )
        r_patch = requests.patch(
            f"{self.base}/incidencias/{id1}",
            json={"estado": "en_proceso"},
            verify=self.cert,
            timeout=10,
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["estado"], "en_proceso")

        r_put = requests.put(
            f"{self.base}/incidencias/{id1}",
            json={"tipo": "alerta", "descripcion": "Actualizada"},
            verify=self.cert,
            timeout=10,
        )
        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_put.json()["estado"], "abierta")

        # F8: Auditoria y DELETE
        self.assertEqual(requests.get(self.base + "/logs", verify=self.cert, timeout=10).status_code, 200)
        self.assertEqual(requests.get(self.base + "/contadores", verify=self.cert, timeout=10).status_code, 200)
        r_alertas = requests.get(self.base + "/alertas", verify=self.cert, timeout=10)
        self.assertEqual(r_alertas.status_code, 200)
        self.assertTrue(any(a.get("incidencia_id") == id2 for a in r_alertas.json()))

        self.assertEqual(
            requests.delete(f"{self.base}/incidencias/{id1}", verify=self.cert, timeout=10).status_code,
            204,
        )
        self.assertEqual(
            requests.get(f"{self.base}/incidencias/{id1}", verify=self.cert, timeout=10).status_code,
            404,
        )
        self.assertEqual(
            requests.delete(f"{self.base}/incidencias/{id2}", verify=self.cert, timeout=10).status_code,
            204,
        )

    def test_integracion_agente_puertos_y_cliente_admin(self):
        # F6: socket TCP abierto simulado -> agente_puertos reporta por HTTPS con X-API-Key
        with tempfile.TemporaryDirectory() as tmp:
            almacen_e2e = AlmacenBitacora(
                os.path.join(tmp, "i_e2e.json"),
                os.path.join(tmp, "a_e2e.json"),
            )
            srv = ServidorBitacoraHTTPS(
                ("127.0.0.1", 0),
                almacen_e2e,
                NotificadorTelegram("", "", almacen_e2e),
                crear_contexto_tls(self.cert, self.llave),
                api_keys={"llave-equipo-01"},
            )
            hilo = threading.Thread(target=srv.serve_forever, daemon=True)
            hilo.start()
            escucha = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            escucha.bind(("127.0.0.1", 0))
            escucha.listen(1)
            puerto_abierto = escucha.getsockname()[1]
            try:
                url = "https://127.0.0.1:%d" % srv.server_address[1]
                detectados = ejecutar_escaneo(
                    host="127.0.0.1",
                    puertos=[puerto_abierto],
                    lista_blanca=[],
                    url_servidor=url,
                    ruta_certificado=self.cert,
                    api_key="llave-equipo-01",
                )
                self.assertEqual(detectados, [puerto_abierto])

                # F9: ClienteAPI autenticado consulta y cierra la incidencia detectada por F6
                cliente = ClienteAPI(url, self.cert, api_key="llave-equipo-01")
                cod, lista = cliente.solicitar("GET", "/incidencias")
                self.assertEqual(cod, 200)
                self.assertEqual(len(lista), 1)
                self.assertIn(str(puerto_abierto), lista[0]["descripcion"])

                cod_patch, actualizada = cliente.solicitar(
                    "PATCH", f"/incidencias/{lista[0]['id']}", {"estado": "resuelta"}
                )
                self.assertEqual(cod_patch, 200)
                self.assertEqual(actualizada["estado"], "resuelta")
            finally:
                escucha.close()
                srv.shutdown()
                srv.server_close()

    def test_auditoria_automatica_cuenta_peticiones(self):
        antes = self.almacen.obtener_contadores()["por_metodo"].get("GET", 0)
        requests.get(self.base + "/salud", verify=self.cert, timeout=10)
        self.assertEqual(self.almacen.obtener_contadores()["por_metodo"]["GET"], antes + 1)

    def test_clientes_concurrentes(self):
        codigos = []

        def cliente():
            codigos.append(requests.get(self.base + "/salud", verify=self.cert, timeout=10).status_code)

        hilos = [threading.Thread(target=cliente) for _ in range(6)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        self.assertEqual(codigos, [200] * 6)

    def test_desconexion_abrupta_no_tumba_el_servidor(self):
        s = socket.create_connection(("127.0.0.1", self.puerto), timeout=5)
        s.close()
        r = requests.get(self.base + "/salud", verify=self.cert, timeout=10)
        self.assertEqual(r.status_code, 200)

    def test_verificar_api_key_401_y_200(self):
        class ManejadorProtegido(ManejadorBitacora):
            def do_POST(self):
                if not self._verificar_api_key():
                    return
                self._enviar_json(200, {"autorizado": True})

        with tempfile.TemporaryDirectory() as tmp:
            almacen_auth = AlmacenBitacora(
                os.path.join(tmp, "i_auth.json"),
                os.path.join(tmp, "a_auth.json"),
            )
            srv = ServidorBitacoraHTTPS(
                ("127.0.0.1", 0),
                almacen_auth,
                NotificadorTelegram("", "", almacen_auth),
                crear_contexto_tls(self.cert, self.llave),
                manejador=ManejadorProtegido,
                api_keys={"clave-secreta-01"},
            )
            hilo = threading.Thread(target=srv.serve_forever, daemon=True)
            hilo.start()
            try:
                url = "https://127.0.0.1:%d/incidencias" % srv.server_address[1]
                r_sin = requests.post(url, json={}, verify=self.cert, timeout=10)
                self.assertEqual(r_sin.status_code, 401)
                r_mal = requests.post(
                    url, json={}, headers={"X-API-Key": "incorrecta"}, verify=self.cert, timeout=10
                )
                self.assertEqual(r_mal.status_code, 401)
                r_ok = requests.post(
                    url, json={}, headers={"X-API-Key": "clave-secreta-01"}, verify=self.cert, timeout=10
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertTrue(r_ok.json()["autorizado"])
                rechazos = [l for l in almacen_auth.obtener_logs() if l["tipo"] == "API_KEY_RECHAZADA"]
                self.assertEqual(len(rechazos), 2)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_monitor_recursos_cpu_ram_crea_incidencia_y_alerta(self):
        with tempfile.TemporaryDirectory() as tmp:
            almacen_mon = AlmacenBitacora(
                os.path.join(tmp, "i_mon.json"),
                os.path.join(tmp, "a_mon.json"),
            )
            notificador_mon = NotificadorTelegram("", "", almacen_mon)
            monitor = MonitorRecursosServidor(
                almacen_mon, notificador_mon, umbral_cpu=85, umbral_ram=85, umbral_disco=90
            )

            creadas = monitor.evaluar_una_vez(
                {"cpu_porcentaje": 96.0, "ram_porcentaje": 91.5, "disco_porcentaje": 50.0}
            )
            self.assertEqual(len(creadas), 2)
            self.assertIn("96.0%", creadas[0]["descripcion"])
            self.assertIn("91.5%", creadas[1]["descripcion"])
            self.assertEqual(len(almacen_mon.cargar_alertas()), 2)

            # Segundo ciclo con las mismas incidencias abiertas: no duplica
            repetidas = monitor.evaluar_una_vez(
                {"cpu_porcentaje": 96.0, "ram_porcentaje": 91.5, "disco_porcentaje": 50.0}
            )
            self.assertEqual(repetidas, [])
            self.assertEqual(len(almacen_mon.listar_incidencias()), 2)

            # Al resolver CPU, una nueva alza vuelve a generar incidencia
            almacen_mon.actualizar_estado(creadas[0]["id"], "resuelta")
            almacen_mon.registrar_evento("TLS_RECHAZADO", "10.0.0.5", "HTTP plano")
            nuevas = monitor.evaluar_una_vez(
                {"cpu_porcentaje": 97.0, "ram_porcentaje": 40.0, "disco_porcentaje": 50.0}
            )
            self.assertEqual(len(nuevas), 2)
            self.assertTrue(any("97.0%" in i["descripcion"] for i in nuevas))
            self.assertTrue(any("Alteracion de seguridad" in i["descripcion"] for i in nuevas))

            # Verificar persistencia en SQLite por fecha actual
            hoy = creadas[0]["hora"][:10]
            resumen = almacen_mon.resumen_por_fecha(hoy)
            self.assertEqual(resumen["total"], 4)
            self.assertEqual(resumen["total_alertas"], 4)

    def test_agente_simula_cpu_96_por_https(self):
        activos = verificar_recursos_locales(
            url_servidor=self.base,
            ruta_certificado=self.cert,
            umbral_cpu=85.0,
            umbral_ram=85.0,
            simular_cpu=96.0,
            simular_ram=30.0,
        )
        self.assertEqual(activos, {"cpu"})
        incidencias = self.almacen.listar_incidencias(tipo="incidente")
        self.assertTrue(any("96.0%" in i["descripcion"] for i in incidencias))
        for inc in incidencias:
            if "96.0%" in inc["descripcion"]:
                self.almacen.eliminar_incidencia(inc["id"])

    def test_cliente_pruebas_alertas_levanta_evidencia(self):
        with tempfile.TemporaryDirectory() as tmp:
            almacen_pr = AlmacenBitacora(
                os.path.join(tmp, "i_pr.json"),
                os.path.join(tmp, "a_pr.json"),
            )
            srv = ServidorBitacoraHTTPS(
                ("127.0.0.1", 0),
                almacen_pr,
                NotificadorTelegram("", "", almacen_pr),
                crear_contexto_tls(self.cert, self.llave),
            )
            hilo = threading.Thread(target=srv.serve_forever, daemon=True)
            hilo.start()
            try:
                url = "https://127.0.0.1:%d" % srv.server_address[1]
                cod_cpu, inc_cpu = escenario_umbral_cpu(url, self.cert, porcentaje=96.0)
                self.assertEqual(cod_cpu, 201)
                self.assertIn("96.0%", inc_cpu["descripcion"])

                resultados = escenario_acumulacion_tres_abiertas(url, self.cert)
                self.assertEqual([r[0] for r in resultados], [201, 201, 201])

                detectados = escenario_puerto_no_autorizado(url, self.cert)
                self.assertEqual(len(detectados), 1)

                evidencia = obtener_evidencia_alertas(url, self.cert)
                self.assertEqual(len(evidencia["incidencias"]), 5)
                self.assertTrue(
                    any(
                        f"Puerto no autorizado abierto: {detectados[0]}" in i["descripcion"]
                        for i in evidencia["incidencias"]
                    )
                )
                self.assertGreaterEqual(len(evidencia["alertas"]), 2)
                self.assertEqual(
                    evidencia["alertas"][0]["motivo"],
                    "UMBRAL_CRITICO_DIRECTO (1/1)",
                )
                self.assertTrue(
                    any(
                        str(a.get("motivo", "")).startswith("UMBRAL_ACUMULACION")
                        for a in evidencia["alertas"]
                    )
                )
            finally:
                srv.shutdown()
                srv.server_close()

    def test_puerto_configurable_y_aviso_si_esta_en_uso(self):
        args = construir_parser().parse_args(["--host", "127.0.0.1", "--puerto", "8444"])
        self.assertEqual((args.host, args.puerto), ("127.0.0.1", 8444))

        salida_err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch("servidor_bitacora.config.RUTA_CERTIFICADO", self.cert), \
             mock.patch("servidor_bitacora.config.RUTA_LLAVE", self.llave), \
             mock.patch("servidor_bitacora.config.RUTA_INCIDENCIAS", os.path.join(tmp, "i.json")), \
             mock.patch("servidor_bitacora.config.RUTA_ALERTAS", os.path.join(tmp, "a.json")), \
             mock.patch("sys.stderr", salida_err):
            codigo = servidor_main(["--host", "127.0.0.1", "--puerto", str(self.puerto)])
        self.assertEqual(codigo, 1)
        self.assertIn("ya esta en uso", salida_err.getvalue())
        self.assertIn("--puerto", salida_err.getvalue())

    def test_web_tienda_sirve_portal_y_evidencias_fernanda(self):
        with tempfile.TemporaryDirectory() as tmp:
            almacen_web = AlmacenBitacora(
                os.path.join(tmp, "i_web.json"),
                os.path.join(tmp, "a_web.json"),
            )
            srv_https = ServidorBitacoraHTTPS(
                ("127.0.0.1", 0),
                almacen_web,
                NotificadorTelegram("", "", almacen_web),
                crear_contexto_tls(self.cert, self.llave),
            )
            hilo_https = threading.Thread(target=srv_https.serve_forever, daemon=True)
            hilo_https.start()

            url_https = "https://127.0.0.1:%d" % srv_https.server_address[1]
            srv_web = ServidorWebTienda(
                ("127.0.0.1", 0),
                url_https,
                self.cert,
                ruta_llave=self.llave,
                clave_web="secreto-equipo01",
            )
            hilo_web = threading.Thread(target=srv_web.serve_forever, daemon=True)
            hilo_web.start()
            base_web = "https://127.0.0.1:%d" % srv_web.server_address[1]
            sesion = requests.Session()
            sesion.verify = self.cert
            try:
                html = sesion.get(base_web + "/", timeout=10)
                self.assertEqual(html.status_code, 200)
                self.assertIn("Equipos en Red", html.text)
                self.assertIn("Bitácora y Umbrales", html.text)
                self.assertEqual(sesion.get(base_web + "/estilos.css", timeout=10).status_code, 200)
                self.assertEqual(sesion.get(base_web + "/app.js", timeout=10).status_code, 200)

                # Sin iniciar sesion, /api/estado rechaza con 401
                self.assertEqual(sesion.get(base_web + "/api/estado", timeout=10).status_code, 401)
                self.assertEqual(
                    sesion.post(base_web + "/api/login", json={"clave": "mala"}, timeout=10).status_code,
                    401,
                )
                self.assertEqual(
                    sesion.post(base_web + "/api/login", json={"clave": "secreto-equipo01"}, timeout=10).status_code,
                    200,
                )

                # Modificar umbrales en vivo desde la consola web autenticada sobre HTTPS/TLS
                r_umb = sesion.patch(
                    base_web + "/api/umbrales",
                    json={"cpu": {"nivel_1": 58, "nivel_2": 80, "nivel_3": 97}, "intervalo_segundos": 10},
                    timeout=10,
                )
                self.assertEqual(r_umb.status_code, 200)
                self.assertEqual(r_umb.json()["cpu"]["nivel_1"], 58.0)

                # Vincular laptops independientes con su MAC y usuario (Rodrigo y Fernanda)
                r_nod = sesion.post(
                    base_web + "/api/nodos/latido",
                    json={
                        "nodo_id": "laptop-rodrigo",
                        "nombre": "Laptop Rodrigo",
                        "rol": "monitoreo",
                        "usuario": "Rodrigo García",
                        "ip": "192.168.1.34",
                        "mac": "AA-BB-CC-11-22-33",
                        "cpu_porcentaje": 80.5,
                        "ram_porcentaje": 66.0,
                    },
                    timeout=10,
                )
                self.assertEqual(r_nod.status_code, 200)
                self.assertEqual(r_nod.json()["nodo"]["nivel_alerta"], "nivel_2")
                self.assertEqual(r_nod.json()["nodo"]["mac"], "aa:bb:cc:11:22:33")
                self.assertEqual(r_nod.json()["nodo"]["usuario"], "Rodrigo García")

                # Renombrar permanentemente por MAC y verificar que persiste aunque reconecte
                r_ren = sesion.patch(
                    base_web + "/api/nodos/laptop-rodrigo",
                    json={"nombre": "ThinkPad de Rodrigo", "accion": "escanear_ahora"},
                    timeout=10,
                )
                self.assertEqual(r_ren.status_code, 200)
                self.assertEqual(r_ren.json()["nombre"], "ThinkPad de Rodrigo")
                self.assertEqual(r_ren.json()["accion_pendiente"], "escanear_ahora")

                # Verificar permisos diferenciados por rol: rodrigo (monitoreo) y cajero reciben 403 en acciones restringidas
                ses_rodrigo = requests.Session()
                ses_rodrigo.verify = self.cert
                self.assertEqual(
                    ses_rodrigo.post(
                        base_web + "/api/login",
                        json={"usuario": "rodrigo", "clave": "rodrigo123", "nombre_dispositivo": "Celular Rodrigo"},
                        timeout=10,
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    ses_rodrigo.patch(
                        base_web + "/api/umbrales",
                        json={"intervalo_segundos": 5},
                        timeout=10,
                    ).status_code,
                    403,
                )

                ses_cajero = requests.Session()
                ses_cajero.verify = self.cert
                self.assertEqual(
                    ses_cajero.post(
                        base_web + "/api/login",
                        json={"usuario": "cajero", "clave": "caja123"},
                        timeout=10,
                    ).status_code,
                    200,
                )
                self.assertEqual(ses_cajero.get(base_web + "/api/nodos", timeout=10).status_code, 403)

                r_post = sesion.post(
                    base_web + "/api/incidencias",
                    json={"tipo": "alerta", "descripcion": "Prueba desde portal"},
                    timeout=10,
                )
                self.assertEqual(r_post.status_code, 201)
                inc_id = r_post.json()["id"]

                r_patch = sesion.patch(
                    f"{base_web}/api/incidencias/{inc_id}",
                    json={"estado": "resuelta"},
                    timeout=10,
                )
                self.assertEqual(r_patch.status_code, 200)
                self.assertEqual(r_patch.json()["estado"], "resuelta")

                r_put = sesion.put(
                    f"{base_web}/api/incidencias/{inc_id}",
                    json={"tipo": "vulnerabilidad", "descripcion": "Reemplazada PUT"},
                    timeout=10,
                )
                self.assertEqual(r_put.status_code, 200)
                self.assertEqual(r_put.json()["estado"], "abierta")

                r_estado = sesion.get(base_web + "/api/estado", timeout=10)
                self.assertEqual(r_estado.status_code, 200)
                self.assertTrue(r_estado.json()["conectado"])
                self.assertTrue(r_estado.json()["tls_web"])
                self.assertEqual(len(r_estado.json()["incidencias"]), 1)

                r_conc = sesion.post(base_web + "/api/evidencia/concurrencia", timeout=10)
                self.assertEqual(r_conc.status_code, 200)
                self.assertTrue(r_conc.json()["exito"])
                self.assertEqual(r_conc.json()["codigos"], [200, 200, 200])

                r_tol = sesion.post(base_web + "/api/evidencia/tolerancia", timeout=10)
                self.assertEqual(r_tol.status_code, 200)
                self.assertTrue(r_tol.json()["exito"])
                self.assertEqual(r_tol.json()["salud_posterior"], 200)

                r_del = sesion.delete(f"{base_web}/api/incidencias/{inc_id}", timeout=10)
                self.assertEqual(r_del.status_code, 204)
            finally:
                srv_web.shutdown()
                srv_web.server_close()
                srv_https.shutdown()
                srv_https.server_close()

    def test_tres_niveles_umbrales_bot_y_mitigacion(self):
        with tempfile.TemporaryDirectory() as tmp:
            almacen_3n = AlmacenBitacora(
                os.path.join(tmp, "i_3n.json"),
                os.path.join(tmp, "a_3n.json"),
            )
            notificador_3n = NotificadorTelegram("", "", almacen_3n)
            monitor_3n = MonitorRecursosServidor(almacen_3n, notificador_3n, ip_servidor="192.168.1.50")

            # Nivel 1 (CPU 62%, RAM 66%): registra aviso preventivo sin disparar Telegram inmediato
            c_n1 = monitor_3n.evaluar_una_vez(
                {"cpu_porcentaje": 62.0, "ram_porcentaje": 66.0, "disco_porcentaje": 40.0}
            )
            self.assertEqual(len(c_n1), 2)
            self.assertTrue(all(i["tipo"] == "alerta" for i in c_n1))
            self.assertEqual(len(almacen_3n.cargar_alertas()), 0)

            # Nivel 2 al 80%: registra alerta_nivel2 y dispara notificacion prioritaria a Telegram
            c_n2 = monitor_3n.evaluar_una_vez(
                {"cpu_porcentaje": 80.0, "ram_porcentaje": 50.0, "disco_porcentaje": 40.0}
            )
            self.assertEqual(len(c_n2), 1)
            self.assertEqual(c_n2[0]["tipo"], "alerta_nivel2")
            alertas = almacen_3n.cargar_alertas()
            self.assertEqual(len(alertas), 1)
            self.assertEqual(alertas[0]["motivo"], "UMBRAL_NIVEL_2_PRIORITARIO")

            # Nivel 3 >= 98%: emergencia critica inmediata con diagnostico de procesos
            c_n3 = monitor_3n.evaluar_una_vez(
                {"cpu_porcentaje": 98.5, "ram_porcentaje": 50.0, "disco_porcentaje": 40.0}
            )
            self.assertEqual(len(c_n3), 1)
            self.assertEqual(c_n3[0]["tipo"], "incidente")
            self.assertIn("EMERGENCIA CRITICA", c_n3[0]["descripcion"])

            # Modificacion en caliente desde comandos del Bot de Telegram (/umbral, /intervalo, /nodos, /mitigar)
            bot = BotComandos(
                "TOKEN",
                ["100"],
                almacen_3n,
                info_servidor={"puerto": 8443, "ip_lan": "192.168.1.50"},
            )
            resp_umb = bot.procesar_comando("/umbral ram 60 78 96")
            self.assertIn("78%", resp_umb)
            self.assertEqual(almacen_3n.obtener_umbrales()["ram"]["nivel_2"], 78.0)

            resp_int = bot.procesar_comando("/intervalo 8")
            self.assertIn("8 segundos", resp_int)
            self.assertEqual(almacen_3n.obtener_umbrales()["intervalo_segundos"], 8)

            resp_nod = bot.procesar_comando("/nodos")
            self.assertIn("192.168.1.50", resp_nod)

            resp_mit = bot.procesar_comando(f"/mitigar {c_n3[0]['id']}")
            self.assertIn("en_proceso", resp_mit)
            self.assertEqual(almacen_3n.obtener_incidencia(c_n3[0]["id"])["estado"], "en_proceso")


if __name__ == "__main__":
    unittest.main()
