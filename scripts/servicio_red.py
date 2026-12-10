"""Gestor de despliegue en red local y servicio systemd de usuario.

Uso:
    python3 scripts/servicio_red.py preparar-lan      # Regenera certificado.pem con IP del router y muestra comandos
    python3 scripts/servicio_red.py instalar-servicio # Genera unidades systemd --user para servidor y web
"""

import argparse
import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "scripts"))

import config  # noqa: E402
from generar_certificados import generar  # noqa: E402


def preparar_lan(ips_extra=()):
    ip_router = config.obtener_ip_lan()
    cert, llave, san = generar(RAIZ, ips_extra=[ip_router, *ips_extra], force=True)
    api_txt = ""
    if config.API_KEYS:
        ejemplo_key = sorted(config.API_KEYS)[0]
        api_txt = f" --api-key {ejemplo_key}"

    print("======================================================================")
    print(f" RED LISTA EN ROUTER — IP DEL SERVIDOR CENTRAL: {ip_router}")
    print(f" Certificado TLS actualizado ({san})")
    print("----------------------------------------------------------------------")
    print(" 1) En TU computadora (Servidor Central + Consola Web HTTPS/TLS):")
    print(f"    python3 servidor_bitacora.py --host 0.0.0.0 --puerto {config.PUERTO}")
    print(f"    python3 web_tienda.py --host 0.0.0.0 --puerto {config.PUERTO_WEB} --url-bitacora https://{ip_router}:{config.PUERTO}{api_txt}")
    print(f"    Abrir en navegador (cifrado HTTPS + clave '{config.WEB_CLAVE}'): https://{ip_router}:{config.PUERTO_WEB}")
    print("")
    print(" 2) En la laptop de RODRIGO (copiar agente_puertos.py y certificado.pem):")
    print(f"    python3 agente_puertos.py --url https://{ip_router}:{config.PUERTO} --cert certificado.pem --nodo laptop-rodrigo --nombre \"Laptop Rodrigo\"{api_txt}")
    print("")
    print(" 3) En la laptop de FERNANDA (copiar cliente_admin.py y certificado.pem):")
    print(f"    python3 cliente_admin.py --url https://{ip_router}:{config.PUERTO} --cert certificado.pem --nodo laptop-fernanda --nombre \"Laptop Fernanda\"{api_txt}")
    print("======================================================================")
    return cert, llave, ip_router


def instalar_unidades_systemd():
    ip_router = config.obtener_ip_lan()
    systemd_dir = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(systemd_dir, exist_ok=True)
    py_bin = sys.executable

    unidad_srv = f"""[Unit]
Description=Servidor HTTPS Bitacora de Incidencias (Equipo 01)
After=network-online.target

[Service]
Type=simple
WorkingDirectory={RAIZ}
ExecStart={py_bin} {os.path.join(RAIZ, 'servidor_bitacora.py')} --host 0.0.0.0 --puerto {config.PUERTO}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""

    api_flag = f" --api-key {sorted(config.API_KEYS)[0]}" if config.API_KEYS else ""
    unidad_web = f"""[Unit]
Description=Consola Web y Punto de Venta Bitacora (Equipo 01)
After=bitacora-servidor.service

[Service]
Type=simple
WorkingDirectory={RAIZ}
ExecStart={py_bin} {os.path.join(RAIZ, 'web_tienda.py')} --host 0.0.0.0 --puerto {config.PUERTO_WEB} --url-bitacora https://{ip_router}:{config.PUERTO}{api_flag}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""

    ruta_srv = os.path.join(systemd_dir, "bitacora-servidor.service")
    ruta_web = os.path.join(systemd_dir, "bitacora-web.service")
    with open(ruta_srv, "w", encoding="utf-8") as f:
        f.write(unidad_srv)
    with open(ruta_web, "w", encoding="utf-8") as f:
        f.write(unidad_web)

    print(f"Unidades creadas:\n  {ruta_srv}\n  {ruta_web}")
    print("Para activarlas como servicio en Linux ejecuta:")
    print("  systemctl --user daemon-reload")
    print("  systemctl --user enable --now bitacora-servidor.service bitacora-web.service")
    print("  systemctl --user status bitacora-servidor.service")


def main():
    parser = argparse.ArgumentParser(description="Utilidad de red LAN y servicio systemd.")
    sub = parser.add_subparsers(dest="accion", required=True)
    p_lan = sub.add_parser("preparar-lan", help="Actualiza certificado con IP LAN y muestra guia")
    p_lan.add_argument("--ip", action="append", default=[], help="IP adicional para el certificado")
    sub.add_parser("instalar-servicio", help="Genera unidades systemd --user")
    args = parser.parse_args()

    if args.accion == "preparar-lan":
        preparar_lan(args.ip)
    elif args.accion == "instalar-servicio":
        instalar_unidades_systemd()
    return 0


if __name__ == "__main__":
    sys.exit(main())
