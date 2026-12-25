import base64
import os
import re
import json
import time
import requests
from io import BytesIO
from PIL import Image
import unicodedata

from pathlib import Path
from datetime import datetime, timezone
from difflib import SequenceMatcher
from urllib.parse import urlparse


# ==========================================================
# CONFIGURACION
# ==========================================================

ALLDEBRID_API_KEY = os.environ["ALLDEBRID_API_KEY"]
TMDB_API_KEY = os.environ["TMDB_API_KEY"]

AD = "https://api.alldebrid.com"
TMDB = "https://api.themoviedb.org/3"
IMAGE = "https://image.tmdb.org/t/p/"

VIDEO_EXTENSIONS = (
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv",
    ".mpg", ".mpeg", ".m2ts", ".mts", ".ts", ".webm",
    ".ogv", ".vob", ".3gp", ".flv"
)

HEADERS = {"Authorization": f"Bearer {ALLDEBRID_API_KEY}"}
session = requests.Session()
session.headers.update(HEADERS)

CATALOG_MODE = "series"  # all, peliculas, series o kids

def es_animacion(ficha, tipo=None):
    if not isinstance(ficha, dict):
        return None

    generos = ficha.get("genres", [])
    if not isinstance(generos, list):
        generos = []

    # Si una ficha antigua no guardo sus generos, recuperarlos de TMDB
    # usando su ID. Si no hay datos verificables, no se clasifica a ciegas.
    if not generos and tipo:
        tmdb_id = ficha.get("tmdb_id") or ficha.get("id")
        if tmdb_id:
            detalles = tmdb_get(f"/{tipo}/{tmdb_id}")
            generos = [
                x.get("name", "")
                for x in detalles.get("genres", [])
                if isinstance(x, dict)
            ]
            ficha["genres"] = generos

    if not generos:
        return None

    return any(
        normalizar(g if isinstance(g, str) else g.get("name", ""))
        in ("animacion", "animation")
        for g in generos
        if isinstance(g, (str, dict))
    )


def pertenece_catalogo(ficha, tipo):
    animacion = es_animacion(ficha, tipo)

    # Ante una ficha sin genero verificable, se excluye para evitar mezclas.
    if animacion is None:
        return False

    if CATALOG_MODE == "kids":
        return animacion

    if CATALOG_MODE == "series" and tipo == "tv":
        return not animacion

    if CATALOG_MODE == "peliculas" and tipo == "movie":
        return not animacion

    return False

ALIAS_TITULOS = {
    "84114.V1N1": "Vinicius",
}


# ==========================================================
# JSON
# ==========================================================

def leer(nombre, defecto):
    ruta = Path(nombre)

    if not ruta.exists():
        return defecto

    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception as error:
        raise Exception(
            f"No se puede leer {nombre}. "
            f"No se modificara ningun catalogo: {error}"
        )


def guardar(nombre, datos):
    ruta = Path(nombre)
    temporal = ruta.with_suffix(ruta.suffix + ".tmp")

    temporal.write_text(
        json.dumps(datos, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    temporal.replace(ruta)


# ==========================================================
# ALLDEBRID
# ==========================================================

def alldebrid(endpoint, datos=None):
    respuesta = session.post(
        AD + endpoint,
        data=datos or {},
        timeout=60
    )

    respuesta.raise_for_status()
    resultado = respuesta.json()

    if not isinstance(resultado, dict):
        raise Exception("Respuesta inesperada de AllDebrid")

    if resultado.get("status") != "success":
        error = resultado.get("error", {})
        raise Exception(f"Error AllDebrid: {error or resultado}")

    return resultado.get("data", {})


def normalizar_lista_magnets(elementos):
    if elementos is None:
        return []

    if isinstance(elementos, list):
        lista = elementos

    elif isinstance(elementos, dict):
        if "id" in elementos or "magnet_id" in elementos:
            lista = [elementos]
        else:
            lista = list(elementos.values())

    elif isinstance(elementos, (str, int)):
        lista = [elementos]

    else:
        return []

    resultado = []

    for elemento in lista:
        if isinstance(elemento, dict):
            magnet = dict(elemento)
            magnet_id = magnet.get("id") or magnet.get("magnet_id")

            if magnet_id is None:
                continue

            magnet["id"] = str(magnet_id)
            resultado.append(magnet)

        elif isinstance(elemento, (str, int)):
            magnet_id = str(elemento).strip()

            if magnet_id:
                resultado.append({
                    "id": magnet_id,
                    "filename": magnet_id
                })

    return resultado


def obtener_magnets():
    data = alldebrid(
        "/v4.1/magnet/status",
        {"status": "ready"}
    )

    return normalizar_lista_magnets(
        data.get("magnets", [])
    )


def enlace_directo_valido(url):
    """Acepta únicamente enlaces de descarga /dl/ de AllDebrid."""

    if not isinstance(url, str) or not url.strip():
        return False

    try:
        partes = urlparse(url.strip())
        host = (partes.hostname or "").lower()

        dominio_valido = (
            host.endswith(".debrid.it")
            or host.endswith(".alldeb.ovh")
        )

        return (
            partes.scheme == "https"
            and dominio_valido
            and partes.path.startswith("/dl/")
        )

    except Exception:
        return False


def desbloquear_enlace(url):
    """
    Intenta convertir un enlace /f/ en un enlace /dl/.
    Se conserva para futuras ejecuciones desde un entorno autorizado.
    """

    if not isinstance(url, str) or not url.strip():
        return ""

    url = url.strip()

    if enlace_directo_valido(url):
        return url

    try:
        print("Desbloqueando enlace en AllDebrid...")

        data = alldebrid(
            "/v4/link/unlock",
            {"link": url}
        )

        enlace = data.get("link", "")

        if enlace_directo_valido(enlace):
            print("Enlace directo /dl/ conseguido.")
            return enlace

        delayed_id = data.get("delayed")

        if not delayed_id:
            print("AllDebrid no devolvio enlace directo.")
            return ""

        print("Enlace pendiente; esperando a AllDebrid...")

        for intento in range(24):
            time.sleep(5)

            resultado = alldebrid(
                "/v4/link/delayed",
                {"id": delayed_id}
            )

            estado = resultado.get("status")

            if estado == 2:
                enlace = resultado.get("link", "")

                if enlace_directo_valido(enlace):
                    print("Enlace delayed /dl/ conseguido.")
                    return enlace

                return ""

            if estado == 3:
                print("AllDebrid no pudo generar el enlace.")
                return ""

            print(f"Enlace pendiente: {intento + 1}/24")

        print("Se agotaron los 120 segundos de espera.")
        return ""

    except Exception as error:
        print("Error desbloqueando enlace:", str(error))
        return ""


def recorrer_archivos(elementos, ruta=""):
    encontrados = []

    if not isinstance(elementos, list):
        return encontrados

    for elemento in elementos:
        if not isinstance(elemento, dict):
            continue

        nombre = str(elemento.get("n", "")).strip()
        if not nombre:
            continue

        ruta_actual = f"{ruta}/{nombre}".strip("/")
        hijos = elemento.get("e")

        # Las carpetas también aportan el título real del contenido.
        if isinstance(hijos, list):
            encontrados.extend(
                recorrer_archivos(hijos, ruta_actual)
            )
            continue

        if nombre.lower().endswith(VIDEO_EXTENSIONS):
            encontrados.append({
                "name": nombre,
                "path": ruta_actual,
                "folders": [x for x in ruta.split("/") if x],
                "size": elemento.get("s", 0),
            })

    return encontrados


def obtener_archivos(magnet_id):
    data = alldebrid(
        "/v4/magnet/files",
        {"id[]": magnet_id}
    )

    magnets = normalizar_lista_magnets(
        data.get("magnets", [])
    )

    for magnet in magnets:
        if str(magnet.get("id")) == str(magnet_id):
            return recorrer_archivos(
                magnet.get("files", [])
            )

    # No confundir una respuesta incompleta de la API con un magnet vacío.
    # El llamador marcará este magnet como no comprobado y conservará sus fichas.
    raise RuntimeError(
        f"AllDebrid no confirmó la respuesta del magnet {magnet_id}"
    )


def fecha_incorporacion(magnet):
    valor = (
        magnet.get("uploadDate")
        or magnet.get("upload_date")
        or magnet.get("date")
    )

    if valor:
        try:
            if isinstance(valor, (int, float)):
                return datetime.fromtimestamp(
                    valor,
                    timezone.utc
                ).isoformat()

            return str(valor)

        except Exception:
            pass

    return datetime.now(timezone.utc).isoformat()


# ==========================================================
# TITULOS Y CALIDAD
# ==========================================================

def clave_archivo(magnet_id, archivo):
    return str(magnet_id) + "|" + str(archivo["path"])


def normalizar(texto):
    texto = unicodedata.normalize(
        "NFD",
        str(texto).lower()
    )

    texto = "".join(
        c for c in texto
        if unicodedata.category(c) != "Mn"
    )

    return re.sub(r"[^a-z0-9]", "", texto)


def extraer_anio(*textos):
    # No tomar años que formen parte de dominios, nombres de webs o etiquetas.
    for texto in textos:
        if not texto:
            continue
        limpio = str(texto)
        limpio = re.sub(r"(?i)(?:https?://)?(?:www\.)?[a-z0-9-]+\.(?:com|net|org|es|info|to)\b", " ", limpio)
        limpio = re.sub(r"(?i)www\.[^\s]+", " ", limpio)

        # Priorizar el año entre paréntesis, típico de los nombres de películas.
        encontrados = re.findall(r"\(\s*((?:19|20)\d{2})\s*\)", limpio)
        encontrados += re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", limpio)
        for valor in encontrados:
            anio = int(valor)
            if 1900 <= anio <= 2035:
                return anio
    return None


def quitar_extension_video(texto):
    texto = str(texto or "").strip()
    extension = Path(texto).suffix.lower()
    if extension in VIDEO_EXTENSIONS:
        return texto[:-len(extension)]
    return texto


def limpiar_titulo(texto):
    # No usar Path.stem en nombres de carpetas: puede cortar títulos con puntos.
    texto = quitar_extension_video(texto)

    texto = re.sub(
        r"(?i)https?://[^\s]+|(?:www\.)?[a-z0-9-]+\.(?:com|net|org|es|info|to)\b",
        " ",
        texto
    )

    # Eliminar etiquetas entre corchetes/llaves, aunque falte el cierre.
    texto = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", texto)
    texto = re.sub(r"\[[^\]]*$|\{[^}]*$", " ", texto)

    # Conservar el título principal, pero retirar el año de la consulta.
    texto = re.sub(r"(?<!\d)(?:19|20)\d{2}(?!\d)", " ", texto)

    patrones = [
        r"(?i)\b\d{3,4}p\b",
        r"(?i)\b4k\d*\b|\b2160\b|\buhd\b",
        r"(?i)\bfhd\b|\bhd\b",
        r"(?i)\bbluray\b|\bbrrip\b|\bwebrip\b|\bweb[- ]?dl\b|\bweb\b",
        r"(?i)\bhdr10?\+?\b|\bhdr\b|\bdovi\b|\bdolby vision\b",
        r"(?i)\bremux\b|\bx264\b|\bx265\b|\bh264\b|\bh265\b|\bhevc\b|\bav1\b",
        r"(?i)\bac3\b|\beac3\b|\bdts(?:-hd)?\b|\btrue\s*hd\b",
        r"(?i)\batmos\b|\baac\b|\bflac\b",
        r"(?i)\b\d+(?:\.\d+)?\s*ch\b|\b\d\.\d\b",
        r"(?i)\b\d+bit\b",
        r"(?i)\bcastellano\b|\bespañol\b|\bingles\b|\benglish\b",
        r"(?i)\bsubs?\b|\bsubtitulos\b|\bes-en\b|\ben-es\b",
        r"(?i)\bproper\b|\brepack\b|\bextended\b|\bdirectors cut\b",
        r"(?i)\btemporada\s*\d+\b",
    ]
    for patron in patrones:
        texto = re.sub(patron, " ", texto)

    # Retirar grupos de distribución al final del nombre (p. ej. -FGT).
    # No forman parte del título y provocan falsos rechazos en TMDB.
    texto = re.sub(r"(?i)[._-](?:FGT|YIFY|YTS|RARBG|SPARKS|EVO|PSA|ION10|GECKOS|FLUX|NTB|AMIABLE|DON|ETHEL|TGX)\s*$", " ", texto)

    # Retirar identificadores habituales de uploader al final del nombre.
    texto = re.sub(r"(?i)\s+by[a-z0-9_-]+\s*$", " ", texto)
    texto = re.sub(r"[._]+", " ", texto)
    texto = re.sub(r"[-]+", " ", texto)
    texto = re.sub(r"\s+", " ", texto)
    return texto.strip(" -_.[]{}")


def titulo_alias(texto):
    compacto = normalizar(quitar_extension_video(texto))
    for clave, titulo in ALIAS_TITULOS.items():
        if normalizar(clave) in compacto:
            return titulo
    return None


def obtener_titulos_candidatos(archivo, nombre_magnet=""):
    candidatos = []
    carpetas = archivo.get("folders", [])
    if not isinstance(carpetas, list):
        carpetas = []

    ruta = str(archivo.get("path", "") or "")
    partes_ruta = [x for x in ruta.split("/") if x]
    if partes_ruta and partes_ruta[-1] == archivo.get("name"):
        partes_ruta = partes_ruta[:-1]

    # Carpeta más cercana al vídeo primero; después las carpetas superiores,
    # el nombre del archivo y el nombre del magnet.
    nombres = list(reversed(carpetas)) + list(reversed(partes_ruta))
    nombres += [archivo.get("name", ""), nombre_magnet]

    nombres_unicos = []
    vistos_nombres = set()
    for nombre in nombres:
        nombre = str(nombre or "").strip()
        clave_nombre = normalizar(nombre)
        if nombre and clave_nombre not in vistos_nombres:
            vistos_nombres.add(clave_nombre)
            nombres_unicos.append(nombre)

    for nombre in nombres_unicos:
        alias = titulo_alias(nombre)
        if alias:
            candidatos.append(alias)

    for nombre in nombres_unicos:
        base = quitar_extension_video(nombre)
        base_sin_tags = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", base)
        base_sin_tags = re.sub(r"\[[^\]]*$|\{[^}]*$", " ", base_sin_tags)

        # Los nombres alternativos entre paréntesis también pueden ser útiles.
        originales = re.findall(r"\(([^()]*)\)", base_sin_tags)
        for original in originales:
            if re.fullmatch(r"\s*(?:19|20)\d{2}\s*", original):
                continue
            limpio = limpiar_titulo(original)
            if limpio and len(normalizar(limpio)) >= 3:
                candidatos.append(limpio)

        principal = re.sub(r"\([^()]*\)", " ", base_sin_tags)
        limpio = limpiar_titulo(principal)
        if limpio and len(normalizar(limpio)) >= 3:
            candidatos.append(limpio)

    resultado = []
    vistos = set()
    for titulo in candidatos:
        clave = normalizar(titulo)
        if len(clave) < 3 or clave.isdigit() or clave in vistos:
            continue
        vistos.add(clave)
        resultado.append(titulo)
    return resultado

def calidad(texto):
    texto = str(texto).lower()

    if re.search(r"4k|2160p|uhd", texto):
        return "4K"

    if re.search(r"fhd|1080p|full hd", texto):
        return "FHD"

    if re.search(r"720p|\bhd\b", texto):
        return "HD"

    return ""


# ==========================================================
# TMDB
# ==========================================================

def tmdb_get(endpoint, params=None):
    parametros = {
        "api_key": TMDB_API_KEY,
        "language": "es-ES"
    }

    if params:
        parametros.update(params)

    respuesta = requests.get(
        TMDB + endpoint,
        params=parametros,
        timeout=30
    )

    respuesta.raise_for_status()

    return respuesta.json()


def similitud_titulo(busqueda, nombre):
    a = normalizar(busqueda)
    b = normalizar(nombre)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    ratio = SequenceMatcher(None, a, b).ratio()

    palabras_a = set(
        re.findall(r"[a-z0-9]+", str(busqueda).lower())
    )

    palabras_b = set(
        re.findall(r"[a-z0-9]+", str(nombre).lower())
    )

    if palabras_a and palabras_b:
        interseccion = len(palabras_a & palabras_b)
        union = len(palabras_a | palabras_b)

        jaccard = interseccion / union if union else 0

        ratio = max(ratio, jaccard)

    return ratio


def fecha_resultado(item, tipo):
    return (
        item.get("release_date", "")
        if tipo == "movie"
        else item.get("first_air_date", "")
    )


# Cache para no repetir consultas de títulos alternativos durante una ejecución.
TMDB_TITULOS_CACHE = {}


def titulos_alternativos_tmdb(item, tipo):
    """Devuelve títulos oficiales/localizados de una ficha de TMDB."""
    tmdb_id = item.get("id")
    if not tmdb_id:
        return []

    clave = (tipo, str(tmdb_id))
    if clave in TMDB_TITULOS_CACHE:
        return TMDB_TITULOS_CACHE[clave]

    nombres = []
    endpoint = (
        f"/movie/{tmdb_id}/alternative_titles"
        if tipo == "movie"
        else f"/tv/{tmdb_id}/alternative_titles"
    )
    campo = "titles" if tipo == "movie" else "results"

    try:
        datos = tmdb_get(endpoint)
        for entrada in datos.get(campo, []):
            if isinstance(entrada, dict):
                titulo = entrada.get("title") or entrada.get("name")
                if titulo:
                    nombres.append(titulo)
    except Exception as error:
        print("No se pudieron consultar títulos alternativos TMDB:", error)

    # Las traducciones incluyen el título localizado en cada idioma.
    try:
        traducciones = tmdb_get(f"/{tipo}/{tmdb_id}/translations")
        for entrada in traducciones.get("translations", []):
            datos_idioma = entrada.get("data", {})
            if not isinstance(datos_idioma, dict):
                continue
            titulo = datos_idioma.get("title") or datos_idioma.get("name")
            if titulo:
                nombres.append(titulo)
    except Exception as error:
        print("No se pudieron consultar traducciones TMDB:", error)

    resultado = list(dict.fromkeys(
        str(nombre).strip() for nombre in nombres if str(nombre).strip()
    ))
    TMDB_TITULOS_CACHE[clave] = resultado
    return resultado


def puntuar_resultado(titulo_busqueda, item, tipo, anio=None):
    if tipo == "movie":
        nombres = [
            item.get("title", ""),
            item.get("original_title", "")
        ]
    else:
        nombres = [
            item.get("name", ""),
            item.get("original_name", "")
        ]

    # Comparar también los títulos alternativos y todas las traducciones
    # que TMDB tenga registradas, no solo el idioma de la búsqueda.
    nombres.extend(titulos_alternativos_tmdb(item, tipo))

    puntuacion = max(
        [
            similitud_titulo(titulo_busqueda, n)
            for n in nombres if n
        ] or [0.0]
    )

    fecha = fecha_resultado(item, tipo)
    anio_resultado = None

    if fecha and len(fecha) >= 4 and fecha[:4].isdigit():
        anio_resultado = int(fecha[:4])

    # El año confirma una coincidencia de título; nunca identifica una obra
    # por sí solo. Una diferencia grande descarta el resultado.
    if anio and anio_resultado:
        diferencia = abs(anio - anio_resultado)
        if diferencia > 1:
            return 0.0
        if diferencia == 0:
            puntuacion += 0.08
        else:
            puntuacion -= 0.08
    elif anio and not anio_resultado:
        puntuacion -= 0.05

    return min(puntuacion, 1.0)


def buscar_tmdb(titulo, tipo, anio=None):
    endpoint = (
        "/search/movie"
        if tipo == "movie"
        else "/search/tv"
    )

    consultas = []
    if anio:
        consultas.append(
            {"year": anio}
            if tipo == "movie"
            else {"first_air_date_year": anio}
        )
    consultas.append({})

    todos = {}
    for extras in consultas:
        parametros = {
            "query": titulo,
            "include_adult": "false",
            **extras
        }
        try:
            resultados = tmdb_get(endpoint, parametros).get("results", [])
        except Exception as error:
            print("Error consultando TMDB:", error)
            continue

        for item in resultados:
            if isinstance(item, dict) and item.get("id"):
                todos[item["id"]] = item

    mejor = None
    mejor_puntuacion = 0.0
    for item in todos.values():
        puntuacion = puntuar_resultado(titulo, item, tipo, anio)
        if puntuacion > mejor_puntuacion:
            mejor = item
            mejor_puntuacion = puntuacion

    if mejor is None or mejor_puntuacion < 0.72:
        print(
            "TMDB: coincidencia rechazada para",
            repr(titulo),
            "| puntuacion:",
            round(mejor_puntuacion, 3)
        )
        return None

    print(
        "TMDB: coincidencia aceptada:",
        mejor.get("title") or mejor.get("name", ""),
        "| puntuacion:",
        round(mejor_puntuacion, 3)
    )
    return mejor


def buscar_tmdb_candidatos(candidatos, tipo, anio=None):
    mejor = None
    mejor_puntuacion = 0.0

    for titulo in candidatos:
        if not titulo:
            continue

        print(
            "Buscando en TMDB:",
            titulo,
            "| ano:",
            anio or "no indicado"
        )

        resultado = buscar_tmdb(titulo, tipo, anio)
        if not resultado:
            continue

        puntuacion = puntuar_resultado(titulo, resultado, tipo, anio)
        if puntuacion > mejor_puntuacion:
            mejor = resultado
            mejor_puntuacion = puntuacion

    return mejor
def imagen(ruta, tamano="w780"):
    return IMAGE + tamano + ruta if ruta else ""


def edad_pelicula(tmdb_id):
    try:
        datos = tmdb_get(
            f"/movie/{tmdb_id}/release_dates"
        )

        for pais in datos.get("results", []):
            if pais.get("iso_3166_1") == "ES":
                for fecha in pais.get("release_dates", []):
                    valor = fecha.get("certification")

                    if valor:
                        return valor + "+"

    except Exception:
        pass

    return ""


def edad_serie(tmdb_id):
    try:
        datos = tmdb_get(
            f"/tv/{tmdb_id}/content_ratings"
        )

        for pais in datos.get("results", []):
            if pais.get("iso_3166_1") == "ES":
                valor = pais.get("rating", "")

                if valor:
                    return valor + "+"

    except Exception:
        pass

    return ""


from io import BytesIO
from PIL import Image


def clasificar_logo_tmdb(logo):
    """Clasifica un logo; si no se puede comprobar, se descarta por seguridad."""
    try:
        url = IMAGE + "w185" + logo["file_path"]
        respuesta = requests.get(url, timeout=12)
        respuesta.raise_for_status()
        imagen_logo = Image.open(BytesIO(respuesta.content)).convert("RGBA")
        imagen_logo.thumbnail((64, 64))
        visibles = [p for p in imagen_logo.getdata() if p[3] > 32]
        if not visibles:
            return False, 0
        coloreados = sum(
            1 for r, g, b, a in visibles
            if max(r, g, b) - min(r, g, b) > 22
        )
        luminosidad = sum(
            0.2126*r + 0.7152*g + 0.0722*b
            for r, g, b, a in visibles
        ) / len(visibles)
        tiene_color = (coloreados / len(visibles)) >= 0.02
        return tiene_color, luminosidad
    except Exception:
        # Nunca tratar un logo no analizado como si fuera de color.
        return False, 0


def crear_logo_blanco_tmdb(logo, base_imagen):
    """Convierte a blanco un logo oscuro conservando íntegra su transparencia."""
    url = base_imagen + "w780" + logo["file_path"]
    try:
        respuesta = requests.get(url, timeout=15)
        respuesta.raise_for_status()
        original = Image.open(BytesIO(respuesta.content)).convert("RGBA")
        blanco = Image.new("RGBA", original.size, (255, 255, 255, 0))
        blanco.putalpha(original.getchannel("A"))
        salida = BytesIO()
        blanco.save(salida, format="PNG")
        return "data:image/png;base64," + base64.b64encode(salida.getvalue()).decode("ascii")
    except Exception as error:
        print(f"No se pudo convertir el logo oscuro a blanco: {error}")
        # Nunca devolver el archivo negro/gris: reintentar para evitar guardar un logo incorrecto.
        raise RuntimeError("No se pudo generar la versión blanca del logo de TMDB") from error


def elegir_logo_tmdb(logos, idioma_original=None):
    """Elige primero español; después el idioma original. Dentro de cada idioma prioriza color."""
    original = str(idioma_original or "").strip().lower()
    candidatos = []
    for logo in logos:
        if not logo.get("file_path"):
            continue
        codigo = str(logo.get("iso_639_1") or "").replace("_", "-").lower()
        # TMDB etiqueta los logos por idioma ISO 639-1 (por ejemplo, "es"),
        # no por región. Por eso "es" representa la prioridad de español de España;
        # "es-MX" queda como alternativa secundaria si aparece en los metadatos.
        if codigo in ("es", "es-es"):
            prioridad_idioma = 0
        elif codigo == "es-mx":
            prioridad_idioma = 1
        elif original and codigo == original:
            prioridad_idioma = 2
        elif codigo == "en":
            prioridad_idioma = 3
        elif not codigo:
            prioridad_idioma = 4
        else:
            prioridad_idioma = 5
        tiene_color, luminosidad = clasificar_logo_tmdb(logo)
        clave = (
            prioridad_idioma,
            0 if tiene_color else 1,
            -(logo.get("vote_average") or 0),
            -(logo.get("width") or 0),
        )
        candidatos.append((clave, dict(logo), tiene_color, luminosidad))

    if not candidatos:
        return None

    candidatos.sort(key=lambda item: item[0])
    _, elegido, tiene_color, luminosidad = candidatos[0]
    if not tiene_color and luminosidad < 128:
        elegido["_logo_url"] = crear_logo_blanco_tmdb(elegido, IMAGE)
    else:
        elegido["_logo_url"] = IMAGE + "w780" + elegido["file_path"]
    return elegido

def buscar_logo(tipo, tmdb_id):
    try:
        detalles = tmdb_get(f"/{tipo}/{tmdb_id}")
        idioma_original = detalles.get("original_language")
        idiomas = ["es"]
        if idioma_original and idioma_original not in idiomas:
            idiomas.append(idioma_original)
        if "en" not in idiomas:
            idiomas.append("en")
        idiomas.append("null")
        datos = tmdb_get(
            f"/{tipo}/{tmdb_id}/images",
            {"include_image_language": ",".join(idiomas)}
        )
        elegido = elegir_logo_tmdb(datos.get("logos", []), idioma_original)
        return (elegido.get("_logo_url") or imagen(elegido.get("file_path"), "w780")) if elegido else ""
    except Exception as error:
        print(f"No se pudo consultar el logo TMDB {tipo}/{tmdb_id}: {error}")
        return ""


# ==========================================================
# PELICULAS
# ==========================================================

def construir_datos_tmdb_pelicula(resultado, titulo_fallback):
    tmdb_id = resultado["id"]

    detalles = tmdb_get(
        f"/movie/{tmdb_id}"
    )

    return {
        "title": detalles.get("title") or titulo_fallback,
        "tmdb_id": tmdb_id,
        "poster": imagen(detalles.get("poster_path"), "w780"),
        "backdrop": imagen(detalles.get("backdrop_path"), "original"),
        "logo": buscar_logo("movie", tmdb_id),
        "overview": detalles.get("overview", ""),
        "release_date": detalles.get("release_date", ""),
        "runtime": detalles.get("runtime", 0),
        "genres": [
            x["name"]
            for x in detalles.get("genres", [])
        ],
        "age_rating": edad_pelicula(tmdb_id),
        "match_status": "encontrada"
    }


def datos_pelicula(archivo, magnet_id, nombre_magnet="", added_at=""):
    candidatos = obtener_titulos_candidatos(
        archivo,
        nombre_magnet
    )

    anio = extraer_anio(
        nombre_magnet,
        archivo.get("path"),
        archivo.get("name")
    )

    if not candidatos:
        print(
            "No se pudo extraer el titulo:",
            archivo.get("name")
        )
        return None

    print(
        "Titulos candidatos:",
        candidatos,
        "| ano:",
        anio or "no indicado"
    )

    resultado = buscar_tmdb_candidatos(
        candidatos,
        "movie",
        anio
    )

    if not resultado:
        print(
            "Pelicula sin coincidencia fiable:",
            candidatos
        )
        return None

    ficha = construir_datos_tmdb_pelicula(
        resultado,
        candidatos[0]
    )

    url_origen = archivo.get("url", "")

    ficha.update({
        "magnet_id": str(magnet_id),
        "file_path": archivo["path"],
        "stream_url": (
            url_origen
            if enlace_directo_valido(url_origen)
            else ""
        ),
        "pending_url": (
            ""
            if enlace_directo_valido(url_origen)
            else url_origen
        ),
        "quality": calidad(
            archivo.get("name", "") + " " + nombre_magnet
        ),
        "added_at": added_at,
        "source_name": nombre_magnet
    })

    return ficha


# ==========================================================
# SERIES Y EPISODIOS
# ==========================================================

def detectar_episodio(nombre, ruta=""):
    # Buscar temporada/episodio en el MKV y en cada carpeta de la ruta.
    partes = [str(nombre or "")]
    if ruta:
        partes.extend(x for x in str(ruta).split("/") if x)

    for parte in partes:
        nombre_original = Path(parte).stem
        patron = re.search(
            r"(?i)(.*?)(?:S(\d{1,2})E(\d{1,3})|(\d{1,2})x(\d{1,3}))",
            nombre_original
        )
        if patron:
            serie = limpiar_titulo(patron.group(1))
            temporada = int(patron.group(2) or patron.group(4))
            episodio = int(patron.group(3) or patron.group(5))
            if serie:
                return {"serie": serie, "temporada": temporada, "episodio": episodio}

        patron = re.search(
            r"(?i)^(.*?)\s*\[?\s*(?:cap(?:itulo)?|episodio|ep)\.?\s*(\d{3,4})\s*\]?",
            nombre_original
        )
        if patron:
            serie = limpiar_titulo(patron.group(1))
            numero = patron.group(2)
            if serie:
                temporada = int(numero[:-2])
                episodio = int(numero[-2:])
                if temporada > 0 and episodio > 0:
                    return {"serie": serie, "temporada": temporada, "episodio": episodio}
    return None

def datos_serie(titulo, anio=None):
    resultado = buscar_tmdb_candidatos(
        [titulo],
        "tv",
        anio
    )

    if not resultado:
        print("Serie sin coincidencia fiable:", titulo)
        return None

    tmdb_id = resultado["id"]

    detalles = tmdb_get(
        f"/tv/{tmdb_id}"
    )

    return {
        "id": tmdb_id,
        "tmdb_id": tmdb_id,
        "title": detalles.get("name", titulo),
        "poster": imagen(detalles.get("poster_path"), "w780"),
        "backdrop": imagen(detalles.get("backdrop_path"), "original"),
        "logo": buscar_logo("tv", tmdb_id),
        "overview": detalles.get("overview", ""),
        "first_air_date": detalles.get("first_air_date", ""),
        "genres": [
            x["name"]
            for x in detalles.get("genres", [])
        ],
        "age_rating": edad_serie(tmdb_id),
        "number_of_seasons": detalles.get("number_of_seasons", 0),
        "quality": ""
    }


def obtener_datos_episodio(tmdb_id, temporada, episodio):
    try:
        datos = tmdb_get(
            f"/tv/{tmdb_id}/season/{temporada}/episode/{episodio}"
        )

        return {
            "titulo": datos.get(
                "name",
                f"Episodio {episodio}"
            ),
            "sinopsis": datos.get("overview", ""),
            "imagen": imagen(
                datos.get("still_path"),
                "w500"
            ),
            "duracion": datos.get("runtime") or 0
        }

    except Exception:
        return {
            "titulo": f"Episodio {episodio}",
            "sinopsis": "",
            "imagen": "",
            "duracion": 0
        }


# ==========================================================
# REPARAR FICHAS ANTIGUAS
# ==========================================================

def reparar_peliculas_existentes(peliculas):
    reparadas = 0
    sin_coincidencia = 0

    for pelicula in peliculas:
        if not isinstance(pelicula, dict):
            continue

        fuente = (
            pelicula.get("source_name")
            or pelicula.get("file_path", "")
        )

        ruta = pelicula.get("file_path", "")

        nombre_archivo = (
            Path(ruta).name
            if ruta
            else fuente
        )

        archivo = {
            "name": nombre_archivo,
            "path": ruta,
            "url": pelicula.get("stream_url", "")
        }

        candidatos = obtener_titulos_candidatos(
            archivo,
            fuente
        )

        anio = extraer_anio(fuente, ruta)

        titulo_actual = str(
            pelicula.get("title", "")
        ).strip()

        ficha_generica = (
            not titulo_actual
            or titulo_actual.isdigit()
            or normalizar(titulo_actual) in (
                "2026",
                "2025",
                "2024"
            )
        )

        if not ficha_generica or not candidatos:
            continue

        print(
            "Revisando ficha antigua:",
            fuente,
            "| candidatos:",
            candidatos
        )

        resultado = buscar_tmdb_candidatos(
            candidatos,
            "movie",
            anio
        )

        if resultado:
            nueva_ficha = construir_datos_tmdb_pelicula(
                resultado,
                candidatos[0]
            )

            for campo in (
                "magnet_id",
                "file_path",
                "stream_url",
                "pending_url",
                "quality",
                "added_at",
                "source_name"
            ):
                if campo in pelicula:
                    nueva_ficha[campo] = pelicula[campo]

            # Copiar cualquier campo marcado expresamente como manual,
            # además de su valor visible (manual_title -> title, etc.).
            for campo, valor in pelicula.items():
                if not valor:
                    continue

                if campo.startswith("manual_"):
                    destino = campo[len("manual_"):]
                    nueva_ficha[campo] = valor
                    if destino in pelicula:
                        nueva_ficha[destino] = pelicula[destino]

                elif campo.endswith("_manual"):
                    destino = campo[:-7]
                    nueva_ficha[campo] = valor
                    if destino in pelicula:
                        nueva_ficha[destino] = pelicula[destino]

            pelicula.clear()
            pelicula.update(nueva_ficha)

            reparadas += 1

            print(
                "Ficha antigua corregida:",
                pelicula.get("title")
            )

        else:
            pelicula["title"] = candidatos[0]
            pelicula["tmdb_id"] = None
            pelicula["poster"] = ""
            pelicula["backdrop"] = ""
            pelicula["logo"] = ""
            pelicula["overview"] = ""
            pelicula["release_date"] = ""
            pelicula["runtime"] = 0
            pelicula["genres"] = []
            pelicula["age_rating"] = ""
            pelicula["match_status"] = "pendiente_tmdb"

            sin_coincidencia += 1

            print(
                "Ficha sin coincidencia fiable:",
                candidatos[0]
            )

    print("Fichas antiguas reparadas:", reparadas)
    print("Fichas pendientes de TMDB:", sin_coincidencia)


# ==========================================================
# ACTUALIZAR ENLACES EXISTENTES
# ==========================================================

def actualizar_enlace_pelicula(
    pelicula,
    archivo,
    magnet_id,
    nombre_magnet
):
    nueva_url = archivo.get("url", "")

    if not enlace_directo_valido(nueva_url):
        return False

    url_anterior = pelicula.get("stream_url", "")

    if url_anterior == nueva_url:
        return False

    pelicula["stream_url"] = nueva_url
    pelicula["pending_url"] = ""
    pelicula["magnet_id"] = str(magnet_id)
    pelicula["file_path"] = archivo["path"]

    if nombre_magnet:
        pelicula["source_name"] = nombre_magnet

    print(
        "ENLACE DE PELICULA ACTUALIZADO:",
        pelicula.get("title", archivo.get("name"))
    )

    return True


def actualizar_enlace_episodio(
    episodio,
    archivo,
    magnet_id
):
    nueva_url = archivo.get("url", "")

    if not enlace_directo_valido(nueva_url):
        return False

    url_anterior = episodio.get("url", "")

    if url_anterior == nueva_url:
        return False

    episodio["url"] = nueva_url
    episodio["pending_url"] = ""
    episodio["magnet_id"] = str(magnet_id)
    episodio["file_path"] = archivo["path"]

    print(
        "ENLACE DE EPISODIO ACTUALIZADO:",
        archivo.get("name")
    )

    return True


# ==========================================================
# ACTUALIZACION PRINCIPAL
# ==========================================================


def eliminar_enlaces_temporales(datos):
    """Evita publicar enlaces de desbloqueo de corta duración en los JSON."""
    if isinstance(datos, dict):
        for campo in ("url", "link", "links", "stream_url", "direct_url", "play_url", "pending_url", "download_url", "direct_link", "stream_link", "playback_url", "unlocked_url", "alldebrid_url"):
            datos.pop(campo, None)
        for valor in datos.values():
            eliminar_enlaces_temporales(valor)
    elif isinstance(datos, list):
        for elemento in datos:
            eliminar_enlaces_temporales(elemento)


def main():
    print("--------------------------------")
    print("ACTUALIZANDO SHARKTV ALLDEBRID")
    print("--------------------------------")

    peliculas = leer("peliculas.json", [])
    series = leer("series.json", [])
    episodios = leer("episodios.json", {})

    if not isinstance(peliculas, list):
        raise Exception("peliculas.json no tiene formato valido")

    if not isinstance(series, list):
        raise Exception("series.json no tiene formato valido")

    if not isinstance(episodios, dict):
        raise Exception("episodios.json no tiene formato valido")

    # Limpiar tambien los catalogos antiguos, no solo las novedades.
    if CATALOG_MODE == "series":
        peliculas = []
        series = [
            x for x in series
            if isinstance(x, dict) and pertenece_catalogo(x, "tv")
        ]
    elif CATALOG_MODE == "peliculas":
        peliculas = [
            x for x in peliculas
            if isinstance(x, dict) and pertenece_catalogo(x, "movie")
        ]
        series = []
    else:  # kids: peliculas y series, ambas exclusivamente de animacion
        peliculas = [
            x for x in peliculas
            if isinstance(x, dict) and pertenece_catalogo(x, "movie")
        ]
        series = [
            x for x in series
            if isinstance(x, dict) and pertenece_catalogo(x, "tv")
        ]

    ids_series_validas = {
        str(x.get("id") or x.get("tmdb_id"))
        for x in series
        if x.get("id") is not None or x.get("tmdb_id") is not None
    }
    episodios = {
        str(tmdb_id): lista
        for tmdb_id, lista in episodios.items()
        if str(tmdb_id) in ids_series_validas and isinstance(lista, list)
    }

    # Completar la duración TMDB de episodios que ya estaban guardados.
    if TMDB_API_KEY and CATALOG_MODE == "series":
        for tmdb_id, lista in episodios.items():
            for episodio in lista:
                if episodio.get("duracion") or episodio.get("runtime"):
                    continue
                temporada = episodio.get("temporada")
                numero = episodio.get("numero")
                if not temporada or not numero:
                    continue
                datos_tmdb = obtener_datos_episodio(tmdb_id, temporada, numero)
                duracion = datos_tmdb.get("duracion", 0)
                if duracion:
                    episodio["duracion"] = duracion
                    print(f"Duración TMDB añadida: {tmdb_id} T{temporada}E{numero} ({duracion} min)")

    reparar_peliculas_existentes(peliculas)

    peliculas_por_clave = {}

    for pelicula in peliculas:
        if not isinstance(pelicula, dict):
            continue

        if (
            "magnet_id" in pelicula
            and "file_path" in pelicula
        ):
            clave = (
                str(pelicula["magnet_id"])
                + "|"
                + str(pelicula["file_path"])
            )

            peliculas_por_clave[clave] = pelicula

    series_por_id = {}

    for serie in series:
        if (
            isinstance(serie, dict)
            and serie.get("id") is not None
        ):
            series_por_id[str(serie["id"])] = serie

    episodios_por_clave = {}

    for tmdb_id, lista in episodios.items():
        if not isinstance(lista, list):
            continue

        for episodio in lista:
            if not isinstance(episodio, dict):
                continue

            if (
                "magnet_id" in episodio
                and "file_path" in episodio
            ):
                clave = (
                    str(episodio["magnet_id"])
                    + "|"
                    + str(episodio["file_path"])
                )

                episodios_por_clave[clave] = episodio

    series_cache = {}

    nuevas_peliculas_lista = []
    nuevas_series_lista = []

    print("Peliculas existentes:", len(peliculas))
    print("Series existentes:", len(series))
    print("Consultando magnets de AllDebrid...")

    magnets = obtener_magnets()

    # Cero magnets listos no demuestra que todo el catálogo haya desaparecido:
    # puede ser una respuesta vacía/transitoria o magnets aún procesándose.
    # Se evita borrar todos los JSON por una única consulta sin resultados.
    if not magnets and (peliculas or series or episodios):
        raise SystemExit(
            "AllDebrid no ha devuelto magnets listos. "
            "Se conservan los catálogos existentes por seguridad."
        )

    print("Magnets terminados:", len(magnets))

    if not magnets:
        print(
            "AllDebrid no tiene magnets listos. "
            "Se retirará del catálogo el contenido que ya no esté disponible."
        )

    nuevas_peliculas = 0
    nuevas_series = 0
    nuevos_episodios = 0

    enlaces_peliculas_actualizados = 0
    enlaces_episodios_actualizados = 0

    archivos_examinados = 0
    contador_video = 0
    enlaces_pendientes = 0

    # Claves de archivos confirmados como disponibles en AllDebrid.
    # Si falla la consulta de un magnet concreto, se conservan sus entradas
    # anteriores para no borrar contenido por un error temporal de API.
    archivos_disponibles = set()
    magnets_con_error = set()

    for magnet in magnets:
        if not isinstance(magnet, dict):
            continue

        magnet_id = magnet.get("id")

        if not magnet_id:
            continue

        nombre_magnet = magnet.get(
            "filename",
            magnet_id
        )

        added_at = fecha_incorporacion(magnet)

        print("--------------------------------")
        print("Examinando magnet:", nombre_magnet)

        try:
            archivos = obtener_archivos(magnet_id)

        except Exception as error:
            magnets_con_error.add(str(magnet_id))
            print(
                "Error leyendo magnet:",
                magnet_id,
                error
            )
            continue

        # La consulta del magnet terminó correctamente: registrar sus vídeos.
        for archivo_disponible in archivos:
            if (
                isinstance(archivo_disponible, dict)
                and archivo_disponible.get("path")
            ):
                archivos_disponibles.add(
                    clave_archivo(magnet_id, archivo_disponible)
                )

        print(
            "Archivos de vídeo encontrados en este magnet:",
            len(archivos)
        )

        contador_video += len(archivos)

        for archivo in archivos:
            if not isinstance(archivo, dict):
                continue

            archivos_examinados += 1

            nombre = archivo.get("name", "")

            if not nombre:
                continue

            if re.search(
                r"(?i)sample|trailer|extras",
                nombre
            ):
                print("Archivo auxiliar ignorado:", nombre)
                continue

            # --------------------------------------------------
            # IMPORTANTE:
            # No se intenta desbloquear desde GitHub Actions.
            # Se conserva el enlace original como pendiente.
            # --------------------------------------------------

            url_origen = archivo.get("url", "")

            if enlace_directo_valido(url_origen):
                url_directa = url_origen
            else:
                url_directa = ""
                enlaces_pendientes += 1

            archivo["url"] = url_directa

            clave = clave_archivo(
                magnet_id,
                archivo
            )

            # ==================================================
            # SERIES Y EPISODIOS
            # ==================================================

            episodio_detectado = detectar_episodio(nombre, archivo.get("path", ""))

            if episodio_detectado:
                if CATALOG_MODE == "peliculas":
                    continue
                titulo_serie = episodio_detectado["serie"]
                clave_serie = normalizar(titulo_serie)

                if clave_serie not in series_cache:
                    anio_serie = extraer_anio(
                        nombre_magnet,
                        nombre
                    )

                    info = datos_serie(
                        titulo_serie,
                        anio_serie
                    )

                    if not info:
                        continue

                    # Clasificar antes de añadir la serie al JSON.
                    if not pertenece_catalogo(info, "tv"):
                        continue

                    tmdb_id = str(info["id"])

                    if tmdb_id in series_por_id:
                        serie_existente = series_por_id[tmdb_id]

                        if not serie_existente.get("added_at"):
                            serie_existente["added_at"] = added_at
                        # Respetar la clasificación manual si está marcada.
                        if not serie_existente.get("manual_genres") and not serie_existente.get("genres_manual"):
                            serie_existente["genres"] = info.get("genres", [])

                        series_cache[clave_serie] = serie_existente

                    else:
                        info["added_at"] = added_at

                        nuevas_series_lista.append(info)

                        series_por_id[tmdb_id] = info

                        series_cache[clave_serie] = info

                        nuevas_series += 1

                    episodios.setdefault(tmdb_id, [])

                info_serie = series_cache[clave_serie]

                if not pertenece_catalogo(info_serie, "tv"):
                    continue

                tmdb_id = str(info_serie["id"])

                if clave in episodios_por_clave:
                    episodio_existente = episodios_por_clave[clave]

                    if url_directa:
                        if actualizar_enlace_episodio(
                            episodio_existente,
                            archivo,
                            magnet_id
                        ):
                            enlaces_episodios_actualizados += 1

                    elif not episodio_existente.get("pending_url"):
                        url_anterior = episodio_existente.get("url", "")

                        if (
                            url_anterior
                            and not enlace_directo_valido(url_anterior)
                        ):
                            episodio_existente["pending_url"] = url_anterior
                            episodio_existente["url"] = ""

                        elif url_origen:
                            episodio_existente["pending_url"] = url_origen

                    print("Episodio ya existente:", nombre)

                    continue

                datos_tmdb = obtener_datos_episodio(
                    tmdb_id,
                    episodio_detectado["temporada"],
                    episodio_detectado["episodio"]
                )

                nuevo = {
                    "numero": episodio_detectado["episodio"],
                    "temporada": episodio_detectado["temporada"],
                    "titulo": datos_tmdb["titulo"],
                    "sinopsis": datos_tmdb["sinopsis"],
                    "imagen": datos_tmdb["imagen"],
                    "duracion": datos_tmdb.get("duracion", 0),
                    "magnet_id": str(magnet_id),
                    "file_path": archivo["path"],
                    "url": url_directa,
                    "pending_url": (
                        ""
                        if url_directa
                        else url_origen
                    ),
                    "quality": calidad(
                        nombre + " " + nombre_magnet
                    ),
                    "added_at": added_at
                }

                episodios[tmdb_id].append(nuevo)

                episodios_por_clave[clave] = nuevo

                nuevos_episodios += 1

                print(
                    "Nuevo episodio:",
                    titulo_serie,
                    "T",
                    episodio_detectado["temporada"],
                    "E",
                    episodio_detectado["episodio"],
                    "| Enlace:",
                    "directo" if url_directa else "pendiente"
                )

            # ==================================================
            # PELICULAS Y DOCUMENTALES
            # ==================================================

            else:
                if CATALOG_MODE == "series":
                    continue
                if clave in peliculas_por_clave:
                    pelicula_existente = peliculas_por_clave[clave]

                    if url_directa:
                        if actualizar_enlace_pelicula(
                            pelicula_existente,
                            archivo,
                            magnet_id,
                            nombre_magnet
                        ):
                            enlaces_peliculas_actualizados += 1

                    elif not pelicula_existente.get("pending_url"):
                        url_anterior = pelicula_existente.get(
                            "stream_url",
                            ""
                        )

                        if (
                            url_anterior
                            and not enlace_directo_valido(url_anterior)
                        ):
                            if "/f/" in url_anterior:
                                pelicula_existente["pending_url"] = url_anterior
                                pelicula_existente["stream_url"] = ""

                        elif url_origen:
                            pelicula_existente["pending_url"] = url_origen

                    print("Pelicula ya existente:", nombre)

                    continue

                try:
                    pelicula = datos_pelicula(
                        archivo,
                        magnet_id,
                        nombre_magnet,
                        added_at
                    )

                except Exception as error:
                    print(
                        "Error obteniendo datos de pelicula:",
                        nombre,
                        error
                    )
                    continue

                if pelicula:
                    if not pertenece_catalogo(pelicula, "movie"):
                        continue
                    nuevas_peliculas_lista.append(pelicula)

                    peliculas_por_clave[clave] = pelicula

                    nuevas_peliculas += 1

                    print(
                        "Nueva pelicula:",
                        pelicula["title"],
                        "| Enlace:",
                        "directo" if url_directa else "pendiente"
                    )

    # ======================================================
    # NOVEDADES AL PRINCIPIO
    # ======================================================

    peliculas = nuevas_peliculas_lista + peliculas
    series = nuevas_series_lista + series

    # ======================================================
    # LIMPIAR CONTENIDO QUE YA NO ESTÁ DISPONIBLE EN ALLDEBRID
    # ======================================================

    def sigue_disponible(registro):
        if not isinstance(registro, dict):
            return False

        magnet_id = registro.get("magnet_id")
        file_path = registro.get("file_path")

        # Mantener registros antiguos sin identificadores verificables.
        if magnet_id is None or not file_path:
            return True

        clave = f"{magnet_id}|{file_path}"

        return (
            clave in archivos_disponibles
            or str(magnet_id) in magnets_con_error
        )

    peliculas_antes_limpieza = len(peliculas)
    series_antes_limpieza = len(series)
    episodios_antes_limpieza = sum(
        len(lista)
        for lista in episodios.values()
        if isinstance(lista, list)
    )

    peliculas = [
        pelicula
        for pelicula in peliculas
        if sigue_disponible(pelicula)
    ]

    episodios_limpios = {}

    for tmdb_id, lista in episodios.items():
        if not isinstance(lista, list):
            continue

        disponibles = [
            episodio
            for episodio in lista
            if sigue_disponible(episodio)
        ]

        if disponibles:
            episodios_limpios[str(tmdb_id)] = disponibles

    episodios = episodios_limpios

    # Una serie solo permanece si conserva al menos un episodio disponible.
    ids_series_con_episodios = set(episodios.keys())

    series = [
        serie
        for serie in series
        if isinstance(serie, dict)
        and str(serie.get("id") or serie.get("tmdb_id") or "")
        in ids_series_con_episodios
    ]

    episodios_despues_limpieza = sum(
        len(lista)
        for lista in episodios.values()
    )

    print(
        "Limpieza AllDebrid: películas retiradas:",
        peliculas_antes_limpieza - len(peliculas)
    )
    print(
        "Limpieza AllDebrid: series retiradas:",
        series_antes_limpieza - len(series)
    )
    print(
        "Limpieza AllDebrid: episodios retirados:",
        episodios_antes_limpieza - episodios_despues_limpieza
    )
    print(
        "Magnets no comprobados por error (se conserva su contenido):",
        len(magnets_con_error)
    )

    # ======================================================
    # ORDENAR EPISODIOS
    # ======================================================

    for tmdb_id in episodios:
        if isinstance(episodios[tmdb_id], list):
            episodios[tmdb_id].sort(
                key=lambda x: (
                    x.get("temporada", 0),
                    x.get("numero", 0)
                ) if isinstance(x, dict) else (0, 0)
            )

    # ======================================================
    # RENOVAR LOGOS EXISTENTES UNA SOLA VEZ
    # ======================================================
    for lista, tipo_tmdb in ((peliculas, "movie"), (series, "tv")):
        for ficha in lista:
            if not isinstance(ficha, dict):
                continue
            if ficha.get("manual_logo"):
                ficha["logo_selection_version"] = 3
                continue
            tmdb_id = ficha.get("tmdb_id")
            if not tmdb_id:
                continue
            logo_nuevo = buscar_logo(tipo_tmdb, tmdb_id)
            ficha["logo"] = logo_nuevo or ficha.get("logo") or ""
            ficha["logo_selection_version"] = 3

    # ======================================================
    # GUARDAR CATALOGOS
    # ======================================================

    # Los enlaces temporales/directos nunca se publican en GitHub Pages.
    # La reproduccion se desbloquea bajo demanda desde el Worker.
    eliminar_enlaces_temporales(peliculas)
    eliminar_enlaces_temporales(series)
    eliminar_enlaces_temporales(episodios)

    guardar("peliculas.json", peliculas)
    guardar("series.json", series)
    guardar("episodios.json", episodios)

    # ======================================================
    # RESUMEN
    # ======================================================

    print("--------------------------------")
    print("ACTUALIZACION COMPLETADA")
    print("--------------------------------")

    print("Magnets examinados:", len(magnets))
    print("Archivos de vídeo examinados:", archivos_examinados)
    print("TOTAL DE ARCHIVOS DE VÍDEO:", contador_video)

    print("Peliculas nuevas:", nuevas_peliculas)
    print("Series nuevas:", nuevas_series)
    print("Episodios nuevos:", nuevos_episodios)

    print(
        "Enlaces de peliculas actualizados:",
        enlaces_peliculas_actualizados
    )

    print(
        "Enlaces de episodios actualizados:",
        enlaces_episodios_actualizados
    )

    print("Enlaces pendientes:", enlaces_pendientes)

    print("Peliculas totales:", len(peliculas))
    print("Series totales:", len(series))

    print(
        "Episodios totales:",
        sum(
            len(x)
            for x in episodios.values()
            if isinstance(x, list)
        )
    )

    print("--------------------------------")
    print("Catalogos guardados correctamente.")
    print("Novedades colocadas al principio.")
    print("Los enlaces pendientes se guardan en pending_url.")
    print("No se han intentado desbloqueos desde GitHub.")
    print("Los enlaces directos existentes se conservan.")
    print("--------------------------------")


if __name__ == "__main__":
    main()
