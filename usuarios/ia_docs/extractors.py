"""Structured regex extractors for company and SENA developer verification documents."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher

from .types import DatosDesarrolladorExtraidos, DatosEmpresaExtraidos


def _normalizar_texto(texto: str) -> str:
    """Elimina tildes, convierte a minúsculas y normaliza espacios."""
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto.lower()).strip()


def _similitud(a: str, b: str) -> float:
    """Similitud de cadenas usando SequenceMatcher (0.0 - 1.0)."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, _normalizar_texto(a), _normalizar_texto(b)).ratio()


_RE_NIT = re.compile(
    r"(?:nit|n\.i\.t\.?|nitde|nit\s+de\s+la\s+empresa)[:\s#]*"
    r"(\d[\d\.\s]{5,14}\d)"
    r"(?:\s*[-–]\s*(\d))?",
    re.IGNORECASE,
)
_RE_NIT_GENERICO = re.compile(r"\b(\d{7,10})\s*[-–]\s*(\d)\b")
_RE_MATRICULA = re.compile(
    r"(?:matr[ií]cula\s+mercantil|n[úu]mero\s+de\s+matr[ií]cula)[:\s]*(\d[\d\.\-\s]{3,15})",
    re.IGNORECASE,
)
_RE_RAZON_SOCIAL = re.compile(
    r"(?:raz[oó]n\s+social|denominaci[oó]n\s+social|nombre\s+de\s+la\s+empresa)[:\s]+([A-ZÁÉÍÓÚÑ][^\n\r]{3,80})",
    re.IGNORECASE,
)
_RE_REPRESENTANTE = re.compile(
    r"(?:representante\s+legal|firmado\s+por|representado\s+por)[:\s]+([A-ZÁÉÍÓÚÑa-záéíóúñ][^\n\r]{5,60})",
    re.IGNORECASE,
)
_RE_FECHA = re.compile(
    r"\b(\d{1,2})[\/\-\s](\d{1,2})[\/\-\s](\d{2,4})\b"
    r"|\b(\d{1,2})\s+de\s+([a-záéíóúñ]+)\s+de\s+(\d{4})\b",
    re.IGNORECASE,
)

_MESES_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4,
    "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}

_RE_FICHA = re.compile(
    r"(?:ficha|n[uú]mero\s+de\s+ficha|ficha\s+de\s+caracterizaci[oó]n)[:\s]*(\d{5,8})",
    re.IGNORECASE,
)
_RE_FICHA_GENERICA = re.compile(r"\b(\d{7})\b")
_RE_PROGRAMA = re.compile(
    r"(?:programa\s+de\s+formaci[oó]n|programa)[:\s]+([A-ZÁÉÍÓÚÑa-záéíóúñ][^\n\r]{5,120})",
    re.IGNORECASE,
)
_RE_CENTRO = re.compile(
    r"(?:centro\s+de\s+formaci[oó]n|centro)[:\s]+([A-ZÁÉÍÓÚÑa-záéíóúñ][^\n\r]{5,100})",
    re.IGNORECASE,
)
_RE_ESTADO_FORMACION = re.compile(
    r"(?:estado|estado\s+de\s+formaci[oó]n)[:\s]+(en\s+formaci[oó]n|electiva|pr[aá]ctica|graduado|egresado|por\s+certificar)",
    re.IGNORECASE,
)


def _limpiar_numero(texto: str) -> str:
    """Extrae solo dígitos de una cadena."""
    return re.sub(r"\D", "", texto)


def _parsear_fecha(match: re.Match) -> str | None:
    """Convierte un match de fecha a string ISO."""
    try:
        if match.group(4):  # formato "dd de mes de YYYY"
            dia = int(match.group(4))
            mes = _MESES_ES.get(match.group(5).lower(), 0)
            anio = int(match.group(6))
        else:
            dia = int(match.group(1))
            mes = int(match.group(2))
            anio = int(match.group(3))
            if anio < 100:
                anio += 2000

        if 1 <= mes <= 12 and 1 <= dia <= 31 and 1900 <= anio <= 2100:
            return date(anio, mes, dia).isoformat()
    except (TypeError, ValueError):
        return None
    return None


def extraer_datos_empresa(texto: str) -> DatosEmpresaExtraidos:
    """Extrae campos estructurados de empresa desde texto de documento."""
    datos = DatosEmpresaExtraidos()

    m = _RE_NIT.search(texto)
    if m:
        datos.nit = _limpiar_numero(m.group(1))
        datos.digito_verificacion = m.group(2) if m.group(2) else None
    else:
        m = _RE_NIT_GENERICO.search(texto)
        if m:
            datos.nit = _limpiar_numero(m.group(1))
            datos.digito_verificacion = m.group(2)

    m = _RE_RAZON_SOCIAL.search(texto)
    if m:
        datos.razon_social = m.group(1).strip()

    m = _RE_MATRICULA.search(texto)
    if m:
        datos.matricula_mercantil = _limpiar_numero(m.group(1))

    m = _RE_REPRESENTANTE.search(texto)
    if m:
        datos.representante_legal = m.group(1).strip()

    for m in _RE_FECHA.finditer(texto):
        fecha = _parsear_fecha(m)
        if fecha:
            datos.fecha_expedicion = fecha
            break

    if not datos.nit:
        datos.campos_no_encontrados.append("nit")
    if not datos.razon_social:
        datos.campos_no_encontrados.append("razon_social")
    if not datos.fecha_expedicion:
        datos.campos_no_encontrados.append("fecha_expedicion")
    if not datos.matricula_mercantil:
        datos.campos_no_encontrados.append("matricula_mercantil")
    if not datos.representante_legal:
        datos.campos_no_encontrados.append("representante_legal")

    return datos


def extraer_datos_desarrollador(texto: str) -> DatosDesarrolladorExtraidos:
    """Extrae campos estructurados de aprendiz/egresado SENA desde texto."""
    datos = DatosDesarrolladorExtraidos()

    m = _RE_FICHA.search(texto)
    if m:
        datos.numero_ficha = m.group(1).strip()
    else:
        m = _RE_FICHA_GENERICA.search(texto)
        if m:
            datos.numero_ficha = m.group(1)

    m = _RE_PROGRAMA.search(texto)
    if m:
        datos.programa_formacion = m.group(1).strip().rstrip(",;.")

    m = _RE_CENTRO.search(texto)
    if m:
        datos.centro_formacion = m.group(1).strip().rstrip(",;.")

    m = _RE_ESTADO_FORMACION.search(texto)
    if m:
        datos.estado_formacion = m.group(1).strip()

    lineas = texto.split("\n")
    for linea in lineas[:20]:
        linea = linea.strip()
        if 8 < len(linea) < 60 and re.match(r"^[A-ZÁÉÍÓÚÑ][a-záéíóúñ]", linea):
            if not re.search(r"sena|servicio|nacional|formaci", linea, re.I):
                datos.nombre = linea
                break

    datos.fechas = []
    for m in _RE_FECHA.finditer(texto):
        fecha = _parsear_fecha(m)
        if fecha and fecha not in datos.fechas:
            datos.fechas.append(fecha)

    if not datos.numero_ficha:
        datos.campos_no_encontrados.append("numero_ficha")
    if not datos.programa_formacion:
        datos.campos_no_encontrados.append("programa_formacion")
    if not datos.centro_formacion:
        datos.campos_no_encontrados.append("centro_formacion")
    if not datos.nombre:
        datos.campos_no_encontrados.append("nombre")

    return datos
