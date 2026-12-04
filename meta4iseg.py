#!/usr/bin/env python3
"""Inventario docente de archivos públicos y metadatos de un sitio autorizado."""
import argparse
import atexit
import hashlib
import html
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import venv
import zipfile
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit, unquote
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener, urlopen
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree as ET

USER_AGENT = "Meta4iseg/1.0 (authorized educational inventory)"
EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".svg",
              ".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".wav", ".ogg",
              ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".txt", ".csv", ".zip"}
FILE_MIME_PREFIXES = ("image/", "video/", "audio/")
FILE_MIME_TYPES = {"application/pdf", "application/zip", "application/msword",
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                   "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                   "application/vnd.ms-excel", "application/vnd.ms-powerpoint", "text/plain", "text/csv"}
EXPOSURE_EXTENSIONS = {".bak", ".backup", ".old", ".sql", ".env", ".ini", ".conf", ".log", ".pem", ".key"}
EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w.-])", re.I)

BANNER = r"""
  @@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
  @                                                         @
  @   __  __ _____ _____  _    _  _ ___ ____  _____ ____    @
  @  |  \/  | ____|_   _|/ \  | || |_ _/ ___|| ____/ ___|   @
  @  | |\/| |  _|   | | / _ \ | || || |\___ \|  _|| |  _    @
  @  | |  | | |___  | |/ ___ \|__   _| | ___) | |__| |_| |   @
  @  |_|  |_|_____| |_/_/   \_\  |_||___|____/|_____\____|   @
  @                                                         @
  @                  META4ISEG  ·  4ISEG                   @
  @@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
"""


def show_banner():
    color = "\033[1;36m" if sys.stdout.isatty() else ""
    reset = "\033[0m" if color else ""
    print(color + BANNER + reset, flush=True)


class Progress:
    """Show the current phase while network calls run in the main thread."""
    def __init__(self):
        self.phase = "Preparando análisis"
        self.started = time.monotonic()
        self.done = threading.Event()
        self.thread = None
        self.active = False

    def start(self):
        self.active = True
        self.started = time.monotonic()
        if sys.stdout.isatty():
            self.thread = threading.Thread(target=self._animate, daemon=True)
            self.thread.start()
        else:
            print(self.phase, flush=True)

    def update(self, phase):
        self.phase = phase
        if self.active and not sys.stdout.isatty():
            print(phase, flush=True)

    def _animate(self):
        frames = "-\\|/"
        index = 0
        while not self.done.wait(0.15):
            seconds = int(time.monotonic() - self.started)
            print(f"\r\033[K{frames[index % len(frames)]} {self.phase} ({seconds} s)", end="", flush=True)
            index += 1

    def stop(self):
        if not self.active:
            return
        self.active = False
        self.done.set()
        if self.thread:
            self.thread.join(timeout=1)
            print("\r\033[K", end="", flush=True)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.in_style = False

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.urls.extend(re.findall(r"url\(\s*['\"]?([^)'\"]+)", data, re.I))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "style":
            self.in_style = True
        if values.get("style"):
            self.urls.extend(re.findall(r"url\(\s*['\"]?([^)'\"]+)", values["style"], re.I))
        keys = ("href",) if tag in ("a", "link") else ("src", "srcset", "data-src", "data-original", "data-lazy-src", "data-srcset", "poster") if tag in ("img", "video", "audio", "source") else ("content",) if tag == "meta" and values.get("property", "").lower() in ("og:image", "og:video") else ()
        for key in keys:
            value = values.get(key)
            if value:
                if key in ("srcset", "data-srcset"):
                    self.urls.extend(part.strip().split()[0] for part in value.split(",") if part.strip())
                else:
                    self.urls.append(value)


def canonical(url):
    url, _ = urldefrag(url)
    p = urlsplit(url)
    if p.scheme.lower() not in ("http", "https") or not p.hostname or any(ch.isspace() for ch in p.hostname):
        return None
    port = f":{p.port}" if p.port else ""
    return urlunsplit((p.scheme.lower(), p.hostname.lower() + port, p.path or "/", p.query, ""))


def office_metadata(path):
    if path.suffix.lower() not in (".docx", ".xlsx", ".pptx"):
        return {}
    try:
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("docProps/core.xml"))
        return {node.tag.rsplit("}", 1)[-1]: node.text for node in root if node.text}
    except (KeyError, ValueError, zipfile.BadZipFile, ET.ParseError):
        return {}


def metadata(path):
    data = office_metadata(path)
    try:
        result = subprocess.run(["exiftool", "-json", "-n", "-G1", "-a", "-u", "-ee", str(path)],
                                capture_output=True, text=True, timeout=60)
        if result.stdout.strip():
            for index, entry in enumerate(json.loads(result.stdout)):
                if isinstance(entry, dict):
                    prefix = f"Embedded{index}:" if index else ""
                    data.update({prefix + key: value for key, value in entry.items() if key != "SourceFile"})
        if result.returncode or result.stderr.strip():
            data["ExtractionWarning"] = result.stderr.strip()[:500] or f"ExifTool terminó con código {result.returncode}"
    except (subprocess.SubprocessError, ValueError, IndexError) as exc:
        data["ExtractionError"] = str(exc)
    data.pop("SourceFile", None)
    return data


def clues(data):
    """Return possible hostnames/IPs that appear in extracted metadata only."""
    raw = json.dumps(data, ensure_ascii=False)
    ips = sorted(set(re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", raw)))
    ips = [ip for ip in ips if all(int(part) <= 255 for part in ip.split("."))]
    hosts = set(re.findall(r"[A-Za-z][\w-]*(?:\.[A-Za-z][\w-]*)+", raw))
    return {"ips": ips, "hostnames": sorted(hosts)}


def highlights(data):
    users = set()
    fields = {key.rsplit(":", 1)[-1].lower().replace("_", ""): value for key, value in data.items()}
    for key, value in data.items():
        name = key.rsplit(":", 1)[-1].lower().replace("_", "")
        if name in ("author", "creator", "lastmodifiedby", "owner", "username", "artist"):
            if isinstance(value, (str, int)) and str(value).strip():
                users.add(str(value).strip())
    lat = parse_coordinate(fields.get("gpslatitude"), fields.get("gpslatituderef"))
    lon = parse_coordinate(fields.get("gpslongitude"), fields.get("gpslongituderef"))
    if lat is None or lon is None:
        position = fields.get("gpsposition") or fields.get("gpscoordinates")
        if isinstance(position, str):
            parts = position.split(",", 1) if "," in position else position.split()
            if len(parts) == 2:
                lat, lon = parse_coordinate(parts[0]), parse_coordinate(parts[1])
    gps = (lat, lon) if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 else None
    device = " ".join(str(fields.get(key, "")).strip() for key in ("make", "model") if fields.get(key)).strip()
    capture_date = next((str(fields[key]) for key in ("datetimeoriginal", "createdate", "datecreated", "mediacreatedate")
                         if fields.get(key)), "")
    software = next((str(fields[key]) for key in ("software", "creatortool", "producer", "application")
                     if fields.get(key)), "")
    serial = next((str(fields[key]) for key in ("cameraserialnumber", "bodyserialnumber", "serialnumber", "lensserialnumber")
                   if fields.get(key)), "")
    return {"users": sorted(users), "gps": gps, "device": device, "captured_at": capture_date,
            "software": software, "serial": serial}


def parse_coordinate(value, reference=None):
    if value is None:
        return None
    try:
        coordinate = float(value)
    except (TypeError, ValueError):
        numbers = re.findall(r"\d+(?:\.\d+)?", str(value))
        if not numbers:
            return None
        coordinate = float(numbers[0])
        if len(numbers) > 1:
            coordinate += float(numbers[1]) / 60
        if len(numbers) > 2:
            coordinate += float(numbers[2]) / 3600
    direction = str(reference or value).upper().strip()
    if direction.endswith(("S", "W")):
        coordinate = -abs(coordinate)
    return coordinate


def parse_robots(raw):
    directives = []
    for line in raw.splitlines():
        value = line.split("#", 1)[0].strip()
        if ":" in value:
            key, item = value.split(":", 1)
            directives.append({"directive": key.strip(), "value": item.strip()})
    return directives


def proxy_signals(headers, cnames=()):
    checks = (("Cloudflare", "cf-ray", None), ("Cloudflare", "server", "cloudflare"),
              ("Akamai", "x-akamai-transformed", None), ("Akamai", "server", "akamai"),
              ("Fastly", "x-served-by", "cache-"), ("Sucuri", "x-sucuri-id", None),
              ("Imperva", "x-iinfo", None), ("CloudFront", "x-amz-cf-id", None))
    found = []
    for provider, key, needle in checks:
        value = headers.get(key, "")
        if value and (needle is None or needle in value.lower()):
            found.append({"provider": provider, "evidence": f"{key}: {value}"})
    for cname in cnames:
        lower = cname.lower()
        for provider, marker in (("Cloudflare", "cloudflare"), ("CloudFront", "cloudfront"),
                                 ("Akamai", "akamai"), ("Fastly", "fastly"),
                                 ("Sucuri", "sucuri"), ("Imperva", "imperva")):
            if marker in lower:
                found.append({"provider": provider, "evidence": f"CNAME: {cname}"})
    return found


def ensure_wappalyzer():
    existing = shutil.which("wappalyzer")
    if existing:
        return existing, ensure_chromium(existing)
    managed = Path.home() / ".cache" / "meta4iseg" / "venv"
    executable = managed / "bin" / "wappalyzer"
    if executable.is_file():
        return str(executable), ensure_chromium(str(executable))
    print("Wappalyzer no está instalado. Preparando un entorno aislado para instalarlo...")
    try:
        managed_python = managed / "bin" / "python"
        pip_ready = managed_python.is_file() and subprocess.run([str(managed_python), "-m", "pip", "--version"],
                                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not pip_ready:
            try:
                venv.EnvBuilder(with_pip=True).create(managed)
            except (OSError, subprocess.SubprocessError):
                if not shutil.which("apt-get"):
                    raise
                print("Falta soporte para entornos virtuales; instalando python3-venv...")
                prefix = [] if os.geteuid() == 0 else ["sudo"]
                subprocess.run(prefix + ["apt-get", "update"], check=True)
                subprocess.run(prefix + ["apt-get", "install", "-y", "python3-venv"], check=True)
                venv.EnvBuilder(with_pip=True).create(managed)
        python = str(managed / "bin" / "python")
        subprocess.run([python, "-m", "pip", "install", "wappalyzer"], check=True)
        subprocess.run([python, "-m", "playwright", "install", "chromium"], check=True)
        if executable.is_file():
            return str(executable), None
        return None, "La instalación terminó sin crear el ejecutable de Wappalyzer."
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"No se pudo instalar Wappalyzer: {exc}. Instala python3-venv y comprueba la conexión a Internet."


def ensure_chromium(executable):
    python = Path(executable).resolve().parent / "python"
    if not python.is_file():
        return "No se encontró el Python del entorno de Wappalyzer. Reinstala Wappalyzer con pipx o deja que Meta4iseg lo instale."
    print("Comprobando Chromium para Wappalyzer (se descargará si falta)...", flush=True)
    try:
        subprocess.run([str(python), "-m", "playwright", "install", "chromium"],
                       check=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return ("No se pudo preparar Chromium para Wappalyzer. Ejecuta como tu usuario habitual: "
                f"{python} -m playwright install chromium")
    return None


ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def readable_wappalyzer_error(raw):
    clean = ANSI_RE.sub("", raw or "")
    lower = clean.lower()
    if "executable" in lower and "doesn't exist" in lower:
        return "Chromium no está instalado para esta cuenta de usuario. Meta4iseg intentará instalarlo en la siguiente ejecución; si persiste, consulta el README."
    if "failed to initialize chromium browser contexts" in lower:
        return "Wappalyzer no pudo iniciar Chromium. Comprueba la instalación del navegador y sus dependencias; consulta el README."
    if "certificate" in lower or "ssl" in lower:
        return "Wappalyzer rechazó el certificado HTTPS del sitio. El rastreo principal puede continuar, pero la detección de tecnologías queda incompleta."
    for line in clean.splitlines():
        line = line.strip()
        if line and not line.startswith(("Traceback", "File ", "^", "~")) and len(line) < 180:
            return f"Wappalyzer no completó la detección: {line}"
    return "Wappalyzer no completó la detección de tecnologías; revisa su instalación y vuelve a intentarlo."


def run_wappalyzer(url, executable, full=True):
    if not executable:
        return {"error": "Wappalyzer no está disponible", "technologies": {}}
    try:
        full_error = None
        if full:
            result = subprocess.run([executable, "-i", url, "--scan-type", "full", "-w", "1",
                                     "-t", "30", "-oJ"], capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                data = json.loads(result.stdout)
                technologies = data.get(url, data) if isinstance(data, dict) else {}
                return {"technologies": technologies if isinstance(technologies, dict) else {}, "error": None, "note": None}
            full_error = readable_wappalyzer_error(result.stderr)
        fallback = subprocess.run([executable, "-i", url, "--scan-type", "balanced", "-w", "1",
                                   "-t", "15", "-oJ"], capture_output=True, text=True, timeout=60)
        if fallback.returncode:
            return {"error": full_error or readable_wappalyzer_error(fallback.stderr), "technologies": {}}
        data = json.loads(fallback.stdout)
        technologies = data.get(url, data) if isinstance(data, dict) else {}
        return {"technologies": technologies if isinstance(technologies, dict) else {}, "error": None,
                "note": "Se usó la detección HTTP de Wappalyzer porque Chromium no completó el análisis; puede identificar menos tecnologías."}
    except subprocess.TimeoutExpired:
        return {"error": "Wappalyzer tardó más de 120 segundos; la detección se omitió y el rastreo continuó.", "technologies": {}}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"error": readable_wappalyzer_error(str(exc)), "technologies": {}}


def file_category(item):
    suffix = Path(unquote(urlsplit(item["url"]).path)).suffix.lower()
    kind = item.get("content_type", "")
    if kind.startswith("image/"):
        return "Fotos e imágenes"
    if kind.startswith("video/"):
        return "Vídeos"
    if kind.startswith("audio/"):
        return "Audio"
    if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".svg"}:
        return "Fotos e imágenes"
    if suffix in {".mp4", ".mov", ".avi", ".mkv", ".webm"}:
        return "Vídeos"
    if suffix in {".mp3", ".wav", ".ogg"}:
        return "Audio"
    if suffix in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp"}:
        return "Documentos"
    if suffix in {".txt", ".csv", ".md"}:
        return "Textos"
    if suffix in {".zip", ".tar", ".gz", ".7z"}:
        return "Comprimidos"
    return "Otros"


def downloadable(url, kind):
    if kind in ("text/html", "application/xhtml+xml"):
        return False
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    return suffix in EXTENSIONS or kind.startswith(FILE_MIME_PREFIXES) or kind in FILE_MIME_TYPES


CATEGORY_DIRS = {"Fotos e imágenes": "imagenes", "Vídeos": "videos", "Audio": "audio",
                 "Documentos": "documentos", "Textos": "textos", "Comprimidos": "comprimidos", "Otros": "otros"}


def project_name(host, custom=None):
    value = custom or host
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    if not name or name in (".", ".."):
        raise ValueError("El nombre del proyecto no es válido")
    return name


def dns_tls_info(url):
    parts = urlsplit(url)
    info = {"addresses": [], "records": {}, "tls": {}, "errors": []}
    try:
        info["addresses"] = sorted({row[4][0] for row in socket.getaddrinfo(parts.hostname, None)})
    except OSError as exc:
        info["errors"].append(f"DNS: {exc}")
    if shutil.which("dig"):
        for kind in ("A", "AAAA", "CNAME", "NS", "MX", "TXT", "CAA"):
            try:
                result = subprocess.run(["dig", "+short", parts.hostname, kind], capture_output=True,
                                        text=True, timeout=8)
                info["records"][kind] = result.stdout.splitlines()[:30] if result.returncode == 0 else []
            except (OSError, subprocess.SubprocessError):
                info["records"][kind] = []
        for kind in ("A", "AAAA"):
            for value in info["records"].get(kind, []):
                try:
                    info["addresses"].append(str(ipaddress.ip_address(value.strip())))
                except ValueError:
                    pass
        info["addresses"] = sorted(set(info["addresses"]))
    if parts.scheme == "https":
        try:
            context = ssl.create_default_context()
            with socket.create_connection((parts.hostname, parts.port or 443), timeout=10) as sock:
                with context.wrap_socket(sock, server_hostname=parts.hostname) as secure:
                    cert = secure.getpeercert()
                    info["tls"] = {"version": secure.version(), "expires": cert.get("notAfter"),
                                   "subject": ", ".join("=".join(x) for group in cert.get("subject", ()) for x in group),
                                   "issuer": ", ".join("=".join(x) for group in cert.get("issuer", ()) for x in group)}
        except (OSError, ssl.SSLError) as exc:
            info["errors"].append(f"TLS: {exc}")
    return info


def geolocate_ips(addresses):
    result = []
    for raw in addresses[:10]:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            continue
        item = {"ip": str(address), "location": None, "error": None}
        if not address.is_global:
            item["error"] = "Dirección no pública; no se consulta geolocalización externa."
        else:
            try:
                request = Request(f"https://ipapi.co/{address}/json/", headers={"User-Agent": USER_AGENT})
                with urlopen(request, timeout=7) as response:
                    data = json.loads(response.read(20_001))
                if not isinstance(data, dict) or data.get("error"):
                    item["error"] = "El servicio de geolocalización no devolvió una ubicación."
                else:
                    item["location"] = {key: data.get(key) for key in
                                        ("country_name", "region", "city", "latitude", "longitude", "org", "asn")}
            except (OSError, TimeoutError, ValueError, json.JSONDecodeError):
                item["error"] = "No se pudo consultar la ubicación aproximada de esta IP."
        result.append(item)
    return result


def expires_status(headers):
    value = headers.get("expires")
    if not value:
        return None
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        if date >= datetime.now(timezone.utc):
            return None
        no_cache = "no-cache" in headers.get("cache-control", "").lower() or "no-store" in headers.get("cache-control", "").lower()
        return (f"Fecha de expiración pasada ({date.year}). " +
                ("Junto con Cache-Control, parece una instrucción intencionada para no reutilizar la respuesta sin comprobarla."
                 if no_cache else "Conviene revisar si la política de caché es la prevista."))
    except (TypeError, ValueError, OverflowError):
        return "La fecha de Expires no se pudo interpretar; revisa su formato."


def cookie_flags(headers):
    values = headers.get_all("Set-Cookie", [])
    cookies = []
    for raw in values:
        parts = [part.strip() for part in raw.split(";")]
        name = parts[0].split("=", 1)[0].strip()
        flags = {part.split("=", 1)[0].lower(): part.split("=", 1)[1] if "=" in part else True for part in parts[1:]}
        cookies.append({"name": name, "secure": "secure" in flags,
                        "httponly": "httponly" in flags, "samesite": flags.get("samesite", "")})
    return cookies


def summarize_findings(report):
    findings = []
    def add(area, evidence, action, confidence="alta"):
        findings.append({"area": area, "evidence": evidence, "action": action, "confidence": confidence})
    headers = report["http_headers"]
    expiry_note = expires_status(headers)
    if expiry_note:
        add("Caché HTTP", f"Expires: {headers.get('expires')}. {expiry_note}",
            "Confirmar que la política de caché es intencionada; una fecha pasada no es por sí sola una vulnerabilidad.")
    if report["start_url"].startswith("https://"):
        for name, action in (("strict-transport-security", "Configurar HSTS tras verificar el uso de HTTPS en todos los subdominios afectados."),
                             ("content-security-policy", "Definir una política CSP adaptada a los recursos legítimos."),
                             ("x-content-type-options", "Añadir X-Content-Type-Options: nosniff.")):
            if name not in headers:
                add("Cabeceras", f"No se observó {name} en la respuesta inicial.", action)
    for cookie in report["cookies"]:
        missing = [key for key in ("secure", "httponly", "samesite") if not cookie[key]]
        if missing:
            add("Cookies", f"{cookie['name']}: faltan {', '.join(missing)}.",
                "Revisar los atributos de la cookie según su función; las cookies de sesión deben protegerse especialmente.")
    for item in report["exposed_links"]:
        add("Archivos enlazados", item, "Retirar el archivo del sitio público o justificar expresamente su publicación.")
    for url in report["directory_listings"]:
        add("Listado de directorio", url, "Desactivar el listado automático y publicar solo los archivos previstos.", "media")
    if report["emails"]:
        add("Contactos", f"{len(report['emails'])} direcciones visibles en páginas públicas.",
            "Comprobar que cada dirección publicada es necesaria y está aprobada para difusión.")
    if any(item["highlights"]["gps"] for item in report["files"]):
        add("Metadatos GPS", "Se encontraron coordenadas en archivos descargados.",
            "Eliminar coordenadas de las copias destinadas a publicación cuando no sean necesarias.")
    if any(item["highlights"]["users"] for item in report["files"]):
        add("Metadatos de autor", "Se encontraron nombres de autor o usuario en archivos descargados.",
            "Revisar y limpiar los metadatos antes de publicar documentos.")
    return findings


def render_html(report, target):
    esc = lambda value: html.escape(str(value), quote=True)
    files = report["files"]
    users = sorted({user for item in files for user in item["highlights"]["users"]})
    ips = sorted({ip for item in files for ip in item["clues"]["ips"]})
    hosts = sorted({host for item in files for host in item["clues"]["hostnames"]})
    networks = sorted({str(ipaddress.ip_network(ip + "/24", strict=False)) for ip in ips
                       if isinstance(ipaddress.ip_address(ip), ipaddress.IPv4Address)})
    positions = [(item["url"], item["highlights"]["gps"]) for item in files if item["highlights"]["gps"]]
    def pills(values, empty="Sin datos"):
        return " ".join(f"<span class='pill'>{esc(value)}</span>" for value in values) if values else f"<span class='muted'>{empty}</span>"
    sections = []
    target_ips = report["dns_tls"]["addresses"]
    geo_rows = "".join("<tr><th>" + esc(item["ip"]) + "</th><td>" +
                       (esc(", ".join(str(item["location"].get(key)) for key in ("city", "region", "country_name")
                                      if item["location"].get(key))) if item["location"] else esc(item["error"] or "Sin datos")) +
                       "</td><td>" +
                       (esc(item["location"].get("org") or "") if item["location"] else "") +
                       "</td><td>" +
                       (esc(f"{item['location']['latitude']}, {item['location']['longitude']}")
                        if item["location"] and item["location"].get("latitude") is not None and item["location"].get("longitude") is not None else "") +
                       "</td></tr>" for item in report["ip_geolocation"])
    sections.append("<section><h2>IP del objetivo <small>" + str(len(target_ips)) + "</small></h2><p>" +
                    pills(target_ips, "No se pudo resolver el dominio desde esta máquina.") +
                    "</p><table><tr><th>IP</th><th>Ubicación aproximada</th><th>Organización</th><th>Coordenadas aprox.</th></tr>" + geo_rows +
                    "</table><p class='muted'>Fuente de ubicación: ipapi.co. Si hay CDN o proxy, la ubicación puede corresponder a su nodo y no al servidor original.</p></section>")
    for title, values in (("Usuarios y autores", users), ("IP halladas en metadatos", ips),
                          ("Redes /24 estimadas", networks), ("Nombres de host", hosts)):
        sections.append(f"<section><h2>{title} <small>{len(values)}</small></h2>{pills(values)}</section>")
    location_rows = "".join(f"<tr><td>{esc(url)}</td><td>{esc(lat)}, {esc(lon)}</td></tr>" for url, (lat, lon) in positions)
    image_count = sum(file_category(item) == "Fotos e imágenes" for item in files)
    camera_rows = "".join("<tr><td>" + esc(item["url"]) + "</td><td>" + esc(item["highlights"]["device"]) +
                          "</td><td>" + esc(item["highlights"]["captured_at"]) + "</td><td>" +
                          esc(item["highlights"]["software"]) + "</td></tr>" for item in files
                          if any(item["highlights"].get(key) for key in ("device", "captured_at", "software")))
    sections.append("<section><h2>Dispositivos, fechas y programas</h2><table><tr><th>Archivo</th><th>Dispositivo</th><th>Fecha de captura o creación</th><th>Programa</th></tr>" + camera_rows + "</table></section>")
    sections.append("<section><h2>Posiciones GPS <small>" + str(len(positions)) +
                    "</small></h2><p>Se analizaron " + str(image_count) +
                    " imágenes descargadas. Solo se muestran coordenadas presentes en sus metadatos o en otros archivos descargados.</p>" +
                    "<table><tr><th>Archivo</th><th>Latitud, longitud</th></tr>" + location_rows + "</table></section>")
    robots = report["robots"]
    directives = robots.get("directives", [])
    robot_rows = "".join(f"<tr><th>{esc(x['directive'])}</th><td>{esc(x['value'])}</td></tr>" for x in directives)
    sections.append("<section><h2>robots.txt</h2><p>" + esc(robots.get("status", "")) +
                    "</p><table><tr><th>Directiva</th><th>Valor</th></tr>" + robot_rows +
                    "</table><details><summary>Texto completo</summary><pre>" + esc(robots.get("raw", "")) + "</pre></details></section>")
    signals = report["proxy_signals"]
    sections.append("<section><h2>CDN o proxy</h2><p>" +
                    ("Se encontraron señales de: " + pills([x["provider"] for x in signals]) if signals else
                     "No se identificó un proveedor CDN o proxy en las cabeceras y CNAME observados. Puede existir uno aunque no deje estas señales.") +
                    "</p>" + ("<p><b>Evidencia:</b> " + pills([x["evidence"] for x in signals]) + "</p>" if signals else "") +
                    "<p class='muted'>Esta comprobación no revela necesariamente la ubicación ni la IP del servidor original.</p></section>")
    wapp = report["wappalyzer"]
    tech_rows = "".join("<tr><th>" + esc(name) + "</th><td>" + esc(", ".join(info.get("categories", []))) +
                        "</td><td>" + esc(info.get("version", "")) + "</td><td>" + esc(info.get("confidence", "")) +
                        "</td></tr>" for name, info in sorted(wapp.get("technologies", {}).items()))
    sections.append("<section><h2>Tecnologías detectadas con Wappalyzer</h2>" +
                    ("<div class='notice'><b>Detección no disponible</b><p>" + esc(wapp["error"]) +
                     "</p><p>El resto del inventario se ha generado igualmente.</p></div>" if wapp.get("error") else
                     "<p class='muted'>Las tecnologías son indicios detectados por Wappalyzer; revisa la confianza antes de sacar conclusiones.</p>") +
                    ("<p class='notice'>" + esc(wapp["note"]) + "</p>" if wapp.get("note") else "") +
                    "<table><tr><th>Tecnología</th><th>Categoría</th><th>Versión</th><th>Confianza</th></tr>" +
                    tech_rows + "</table></section>")
    dns = report["dns_tls"]
    dns_rows = "".join(f"<tr><th>{esc(kind)}</th><td>{pills(values)}</td></tr>" for kind, values in dns["records"].items())
    tls_rows = "".join(f"<tr><th>{esc(key)}</th><td>{esc(value)}</td></tr>" for key, value in dns["tls"].items())
    sections.append("<section><h2>DNS y TLS</h2><p><b>Direcciones resueltas:</b> " + pills(dns["addresses"]) +
                    "</p><table>" + dns_rows + tls_rows + "</table><p>" + pills(dns["errors"]) + "</p></section>")
    expiry_note = expires_status(report["http_headers"])
    header_rows = "".join(f"<tr{' class=\'alert\'' if key == 'expires' and expiry_note else ''}><th>{esc(key)}</th><td>{esc(value)}" +
                          ("<br><b>Atención:</b> " + esc(expiry_note) if key == "expires" and expiry_note else "") +
                          "</td></tr>" for key, value in sorted(report["http_headers"].items()))
    cookie_rows = "".join(f"<tr><th>{esc(x['name'])}</th><td>Secure: {esc(x['secure'])} · HttpOnly: {esc(x['httponly'])} · SameSite: {esc(x['samesite'])}</td></tr>" for x in report["cookies"])
    sections.append("<section><h2>Cabeceras y cookies</h2><table>" + header_rows + cookie_rows + "</table></section>")
    for title, values in (("Correos publicados", report["emails"]),
                          ("Archivos de posible exposición enlazados", report["exposed_links"]),
                          ("Listados de directorio observados", report["directory_listings"]),
                          ("URLs anunciadas en sitemaps", report["sitemap_urls"])):
        sections.append(f"<section><h2>{title} <small>{len(values)}</small></h2>{pills(values)}</section>")
    sections.append("<section><h2>Datos exportados</h2><p><a href='datos/inventario.json' download>Inventario JSON</a> · "
                    "<a href='datos/correos.txt' download>Correos TXT</a> · "
                    "<a href='datos/robots.txt' download>robots.txt</a></p></section>")
    finding_rows = "".join(f"<tr><th>{esc(x['area'])}</th><td>{esc(x['evidence'])}</td><td>{esc(x['action'])}</td><td>{esc(x['confidence'])}</td></tr>" for x in report["findings"])
    sections.insert(0, "<section><h2>Hallazgos y acciones</h2><table><tr><th>Área</th><th>Evidencia</th><th>Acción</th><th>Confianza</th></tr>" + finding_rows + "</table></section>")
    details = []
    for item in files:
        rows = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in sorted(item["metadata"].items()))
        local = Path(item["path"]).relative_to(target.parent).as_posix()
        details.append(f"<details><summary>{esc(item['url'])} <span class='muted'>({item['bytes']} bytes)</span></summary>"
                       f"<p><a href='{esc(local)}' download>Descargar copia</a> · SHA-256: <code>{esc(item['sha256'])}</code></p>"
                       f"<p><b>Usuarios:</b> {pills(item['highlights']['users'])} "
                       f"<b>IP:</b> {pills(item['clues']['ips'])} "
                       f"<b>Hosts:</b> {pills(item['clues']['hostnames'])} "
                       f"<b>Dispositivo:</b> {esc(item['highlights']['device'])} "
                       f"<b>Fecha:</b> {esc(item['highlights']['captured_at'])} "
                       f"<b>Programa:</b> {esc(item['highlights']['software'])} "
                       f"<b>Número de serie:</b> {esc(item['highlights']['serial'])}</p>"
                       f"<table><tr><th>Metadato</th><th>Valor</th></tr>{rows}</table></details>")
    page_list = "".join(f"<li>{esc(url)}</li>" for url in report["pages"])
    error_list = "".join(f"<li>{esc(e['url'])}: {esc(e['error'])}</li>" for e in report["errors"])
    css = "body{font:15px system-ui;margin:0 auto;max-width:1100px;padding:24px;color:#18212b;background:#f7f9fc}h1{margin-bottom:4px}section,details{background:white;border:1px solid #dce3eb;border-radius:9px;padding:16px;margin:12px 0}summary{cursor:pointer;overflow-wrap:anywhere;font-weight:600}small,.muted{color:#667586;font-weight:400}.pill{display:inline-block;background:#e8f1ff;padding:5px 8px;border-radius:20px;margin:3px}.notice{background:#fff7e6;border-left:4px solid #d89500;padding:12px;border-radius:6px}.notice p{margin:6px 0}.alert{background:#ffe5e5;color:#8f1d1d}table{width:100%;border-collapse:collapse;table-layout:fixed}td,th{padding:7px;border-bottom:1px solid #e6ebf0;text-align:left;overflow-wrap:anywhere}th{width:30%}code,li,pre{overflow-wrap:anywhere;white-space:pre-wrap}.stats{font-size:1.15em}"
    document = ("<!doctype html><html lang='es'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                f"<title>Meta4iseg · Inventario de exposición web</title><style>{css}</style><main><h1>Meta4iseg · Inventario de exposición web</h1>"
                f"<p>Sitio: {esc(report['start_url'])} · Análisis: {esc(report['generated_at'])}</p><p class='stats'>{len(report['pages'])} páginas · {len(files)} archivos · {len(report['errors'])} incidencias</p>"
                + "".join(sections) + "<h2>Archivos y metadatos completos</h2>" + "".join(details) +
                "<section><h2>Páginas visitadas</h2><ul>" + page_list + "</ul></section>" +
                "<section><h2>Incidencias</h2><ul>" + error_list + "</ul></section></main></html>")
    target.write_text(document, encoding="utf-8")


class SameOriginRedirects(HTTPRedirectHandler):
    def __init__(self, origin):
        self.origin = origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = canonical(newurl)
        if not target or urlsplit(target).netloc != self.origin:
            raise ValueError("redirección fuera del sitio")
        return super().redirect_request(req, fp, code, msg, headers, target)


def main():
    show_banner()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", help="URL inicial de un sitio que tienes permiso para inventariar")
    parser.add_argument("--out", type=Path, default=Path.home() / "Desktop" / "meta4iseg",
                        help="Carpeta base de proyectos (por defecto ~/Desktop/meta4iseg)")
    parser.add_argument("--project", help="Nombre de la subcarpeta del proyecto; por defecto, el host")
    parser.add_argument("--max-depth", type=int, default=3)
    parser.add_argument("--max-pages", type=int, default=100)
    parser.add_argument("--max-files", type=int, default=100)
    parser.add_argument("--max-mb", type=int, default=25, help="Límite por archivo")
    parser.add_argument("--delay", type=float, default=0.5, help="Pausa entre peticiones, en segundos")
    parser.add_argument("--ca-bundle", type=Path, help="Archivo PEM de CA confiables para HTTPS")
    parser.add_argument("--insecure", action="store_true", help="Omitir la comprobación TLS del rastreador (solo para diagnóstico)")
    args = parser.parse_args()
    interactive = sys.stdin.isatty()
    if sys.stdin.isatty():
        print("\n[1/2] VPN")
        print("\033[1mActiva tu Proton VPN antes del análisis.\033[0m")
        answer = input("Pulsa Intro cuando esté conectada (o escribe 'salir'):\n> ").strip().lower()
        if answer == "salir":
            print("Análisis cancelado.")
            return
    if min(args.max_depth, args.max_pages, args.max_files, args.max_mb) < 0 or args.delay < 0:
        parser.error("Los límites y la pausa deben ser no negativos")
    if interactive and not args.url:
        print("\n[2/2] Sitio a analizar")
    while True:
        if not args.url:
            if not interactive:
                parser.error("Indica una URL al ejecutar sin terminal interactiva")
            try:
                args.url = input("Escribe el dominio o URL (ejemplo: bnm.iib.unam.mx):\n> ").strip()
            except EOFError:
                print("\nAnálisis cancelado: no se recibió una URL.")
                return
        candidate = args.url.strip().replace("\\:", ":")
        if candidate and "://" not in candidate:
            candidate = "https://" + candidate
        try:
            start = canonical(candidate) if candidate else None
        except ValueError:
            start = None
        if start:
            break
        if not interactive:
            parser.error("URL no válida; usa un dominio o una URL HTTP(S)")
        print("La dirección está vacía o no es válida. Vuelve a escribirla, por ejemplo: https://bnm.iib.unam.mx/")
        args.url = None
    if not shutil.which("exiftool"):
        parser.error("Falta ExifTool. En Kali: sudo apt update && sudo apt install libimage-exiftool-perl")
    if args.insecure and args.ca_bundle:
        parser.error("Usa --ca-bundle o --insecure, no ambos")
    if args.ca_bundle and not args.ca_bundle.is_file():
        parser.error(f"No existe el archivo de CA: {args.ca_bundle}")
    if args.insecure:
        print("Aviso: la comprobación TLS del rastreador está desactivada; Wappalyzer puede seguir rechazando el certificado.", file=sys.stderr)
    origin = urlsplit(start).netloc
    host = urlsplit(start).hostname.removeprefix("www.")
    try:
        project_dir = args.out / project_name(host, args.project)
    except ValueError as exc:
        parser.error(str(exc))
    context = ssl._create_unverified_context() if args.insecure else ssl.create_default_context(cafile=str(args.ca_bundle) if args.ca_bundle else None)
    opener = build_opener(SameOriginRedirects(origin), HTTPSHandler(context=context))
    robots = RobotFileParser()
    robots_url = urljoin(start, "/robots.txt")
    robots.set_url(robots_url)
    robots_info = {"url": robots_url, "status": "", "raw": "", "directives": []}
    for attempt in range(2):
        try:
            with opener.open(Request(robots_url, headers={"User-Agent": USER_AGENT}), timeout=15) as response:
                raw = response.read(500_001)
                if len(raw) > 500_000:
                    parser.error("robots.txt supera el límite de 500 KB")
                robots_info["raw"] = raw.decode("utf-8", errors="replace")
                robots_info["status"] = "Disponible"
                robots_info["directives"] = parse_robots(robots_info["raw"])
                robots.parse(robots_info["raw"].splitlines())
            break
        except HTTPError as exc:
            if exc.code in (404, 410):
                robots_info["status"] = f"No existe (HTTP {exc.code})"
                robots.parse([])
                break
            parser.error(f"No se pudo consultar robots.txt: HTTP {exc.code}")
        except (URLError, OSError, ValueError) as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                if attempt == 0 and not args.insecure and sys.stdin.isatty():
                    answer = input("El certificado TLS no es de confianza. ¿Continuar sin validarlo solo para este análisis? [s/N]: ").strip().lower()
                    if answer in ("s", "si", "sí"):
                        args.insecure = True
                        opener = build_opener(SameOriginRedirects(origin), HTTPSHandler(context=ssl._create_unverified_context()))
                        print("Aviso: se continúa sin validar TLS; verifica el certificado antes de confiar en los resultados.", file=sys.stderr)
                        continue
                parser.error("No se pudo validar el certificado HTTPS del sitio. Revisa fecha/hora y certificados de Kali; si usas una CA propia, pasa --ca-bundle /ruta/ca.pem.")
            parser.error(f"No se pudo consultar robots.txt: {exc}")
    wappalyzer_executable, install_error = ensure_wappalyzer()
    if install_error:
        print(install_error, file=sys.stderr)
    progress = Progress()
    progress.start()
    atexit.register(progress.stop)
    progress.update("Consultando DNS y TLS")
    project_dir.mkdir(parents=True, exist_ok=True)
    files_dir = project_dir / "archivos"
    files_dir.mkdir(exist_ok=True)
    queue = deque([(start, 0)])
    seen = set()
    report = {"start_url": start, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "pages": [], "files": [], "errors": [], "robots": robots_info,
              "proxy_signals": [], "wappalyzer": {"technologies": {}, "error": "No ejecutado"},
              "dns_tls": dns_tls_info(start), "http_headers": {}, "cookies": [], "emails": [],
              "exposed_links": [], "directory_listings": [], "sitemap_urls": [], "findings": [], "ip_geolocation": []}
    progress.update("Geolocalizando IP públicas del objetivo")
    report["ip_geolocation"] = geolocate_ips(report["dns_tls"]["addresses"])
    if robots.can_fetch(USER_AGENT, start):
        if install_error and not wappalyzer_executable:
            report["wappalyzer"]["error"] = install_error
        else:
            progress.update("Analizando tecnologías con Wappalyzer" + (" (hasta 120 s)" if not install_error else " por HTTP"))
            report["wappalyzer"] = run_wappalyzer(start, wappalyzer_executable, full=not install_error)
            if install_error and report["wappalyzer"].get("error"):
                report["wappalyzer"]["error"] = install_error
    progress.update("Leyendo sitemaps")
    sitemap_sources = [canonical(urljoin(start, item["value"])) for item in robots_info["directives"]
                       if item["directive"].lower() == "sitemap"]
    if not sitemap_sources:
        sitemap_sources = [urljoin(start, "/sitemap.xml")]
    for sitemap_url in sitemap_sources[:5]:
        if not sitemap_url or urlsplit(sitemap_url).netloc != origin or not robots.can_fetch(USER_AGENT, sitemap_url):
            continue
        try:
            time.sleep(args.delay)
            with opener.open(Request(sitemap_url, headers={"User-Agent": USER_AGENT}), timeout=15) as response:
                raw = response.read(500_001)
                if len(raw) > 500_000:
                    continue
                root = ET.fromstring(raw)
                for node in root.iter():
                    if node.tag.rsplit("}", 1)[-1] == "loc" and node.text:
                        target = canonical(node.text.strip())
                        if target and urlsplit(target).netloc == origin and robots.can_fetch(USER_AGENT, target):
                            report["sitemap_urls"].append(target)
                            if len(report["sitemap_urls"]) >= 100:
                                break
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, ET.ParseError):
            pass
        if len(report["sitemap_urls"]) >= 100:
            break
    queue.extend((url, 1) for url in report["sitemap_urls"])
    while queue and len(report["files"]) < args.max_files:
        url, depth = queue.popleft()
        if url in seen or urlsplit(url).netloc != origin or not robots.can_fetch(USER_AGENT, url):
            continue
        progress.update(f"Rastreando: {len(report['pages'])} páginas, {len(report['files'])} archivos")
        seen.add(url)
        if len(seen) > 1:
            time.sleep(args.delay)
        try:
            with opener.open(Request(url, headers={"User-Agent": USER_AGENT}), timeout=15) as response:
                if url == start:
                    report["http_headers"] = {key.lower(): value for key, value in response.headers.items()
                                              if key.lower() != "set-cookie"}
                    report["cookies"] = cookie_flags(response.headers)
                    report["proxy_signals"] = proxy_signals(
                        report["http_headers"], report["dns_tls"]["records"].get("CNAME", []))
                final = canonical(response.geturl())
                if not final or urlsplit(final).netloc != origin or not robots.can_fetch(USER_AGENT, final):
                    continue
                kind = response.headers.get_content_type()
                is_file = downloadable(final, kind)
                if is_file:
                    max_bytes = args.max_mb * 1024 * 1024
                    if int(response.headers.get("Content-Length", 0)) > max_bytes:
                        report["errors"].append({"url": url, "error": "archivo demasiado grande"})
                        continue
                    content = response.read(max_bytes + 1)
                    if len(content) > max_bytes:
                        report["errors"].append({"url": url, "error": "archivo demasiado grande"})
                        continue
                    suffix = Path(unquote(urlsplit(final).path)).suffix.lower() or mimetypes.guess_extension(kind) or ".bin"
                    digest = hashlib.sha256(content).hexdigest()
                    category = file_category({"url": final, "content_type": kind})
                    category_dir = files_dir / CATEGORY_DIRS[category]
                    category_dir.mkdir(parents=True, exist_ok=True)
                    path = category_dir / (digest[:16] + suffix[:12])
                    path.write_bytes(content)
                    data = metadata(path)
                    report["files"].append({"url": final, "path": str(path), "bytes": len(content),
                                            "sha256": digest, "content_type": kind, "metadata": data,
                                            "clues": clues(data), "highlights": highlights(data)})
                elif kind in ("text/html", "application/xhtml+xml"):
                    if depth > args.max_depth or len(report["pages"]) >= args.max_pages:
                        continue
                    body = response.read(2_000_001)
                    if len(body) > 2_000_000:
                        report["errors"].append({"url": url, "error": "página HTML demasiado grande"})
                        continue
                    report["pages"].append(final)
                    body_text = body.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                    report["emails"] = sorted(set(report["emails"]) | set(EMAIL_RE.findall(body_text)))[:100]
                    if re.search(r"<title>\s*Index of\s*/|<h1>\s*Index of\s*/", body_text, re.I):
                        report["directory_listings"].append(final)
                    links = Links()
                    links.feed(body_text)
                    if depth < args.max_depth:
                        for item in links.urls:
                            target = canonical(urljoin(final, item))
                            if target and urlsplit(target).netloc == origin and target not in seen:
                                if Path(unquote(urlsplit(target).path)).suffix.lower() in EXPOSURE_EXTENSIONS:
                                    report["exposed_links"].append(target)
                                if Path(unquote(urlsplit(target).path)).suffix.lower() in EXTENSIONS:
                                    queue.appendleft((target, depth + 1))
                                else:
                                    queue.append((target, depth + 1))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            report["errors"].append({"url": url, "error": str(exc)})
    report["exposed_links"] = sorted(set(report["exposed_links"]))
    report["directory_listings"] = sorted(set(report["directory_listings"]))
    report["sitemap_urls"] = sorted(set(report["sitemap_urls"]))
    report["findings"] = summarize_findings(report)
    progress.update("Generando informe HTML y exportaciones")
    site_name = re.sub(r"[^A-Za-z0-9_-]+", "_", host.split(".")[0]) or "sitio"
    data_dir = project_dir / "datos"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "inventario.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (data_dir / "correos.txt").write_text("\n".join(report["emails"]) + ("\n" if report["emails"] else ""), encoding="utf-8")
    (data_dir / "robots.txt").write_text(robots_info["raw"], encoding="utf-8")
    target = project_dir / f"{site_name}_informe.html"
    render_html(report, target)
    progress.stop()
    counts = {category: 0 for category in ("Fotos e imágenes", "Vídeos", "Audio", "Documentos", "Textos", "Comprimidos", "Otros")}
    for item in report["files"]:
        counts[file_category(item)] += 1
    print(f"\nAnálisis terminado: {len(report['pages'])} páginas y {len(report['files'])} archivos descargados.")
    for category, count in counts.items():
        print(f"  {category}: {count}")
    print(f"  IP del objetivo: {len(report['dns_tls']['addresses'])}")
    print(f"  IP con ubicación aproximada: {sum(item['location'] is not None for item in report['ip_geolocation'])}")
    print(f"  Archivos con GPS: {sum(item['highlights']['gps'] is not None for item in report['files'])}")
    print(f"  Correos encontrados: {len(report['emails'])}")
    if report["wappalyzer"].get("error"):
        print(f"  Wappalyzer: {str(report['wappalyzer']['error'])[:240]}")
    print(f"  Incidencias de rastreo: {len(report['errors'])}")
    print(f"Informe HTML: {target}")
    if sys.stdin.isatty() and input("¿Abrir el informe HTML ahora? [S/n]: ").strip().lower() in ("", "s", "si", "sí"):
        try:
            subprocess.Popen(["xdg-open", str(target.resolve())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            print(f"No se pudo abrir el navegador: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
