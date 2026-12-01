"""RF 9.2.2: validación visual multidispositivo (móvil y escritorio) de badges."""
from datetime import datetime, timezone

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from playwright.sync_api import expect

from postulaciones.models import Postulacion
from proyectos.models import Proyecto
from usuarios.models import PerfilDesarrollador, PerfilEmpresa

User = get_user_model()
FECHA_VERIFICACION = datetime(2026, 4, 15, 12, 0, tzinfo=timezone.utc)


def _assert_badge_visible_y_encuadrado(page, selector, texto_esperado, fecha_esperada):
    badge = page.locator(selector).first
    expect(badge).to_be_visible(timeout=5000)
    texto = ' '.join(badge.inner_text().split())
    assert texto_esperado.lower() in texto.lower(), f'Texto inesperado en {selector}: {texto!r}'
    tooltip = (badge.get_attribute('title') or '') + ' ' + (badge.get_attribute('aria-label') or '')
    assert fecha_esperada in tooltip, f'Fecha {fecha_esperada} ausente en tooltip de {selector}: {tooltip!r}'
    box = badge.bounding_box()
    assert box is not None and box['width'] > 0 and box['height'] > 0
    vp = page.viewport_size
    assert box['x'] >= -1, f'Badge {selector} recortado a la izquierda: {box}'
    assert box['x'] + box['width'] <= vp['width'] + 2, (
        f'Badge {selector} desborda viewport ({vp["width"]}px): {box}'
    )
    estilos = badge.evaluate(
        'el => { const s = getComputedStyle(el); return { opacity: parseFloat(s.opacity), display: s.display, visibility: s.visibility }; }'
    )
    assert estilos['display'] != 'none'
    assert estilos['visibility'] == 'visible'
    assert estilos['opacity'] > 0


@pytest.mark.e2e
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('viewport', [
    pytest.param({'width': 1280, 'height': 800}, id='escritorio'),
    pytest.param({'width': 375, 'height': 812}, id='movil'),
])
def test_rf_922_badges_visibles_y_encuadrados_multidispositivo(
    page, live_server, login_user, viewport,
):
    page.set_viewport_size(viewport)
    empresa = User.objects.create_user(
        username='e2e_badge_emp',
        email='e2e_badge_emp@test.jobdevs',
        nombre='Empresa Badge E2E',
        rol='empresa',
        estado='activo',
        password='E2ETest123!',
    )
    PerfilEmpresa.objects.update_or_create(
        usuario=empresa,
        defaults={
            'nombre_empresa': 'Empresa Verificada E2E',
            'estado_verificacion': 'verificada',
            'tipo_persona': 'juridica',
            'fecha_verificacion': FECHA_VERIFICACION,
        },
    )
    dev = User.objects.create_user(
        username='e2e_badge_dev',
        email='e2e_badge_dev@test.jobdevs',
        nombre='Dev Badge E2E',
        rol='desarrollador',
        estado='activo',
        password='E2ETest123!',
    )
    PerfilDesarrollador.objects.update_or_create(
        usuario=dev,
        defaults={
            'estado_verificacion': 'verificado',
            'condicion_sena': 'aprendiz',
            'programa_formacion': 'ADSO',
            'ficha': '2999999',
            'fecha_verificacion': FECHA_VERIFICACION,
        },
    )
    proyecto = Proyecto.objects.create(
        empresa=empresa,
        titulo='Proyecto Badge Visual',
        descripcion='Proyecto para validar badge en catálogo y postulaciones.',
        tipo_solucion='sitio_web',
        prioridad='alta',
        estado='publicado',
        vacantes=2,
    )
    Proyecto.objects.create(
        empresa=empresa,
        titulo='Proyecto Catálogo Badge',
        descripcion='Proyecto visible en catálogo sin postulación previa.',
        tipo_solucion='sitio_web',
        prioridad='media',
        estado='publicado',
        vacantes=2,
    )
    Postulacion.objects.create(
        proyecto=proyecto,
        desarrollador=dev,
        mensaje='Carta de presentación para validación visual de badge.',
        estado='pendiente',
    )

    # 1. Como desarrollador: perfil público de empresa y catálogo
    login_user(dev)
    page.goto(live_server.url + reverse('detalle_empresa', args=[empresa.pk]), wait_until='domcontentloaded')
    _assert_badge_visible_y_encuadrado(page, '[data-testid="badge-empresa"]', 'Empresa Verificada', '15/04/2026')

    page.goto(live_server.url + reverse('listar_proyectos'), wait_until='domcontentloaded')
    _assert_badge_visible_y_encuadrado(page, '[data-testid="badge-verificacion"]', 'Empresa Verificada', '15/04/2026')

    # 2. Como empresa: perfil público de desarrollador y lista de postulaciones
    login_user(empresa)
    page.goto(live_server.url + reverse('detalle_desarrollador', args=[dev.pk]), wait_until='domcontentloaded')
    _assert_badge_visible_y_encuadrado(page, '[data-testid="badge-desarrollador"]', 'Aprendiz SENA', '15/04/2026')

    page.goto(live_server.url + reverse('ver_postulaciones_empresa', args=[proyecto.pk]), wait_until='domcontentloaded')
    _assert_badge_visible_y_encuadrado(page, '[data-testid="badge-sena-postulante"]', 'Aprendiz SENA', '15/04/2026')
