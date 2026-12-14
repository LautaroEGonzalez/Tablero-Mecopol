# TabletDeck — Stream Deck + panel FOG en la tablet EXO

Tres pantallas que se pasan deslizando o con las pestañas de abajo:

1. **Teclas**: mute, controles de YouTube, recorte, Win+L, Claude, escritorio, explorador, FOG web, GLPI, administrador de tareas
2. **FOG**: progreso de cada clonación (%, velocidad, tiempo restante, GiB copiados), cola, multicast y gráfico de envío y recepción de la placa del servidor (10 min / 1 hora)
3. **General**: reloj, estado de la red (ping a los equipos de `"red"` en `config.json`), clima de la UNAJ (temperatura y cielo medidos en Ezeiza por METAR, máxima/mínima/lluvia de Open-Meteo), próximos feriados y CPU/RAM/disco de la PC

La tablet solo muestra una página web. Todo corre en la PC de la oficina.

---

## 1. Instalar en la PC (Windows 10)

1. Instalá **Python 3** desde python.org. En el instalador tildá **"Add python.exe to PATH"**
2. Copiá esta carpeta a la PC, por ejemplo a `C:\TabletDeck`
3. Abrí una terminal en la carpeta y corré:
   ```
   pip install -r requirements.txt
   ```
   (psutil es para CPU/RAM. Sin eso anda igual, solo no muestra esa tarjeta)
4. **Clic derecho en `abrir_firewall.bat` → Ejecutar como administrador** (abre el puerto 8765 para la tablet)
5. Doble clic en **`iniciar.bat`**. Vas a ver algo así:
   ```
   En la tablet abri:  http://10.x.x.x:8765/?k=AbC123xyz
   ```
   La clave `k=` se genera sola la primera vez y queda guardada en `config.json`. Sin esa clave nadie más de la red puede apretar tus botones.

Arranca en **modo demo** (clonaciones falsas) para que pruebes la tablet antes de tocar FOG.

## 2. Conectar FOG

1. En FOG: **FOG Configuration → FOG Settings → API System** → activá la API y copiá el **FOG API Token**
2. **Users → tu usuario → API** → tildá **User API Enable** y copiá el **User API Token**
3. En `config.json`, sección `fog`:
   ```json
   "demo": false,
   "url": "http://10.x.x.x",
   "api_token": "...",
   "user_token": "...",
   "interfaz": "ens18"
   ```
   `interfaz` es la placa de red del servidor FOG (fijate con `ip a` en el servidor; la misma que figura en el storage node). De ahí sale el tráfico de envío.
4. Reiniciá el servidor (cerrá la ventana y abrí `iniciar.bat` de nuevo)

**Si las tarjetas de clonación salen vacías o con datos raros**, abrí en el navegador de la PC
`http://localhost:8765/api/fog/crudo?k=TUCLAVE` → muestra lo que devuelve FOG tal cual. Pasame eso y ajusto los nombres de los campos en `parse_task()` de `server.py`.

## 3. Preparar la tablet

1. Conectala al **mismo WiFi** que la PC
2. Instalá **Fully Kiosk Browser** (Play Store)
3. En Fully: *Start URL* = la URL con la clave · *Keep Screen On* activado · *Screen Orientation* = horizontal · *Launch on Boot* activado
4. Listo: al prenderla abre directo el panel

### Si la red WiFi no deja que la tablet vea a la PC (pasa en redes de facultad)

Usá el cable USB:
1. En la tablet: activá *Opciones de desarrollador → Depuración USB*
2. En la PC (con [platform-tools](https://developer.android.com/tools/releases/platform-tools)):
   ```
   adb reverse tcp:8765 tcp:8765
   ```
3. En Fully, la URL pasa a ser `http://localhost:8765/?k=TUCLAVE`

`usb_tablet.bat` repite el `adb reverse` cada 30 segundos, así se recupera solo si se desenchufa el cable o se reinicia la tablet. Busca `adb` en `%LOCALAPPDATA%\Android\platform-tools` o en el PATH. Para que arranque sin ventana al iniciar sesión, poné un acceso directo a `usb_tablet_oculto.vbs` en `shell:startup`.

Si en la tablet aparece "No hay conexión con la PC" pero la página carga, el túnel anda y lo que está mal es la clave en la URL (ojo con confundir la letra O con el cero).

## 4. Que arranque solo al prender la PC

1. `Win + R` → escribí `shell:startup` → Enter
2. Creá ahí un **acceso directo a `iniciar_oculto.vbs`**

Así corre sin ventana. Para apagarlo usá `detener.bat`.

**Importante:** tiene que correr dentro de tu sesión de usuario (como queda con esto), no como servicio de Windows. Si no, no puede simular teclas.

## 5. Sobre el botón "Me voy (Win+L)"

- Pide **dos toques** para que no bloquees la PC sin querer
- **Bloquea** la sesión, no la cierra. Si cerraras sesión se apagaría el servidor y la tablet quedaría muerta
- Con la PC bloqueada, **los paneles FOG y General siguen andando**, pero los botones de teclas no hacen nada (Windows no deja simular teclas en la pantalla de bloqueo). Es lo esperable

## 6. Agregar o cambiar botones

Todo está en `config.json` → `botones`. Cuatro tipos:

| tipo | Qué hace | Ejemplo |
|---|---|---|
| `teclas` | Simula una combinación | `"teclas": "ctrl+shift+m"` |
| `abrir` | Abre un programa, archivo o URL | `"abrir": "C:\\Program Files\\Notepad++\\notepad++.exe"` |
| `comando` | Corre un comando de Windows | `"comando": "start ms-settings:sound"` |
| `bloquear` | Win+L | — |

Teclas disponibles: `ctrl shift alt win esc enter tab space delete printscreen`, flechas (`left up right down`), letras, números, `f1`–`f12` y multimedia (`mute vol_up vol_down play_pause next prev stop`).

Campos opcionales:

- `"grupo"`: el bloque donde aparece la tecla (Audio, YouTube, Sistema, Atajos o uno nuevo con el nombre que quieras)
- `"icono"`: uno de estos nombres: `mute vol-down vol-up prev play next activity lock scissors spark desktop folder disc inventory terminal globe`. Si ponés un emoji, también lo muestra
- `"confirmar": true`: le pone la tapa de seguridad (hay que tocar dos veces)
- `"leyenda"`: el texto chico arriba a la izquierda. Si no lo ponés, muestra solo el atajo de teclado

Los bloques se acomodan solos según cuántas teclas tenga cada uno. Después de editar, reiniciá el servidor y recargá la tablet.

**Ojo con el botón de Claude:** apunta a la app de escritorio en `%LOCALAPPDATA%\AnthropicClaude\claude.exe`. Si no la encuentra ahí, abre claude.ai en el navegador. Si la tenés instalada en otro lado, cambiá la ruta en `config.json`.

**Sobre YouTube:** los botones usan las teclas multimedia de Windows. Chrome y Edge las toman aunque YouTube esté en segundo plano. Si tenés Spotify abierto al mismo tiempo, puede que lo controle a él.
