"""RF 9.2.2: HTML servido, NO visibilidad CSS ni aceptación multidispositivo."""
from datetime import UTC, datetime
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from postulaciones.models import Postulacion
from proyectos.models import Proyecto
from usuarios.models import PerfilDesarrollador, PerfilEmpresa, Usuario

pytestmark = pytest.mark.django_db
FECHA = datetime(2026, 4, 15, 12, tzinfo=UTC)


class Badges(HTMLParser):
    """Extrae texto, atributos e iconos exclusivamente del badge solicitado."""
    def __init__(self, html, testid):
        super().__init__()
        self.testid = testid
        self.badges = []
        self.actual = None
        self.nivel = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.actual is None and attrs.get('data-testid') == self.testid:
            self.actual = {'attrs': attrs, 'texto': '', 'iconos': []}
            self.nivel = 1
        elif self.actual is not None:
            if tag not in ['img', 'br', 'input', 'hr', 'meta', 'link']:
                self.nivel += 1
            if attrs.get('data-lucide'):
                self.actual['iconos'].append(attrs['data-lucide'])

    def handle_endtag(self, tag):
        if self.actual is not None:
            self.nivel -= 1
            if self.nivel == 0:
                self.actual['texto'] = ' '.join(self.actual['texto'].split())
                self.badges.append(self.actual)
                self.actual = None

    def handle_data(self, data):
        if self.actual is not None:
            self.actual['texto'] += data


def usuario(nombre, rol):
    return Usuario.objects.create_user(username=nombre, nombre=nombre, email=f'{nombre}@rf.invalid', rol=rol)


@pytest.mark.parametrize('rol', ['administrador', 'empresa', 'desarrollador'])
@pytest.mark.parametrize('tipo,condicion,label,icono', [
    ('empresa', 'juridica', 'Empresa Verificada', 'check-circle-2'),
    ('empresa', 'natural', 'Negocio Verificado', 'check-circle-2'),
    ('desarrollador', 'aprendiz', 'Aprendiz SENA', 'check-circle'),
    ('desarrollador', 'egresado', 'Egresado SENA', 'check-circle'),
])
def test_rf_922_perfil_badge_texto_e_icono_para_todos_los_roles(client, rol, tipo, condicion, label, icono):
    objetivo = usuario('objetivo_badge', tipo)
    if tipo == 'empresa':
        PerfilEmpresa.objects.update_or_create(usuario=objetivo, defaults={
            'estado_verificacion': 'verificada', 'tipo_persona': condicion, 'fecha_verificacion': FECHA})
    else:
        PerfilDesarrollador.objects.update_or_create(usuario=objetivo, defaults={
            'estado_verificacion': 'verificado', 'condicion_sena': condicion, 'fecha_verificacion': FECHA})
    client.force_login(usuario('observador_badge', rol))
    r = client.get(reverse(f'detalle_{tipo}', args=[objetivo.id]))
    assert r.status_code == 200
    b, = Badges(r.content.decode(), f'badge-{tipo}').badges
    assert b['texto'] == label
    assert icono in b['iconos']


@pytest.mark.parametrize('tipo', ['empresa', 'desarrollador'])
@pytest.mark.parametrize('estado,label', [('sin_verificar', 'Sin Verificar'), ('en_revision', 'En Revisión')])
def test_rf_922_no_concede_insignia_verificada_a_pendientes(client, tipo, estado, label, settings):
    settings.ALLOW_PUBLIC_REGISTRATION = True
    objetivo = usuario('pendiente_badge', tipo)
    if tipo == 'empresa':
        PerfilEmpresa.objects.update_or_create(usuario=objetivo, defaults={'estado_verificacion': estado})
    else:
        PerfilDesarrollador.objects.update_or_create(usuario=objetivo, defaults={'estado_verificacion': estado})
    client.force_login(usuario('visor_pendiente', 'desarrollador'))
    r = client.get(reverse(f'detalle_{tipo}', args=[objetivo.id]))
    assert r.status_code == 200
    b, = Badges(r.content.decode(), f'badge-{tipo}').badges
    assert label in b['texto']
    assert 'check-circle' not in b['iconos']
    assert 'check-circle-2' not in b['iconos']
    assert 'alert-triangle' in b['iconos']


@pytest.mark.parametrize('condicion,label', [('aprendiz', 'Aprendiz SENA'), ('egresado', 'Egresado SENA')])
def test_rf_922_postulaciones_badge_fecha_sin_contaminacion_de_candidato(client, condicion, label):
    empresa = usuario('empresa_post_badge', 'empresa')
    p = Proyecto.objects.create(empresa=empresa, titulo='Proyecto badges sentinela', estado='publicado')
    for n, estado in enumerate(['verificado', 'sin_verificar']):
        dev = usuario(f'dev_post_badge_{n}', 'desarrollador')
        PerfilDesarrollador.objects.update_or_create(usuario=dev, defaults={
            'estado_verificacion': estado, 'condicion_sena': condicion,
            'fecha_verificacion': FECHA if n == 0 else None})
        Postulacion.objects.create(proyecto=p, desarrollador=dev, estado='pendiente')
    client.force_login(empresa)
    r = client.get(reverse('ver_postulaciones_empresa', args=[p.id]))
    assert r.status_code == 200
    badges = Badges(r.content.decode(), 'badge-sena-postulante').badges
    assert len(badges) == 2
    por_texto = {b['texto']: b for b in badges}
    assert set(por_texto) == {label, 'Sin Verificar'}
    assert por_texto[label]['attrs']['title'] == 'Verificado el 15/04/2026'
    assert '15/04/2026' not in por_texto['Sin Verificar']['attrs']['title']
    assert 'badge-success' in por_texto[label]['attrs']['class']
    assert 'badge-success' not in por_texto['Sin Verificar']['attrs']['class']


@pytest.mark.parametrize('rol', ['administrador', 'empresa', 'desarrollador'])
def test_rf_922_catalogo_badge_empresa_texto_icono_por_rol(client, rol):
    empresa = usuario('empresa_catalogo_badge', 'empresa')
    PerfilEmpresa.objects.update_or_create(usuario=empresa, defaults={
        'estado_verificacion': 'verificada', 'fecha_verificacion': FECHA})
    Proyecto.objects.create(empresa=empresa, titulo='Oferta empresa verificada', estado='publicado')
    client.force_login(usuario('lector_catalogo', rol))
    r = client.get(reverse('listar_proyectos'))
    assert r.status_code == 200
    b, = Badges(r.content.decode(), 'badge-verificacion').badges
    assert b['texto'] == 'Empresa Verificada'
    assert 'check-circle' in b['iconos']


@pytest.mark.parametrize('tipo', ['empresa', 'desarrollador'])
def test_rf_922_perfil_verificado_tooltip_contiene_fecha(client, tipo):
    objetivo = usuario('objetivo_tooltip', tipo)
    modelo = PerfilEmpresa if tipo == 'empresa' else PerfilDesarrollador
    modelo.objects.update_or_create(usuario=objetivo, defaults={
        'estado_verificacion': 'verificada' if tipo == 'empresa' else 'verificado',
        'fecha_verificacion': FECHA})
    client.force_login(usuario('visor_tooltip', 'desarrollador'))
    r = client.get(reverse(f'detalle_{tipo}', args=[objetivo.id]))
    assert r.status_code == 200
    b, = Badges(r.content.decode(), f'badge-{tipo}').badges
    assert '15/04/2026' in b['attrs'].get('title', ''), 'RF 9.2.2:F exige tooltip con fecha en el badge del perfil'


def test_rf_922_catalogo_verificado_tooltip_contiene_fecha(client):
    empresa = usuario('empresa_tooltip_catalogo', 'empresa')
    PerfilEmpresa.objects.update_or_create(usuario=empresa, defaults={
        'estado_verificacion': 'verificada', 'fecha_verificacion': FECHA})
    Proyecto.objects.create(empresa=empresa, titulo='Oferta tooltip', estado='publicado')
    client.force_login(usuario('lector_tooltip_catalogo', 'desarrollador'))
    r = client.get(reverse('listar_proyectos'))
    assert r.status_code == 200
    b, = Badges(r.content.decode(), 'badge-verificacion').badges
    assert '15/04/2026' in b['attrs'].get('title', ''), 'RF 9.2.2:F exige tooltip con fecha en el listado'
