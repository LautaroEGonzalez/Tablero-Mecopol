# CLAUDE.md: contexto para dejar TabletDeck andando

Sos Claude Code y estás corriendo en la **PC de la oficina de Lautaro** (Windows 10, UNAJ, área de soporte). Lautaro te va a pedir que "hagas todo". Este archivo explica qué es el proyecto, qué hacer y en qué orden, y qué cosas tiene que hacer él con sus manos.

Respondele en español rioplatense, directo y con formato fácil de leer (títulos, listas cortas, negritas).

---

## Qué es

Una tablet vieja (**EXO Wave i101L, Android 9**) se usa como **Stream Deck** y panel de monitoreo de la PC de la oficina:

- **Pantalla Teclas**: atajos que se ejecutan en esta PC (mute, controles de YouTube con teclas multimedia, recorte Win+Shift+S, bloquear con Win+L, abrir Claude, escritorio, explorador, FOG web, GLPI, administrador de tareas)
- **Pantalla FOG**: progreso de cada clonación del servidor FOG del laboratorio, la cola, multicast y un gráfico del envío y la recepción de la placa del servidor (10 min / 1 hora)
- **Pantalla General**: reloj, estado de la red (ping a los equipos de `"red"` en `config.json`), clima de la UNAJ, próximos feriados, CPU/RAM/disco de esta PC

## Cómo funciona

```
Tablet (Fully Kiosk Browser) ──HTTP cada 2 s──▶ server.py en esta PC (puerto 8765)
                                                   ├─ simula teclas / bloquea / abre apps (ctypes, user32)
                                                   ├─ consulta la API REST de FOG + /fog/status/bandwidth.php
                                                   └─ clima: METAR de aviationweather.gov (observación real) + open-meteo.com (pronóstico); feriados de argentinadatos.com; ping a la red
```

| Archivo | Qué es |
|---|---|
| `server.py` | Servidor solo con la librería estándar de Python. `psutil` es opcional (CPU/RAM). En Linux simula las acciones (solo hace log) |
| `config.json` | Puerto, clave de acceso, datos de FOG, ubicación del clima y lista de teclas |
| `web/index.html` | Toda la interfaz: un solo archivo, sin frameworks, pensado para el WebView de Chrome en Android 9 |
| `web/fonts/` | Tipografía Barlow local (la tablet no depende de internet para mostrarla) |
| `iniciar.bat` / `iniciar_oculto.vbs` / `detener.bat` | Arrancar con ventana, sin ventana, y apagar |
| `abrir_firewall.bat` | Regla de entrada para el puerto 8765 (**requiere administrador**) |
| `LEEME.md` | Guía para humanos, con el mismo contenido de este archivo |

Endpoints (todos piden `?k=CLAVE`):

- `GET /api/estado`: todo el estado (FOG y general)
- `GET /api/botones`: las teclas
- `POST /api/accion/<id>`: ejecuta una tecla
- `GET /api/fog/crudo`: respuesta cruda de FOG, para depurar nombres de campos

---

## Reglas importantes

1. **El repo es PÚBLICO** (rama `tablet-deck` de `Tablero-Mecopol`). **Nunca** hagas commit de `config.json` con tokens, IPs reales ni la clave. Apenas clones, corré:
   ```
   git update-index --skip-worktree config.json
   ```
   Si Lautaro te pide subir cambios de código, commiteá solo `server.py`, `web/` y los demás archivos. **Nunca** `config.json`.
2. **No pruebes el botón `bloquear`** mientras estés trabajando: bloquea la PC y corta tu propia sesión. Para probar acciones usá `escritorio` o `play`.
3. El servidor tiene que correr **en la sesión del usuario** (no como servicio de Windows), porque si no, no puede simular teclas.
4. No instales nada de forma global sin avisar. Lo único que hace falta es Python 3 y `psutil`.
5. Cualquier comando que necesite administrador (firewall), **pedíselo a Lautaro** con el comando exacto. No intentes elevar permisos por tu cuenta.

---

## Plan de trabajo (en este orden)

### 1. Verificar el entorno
- `python --version`: tiene que ser 3.8 o más nuevo. Si no está, pedile que lo instale desde python.org tildando **"Add python.exe to PATH"**
- `pip install -r requirements.txt`
- `git update-index --skip-worktree config.json`

### 2. Probar en modo demo
- `config.json` ya viene con `"demo": true`
- Arrancá `python server.py` **en segundo plano** y leé la URL que imprime. La primera vez genera la `clave` sola y la guarda en `config.json`
- Probá:
  ```
  curl "http://localhost:8765/api/estado?k=CLAVE"
  curl -X POST "http://localhost:8765/api/accion/escritorio?k=CLAVE"
  ```
- Pasale a Lautaro la URL con la IP de la PC para que la abra en la tablet o en el navegador del celular

### 3. Abrir el firewall
- Pedile que ejecute **`abrir_firewall.bat` como administrador**, o que corra en una terminal de administrador:
  ```
  netsh advfirewall firewall add rule name="TabletDeck" dir=in action=allow protocol=TCP localport=8765 profile=any
  ```

### 4. Conectar FOG (necesita datos de Lautaro)
Preguntale, todo junto en un solo mensaje:
- **IP o URL del servidor FOG**
- **FOG API Token**: en FOG, *FOG Configuration → FOG Settings → API System* (si la API está apagada, activarla)
- **User API Token**: en *Users → su usuario → API*, con **"User API Enable"** tildado
- **Nombre de la placa de red del servidor FOG** (`ip a` en el servidor; suele ser `eth0`, `ens18`, `enp3s0`...)

Con eso:
1. Completá la sección `fog` de `config.json` y poné `"demo": false`
2. Reemplazá `IP-DEL-SERVIDOR-FOG` en la tecla `fogweb` y `IP-DEL-GLPI` en la tecla `glpi` (preguntale la URL de GLPI)
3. Probá la API directo, antes de reiniciar el servidor:
   ```
   curl -H "fog-api-token: ..." -H "fog-user-token: ..." http://FOG/fog/system/info
   curl -H "fog-api-token: ..." -H "fog-user-token: ..." http://FOG/fog/task/active
   curl "http://FOG/fog/status/bandwidth.php?dev=INTERFAZ"
   ```
   - Si `bandwidth.php` devuelve `{"dev":"unknown","rx":0,"tx":0}`, la interfaz está mal
   - `bandwidth.php` devuelve la **velocidad actual en Mbps enteros** (`{"rx":1,"tx":0,"speed":2000}`), no un contador: no hay que restar lecturas
   - Si la API devuelve 403, puede ser el **FOG API Token** equivocado; 401, el **User API Token** inválido o sin "User API Enable". Probá también con los dos tokens invertidos, que es fácil confundirlos
4. Reiniciá el servidor y revisá `/api/fog/crudo?k=CLAVE`. **Si hay tareas activas**, compará los nombres de los campos con lo que lee `parse_task()` en `server.py` (`percent`, `pct`, `bpm`, `timeRemaining`, `dataCopied`, `dataTotal`, `host.name`, `state.name`, `type.name`, `image.name`) y ajustalo si la versión de FOG usa otros. Si no hay tareas activas, avisale que lo pruebe la próxima vez que clone un aula
5. Lo mismo para multicast: la clave de la lista en `/fog/multicastsession/current` puede variar según la versión
6. **FOG 1.7** (el de la UNAJ es 1.7.1) cambió la API: las listas vienen en `data` con `recordsTotal` (formato DataTables), y las tareas traen `hostID`/`stateID`/`typeID` en vez de objetos anidados (`?expand` no los anida). `server.py` ya lo resuelve: saca el nombre del host y la imagen de `hostLink`/`imageLink` (`(14) - AULA25-007`) y los nombres de estado y tipo de `/fog/taskstate` y `/fog/tasktype`. Sigue entendiendo el formato viejo

### 5. Botón de Claude
La tecla `claude` abre `%LOCALAPPDATA%\AnthropicClaude\claude.exe` y, si no existe, abre claude.ai. Verificá dónde está instalada la app de escritorio en esta PC (`where claude`, buscar en `%LOCALAPPDATA%` y en `Program Files`) y corregí la ruta en `config.json` si hace falta.

### 6. Arranque automático
- Crear un acceso directo a `iniciar_oculto.vbs` en la carpeta de inicio (`shell:startup`). Lo podés hacer con PowerShell:
  ```powershell
  $s=(New-Object -ComObject WScript.Shell).CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\TabletDeck.lnk")
  $s.TargetPath="$PWD\iniciar_oculto.vbs"; $s.WorkingDirectory="$PWD"; $s.Save()
  ```
- Para apagarlo: `detener.bat`

### 7. Si la tablet no llega a la PC por WiFi
Las redes de la facultad a veces aíslan el WiFi de la red cableada. Alternativa por USB:
- Bajar platform-tools de Google, activar *Depuración USB* en la tablet
- `adb reverse tcp:8765 tcp:8765` → en la tablet la URL pasa a ser `http://localhost:8765/?k=CLAVE`
- Ya está automatizado: `usb_tablet.bat` corre `adb reverse` en bucle cada 30 segundos y `usb_tablet_oculto.vbs` lo arranca sin ventana (acceso directo en `shell:startup`)
- Si la página carga pero dice "No hay conexión con la PC", el túnel anda: revisá la clave de la URL (letra O vs. cero)

---

## Lo que tiene que hacer Lautaro (vos no podés)

En la **tablet**:
1. Android 9 → el WebView lo da **Chrome**: actualizar Chrome desde la Play Store. *Opciones de desarrollador → Implementación de WebView → Chrome*. **No desinstalar Chrome**
2. **Fully Kiosk Browser**: Start URL = la URL con la clave · Keep Screen On · Launch on Boot · orientación horizontal · ocultar barras
3. *Ajustes → Batería → Optimización*: Fully en "No optimizar"
4. Bloqueo de pantalla: ninguno

En **FOG**: activar la API y sacar los tokens (ver paso 4).

---

## Agregar o cambiar teclas

En `config.json` → `botones`. Tipos: `teclas` (ej. `"ctrl+shift+m"`), `abrir` (ruta o URL), `comando` (shell de Windows), `bloquear`.
Campos: `grupo`, `icono` (`mute vol-down vol-up prev play next activity lock scissors spark desktop folder disc inventory terminal globe` o un emoji), `confirmar` (tapa de seguridad), `leyenda`.
Teclas válidas: ver el diccionario `VK` en `server.py`.

Si Lautaro pide íconos nuevos, se agregan en el objeto `ICONS` de `web/index.html` (SVG de trazo, viewBox 24, `stroke-width` heredado).

## Estética (si pide cambios de diseño)

Inspirada en **equipo de rack**: chasis de aluminio azul acero (`#19212b`), teclas con relieve que bajan al tocarlas, displays de vidrio oscuro, **barras de LEDs segmentadas**. Los LEDs tienen significado fijo: **ámbar = actividad o en curso**, **turquesa = OK o terminado**, **rojo = alarma o error**. Tipografía Barlow (UI) y Barlow Condensed (números). Mantenerlo liviano: nada de `backdrop-filter`, animaciones continuas solo en LEDs chicos, y JS compatible con Chrome de Android 9.
