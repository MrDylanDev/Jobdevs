"""Utilidades para fijar el contexto de un dashboard sin depender de pks ni de fechas."""

import datetime
import json
from decimal import Decimal
from pathlib import Path

from django.core.paginator import Page
from django.db import models
from django.forms import BaseForm
from django.http import HttpResponse

GOLDEN_DIR = Path(__file__).parent / 'golden'

# Claves del contexto cuyo valor es un pk (o lista de pks) y a qué tipo de objeto apuntan.
_CLAVES_ID = {
    'proyecto_id': 'proyecto', 'empresa_id': 'usuario', 'desarrollador_id': 'usuario',
    'admin_id': 'usuario', 'admin_ids': 'usuario', 'favoritos_ids': 'proyecto', 'usuario_id': 'usuario',
}


class Etiquetas:
    """Registro objeto -> etiqueta legible, para que el golden no dependa de los pks."""

    def __init__(self):
        self.por_tipo = {'proyecto': {}, 'usuario': {}}
        self.por_modelo = {}

    def poner(self, objeto, etiqueta):
        self.por_modelo[(type(objeto).__name__, objeto.pk)] = etiqueta
        if type(objeto).__name__ == 'Proyecto':
            self.por_tipo['proyecto'][objeto.pk] = etiqueta
        if type(objeto).__name__ == 'Usuario':
            self.por_tipo['usuario'][objeto.pk] = etiqueta
        return objeto

    def id(self, tipo, valor):
        return self.por_tipo[tipo].get(valor, '<id sin etiqueta>')


def _atributos_extra(instancia):
    """Anotaciones y atributos que la vista añade al objeto (no son campos del modelo)."""
    campos = {f.attname for f in instancia._meta.concrete_fields}
    return {
        k: v for k, v in vars(instancia).items()
        if not k.startswith('_') and k not in campos
    }


def _etiqueta_modelo(valor, etiquetas):
    """Etiqueta registrada o, en su defecto, el título del proyecto al que pertenece."""
    registrada = etiquetas.por_modelo.get((type(valor).__name__, valor.pk))
    if registrada:
        return registrada
    for ruta in ('proyecto', 'postulacion.proyecto', 'contratacion.proyecto'):
        actual = valor
        try:
            for parte in ruta.split('.'):
                actual = getattr(actual, parte)
        except AttributeError:
            continue
        if actual is not None and hasattr(actual, 'titulo'):
            return actual.titulo
    return 'sin etiqueta'


_CLAVES_RELATIVAS_A_HOY = {'dias_restantes', 'fecha_minima_reapertura'}


def normalizar(valor, etiquetas, clave=None):
    if clave in _CLAVES_RELATIVAS_A_HOY and valor is not None:
        return '<relativo a hoy>'
    if isinstance(valor, models.Model):
        base = f"<{type(valor).__name__}:{_etiqueta_modelo(valor, etiquetas)}>"
        extras = _atributos_extra(valor)
        if not extras:
            return base
        return {'__modelo__': base, **{k: normalizar(v, etiquetas, clave=k) for k, v in sorted(extras.items())}}
    if clave in _CLAVES_ID and not isinstance(valor, (dict, str)) and valor is not None:
        tipo = _CLAVES_ID[clave]
        if isinstance(valor, (list, tuple, set)):
            return [etiquetas.id(tipo, v) for v in valor]
        if isinstance(valor, int):
            return etiquetas.id(tipo, valor)
    if clave == 'ids' and isinstance(valor, str):
        return f'<{len(valor.split(",")) if valor else 0} pks>'
    if (clave == 'id' or (clave or '').endswith('_id')) and isinstance(valor, int) and not isinstance(valor, bool):
        # pk crudo sin etiqueta: PostgreSQL no reinicia las secuencias entre tests.
        return '<pk>'
    if valor is None or isinstance(valor, (bool, int, str)):
        return valor
    if isinstance(valor, float):
        return round(valor, 4)
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, datetime.datetime):
        return '<datetime>'
    if isinstance(valor, datetime.date):
        return valor.isoformat()
    if isinstance(valor, Page):
        return {'__page__': valor.number, 'paginas': valor.paginator.num_pages,
                'total': valor.paginator.count, 'items': normalizar(list(valor.object_list), etiquetas)}
    if isinstance(valor, BaseForm):
        return f"<form:{type(valor).__name__}>"
    if isinstance(valor, dict):
        return {str(k): normalizar(v, etiquetas, clave=str(k)) for k, v in sorted(valor.items(), key=lambda i: str(i[0]))}
    if isinstance(valor, set):
        return sorted((normalizar(v, etiquetas) for v in valor), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    if isinstance(valor, (list, tuple, models.QuerySet)) or hasattr(valor, '__iter__'):
        return [normalizar(v, etiquetas) for v in valor]
    return f"<{type(valor).__name__}>"


def capturar_contexto(monkeypatch, modulo_vista):
    """Sustituye `render` del módulo de la vista para quedarse con el contexto exacto."""
    capturado = {}

    def falso_render(request, plantilla, contexto=None, *args, **kwargs):
        capturado['__plantilla__'] = plantilla
        capturado.update(contexto or {})
        return HttpResponse('ok')

    monkeypatch.setattr(f'{modulo_vista}.render', falso_render)
    return capturado


def comparar_con_golden(nombre, normalizado):
    import os

    ruta = GOLDEN_DIR / f'{nombre}.json'
    texto = json.dumps(normalizado, indent=1, sort_keys=True, ensure_ascii=False, default=str) + '\n'
    if os.environ.get('UPDATE_GOLDEN') == '1':
        ruta.write_text(texto)
        return
    assert ruta.exists(), f'Falta el golden {ruta}; generalo con UPDATE_GOLDEN=1'
    esperado = json.loads(ruta.read_text())
    obtenido = json.loads(texto)
    distintas = sorted(k for k in set(esperado) | set(obtenido) if esperado.get(k) != obtenido.get(k))
    detalle = '\n'.join(
        f'{k}:\n  esperado={json.dumps(esperado.get(k), ensure_ascii=False)[:300]}'
        f'\n  obtenido={json.dumps(obtenido.get(k), ensure_ascii=False)[:300]}'
        for k in distintas
    )
    assert not distintas, f'Claves distintas del golden {nombre}:\n{detalle}'
