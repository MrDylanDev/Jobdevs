"""Cross-validation, deterministic confidence scoring, and triage entry point."""

from __future__ import annotations

import logging
import re
from datetime import date
from difflib import SequenceMatcher
from typing import Any

from .extractors import _similitud, extraer_datos_desarrollador, extraer_datos_empresa
from .ocr import extraer_texto_documento
from .types import (
    UMBRAL_SIMILITUD_NOMBRE,
    UMBRAL_SIMILITUD_PROGRAMA,
    UMBRAL_SIMILITUD_RAZON_SOCIAL,
    UMBRAL_TEXTO_MINIMO,
    VIGENCIA_DOCUMENTO_DIAS,
    Alerta,
    ResultadoTriaje,
)

logger = logging.getLogger(__name__)


def _validar_dv_nit(nit: str, dv: str | None) -> bool:
    """Valida el dígito de verificación usando el módulo DIAN existente."""
    try:
        from ..utils_dian import calcular_dv_dian
        dv_calculado = calcular_dv_dian(nit)
        if dv is not None:
            return str(dv_calculado) == str(dv)
    except ValueError:
        return True
    return True


def _similitud_programa_sena(programa_extraido: str, programa_registrado: str) -> float:
    """Compara programas SENA usando el catálogo de equivalentes y similitud difusa."""
    from ..services_sena import _grupo_programa, normalizar_programa_formacion

    norm_extraido = normalizar_programa_formacion(programa_extraido)
    norm_registrado = normalizar_programa_formacion(programa_registrado)

    if not norm_extraido or not norm_registrado:
        return 0.0

    grupo_ext = _grupo_programa(norm_extraido)
    grupo_reg = _grupo_programa(norm_registrado)
    if grupo_ext and grupo_ext == grupo_reg:
        return 1.0

    return SequenceMatcher(None, norm_extraido, norm_registrado).ratio()


def _verificar_vigencia_documento(fecha_iso: str | None, dias: int = VIGENCIA_DOCUMENTO_DIAS) -> bool:
    """Retorna True si el documento está dentro del período de vigencia."""
    if not fecha_iso:
        return True
    try:
        fecha = date.fromisoformat(fecha_iso)
        hoy = date.today()
        return (hoy - fecha).days <= dias
    except Exception:
        return True


def analizar_empresa(
    datos_perfil: dict[str, Any],
    texto_documento: str,
) -> ResultadoTriaje:
    """Validación cruzada completa para PerfilEmpresa."""
    resultado = ResultadoTriaje()
    alertas: list[Alerta] = []

    extraidos = extraer_datos_empresa(texto_documento)
    resultado.datos_extraidos = {
        "nit": extraidos.nit,
        "digito_verificacion": extraidos.digito_verificacion,
        "razon_social": extraidos.razon_social,
        "fecha_expedicion": extraidos.fecha_expedicion,
        "matricula_mercantil": extraidos.matricula_mercantil,
        "representante_legal": extraidos.representante_legal,
    }
    resultado.campos_no_encontrados = extraidos.campos_no_encontrados

    nit_registrado = str(datos_perfil.get("numero_documento") or "").strip()
    dv_registrado = str(datos_perfil.get("digito_verificacion") or "").strip()
    razon_registrada = str(datos_perfil.get("razon_social") or "").strip()

    puntos = 0
    puntos_posibles = 0
    discrepancia_critica = False

    if nit_registrado:
        puntos_posibles += 50
        if extraidos.nit:
            nit_doc = re.sub(r"\D", "", extraidos.nit)
            nit_reg = re.sub(r"\D", "", nit_registrado)
            if nit_doc == nit_reg:
                puntos += 40
                resultado.coincidencias.append(f"NIT coincide: {nit_reg}")
                dv_doc = extraidos.digito_verificacion or dv_registrado
                if dv_doc and _validar_dv_nit(nit_reg, dv_doc):
                    puntos += 10
                    resultado.coincidencias.append("Dígito de verificación válido")
                else:
                    alertas.append(Alerta(
                        "advertencia", "DV_INVALIDO",
                        "El dígito de verificación del NIT no coincide o es inválido.",
                    ))
            else:
                discrepancia_critica = True
                alertas.append(Alerta(
                    "critica", "NIT_NO_COINCIDE",
                    f"El NIT del documento ({nit_doc}) no coincide con el registrado ({nit_reg}).",
                ))
                resultado.discrepancias.append(
                    f"NIT: registrado={nit_reg}, documento={nit_doc}"
                )
        else:
            alertas.append(Alerta(
                "advertencia", "NIT_NO_ENCONTRADO",
                "No se encontró el NIT en el documento.",
            ))

    resultado.comparacion["nit"] = {
        "registrado": nit_registrado,
        "extraido": extraidos.nit,
    }

    if razon_registrada:
        puntos_posibles += 30
        if extraidos.razon_social:
            sim = _similitud(razon_registrada, extraidos.razon_social)
            resultado.comparacion["razon_social"] = {
                "registrado": razon_registrada,
                "extraido": extraidos.razon_social,
                "similitud": round(sim, 3),
            }
            if sim >= UMBRAL_SIMILITUD_RAZON_SOCIAL:
                puntos += 30
                resultado.coincidencias.append(
                    f"Razón social coincide ({sim:.0%}): {extraidos.razon_social}"
                )
            else:
                alertas.append(Alerta(
                    "advertencia", "RAZON_SOCIAL_DIFERENTE",
                    f"La razón social presenta diferencias ({sim:.0%} similitud).",
                ))
                resultado.discrepancias.append(
                    f"Razón social: registrada='{razon_registrada}', documento='{extraidos.razon_social}'"
                )
                if sim >= 0.6:
                    puntos += 15
        else:
            alertas.append(Alerta(
                "advertencia", "RAZON_SOCIAL_NO_ENCONTRADA",
                "No se encontró la razón social en el documento.",
            ))

    if extraidos.fecha_expedicion:
        puntos_posibles += 10
        if _verificar_vigencia_documento(extraidos.fecha_expedicion):
            puntos += 10
            resultado.coincidencias.append(
                f"Documento dentro del período de vigencia (expedición: {extraidos.fecha_expedicion})"
            )
        else:
            alertas.append(Alerta(
                "advertencia", "DOCUMENTO_VENCIDO",
                f"El documento podría estar fuera del período de vigencia "
                f"(expedición: {extraidos.fecha_expedicion}).",
            ))

    return _calcular_score_final(
        resultado, alertas, puntos, puntos_posibles, discrepancia_critica
    )


def analizar_desarrollador(
    datos_perfil: dict[str, Any],
    texto_documento: str,
) -> ResultadoTriaje:
    """Validación cruzada completa para PerfilDesarrollador."""
    resultado = ResultadoTriaje()
    alertas: list[Alerta] = []

    extraidos = extraer_datos_desarrollador(texto_documento)
    resultado.datos_extraidos = {
        "nombre": extraidos.nombre,
        "numero_ficha": extraidos.numero_ficha,
        "programa_formacion": extraidos.programa_formacion,
        "centro_formacion": extraidos.centro_formacion,
        "estado_formacion": extraidos.estado_formacion,
        "fechas": extraidos.fechas,
    }
    resultado.campos_no_encontrados = extraidos.campos_no_encontrados

    ficha_registrada = str(datos_perfil.get("ficha") or "").strip()
    programa_registrado = str(datos_perfil.get("programa_formacion") or "").strip()
    nombre_registrado = str(datos_perfil.get("nombre_usuario") or "").strip()

    puntos = 0
    puntos_posibles = 0
    discrepancia_critica = False

    if ficha_registrada:
        puntos_posibles += 50
        if extraidos.numero_ficha:
            ficha_doc = re.sub(r"\D", "", extraidos.numero_ficha)
            ficha_reg = re.sub(r"\D", "", ficha_registrada)
            resultado.comparacion["ficha"] = {
                "registrada": ficha_reg,
                "extraida": ficha_doc,
            }
            if ficha_doc == ficha_reg:
                puntos += 50
                resultado.coincidencias.append(f"Número de ficha coincide: {ficha_reg}")
            else:
                discrepancia_critica = True
                alertas.append(Alerta(
                    "critica", "FICHA_NO_COINCIDE",
                    f"El número de ficha del documento ({ficha_doc}) no coincide "
                    f"con el registrado ({ficha_reg}).",
                ))
                resultado.discrepancias.append(
                    f"Ficha: registrada={ficha_reg}, documento={ficha_doc}"
                )
        else:
            alertas.append(Alerta(
                "advertencia", "FICHA_NO_ENCONTRADA",
                "No se encontró el número de ficha en el documento.",
            ))

    if nombre_registrado and extraidos.nombre:
        puntos_posibles += 25
        sim = _similitud(nombre_registrado, extraidos.nombre)
        resultado.comparacion["nombre"] = {
            "registrado": nombre_registrado,
            "extraido": extraidos.nombre,
            "similitud": round(sim, 3),
        }
        if sim >= UMBRAL_SIMILITUD_NOMBRE:
            puntos += 25
            resultado.coincidencias.append(
                f"Nombre coincide ({sim:.0%}): {extraidos.nombre}"
            )
        else:
            alertas.append(Alerta(
                "advertencia", "NOMBRE_DIFERENTE",
                f"El nombre presenta diferencias ({sim:.0%} similitud).",
            ))
            resultado.discrepancias.append(
                f"Nombre: registrado='{nombre_registrado}', documento='{extraidos.nombre}'"
            )
            if sim >= 0.6:
                puntos += 12

    if programa_registrado and extraidos.programa_formacion:
        puntos_posibles += 20
        sim_prog = _similitud_programa_sena(
            extraidos.programa_formacion, programa_registrado
        )
        resultado.comparacion["programa_formacion"] = {
            "registrado": programa_registrado,
            "extraido": extraidos.programa_formacion,
            "similitud": round(sim_prog, 3),
        }
        if sim_prog >= UMBRAL_SIMILITUD_PROGRAMA:
            puntos += 20
            resultado.coincidencias.append(
                f"Programa de formación coincide ({sim_prog:.0%})"
            )
        else:
            alertas.append(Alerta(
                "advertencia", "PROGRAMA_DIFERENTE",
                f"El programa de formación presenta diferencias ({sim_prog:.0%} similitud).",
            ))
            resultado.discrepancias.append(
                f"Programa: registrado='{programa_registrado}', "
                f"documento='{extraidos.programa_formacion}'"
            )

    if extraidos.fechas:
        puntos_posibles += 5
        fecha_mas_reciente = max(extraidos.fechas)
        if _verificar_vigencia_documento(fecha_mas_reciente):
            puntos += 5
            resultado.coincidencias.append(
                f"Documento dentro del período de vigencia ({fecha_mas_reciente})"
            )
        else:
            alertas.append(Alerta(
                "advertencia", "DOCUMENTO_VENCIDO",
                f"El documento podría estar fuera de vigencia (fecha: {fecha_mas_reciente}).",
            ))

    return _calcular_score_final(
        resultado, alertas, puntos, puntos_posibles, discrepancia_critica
    )


def _calcular_score_final(
    resultado: ResultadoTriaje,
    alertas: list[Alerta],
    puntos: int,
    puntos_posibles: int,
    discrepancia_critica: bool,
) -> ResultadoTriaje:
    """Calcula el score final y determina el estado de triaje."""
    resultado.alertas = [
        {"nivel": a.nivel, "codigo": a.codigo, "mensaje": a.mensaje}
        for a in alertas
    ]

    penalizacion_campos = min(len(resultado.campos_no_encontrados) * 5, 20)

    if puntos_posibles > 0:
        score_base = int((puntos / puntos_posibles) * 100)
    else:
        score_base = 50

    score = max(0, score_base - penalizacion_campos)

    if discrepancia_critica:
        score = min(score, 39)

    if resultado.calidad_imagen in ("borrosa", "ilegible"):
        score = min(score, 55)

    resultado.score_confianza = score

    if score >= 90:
        resultado.estado_triaje = "recomendado_aprobar"
    elif score >= 70:
        resultado.estado_triaje = "revision_recomendada"
    elif score >= 40:
        resultado.estado_triaje = "revision_detallada"
    else:
        resultado.estado_triaje = "discrepancias_criticas"

    partes_just = []
    if resultado.coincidencias:
        partes_just.append(f"Coincidencias: {', '.join(resultado.coincidencias[:3])}.")
    if resultado.discrepancias:
        partes_just.append(f"Discrepancias: {', '.join(resultado.discrepancias[:3])}.")
    if resultado.campos_no_encontrados:
        partes_just.append(
            f"Campos no encontrados: {', '.join(resultado.campos_no_encontrados)}."
        )
    if discrepancia_critica:
        partes_just.append(
            "Discrepancia crítica detectada en identificador principal: "
            "score limitado a < 40."
        )
    resultado.justificacion = " ".join(partes_just) or "Análisis sin datos suficientes."

    return resultado


def analizar_documento_soporte(
    ruta_archivo: str,
    tipo_perfil: str,
    datos_perfil: dict[str, Any],
) -> ResultadoTriaje:
    """Función principal del motor documental."""
    try:
        extraccion = extraer_texto_documento(ruta_archivo)
    except Exception as exc:
        logger.error("Error crítico en extracción de documento: %s", exc)
        return ResultadoTriaje(
            score_confianza=0,
            estado_triaje="error_procesamiento",
            calidad_imagen="ilegible",
            alertas=[{
                "nivel": "critica",
                "codigo": "ERROR_EXTRACCION",
                "mensaje": f"Error al procesar el documento: {exc}",
            }],
            justificacion=f"Error irrecuperable durante el análisis: {exc}",
        )

    alertas_previas: list[dict] = []
    for advertencia in extraccion.advertencias:
        alertas_previas.append({
            "nivel": "calidad",
            "codigo": "CALIDAD_DOCUMENTO",
            "mensaje": advertencia,
        })

    if len(extraccion.texto) < UMBRAL_TEXTO_MINIMO:
        return ResultadoTriaje(
            score_confianza=0,
            estado_triaje="documento_ilegible",
            calidad_imagen="ilegible",
            metodo_extraccion=extraccion.metodo,
            alertas=alertas_previas + [{
                "nivel": "critica",
                "codigo": "TEXTO_INSUFICIENTE",
                "mensaje": "No se pudo extraer texto suficiente del documento.",
            }],
            justificacion="El documento no contiene texto extraíble con los métodos disponibles.",
        )

    if tipo_perfil == "empresa":
        resultado = analizar_empresa(datos_perfil, extraccion.texto)
    elif tipo_perfil == "desarrollador":
        resultado = analizar_desarrollador(datos_perfil, extraccion.texto)
    else:
        raise ValueError(f"Tipo de perfil desconocido: {tipo_perfil!r}")

    resultado.calidad_imagen = extraccion.calidad_imagen
    resultado.metodo_extraccion = extraccion.metodo
    resultado.alertas = alertas_previas + resultado.alertas
    return resultado
