"""F9 - Cliente administrativo independiente de la bitacora en red local (Fernanda).

Se ejecuta desde cualquier computadora en la red del router (--url https://IP_ROUTER:8443)
permitiendo gestionar el CRUD de incidencias, auditar trafico, administrar los nodos
conectados, modificar los 3 niveles de umbrales en vivo y correr pruebas de concurrencia/fallos.
"""

import argparse
import os
import re
import socket
import ssl
import sys
import threading
from urllib.parse import urlsplit
import uuid

import requests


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


class ClienteAPI:
    def __init__(self, url, certificado, api_key=None, nodo_id=None, nombre_nodo=None):
        self.url = url.rstrip("/")
        self.certificado = certificado
        self.nodo_id = nodo_id
        self.nombre_nodo = nombre_nodo or nodo_id
        self.cabeceras = {}

        if api_key:
            self.cabeceras["X-API-Key"] = api_key

    def solicitar(self, metodo, ruta, datos=None, params=None):
        """Envia una peticion HTTPS al servidor central."""
        try:
            respuesta = requests.request(
                metodo,
                f"{self.url}{ruta}",
                json=datos,
                params=params,
                headers=self.cabeceras,
                verify=self.certificado,
                timeout=10,
            )

            if respuesta.status_code == 204:
                return 204, None

            try:
                contenido = respuesta.json()
            except ValueError:
                contenido = {"respuesta": respuesta.text}

            return respuesta.status_code, contenido

        except requests.RequestException as error:
            print(f"Error de conexion con {self.url}: {error}")
            return None, None

    def vincular_nodo_admin(self):
        """Registra la computadora administrativa en el padron /nodos del servidor."""
        if not self.nodo_id:
            return None
        codigo, cuerpo = self.solicitar(
            "POST",
            "/nodos/latido",
            {
                "nodo_id": self.nodo_id,
                "nombre": self.nombre_nodo,
                "rol": "soporte",
                "usuario": os.environ.get("BITACORA_USUARIO", "Fernanda"),
                "ip": obtener_ip_local(),
                "mac": obtener_mac_local(),
                "diagnostico": "Consola administrativa CLI conectada",
            },
        )
        return cuerpo if codigo == 200 else None


def probar_concurrencia(cliente):
    """Realiza tres consultas simultaneas por HTTPS."""
    resultados = [None] * 3

    def consultar(numero):
        codigo, _ = cliente.solicitar("GET", "/salud")
        resultados[numero] = codigo

    hilos = [threading.Thread(target=consultar, args=(i,)) for i in range(3)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()

    print("Resultados de concurrencia:", resultados)
    if all(codigo == 200 for codigo in resultados):
        print("PRUEBA CORRECTA: tres consultas simultaneas exitosas.")
    else:
        print("PRUEBA FALLIDA: revisar respuestas.")


def probar_tolerancia(cliente):
    """Interrumpe una peticion HTTPS truncada y verifica que el servidor siga activo."""
    destino = urlsplit(cliente.url)
    if destino.scheme != "https" or not destino.hostname:
        print("Esta prueba requiere una URL HTTPS valida.")
        return

    host = destino.hostname
    puerto = destino.port or 443

    try:
        contexto = ssl.create_default_context(cafile=cliente.certificado)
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
                print("Conexion incompleta enviada y cerrada abruptamente.")
    except (OSError, ssl.SSLError) as error:
        print(f"Aviso durante corte simulado: {error}")

    codigo, _ = cliente.solicitar("GET", "/salud")
    if codigo == 200:
        print("PRUEBA CORRECTA: el servidor sigue activo (HTTP 200).")
    else:
        print("PRUEBA FALLIDA: revisar estado del servidor.")


def _menu_umbrales(cliente):
    cod, actual = cliente.solicitar("GET", "/umbrales")
    if cod != 200 or not isinstance(actual, dict):
        print(f"No se pudieron obtener umbrales (HTTP {cod}): {actual}")
        return
    print("\n--- Umbrales actuales (3 niveles) ---")
    for rec in ("cpu", "ram", "disco"):
        u = actual[rec]
        print(f"  {rec.upper():5s} -> N1: {u['nivel_1']:g}% | N2: {u['nivel_2']:g}% | N3: {u['nivel_3']:g}%")
    print(f"  Intervalo: {actual['intervalo_segundos']}s | Acumulacion abiertas: {actual['umbral_abiertas']}")

    recurso = input("Recurso a modificar (cpu / ram / disco / intervalo / Enter cancelar): ").strip().lower()
    if not recurso:
        return
    if recurso == "intervalo":
        seg = input("Nuevo intervalo en segundos (ej. 10): ").strip()
        if not seg.isdigit():
            print("Debe ser un numero entero.")
            return
        c, resp = cliente.solicitar("PATCH", "/umbrales", {"intervalo_segundos": int(seg), "origen": cliente.nodo_id or "cli-admin"})
    elif recurso in ("cpu", "ram", "disco"):
        try:
            n1 = float(input(f"Nivel 1 preventivo para {recurso.upper()} % (ej. 60): ").strip())
            n2 = float(input(f"Nivel 2 prioritario para {recurso.upper()} % (ej. 80): ").strip())
            n3 = float(input(f"Nivel 3 emergencia para {recurso.upper()} % (ej. 98): ").strip())
        except ValueError:
            print("Valores numericos invalidos.")
            return
        c, resp = cliente.solicitar(
            "PATCH",
            "/umbrales",
            {recurso: {"nivel_1": n1, "nivel_2": n2, "nivel_3": n3}, "origen": cliente.nodo_id or "cli-admin"},
        )
    else:
        print("Opcion no reconocida.")
        return
    print(f"HTTP {c}: {resp}")


def _menu_nodos(cliente):
    cod, nodos = cliente.solicitar("GET", "/nodos")
    if cod != 200 or not isinstance(nodos, list):
        print(f"No se pudieron listar nodos (HTTP {cod}): {nodos}")
        return
    print(f"\n--- Equipos conectados en la LAN ({len(nodos)}) ---")
    for n in nodos:
        linea = "EN LINEA" if n.get("en_linea") else f"SIN SENAL ({n.get('segundos_sin_reporte')}s)"
        print(
            f"  [{n['nodo_id']}] {n['nombre']} | IP {n['ip']} | Rol {n['rol']} | "
            f"{linea} | Admin={n['estado_admin']} | CPU {n['cpu_porcentaje']}% RAM {n['ram_porcentaje']}% ({n['nivel_alerta']})"
        )
    objetivo = input("\nID de nodo a administrar (Enter para volver): ").strip()
    if not objetivo:
        return
    print("Acciones: 1=Solicitar escaneo  2=Mitigar recursos  3=Poner en mantenimiento  4=Reactivar")
    acc = input("Accion: ").strip()
    cuerpo = None
    if acc == "1":
        cuerpo = {"accion": "escanear_ahora"}
    elif acc == "2":
        cuerpo = {"accion": "mitigar"}
    elif acc == "3":
        cuerpo = {"estado_admin": "mantenimiento"}
    elif acc == "4":
        cuerpo = {"estado_admin": "activo"}
    if cuerpo:
        c, r = cliente.solicitar("PATCH", f"/nodos/{objetivo}", cuerpo)
        print(f"HTTP {c}: {r}")


def main():
    ip_defecto = obtener_ip_local()
    host_corto = socket.gethostname() or "admin"
    parser = argparse.ArgumentParser(description="F9 - Cliente administrativo en red local")
    parser.add_argument(
        "--servidor",
        default="",
        help="IP de la computadora del servidor en el router (ej. 192.168.1.159)",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("BITACORA_URL", ""),
        help="URL del servidor central en el router (ej. https://192.168.1.159:8443)",
    )
    parser.add_argument("--cert", default=os.environ.get("BITACORA_CERT", "certificado.pem"))
    parser.add_argument("--api-key", default=os.environ.get("BITACORA_API_KEY", "equipo01-lan"))
    parser.add_argument("--nodo", default=os.environ.get("BITACORA_NODO", f"admin-{host_corto.lower()}"))
    parser.add_argument("--nombre", default="", help="Nombre visible (ej. 'Laptop de Fernanda')")
    parser.add_argument(
        "--verificar-conexion",
        action="store_true",
        help="Verifica conexion TLS, vincula esta computadora en /nodos y termina",
    )
    args = parser.parse_args()
    if args.servidor.strip():
        ip_srv = args.servidor.strip()
        args.url = ip_srv if ip_srv.startswith("http") else f"https://{ip_srv}:8443"
    elif not args.url.strip():
        ip_ingresada = ""
        try:
            with socket.create_connection(("127.0.0.1", 8443), timeout=0.4):
                args.url = f"https://{ip_defecto}:8443"
        except OSError:
            if os.isatty(0) and not args.verificar_conexion:
                ip_ingresada = input("Ingresa la IP del servidor central en el router (ej. 192.168.1.159): ").strip()
            args.url = f"https://{ip_ingresada or ip_defecto}:8443"

    cliente = ClienteAPI(
        args.url,
        args.cert,
        api_key=args.api_key,
        nodo_id=args.nodo,
        nombre_nodo=args.nombre.strip() or args.nodo,
    )
    cliente.vincular_nodo_admin()

    if args.verificar_conexion:
        cod, datos = cliente.solicitar("GET", "/salud")
        if cod == 200:
            print(f"[OK] Conectado a {args.url} ({datos.get('version_tls')}) desde {obtener_ip_local()} como '{args.nodo}'.")
            return 0
        print(f"[ERROR] Fallo la conexion con {args.url}.", file=sys.stderr)
        return 1

    while True:
        print(f"\n=== CONSOLA ADMINISTRATIVA ({args.nodo} -> {args.url}) ===")
        print("1. Estado del servidor y TLS (/salud)")
        print("2. Registrar incidencia (POST)")
        print("3. Listar incidencias con filtros (GET)")
        print("4. Consultar incidencia por ID (GET)")
        print("5. Cambiar estado (PATCH)")
        print("6. Reemplazar incidencia (PUT)")
        print("7. Eliminar incidencia (DELETE)")
        print("8. Consultar auditoria (/logs, /contadores, /alertas)")
        print("9. Prueba de concurrencia (3 hilos)")
        print("10. Prueba de tolerancia a fallos (corte TLS)")
        print("11. Equipos conectados en la red (/nodos)")
        print("12. Ver o cambiar umbrales de 3 niveles (/umbrales)")
        print("0. Salir")

        opcion = input("Opcion: ").strip()

        if opcion == "0":
            print("Cliente finalizado.")
            break
        elif opcion == "1":
            cliente.vincular_nodo_admin()
            codigo, datos = cliente.solicitar("GET", "/salud")
        elif opcion == "2":
            tipo = input("Tipo (alerta/alerta_nivel2/vulnerabilidad/incidente): ").strip()
            descripcion = input("Descripcion: ").strip()
            codigo, datos = cliente.solicitar(
                "POST",
                "/incidencias",
                {"tipo": tipo, "descripcion": descripcion, "origen": cliente.nodo_id},
            )
        elif opcion == "3":
            tipo = input("Filtrar por tipo (Enter para todos): ").strip()
            estado = input("Filtrar por estado (Enter para todos): ").strip()
            filtros = {}
            if tipo:
                filtros["tipo"] = tipo
            if estado:
                filtros["estado"] = estado
            codigo, datos = cliente.solicitar("GET", "/incidencias", params=filtros)
        elif opcion in ("4", "5", "6", "7"):
            identificador = input("ID de incidencia: ").strip()
            if not identificador.isdigit() or int(identificador) <= 0:
                print("El ID debe ser un entero positivo.")
                continue
            ruta = f"/incidencias/{identificador}"
            if opcion == "4":
                codigo, datos = cliente.solicitar("GET", ruta)
            elif opcion == "5":
                estado = input("Nuevo estado (abierta/en_proceso/resuelta): ").strip()
                codigo, datos = cliente.solicitar("PATCH", ruta, {"estado": estado})
            elif opcion == "6":
                tipo = input("Nuevo tipo: ").strip()
                descripcion = input("Nueva descripcion: ").strip()
                codigo, datos = cliente.solicitar(
                    "PUT", ruta, {"tipo": tipo, "descripcion": descripcion}
                )
            else:
                confirmar = input("Confirmar eliminacion (s/n): ").strip()
                if confirmar.lower() != "s":
                    print("Operacion cancelada.")
                    continue
                codigo, datos = cliente.solicitar("DELETE", ruta)
        elif opcion == "8":
            for ruta in ("/logs", "/contadores", "/alertas"):
                codigo, datos = cliente.solicitar("GET", ruta)
                print(f"\n{ruta}: HTTP {codigo}")
                print(datos)
            continue
        elif opcion == "9":
            probar_concurrencia(cliente)
            continue
        elif opcion == "10":
            probar_tolerancia(cliente)
            continue
        elif opcion == "11":
            _menu_nodos(cliente)
            continue
        elif opcion == "12":
            _menu_umbrales(cliente)
            continue
        else:
            print("Opcion no valida.")
            continue

        if codigo is not None:
            print(f"\nHTTP {codigo}")
            if codigo == 204:
                print("Operacion completada sin contenido.")
            else:
                print(datos)
    return 0


if __name__ == "__main__":
    sys.exit(main())
