# Instrucciones para Rodrigo García (Agente F6 en Red Local)

## 1. Archivos que necesitas en tu laptop
Crea una carpeta y coloca estos **2 archivos** que te pasará Eddi:
1. `agente_puertos.py` (o actualiza tu repositorio con `git pull`)
2. `certificado.pem` (el certificado TLS del servidor de Eddi)

## 2. Requisito único
Tener Python 3 y la librería `requests`:
```bash
pip install requests
```
*(Opcional en Windows/Mac si quieres lectura exacta de CPU: `pip install psutil`).*

## 3. Conectarse al mismo Wi-Fi / Router que Eddi
Asegúrate de estar en la misma red Wi-Fi o Hotspot que la laptop de Eddi y pídele su **IP del router** (por ejemplo `192.168.1.159`).

## 4. Ejecutar tu Agente de Monitoreo vinculado al Servidor
Abre una terminal en esa carpeta y ejecuta (cambiando `192.168.1.159` por la IP actual de Eddi):

```bash
python3 agente_puertos.py --servidor 192.168.1.159 --cert certificado.pem --nodo laptop-rodrigo --nombre "Laptop Rodrigo"
```
*(En Windows usa `python` en vez de `python3`).*

### ¿Qué hace al correrlo?
- Tu laptop se registra automáticamente en el servidor de Eddi con `X-API-Key` sobre TLS y aparece en vivo en `https://<IP_DE_EDDI>:40000` (pestaña **Equipos en Red**, protegida con clave de acceso).
- Escanea tus puertos locales críticos (`21, 22, 23, 445, 3389`), mide tu CPU/RAM/Disco y sincroniza en automático los **3 niveles de umbrales** que tenga configurados el servidor.

## 5. Comandos rápidos para hacer pruebas desde tu laptop frente al profesor
- **Probar Nivel 1 Preventivo (CPU 62 % / RAM 66 %):**
  ```bash
  python3 agente_puertos.py --servidor 192.168.1.159 --nodo laptop-rodrigo --simular-cpu 62 --simular-ram 66 --una-vez
  ```
- **Probar Nivel 2 Prioritario al 80 % (manda alerta a Telegram):**
  ```bash
  python3 agente_puertos.py --servidor 192.168.1.159 --nodo laptop-rodrigo --simular-cpu 80 --una-vez
  ```
- **Probar Nivel 3 Emergencia Crítica al 98.5 %:**
  ```bash
  python3 agente_puertos.py --servidor 192.168.1.159 --nodo laptop-rodrigo --simular-cpu 98.5 --una-vez
  ```
- **Probar detección real de un puerto abierto en tu laptop:**
  En otra terminal abre un puerto temporal (`python3 -m http.server 2323`) y corre:
  ```bash
  python3 agente_puertos.py --servidor 192.168.1.159 --nodo laptop-rodrigo --puertos 2323 --una-vez
  ```
