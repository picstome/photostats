## Español

### Corrección de la 1.1.1

- **Windows: las fotos ya se importan.** En la 1.1.0, en Windows, el recorrido
  encontraba todos los archivos y los metadatos se leían bien, pero Picstome
  Photo Stats los contaba todos como ilegibles: `0 photos, N unreadable`, con la
  tabla `photos` vacía. La app comparaba la ruta que le pedía a exiftool con la
  que exiftool devolvía, y en Windows no coinciden: exiftool reescribe las rutas
  con barras normales (`C:\test\R6_08015.CR3` → `C:/test/R6_08015.CR3`).
  Ahora se comparan normalizadas, así que una biblioteca en Windows se indexa
  entera. Gracias a **JanGoofy** por el informe detallado
  ([#1](https://github.com/picstome/photostats/issues/1)).
- En macOS y Linux no cambia nada: allí las rutas ya coincidían.

Nada más cambia respecto a la 1.1.0: misma funciones, misma caché. Se puede
actualizar encima sin reescanear.

### Descargas por plataforma

| Plataforma | Archivo |
|---|---|
| **macOS** (Apple Silicon, Procesadores M) | `Photo Stats-arm64.dmg` |
| **macOS** (Intel) | `Photo Stats-x64.dmg` |
| **Windows** | `PhotoStats-windows.zip` (o `PhotoStats-Setup.exe`) |
| **Linux** | `PhotoStats-linux.tar.gz` |

### ⚠️ Permisos en macOS (Desarrollador no identificado)

Si macOS bloquea la app por no estar firmada:

1. Ve a **Ajustes del Sistema** > **Privacidad y seguridad**.
2. Baja hasta **Seguridad** y verás el aviso *"Se bloqueó Photo Stats…"*.
3. Pulsa el botón **Abrir de todos modos** (*Open Anyway*) e introduce tu contraseña.

*(También puedes hacer clic derecho sobre la app instalada > **Abrir** > **Abrir**).*

### Requisito previo: exiftool

Photo Stats necesita `exiftool` en el sistema para leer los metadatos:

* **macOS:** `brew install exiftool`
* **Windows:** Descarga `exiftool.exe` de [exiftool.org](https://exiftool.org) y ponlo en tu PATH (o selecciónalo en **Ajustes** dentro de la app).
* **Linux:** `sudo apt install libimage-exiftool-perl`

---

## English

### What's fixed in 1.1.1

- **Windows: photos are imported again.** In 1.1.0 on Windows the walk found
  every file and the metadata was read fine, yet Photo Stats counted all of them
  as unreadable: `0 photos, N unreadable`, with an empty `photos` table. The app
  was comparing the path it asked exiftool for with the one exiftool answered,
  and on Windows those differ: exiftool rewrites paths with forward slashes
  (`C:\test\R6_08015.CR3` → `C:/test/R6_08015.CR3`). They are now compared
  normalised, so a Windows library indexes in full. Thanks to **JanGoofy** for
  the detailed report ([#1](https://github.com/picstome/photostats/issues/1)).
- Nothing changes on macOS or Linux, where the two paths already matched.

Nothing else changes from 1.1.0: same features, same cache. It can be installed
over the previous version without a rescan.

### Downloads by Platform

| Platform | File |
|---|---|
| **macOS** (Apple Silicon, M processor) | `Photo Stats-arm64.dmg` |
| **macOS** (Intel) | `Photo Stats-x64.dmg` |
| **Windows** | `PhotoStats-windows.zip` (or `PhotoStats-Setup.exe`) |
| **Linux** | `PhotoStats-linux.tar.gz` |

### ⚠️ macOS Permissions (Unidentified Developer)

If macOS blocks the app on first launch:

1. Open **System Settings** > **Privacy & Security**.
2. Scroll down to **Security** to find *"Photo Stats was blocked…"*.
3. Click **Open Anyway** and confirm with your password.

*(Alternatively, right-click the app > **Open** > **Open**).*

### Prerequisite: exiftool

Photo Stats requires `exiftool` to read EXIF metadata:

* **macOS:** `brew install exiftool`
* **Windows:** Download `exiftool.exe` from [exiftool.org](https://exiftool.org) and place it in your PATH (or locate it via **Settings** in the app).
* **Linux:** `sudo apt install libimage-exiftool-perl`
