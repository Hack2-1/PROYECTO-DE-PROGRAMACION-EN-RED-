# Instrucciones para Fernanda (Cliente Administrativo F9 en Red Local)

## 1. Archivos que necesitas en tu laptop
Crea una carpeta y coloca estos **2 archivos** que te pasará Eddi:
1. `cliente_admin.py` (o actualiza tu repositorio con `git pull`)
2. `certificado.pem` (el certificado TLS del servidor de Eddi)

## 2. Requisito único
Tener Python 3 y la librería `requests`:
```bash
pip install requests
```

## 3. Conectarse al mismo Wi-Fi / Router que Eddi
Conéctate a la misma red Wi-Fi o Hotspot que la laptop de Eddi y pídele su **IP del router** (por ejemplo `192.168.1.159`).

## 4. Ejecutar tu Consola Administrativa desde tu laptop
Abre una terminal en esa carpeta y ejecuta (cambiando `192.168.1.159` por la IP actual de Eddi):

```bash
python3 cliente_admin.py --servidor 192.168.1.159 --cert certificado.pem --nodo laptop-fernanda --nombre "Laptop Fernanda"
```
*(En Windows usa `python` en vez de `python3`).*

### ¿Qué puedes hacer desde tu menú (opciones 1 a 12)?
- **Al abrirlo**, tu laptop queda vinculada automáticamente como consola `admin` en el servidor y aparece en la página web.
- **Opciones 1 a 8:** Verificar estado TLS (`GET /salud`), crear (`POST`), filtrar (`GET`), cambiar estado (`PATCH`), reemplazar (`PUT`), borrar (`DELETE`) y consultar auditoría (`/logs`, `/contadores`, `/alertas`).
- **Opción 9:** Ejecutar la **prueba de concurrencia** (3 hilos HTTPS simultáneos desde tu laptop hacia el servidor de Eddi).
- **Opción 10:** Ejecutar la **prueba de tolerancia a fallos** (enviar petición TLS truncada y comprobar que el servidor sigue respondiendo `200 OK`).
- **Opción 11:** Ver todas las computadoras conectadas en el router (`/nodos`) y mandarles órdenes remotas (`Solicitar escaneo`, `Mitigar`, `Mantenimiento`).
- **Opción 12:** Consultar o cambiar en vivo los **3 niveles de umbrales** (`CPU`, `RAM`, `Disco` e `Intervalo`) sin reiniciar el servidor.

## 5. Acceso por Navegador Web (HTTPS/TLS + Clave)
También puedes abrir el navegador en tu laptop y entrar por canal cifrado a:
```text
https://192.168.1.159:40000
```
*(aceptas el certificado autofirmado del equipo e ingresas la clave de consola `equipo01`)*.
