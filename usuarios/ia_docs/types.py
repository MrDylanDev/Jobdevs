"""Data structures and configurable thresholds for local document verification triage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

UMBRAL_BORROSIDAD = 100.0           # varianza Laplaciana mínima para imagen nítida
UMBRAL_TEXTO_MINIMO = 50            # caracteres para considerar extracción PDF útil
UMBRAL_SIMILITUD_RAZON_SOCIAL = 0.85
UMBRAL_SIMILITUD_NOMBRE = 0.85
UMBRAL_SIMILITUD_PROGRAMA = 0.75
MAX_PAGINAS_OCR = 10                # límite de páginas a procesar con OCR
VIGENCIA_DOCUMENTO_DIAS = 90        # días de validez exigidos para el soporte documental


@dataclass
class ResultadoExtraccion:
    """Resultado bruto de la extracción de texto de un documento."""

    texto: str = ""
    metodo: str = "ninguno"          # "pdf_nativo", "ocr", "mixto"
    calidad_imagen: str = "desconocida"  # "nitida", "borrosa", "ilegible"
    paginas: int = 0
    advertencias: list[str] = field(default_factory=list)


@dataclass
class DatosEmpresaExtraidos:
    nit: str | None = None
    digito_verificacion: str | None = None
    razon_social: str | None = None
    fecha_expedicion: str | None = None
    matricula_mercantil: str | None = None
    representante_legal: str | None = None
    campos_no_encontrados: list[str] = field(default_factory=list)


@dataclass
class DatosDesarrolladorExtraidos:
    nombre: str | None = None
    numero_ficha: str | None = None
    programa_formacion: str | None = None
    centro_formacion: str | None = None
    estado_formacion: str | None = None
    fechas: list[str] = field(default_factory=list)
    campos_no_encontrados: list[str] = field(default_factory=list)


@dataclass
class Alerta:
    nivel: str   # "critica", "advertencia", "calidad"
    codigo: str
    mensaje: str


@dataclass
class ResultadoTriaje:
    score_confianza: int = 0
    estado_triaje: str = "indeterminado"
    calidad_imagen: str = "desconocida"
    metodo_extraccion: str = "ninguno"
    datos_extraidos: dict[str, Any] = field(default_factory=dict)
    comparacion: dict[str, Any] = field(default_factory=dict)
    alertas: list[dict] = field(default_factory=list)
    coincidencias: list[str] = field(default_factory=list)
    discrepancias: list[str] = field(default_factory=list)
    campos_no_encontrados: list[str] = field(default_factory=list)
    motor: str = "local"
    fecha_analisis: str = field(
        default_factory=lambda: timezone.now().isoformat()
    )
    justificacion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "score_confianza": self.score_confianza,
            "estado_triaje": self.estado_triaje,
            "calidad_imagen": self.calidad_imagen,
            "metodo_extraccion": self.metodo_extraccion,
            "datos_extraidos": self.datos_extraidos,
            "comparacion": self.comparacion,
            "alertas": self.alertas,
            "coincidencias": self.coincidencias,
            "discrepancias": self.discrepancias,
            "campos_no_encontrados": self.campos_no_encontrados,
            "motor": self.motor,
            "fecha_analisis": self.fecha_analisis,
            "justificacion": self.justificacion,
        }
