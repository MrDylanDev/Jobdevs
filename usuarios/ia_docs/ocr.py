"""Image preprocessing, native PDF text extraction, and local Tesseract OCR."""

from __future__ import annotations

import io
import logging
import sys
from pathlib import Path

from .types import (
    MAX_PAGINAS_OCR,
    UMBRAL_BORROSIDAD,
    UMBRAL_TEXTO_MINIMO,
    ResultadoExtraccion,
)

logger = logging.getLogger(__name__)


def _importar_fitz():
    try:
        import fitz  # PyMuPDF
        return fitz
    except ImportError:
        return None


def _importar_cv2():
    try:
        import cv2
        return cv2
    except ImportError:
        return None


def _importar_pytesseract():
    try:
        import pytesseract
        return pytesseract
    except ImportError:
        return None


def _importar_pil():
    try:
        from PIL import Image
        return Image
    except ImportError:
        return None


def _resolve_facade_hook(name: str, fallback):
    """Resolve optional test patches applied on ``usuarios.services_ia_docs``."""
    facade = sys.modules.get("usuarios.services_ia_docs")
    if facade is not None:
        return getattr(facade, name, fallback)
    return fallback


def detectar_borrosidad(datos_imagen: bytes) -> tuple[bool, float]:
    """Detect image blurriness via Laplacian variance; returns ``(es_borrosa, varianza)``."""
    cv2 = _resolve_facade_hook("_importar_cv2", _importar_cv2)()
    Image = _resolve_facade_hook("_importar_pil", _importar_pil)()

    if cv2 is None or Image is None:
        logger.warning("OpenCV o Pillow no disponibles; no se puede detectar borrosidad.")
        return False, -1.0

    try:
        imagen = Image.open(io.BytesIO(datos_imagen)).convert("L")
        import numpy as np
        arr = np.array(imagen)
        varianza = float(cv2.Laplacian(arr, cv2.CV_64F).var())
        es_borrosa = varianza < UMBRAL_BORROSIDAD
        return es_borrosa, varianza
    except Exception as exc:
        logger.warning("Error detectando borrosidad: %s", exc)
        return False, -1.0


def preprocesar_imagen_para_ocr(datos_imagen: bytes) -> bytes:
    """Apply grayscale -> Otsu binarization -> deskew preprocessing and return PNG bytes."""
    cv2 = _resolve_facade_hook("_importar_cv2", _importar_cv2)()
    Image = _resolve_facade_hook("_importar_pil", _importar_pil)()

    if cv2 is None or Image is None:
        return datos_imagen

    try:
        import numpy as np
        imagen = Image.open(io.BytesIO(datos_imagen)).convert("RGB")
        arr = np.array(imagen)

        gris = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        _, binaria = cv2.threshold(gris, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        coords = np.column_stack(np.where(binaria > 0))
        if len(coords) >= 5:
            angulo = cv2.minAreaRect(coords)[-1]
            if angulo < -45:
                angulo = -(90 + angulo)
            else:
                angulo = -angulo
            if abs(angulo) > 0.5:
                h, w = binaria.shape
                centro = (w // 2, h // 2)
                M = cv2.getRotationMatrix2D(centro, angulo, 1.0)
                binaria = cv2.warpAffine(
                    binaria,
                    M,
                    (w, h),
                    flags=cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_REPLICATE,
                )

        resultado = Image.fromarray(binaria)
        buf = io.BytesIO()
        resultado.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Error en preprocesamiento de imagen: %s", exc)
        return datos_imagen


def extraer_texto_pdf_nativo(ruta_archivo: str) -> ResultadoExtraccion:
    """Extract text from a PDF using PyMuPDF without OCR."""
    fitz = _resolve_facade_hook("_importar_fitz", _importar_fitz)()
    resultado = ResultadoExtraccion()

    if fitz is None:
        resultado.advertencias.append("PyMuPDF no disponible.")
        return resultado

    try:
        doc = fitz.open(ruta_archivo)
        resultado.paginas = len(doc)
        partes = []

        for idx, pagina in enumerate(doc):
            if idx >= MAX_PAGINAS_OCR:
                break
            partes.append(pagina.get_text("text"))

        doc.close()
        resultado.texto = "\n".join(partes).strip()
        resultado.metodo = "pdf_nativo"

        if len(resultado.texto) < UMBRAL_TEXTO_MINIMO:
            resultado.advertencias.append(
                f"Texto nativo insuficiente ({len(resultado.texto)} caracteres). "
                "Se intentará OCR."
            )

    except Exception as exc:
        logger.warning("Error extrayendo texto nativo de PDF: %s", exc)
        resultado.advertencias.append(f"Error en extracción nativa: {exc}")

    return resultado


def _ocr_imagen_bytes(datos: bytes, lang: str = "spa") -> str:
    """Apply Tesseract OCR to image bytes and return extracted text."""
    pytesseract = _resolve_facade_hook("_importar_pytesseract", _importar_pytesseract)()
    Image = _resolve_facade_hook("_importar_pil", _importar_pil)()

    if pytesseract is None or Image is None:
        return ""

    try:
        datos_procesados = preprocesar_imagen_para_ocr(datos)
        imagen = Image.open(io.BytesIO(datos_procesados))
        config = r"--oem 3 --psm 6"
        return pytesseract.image_to_string(imagen, lang=lang, config=config)
    except Exception as exc:
        logger.warning("Error en OCR: %s", exc)
        return ""


def extraer_texto_con_ocr(ruta_archivo: str) -> ResultadoExtraccion:
    """Apply OCR to a PDF (rendering pages at 150 DPI) or image file."""
    fitz = _resolve_facade_hook("_importar_fitz", _importar_fitz)()
    Image = _resolve_facade_hook("_importar_pil", _importar_pil)()
    resultado = ResultadoExtraccion(metodo="ocr")

    if fitz is None:
        if Image is not None:
            try:
                with open(ruta_archivo, "rb") as f:
                    datos = f.read()
                es_borrosa, varianza = detectar_borrosidad(datos)
                resultado.calidad_imagen = "borrosa" if es_borrosa else "nitida"
                if es_borrosa:
                    resultado.advertencias.append(
                        f"Imagen borrosa (varianza Laplaciana={varianza:.1f}). "
                        "Los datos OCR pueden ser poco confiables."
                    )
                resultado.texto = _ocr_imagen_bytes(datos)
                resultado.paginas = 1
            except Exception as exc:
                resultado.advertencias.append(f"Error en OCR directo: {exc}")
        return resultado

    try:
        doc = fitz.open(ruta_archivo)
        resultado.paginas = len(doc)
        partes = []
        calidades = []

        for idx, pagina in enumerate(doc):
            if idx >= MAX_PAGINAS_OCR:
                break
            mat = fitz.Matrix(150 / 72, 150 / 72)
            pix = pagina.get_pixmap(matrix=mat, colorspace=fitz.csGRAY)
            datos_img = pix.tobytes("png")

            es_borrosa, varianza = detectar_borrosidad(datos_img)
            calidades.append(es_borrosa)

            if es_borrosa:
                resultado.advertencias.append(
                    f"Página {idx + 1}: imagen borrosa (Laplaciana={varianza:.1f})."
                )

            texto_pagina = _ocr_imagen_bytes(datos_img)
            partes.append(texto_pagina)

        doc.close()
        resultado.texto = "\n".join(partes).strip()

        if all(calidades):
            resultado.calidad_imagen = "borrosa"
        elif any(calidades):
            resultado.calidad_imagen = "parcialmente_borrosa"
        else:
            resultado.calidad_imagen = "nitida"

    except Exception as exc:
        logger.error("Error en extracción OCR de PDF: %s", exc)
        resultado.advertencias.append(f"Error en OCR: {exc}")

    return resultado


def extraer_texto_documento(ruta_archivo: str) -> ResultadoExtraccion:
    """Main entry point: native PDF extraction first, falling back to or mixing with OCR."""
    sufijo = Path(ruta_archivo).suffix.lower()
    es_imagen = sufijo in {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}

    if es_imagen:
        with open(ruta_archivo, "rb") as f:
            datos = f.read()
        es_borrosa, varianza = detectar_borrosidad(datos)
        resultado = ResultadoExtraccion(metodo="ocr")
        resultado.calidad_imagen = "borrosa" if es_borrosa else "nitida"
        resultado.paginas = 1
        if es_borrosa:
            resultado.advertencias.append(
                f"Imagen borrosa (Laplaciana={varianza:.1f}). OCR poco confiable."
            )
        resultado.texto = _ocr_imagen_bytes(datos)
        return resultado

    nativo = extraer_texto_pdf_nativo(ruta_archivo)

    if len(nativo.texto) >= UMBRAL_TEXTO_MINIMO:
        nativo.calidad_imagen = "nitida"
        return nativo

    ocr = extraer_texto_con_ocr(ruta_archivo)
    ocr.advertencias = nativo.advertencias + ocr.advertencias

    if len(nativo.texto) > 0 and len(ocr.texto) > len(nativo.texto):
        ocr.metodo = "mixto"
        ocr.texto = nativo.texto + "\n" + ocr.texto

    return ocr
