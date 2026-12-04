<p align="center"><img src="assets/banner.png" alt="Meta4iseg: inventario de exposición web" width="100%"></p>

# Meta4iseg

**Meta4iseg** es una herramienta docente para inventariar la exposición pública de una web autorizada. Recorre páginas del mismo host, descarga los archivos enlazados y crea un informe HTML con evidencias y recomendaciones para reducir la superficie de ataque.

## Qué recoge

- Archivos públicos enlazados: fotos, vídeo, audio, PDF, documentos Office, textos, comprimidos y otros formatos. Guarda una copia y su SHA-256.
- Metadatos de ExifTool, incluidos posibles autores, nombres de equipo, direcciones IP y coordenadas GPS.
- Correos visibles, indicios de listados de directorio y archivos potencialmente sensibles que aparezcan enlazados.
- `robots.txt` y URLs anunciadas en sitemaps del mismo host.
- Direcciones DNS, registros CNAME/NS/MX/TXT/CAA cuando está disponible `dig`, y datos básicos del certificado TLS.
- IP del dominio separadas de las IP halladas en metadatos; ubicación aproximada de las IP públicas consultada por HTTPS a [ipapi.co](https://ipapi.co/api/). Si hay CDN, puede corresponder a un nodo del proveedor.
- Cabeceras HTTP, atributos de cookies e indicios de CDN o proxy.
- Tecnologías detectadas con Wappalyzer Next en modo completo, con categoría, versión y confianza cuando están disponibles.

El informe distingue los datos observados de las inferencias y añade una recomendación por hallazgo. Las redes `/24` y los indicios de CDN son orientativos.

Al arrancar muestra un banner de terminal con el nombre de la herramienta:

```text
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
@                    META4ISEG  ·  4ISEG                 @
@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
```

## Limpiar copias anteriores en Kali

Si ya instalaste versiones previas, descarga y ejecuta el asistente de limpieza **desde fuera de las carpetas antiguas**:

```bash
cd /tmp
curl -fL https://raw.githubusercontent.com/4iseg/meta4iseg/main/scripts/reinstalar_kali.sh -o reinstalar_kali.sh
sudo bash /tmp/reinstalar_kali.sh
```

El asistente muestra las rutas concretas que va a borrar y exige escribir `BORRAR`. Elimina las copias conocidas de `meta4iseg` y `foquita` en `/home/kali`, los informes que estén dentro de esas copias y sus entornos virtuales propios en caché; después clona una copia nueva como usuario `kali`. No borra `~/Desktop/meta4iseg`, los paquetes del sistema ni la caché compartida de Playwright. Si tienes informes dentro de una copia antigua que quieras conservar, cópialos antes de confirmar.

## Instalación en Kali Linux

```bash
sudo apt update
sudo apt install python3 libimage-exiftool-perl dnsutils
```

Para una instalación nueva, clona este repositorio desde tu usuario normal `kali` y entra en su carpeta:

```bash
git clone https://github.com/4iseg/meta4iseg.git
cd meta4iseg
python3 meta4iseg.py
```

Evita ejecutarlo como `root`: si lo haces, sus dependencias se instalarán en `/root` y la carpeta de resultados quedará con propietario `root`.

Al iniciarse, Meta4iseg intenta instalar **Wappalyzer Next** en `~/.cache/meta4iseg/venv` si no lo encuentra. Si Wappalyzer ya está instalado con `pipx`, comprueba igualmente que exista el Chromium de **ese mismo entorno** y lo descarga si falta. Si falta `python3-venv`, intentará instalarlo mediante `sudo apt-get`. Esta primera preparación necesita conexión a Internet y puede solicitar la contraseña de Kali. Si el navegador falla, prueba la detección HTTP de Wappalyzer. El informe indica qué modo se utilizó y resume los fallos sin trazas técnicas extensas.

Si Chromium no se puede instalar automáticamente en una instalación `pipx`, ejecútalo como usuario `kali`:

```bash
/home/kali/.local/share/pipx/venvs/wappalyzer/bin/python -m playwright install chromium
```

El navegador se guarda en la caché del usuario que ejecuta el comando; instalarlo como `root` no lo deja disponible para `kali`.

## Uso

Con preguntas interactivas:

```bash
python3 meta4iseg.py
```

El script te recuerda activar Proton VPN, espera a que confirmes y te pide el sitio. **No conecta ni comprueba la VPN automáticamente.** Puedes escribir `bnm.iib.unam.mx` o la URL completa; si dejas la entrada vacía o escribes una dirección inválida, volverá a preguntarte en lugar de salir. Al finalizar muestra el número de archivos por categoría y de correos encontrados, y pregunta si quieres abrir el informe; **Sí es la opción por defecto**.

Durante el análisis, un indicador animado muestra la fase actual y los segundos transcurridos. La detección completa con Wappalyzer puede tardar hasta 120 segundos; si falla, el script continúa con el rastreo y deja el motivo en el informe y en el resumen final.

También puedes pasar la URL directamente:

```bash
python3 meta4iseg.py https://ejemplo-autorizado.com/ --out inventario
```

Por defecto, crea `~/Desktop/meta4iseg/<proyecto>/`. El proyecto toma el nombre del host; también puedes elegirlo con `--project nombre`. Para `https://4iseg.com/`, el informe sería `~/Desktop/meta4iseg/4iseg.com/4iseg_informe.html`.

Dentro de cada proyecto guarda:

```text
archivos/
  imagenes/  videos/  audio/  documentos/  textos/  comprimidos/  otros/
datos/
  inventario.json  correos.txt  robots.txt
<sitio>_informe.html
```

El HTML incluye enlaces para abrir o descargar las copias y los datos exportados. Conserva toda la carpeta del proyecto al trasladar el resultado. ExifTool extrae etiquetas originales, desconocidas e incrustadas de las imágenes y documentos descargados; el informe resume GPS, dispositivo, fecha, programa y autor, y muestra todas las etiquetas por archivo. El rastreador reconoce imágenes sin extensión mediante su tipo MIME, varios atributos de carga diferida y fondos CSS en la página. La sección GPS solo puede mostrar coordenadas de archivos realmente descargados; si una imagen se sirve desde otro host, es una miniatura sin EXIF o no contiene GPS, no aparecerá allí.

| Opción | Valor inicial | Descripción |
| --- | ---: | --- |
| `--out` | `~/Desktop/meta4iseg` | Carpeta base de proyectos |
| `--project` | Host analizado | Nombre de la subcarpeta del proyecto |
| `--max-depth` | `3` | Profundidad máxima de enlaces |
| `--max-pages` | `100` | Máximo de páginas HTML |
| `--max-files` | `100` | Máximo de archivos descargados |
| `--max-mb` | `25` | Límite por archivo en MB |
| `--delay` | `0.5` | Pausa entre peticiones en segundos |
| `--ca-bundle` | — | CA en formato PEM para sitios con certificado propio |
| `--insecure` | desactivado | Omite la validación TLS del rastreador solo para diagnóstico |

Si aparece `CERTIFICATE_VERIFY_FAILED`, comprueba la fecha/hora de Kali y actualiza `ca-certificates`. Cuando la red usa una CA propia, pasa `--ca-bundle /ruta/ca.pem`. En modo interactivo, el script te preguntará si quieres continuar el rastreo sin validar TLS para ese análisis. También puedes usar `--insecure` explícitamente. Wappalyzer puede seguir rechazando el certificado; la validación TLS sigue activada por defecto.

La tabla de cabeceras resalta en rojo un valor `Expires` con fecha pasada. Cuando también hay `Cache-Control: no-cache`, explica que esa fecha puede ser intencionada y no supone por sí sola una vulnerabilidad.

## Alcance y límites

Úsala solo en sitios para los que tengas autorización. El rastreo principal se limita al mismo host, respeta `robots.txt`, no adivina rutas ni enumera subdominios. Wappalyzer ejecuta un navegador y puede solicitar recursos externos referenciados por la página.

Las IP, nombres de equipo, autores y posiciones procedentes de metadatos pueden estar obsoletos. La detección de CDN/proxy no demuestra la arquitectura interna. Meta4iseg cubre exposición pública observable; una auditoría completa requiere además revisión manual y pruebas autenticadas. La integración usa [Wappalyzer Next](https://github.com/s0md3v/wappalyzer-next), un proyecto independiente que ejecuta la extensión de Wappalyzer y no representa todas las funciones del producto comercial actual.
