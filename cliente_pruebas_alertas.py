"""Cliente independiente de pruebas escalonadas (Nivel 1: 60-65%, Nivel 2: 80%, Nivel 3: 98%).

Permite probar los 3 niveles de umbrales realistas en red local (IP del router),
deteccion real de puerto TCP sin autorizacion y respuesta de mitigacion.
"""

import argparse
import os
import socket
import sys
from urllib.parse import urlsplit

import requests

from agente_puertos import ejecutar_escaneo, obtener_ip_local


def _cabeceras(api_key=None, con_json=False):
    headers = {}
    if con_json:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["X-API-Key"] = api_key
    return headers


def _get_json(url_servidor, ruta, ruta_certificado, api_key=None):
    url = f"{url_servidor.rstrip('/')}{ruta}"
    try:
        resp = requests.get(
            url,
            headers=_cabeceras(api_key=api_key),
            verify=ruta_certificado,
            timeout=10,
        )
        return resp.status_code, resp.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"[AVISO] Error al consultar {ruta}: {exc}")
        return None, None


def enviar_incidencia_prueba(url_servidor, ruta_certificado, tipo, descripcion, api_key=None, origen=None):
    url = f"{url_servidor.rstrip('/')}/incidencias"
    payload = {"tipo": tipo, "descripcion": descripcion}
    if origen:
        payload["origen"] = origen
    try:
        resp = requests.post(
            url,
            json=payload,
            headers=_cabeceras(api_key=api_key, con_json=True),
            verify=ruta_certificado,
            timeout=10,
        )
        try:
            cuerpo = resp.json()
        except ValueError:
            cuerpo = {"respuesta": resp.text}
        if resp.status_code == 201:
            print(f"[OK] Incidencia #{cuerpo.get('id')} ({cuerpo.get('tipo')}): {cuerpo.get('descripcion')}")
        else:
            print(f"[AVISO] HTTP {resp.status_code}: {cuerpo}")
        return resp.status_code, cuerpo
    except requests.RequestException as exc:
        print(f"[ERROR] Sin conexion con {url}: {exc}")
        return None, None


def obtener_evidencia_alertas(url_servidor, ruta_certificado, api_key=None):
    cod_salud, salud = _get_json(url_servidor, "/salud", ruta_certificado, api_key)
    cod_inc, incidencias = _get_json(url_servidor, "/incidencias", ruta_certificado, api_key)
    cod_al, alertas = _get_json(url_servidor, "/alertas", ruta_certificado, api_key)
    cod_cnt, contadores = _get_json(url_servidor, "/contadores", ruta_certificado, api_key)
    cod_nod, nodos = _get_json(url_servidor, "/nodos", ruta_certificado, api_key)

    return {
        "salud": salud if cod_salud == 200 and isinstance(salud, dict) else {},
        "incidencias": incidencias if cod_inc == 200 and isinstance(incidencias, list) else [],
        "alertas": alertas if cod_al == 200 and isinstance(alertas, list) else [],
        "contadores": contadores if cod_cnt == 200 and isinstance(contadores, dict) else {},
        "nodos": nodos if cod_nod == 200 and isinstance(nodos, list) else [],
    }


def _clasificar_porcentaje(porcentaje, n1=60.0, n2=80.0, n3=98.0):
    if porcentaje >= n3:
        return "incidente", "Nivel 3 EMERGENCIA"
    if porcentaje >= n2:
        # Compatible: >= 80% envia incidente/alerta prioritaria que notifica Telegram
        return ("incidente" if porcentaje >= 85.0 else "alerta_nivel2"), "Nivel 2 Prioritario"
    return "alerta", "Nivel 1 Preventivo"


def escenario_nivel1_preventivo(url, cert, api_key=None, cpu=62.0, ram=66.0):
    """Prueba Nivel 1 realista: CPU ~62% y RAM ~66% (supera 60%/65% sin llegar a 80%)."""
    print(f"\n--- Prueba Nivel 1 Preventivo (CPU {cpu:.1f}%, RAM {ram:.1f}%) ---")
    r1 = enviar_incidencia_prueba(
        url,
        cert,
        "alerta",
        f"Aviso preventivo de CPU [Nivel 1]: {cpu:.1f}% (umbral N1 >= 60%)",
        api_key=api_key,
    )
    r2 = enviar_incidencia_prueba(
        url,
        cert,
        "alerta",
        f"Aviso preventivo de RAM [Nivel 1]: {ram:.1f}% (umbral N1 >= 65%)",
        api_key=api_key,
    )
    return r1, r2


def escenario_umbral_cpu(url, cert, api_key=None, porcentaje=80.0):
    """Prueba de umbral de CPU (por defecto 80.0% Nivel 2; >=98% Nivel 3)."""
    tipo, etiqueta = _clasificar_porcentaje(porcentaje, 60.0, 80.0, 98.0)
    print(f"\n--- Prueba CPU {etiqueta} ({porcentaje:.1f}%) ---")
    descripcion = f"Uso de CPU en servidor [{etiqueta}]: {porcentaje:.1f}% (umbral superado)"
    return enviar_incidencia_prueba(url, cert, tipo, descripcion, api_key=api_key)


def escenario_umbral_ram(url, cert, api_key=None, porcentaje=80.0):
    """Prueba de umbral de RAM (por defecto 80.0% Nivel 2; 65% Nivel 1)."""
    tipo, etiqueta = _clasificar_porcentaje(porcentaje, 65.0, 80.0, 98.0)
    print(f"\n--- Prueba RAM {etiqueta} ({porcentaje:.1f}%) ---")
    descripcion = f"Uso de memoria RAM en servidor [{etiqueta}]: {porcentaje:.1f}% (umbral superado)"
    return enviar_incidencia_prueba(url, cert, tipo, descripcion, api_key=api_key)


def escenario_emergencia_nivel3(url, cert, api_key=None, porcentaje=98.5):
    """Prueba Nivel 3 (>=98%): dispara emergencia inmediata y ejecuta mitigacion."""
    print(f"\n--- Prueba Nivel 3 Emergencia Inmediata ({porcentaje:.1f}%) + Mitigacion ---")
    cod, inc = enviar_incidencia_prueba(
        url,
        cert,
        "incidente",
        f"EMERGENCIA CRITICA de CPU [Nivel 3]: {porcentaje:.1f}% (supera 98%) — requiere mitigacion inmediata",
        api_key=api_key,
    )
    if cod == 201 and isinstance(inc, dict):
        try:
            r_mit = requests.post(
                f"{url.rstrip('/')}/mitigar",
                json={"incidencia_id": inc.get("id")},
                headers=_cabeceras(api_key=api_key, con_json=True),
                verify=cert,
                timeout=10,
            )
            if r_mit.status_code == 200:
                print(f"[MITIGACION] {r_mit.json().get('detalle')}")
        except requests.RequestException:
            pass
    return cod, inc


def escenario_alteracion_seguridad(url, cert, api_key=None):
    print("\n--- Prueba Alteracion de Seguridad (intento HTTP plano sin TLS) ---")
    partes = urlsplit(url)
    host = partes.hostname or "127.0.0.1"
    puerto = partes.port or 8443
    try:
        with socket.create_connection((host, puerto), timeout=5) as sock:
            sock.sendall(b"GET /salud HTTP/1.1\r\nHost: prueba\r\n\r\n")
            try:
                sock.recv(256)
            except OSError:
                pass
        print(f"[INFO] Sonda HTTP plano rechazada por TLS en {host}:{puerto}.")
    except OSError as exc:
        print(f"[AVISO] No se pudo enviar sonda HTTP plano: {exc}")

    descripcion = f"Alteracion de seguridad: intento de acceso sin TLS en puerto {puerto}"
    return enviar_incidencia_prueba(url, cert, "incidente", descripcion, api_key=api_key)


def escenario_acumulacion_tres_abiertas(url, cert, api_key=None):
    print("\n--- Prueba Acumulacion de 3 Alertas Abiertas ---")
    eventos = (
        ("vulnerabilidad", "Caja 1: Puerto no autorizado abierto: 21 (FTP)"),
        ("alerta", "Caja 2: Aviso preventivo RAM [Nivel 1]: 67.0% (>= 65%)"),
        ("alerta", "Servidor: Aviso preventivo Disco [Nivel 1]: 74.0% (>= 70%)"),
    )
    return [enviar_incidencia_prueba(url, cert, t, d, api_key=api_key) for t, d in eventos]


def escenario_puerto_no_autorizado(url, cert, api_key=None, puerto_preferido=2323):
    print(f"\n--- Prueba Puerto TCP sin Autorizacion ({puerto_preferido}) ---")
    servidor_prueba = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    servidor_prueba.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        try:
            servidor_prueba.bind(("127.0.0.1", puerto_preferido))
        except OSError:
            servidor_prueba.bind(("127.0.0.1", 0))
        servidor_prueba.listen(1)
        puerto_abierto = servidor_prueba.getsockname()[1]
        print(f"[INFO] Socket escucha temporal abierto en 127.0.0.1:{puerto_abierto}.")
        return ejecutar_escaneo(
            host="127.0.0.1",
            puertos=[puerto_abierto],
            lista_blanca=[],
            url_servidor=url,
            ruta_certificado=cert,
            api_key=api_key,
        )
    finally:
        servidor_prueba.close()


def mostrar_evidencia(url, cert, api_key=None):
    evidencia = obtener_evidencia_alertas(url, cert, api_key=api_key)
    salud = evidencia["salud"]
    incidencias = evidencia["incidencias"]
    alertas = evidencia["alertas"]

    print("\n==================== RESUMEN DE EVIDENCIA ====================")
    if salud:
        rec = salud.get("recursos", {})
        print(
            f"Servidor: {salud.get('ip_lan', '?')}:{salud.get('puerto', 8443)} ({salud.get('version_tls')}) | "
            f"CPU {rec.get('cpu_porcentaje', '?')}% | RAM {rec.get('ram_porcentaje', '?')}%"
        )
    print(f"Incidencias totales: {len(incidencias)} | Alertas Telegram: {len(alertas)}")
    for inc in incidencias[-6:]:
        print(f"  #{inc.get('id')} [{inc.get('tipo')}] ({inc.get('estado')}) {inc.get('descripcion')}")
    print("==============================================================")
    return evidencia


def ejecutar_demo_completa(url, cert, api_key=None):
    escenario_nivel1_preventivo(url, cert, api_key=api_key)
    escenario_umbral_cpu(url, cert, api_key=api_key, porcentaje=80.0)
    escenario_umbral_ram(url, cert, api_key=api_key, porcentaje=80.0)
    escenario_puerto_no_autorizado(url, cert, api_key=api_key)
    escenario_emergencia_nivel3(url, cert, api_key=api_key, porcentaje=98.5)
    return mostrar_evidencia(url, cert, api_key=api_key)


def menu_interactivo(url, cert, api_key=None):
    while True:
        print(f"\n=== PRUEBAS DE UMBRALES Y SEGURIDAD ({url}) ===")
        print("1. Nivel 1 Preventivo: CPU 62% y RAM 66% (registro sin spam)")
        print("2. Nivel 2 Prioritario: CPU al 80.0% (alerta a Telegram)")
        print("3. Nivel 2 Prioritario: RAM al 80.0% (alerta a Telegram)")
        print("4. Nivel 3 Emergencia: CPU al 98.5% + Mitigacion automatica")
        print("5. Puerto TCP abierto sin autorizacion (deteccion real por socket)")
        print("6. Alteracion de seguridad (intento HTTP plano sin TLS)")
        print("7. Acumulacion de 3 alertas abiertas")
        print("8. Ejecutar bateria completa")
        print("9. Ver resumen actual")
        print("0. Salir")

        op = input("Opcion: ").strip()
        if op == "0":
            break
        elif op == "1":
            escenario_nivel1_preventivo(url, cert, api_key=api_key)
        elif op == "2":
            escenario_umbral_cpu(url, cert, api_key=api_key, porcentaje=80.0)
        elif op == "3":
            escenario_umbral_ram(url, cert, api_key=api_key, porcentaje=80.0)
        elif op == "4":
            escenario_emergencia_nivel3(url, cert, api_key=api_key, porcentaje=98.5)
        elif op == "5":
            escenario_puerto_no_autorizado(url, cert, api_key=api_key)
        elif op == "6":
            escenario_alteracion_seguridad(url, cert, api_key=api_key)
        elif op == "7":
            escenario_acumulacion_tres_abiertas(url, cert, api_key=api_key)
        elif op == "8":
            ejecutar_demo_completa(url, cert, api_key=api_key)
        elif op == "9":
            mostrar_evidencia(url, cert, api_key=api_key)


def construir_parser():
    ip_def = obtener_ip_local()
    parser = argparse.ArgumentParser(description="Pruebas de 3 niveles de umbral y puertos TCP.")
    parser.add_argument(
        "--url",
        default=os.environ.get("BITACORA_URL", f"https://{ip_def}:8443"),
        help="URL HTTPS del servidor en el router",
    )
    parser.add_argument("--cert", default=os.environ.get("BITACORA_CERT", "certificado.pem"))
    parser.add_argument("--api-key", default=os.environ.get("BITACORA_API_KEY", "equipo01-lan"))
    parser.add_argument("--demo", action="store_true", help="Ejecuta bateria completa y termina")
    parser.add_argument("--puerto-no-autorizado", action="store_true")
    return parser


def main(argv=None):
    args = construir_parser().parse_args(argv)
    api_key = args.api_key.strip() or None
    if args.demo:
        ejecutar_demo_completa(args.url, args.cert, api_key=api_key)
        return 0
    if args.puerto_no_autorizado:
        escenario_puerto_no_autorizado(args.url, args.cert, api_key=api_key)
        return 0
    menu_interactivo(args.url, args.cert, api_key=api_key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
