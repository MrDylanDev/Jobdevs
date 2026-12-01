from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from proyectos.models import HistorialEstadoProyecto, Proyecto

User = get_user_model()


class _RelojAdelantado:
    """Delega en django.utils.timezone, pero ``now()`` avanza ``dias``.

    El historial de estados es inmutable (trigger en PostgreSQL), así que el plazo de
    valoración se agota adelantando el reloj en vez de retroceder la fecha de la fila.
    """

    def __init__(self, dias):
        self._dias = dias

    def now(self):
        return timezone.now() + timedelta(days=self._dias)

    def __getattr__(self, nombre):
        return getattr(timezone, nombre)


def _adelantar_reloj(dias):
    return patch('proyectos.services.timezone', _RelojAdelantado(dias))


class TestFinalizarProyecto:
    """Tests for finalizar_proyecto view."""

    def test_empresa_puede_acceder(self, auth_client, empresa_user):
        """Empresa can access finalizar page (redirects if no hitos)."""
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Para Finalizar',
            descripcion='T', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        response = auth_client.get(
            reverse('finalizar_proyecto', args=[proyecto.id])
        )
        # Redirects because no hitos defined — but page is accessible (not 404/403)
        assert response.status_code == 302

    def test_otra_empresa_no_puede(self, db, empresa_user):
        """Empresa cannot finalize another empresa's project."""
        otra = User.objects.create_user(
            username='otra_emp', email='otra@test.jobdevs',
            nombre='Otra', rol='empresa', estado='activo',
            password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=otra, titulo='Ajeno', descripcion='A',
            tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        from django.test import Client
        client = Client()
        client.login(username='empresa_test', password='TestPass123!')
        response = client.get(
            reverse('finalizar_proyecto', args=[proyecto.id])
        )
        assert response.status_code == 404

    def test_empresa_califica_colaborador_despues_de_finalizado(
        self, auth_client, empresa_user, desarrollador_user
    ):
        """RF 5.2.1: el cierre automático antecede a la valoración del equipo."""

        from contrataciones.models import Contratacion
        from proyectos.models import HistorialEstadoProyecto, Valoracion

        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Cerrado antes de valorar',
            descripcion='P',
            tipo_solucion='sitio_web',
            estado='finalizado',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='finalizada',
        )
        HistorialEstadoProyecto.objects.create(
            proyecto=proyecto,
            estado_anterior='en_revision',
            estado_nuevo='finalizado',
            cambiado_por=empresa_user,
        )

        response = auth_client.post(
            reverse('finalizar_proyecto', args=[proyecto.id]),
            {
                'puntuacion': '5',
                'comentario': 'Excelente calidad técnica y comunicación durante el proyecto',
            },
            follow=True,
        )

        assert response.status_code == 200
        assert Valoracion.objects.filter(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            rol_evaluador='empresa',
            puntuacion=5,
        ).exists()

    def test_finalizar_proyecto_htmx_get_retorna_partial_modal(
        self, auth_client, empresa_user, desarrollador_user
    ):
        """S5: GET con HX-Request devuelve _modal_finalizar_proyecto.html con controles de estrellas."""
        from contrataciones.models import Contratacion
        from proyectos.models import HistorialEstadoProyecto

        desarrollador_user.nombre = 'Dev <script>alert(1)</script>'
        desarrollador_user.save(update_fields=['nombre'])
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto S5 Calificar',
            descripcion='P',
            tipo_solucion='sitio_web',
            estado='finalizado',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='finalizada',
        )
        HistorialEstadoProyecto.objects.create(
            proyecto=proyecto,
            estado_anterior='en_revision',
            estado_nuevo='finalizado',
            cambiado_por=empresa_user,
        )

        resp = auth_client.get(
            reverse('finalizar_proyecto', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
        )
        assert resp.status_code == 200
        html = resp.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="formCalificarModal"' in html
        assert 'hx-post=' in html
        assert 'hx-target="#modalCalificarBody"' in html
        assert 'class="corp-star-rating"' in html
        assert '<script>alert(1)</script>' not in html
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html

    def test_finalizar_proyecto_htmx_post_error_rerenderiza_partial(
        self, auth_client, empresa_user, desarrollador_user
    ):
        """S5: POST HTMX con error de validación re-renderiza el partial con .msg-error."""

        from contrataciones.models import Contratacion
        from proyectos.models import HistorialEstadoProyecto, Valoracion

        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto S5 Error Calificar',
            descripcion='P',
            tipo_solucion='sitio_web',
            estado='finalizado',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='finalizada',
        )
        HistorialEstadoProyecto.objects.create(
            proyecto=proyecto,
            estado_anterior='en_revision',
            estado_nuevo='finalizado',
            cambiado_por=empresa_user,
        )

        resp = auth_client.post(
            reverse('finalizar_proyecto', args=[proyecto.id]),
            {'puntuacion': '5', 'comentario': 'Corto'},
            HTTP_HX_REQUEST='true',
        )
        assert resp.status_code == 200
        html = resp.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="formCalificarModal"' in html
        assert 'class="msg-error"' in html
        assert not Valoracion.objects.filter(proyecto=proyecto).exists()

    def test_finalizar_proyecto_htmx_post_exito_retorna_hx_trigger(
        self, auth_client, empresa_user, desarrollador_user
    ):
        """S5: POST HTMX exitoso guarda valoración y devuelve 200 con HX-Trigger."""
        import json

        from contrataciones.models import Contratacion
        from proyectos.models import HistorialEstadoProyecto, Valoracion

        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto S5 Exito Calificar',
            descripcion='P',
            tipo_solucion='sitio_web',
            estado='finalizado',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='finalizada',
        )
        HistorialEstadoProyecto.objects.create(
            proyecto=proyecto,
            estado_anterior='en_revision',
            estado_nuevo='finalizado',
            cambiado_por=empresa_user,
        )

        resp = auth_client.post(
            reverse('finalizar_proyecto', args=[proyecto.id]),
            {
                'puntuacion': '5',
                'comentario': 'Excelente trabajo técnico, comunicación clara y entregas a tiempo.',
            },
            HTTP_HX_REQUEST='true',
        )
        assert resp.status_code == 200
        assert Valoracion.objects.filter(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            rol_evaluador='empresa',
            puntuacion=5,
        ).exists()
        assert 'HX-Trigger' in resp
        triggers = json.loads(resp['HX-Trigger'])
        assert 'jobdevs:toast' in triggers
        assert triggers['jobdevs:toast']['tipo'] == 'success'
        assert 'jobdevs:calificacion-guardada' in triggers


class TestCalificarEmpresa:
    """RF 5.2.2: el desarrollador califica a la empresa con comentario obligatorio."""

    @pytest.fixture
    def proyecto_finalizado(self, empresa_user, desarrollador_user):
        from contrataciones.models import Contratacion
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto terminado', descripcion='P',
            tipo_solucion='sitio_web', estado='finalizado',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user,
            empresa=empresa_user, estado='finalizada',
        )
        HistorialEstadoProyecto.objects.create(
            proyecto=proyecto, estado_anterior='en_revision',
            estado_nuevo='finalizado', cambiado_por=empresa_user,
        )
        return proyecto

    def test_rechaza_comentario_vacio(self, dev_client, proyecto_finalizado, desarrollador_user):
        from proyectos.models import Valoracion
        response = dev_client.post(
            reverse('calificar_empresa', args=[proyecto_finalizado.id]),
            {'puntuacion': '5', 'comentario': '   '},
        )

        assert response.status_code == 302
        assert response.url == reverse('calificar_empresa', args=[proyecto_finalizado.id])
        assert not Valoracion.objects.filter(
            proyecto=proyecto_finalizado, desarrollador=desarrollador_user
        ).exists()

    def test_califica_y_actualiza_reputacion_empresa(
        self, dev_client, proyecto_finalizado, desarrollador_user, empresa_user
    ):
        from proyectos.models import Valoracion
        from usuarios.models import PerfilEmpresa
        perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)

        response = dev_client.post(
            reverse('calificar_empresa', args=[proyecto_finalizado.id]),
            {'puntuacion': '5', 'comentario': 'Buena comunicación y pagos puntuales'},
        )

        assert response.status_code == 302
        assert Valoracion.objects.filter(
            proyecto=proyecto_finalizado, desarrollador=desarrollador_user,
            rol_evaluador='desarrollador', puntuacion=5,
        ).exists()
        perfil.refresh_from_db()
        assert perfil.calificacion_promedio == 5

    def test_doble_post_concurrente_no_duplica(self, dev_client, proyecto_finalizado, desarrollador_user):
        from proyectos.models import Valoracion
        datos = {'puntuacion': '4', 'comentario': 'Trabajo claro y bien coordinado'}
        dev_client.post(reverse('calificar_empresa', args=[proyecto_finalizado.id]), datos)
        dev_client.post(reverse('calificar_empresa', args=[proyecto_finalizado.id]), datos)

        assert Valoracion.objects.filter(
            proyecto=proyecto_finalizado, desarrollador=desarrollador_user
        ).count() == 1

    def test_rechaza_calificacion_fuera_de_ventana(
        self, dev_client, proyecto_finalizado, desarrollador_user, empresa_user
    ):
        from proyectos.models import Valoracion

        with _adelantar_reloj(31):
            response = dev_client.post(
                reverse('calificar_empresa', args=[proyecto_finalizado.id]),
                {
                    'puntuacion': '4',
                    'comentario': 'Valoración tardía que debe rechazarse por plazo',
                },
                follow=True,
            )

        assert response.status_code == 200
        assert '30 días' in response.content.decode('utf-8')
        assert not Valoracion.objects.filter(
            proyecto=proyecto_finalizado,
            desarrollador=desarrollador_user,
            rol_evaluador='desarrollador',
        ).exists()

    def test_ajax_fuera_de_ventana_devuelve_json_error(
        self, dev_client, proyecto_finalizado
    ):
        with _adelantar_reloj(31):
            url = reverse('calificar_empresa', args=[proyecto_finalizado.id])
            headers = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest', 'HTTP_ACCEPT': 'application/json'}

            get_res = dev_client.get(url, **headers)
            assert get_res.status_code == 400
            get_data = get_res.json()
            assert get_data['ok'] is False
            assert '30 días' in get_data['error']

            post_res = dev_client.post(
                url,
                {'puntuacion': '4', 'comentario': 'Valoración tardía por AJAX', 'origen': 'dashboard'},
                **headers,
            )
            assert post_res.status_code == 400
            post_data = post_res.json()
            assert post_data['ok'] is False
            assert '30 días' in post_data['mensaje']
    def test_htmx_get_retorna_partial_y_escapa_xss(
        self, dev_client, proyecto_finalizado, empresa_user
    ):
        empresa_user.nombre = 'Empresa <script>alert("xss")</script>'
        empresa_user.save(update_fields=['nombre'])
        proyecto_finalizado.titulo = 'Proyecto <img src=x onerror=alert(1)>'
        proyecto_finalizado.save(update_fields=['titulo'])

        url = reverse('calificar_empresa', args=[proyecto_finalizado.id])
        response = dev_client.get(url, HTTP_HX_REQUEST='true')

        assert response.status_code == 200
        template_names = [t.name for t in response.templates]
        assert 'proyectos/partials/_modal_calificar_empresa.html' in template_names
        html = response.content.decode('utf-8')
        assert 'id="jdmFormCalificar"' in html
        assert 'id="jdmStars"' in html
        assert 'jdm-stars' in html
        assert 'id="jdmComentario"' in html
        assert 'id="jdmBtnEnviarCalificacion"' in html
        assert 'csrfmiddlewaretoken' in html
        assert '<script>alert("xss")</script>' not in html
        assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;' in html
        assert '<img src=x onerror=alert(1)>' not in html
        assert '&lt;img src=x onerror=alert(1)&gt;' in html

        ob_res = dev_client.get(f'{url}?obligatorio=1', HTTP_HX_REQUEST='true')
        assert ob_res.status_code == 200
        ob_html = ob_res.content.decode('utf-8')
        assert 'Evaluación requerida' in ob_html
        assert 'Enviar Calificación Obligatoria' in ob_html

    def test_htmx_post_error_validacion_rerenderiza_partial(
        self, dev_client, proyecto_finalizado, desarrollador_user
    ):
        from proyectos.models import Valoracion

        url = reverse('calificar_empresa', args=[proyecto_finalizado.id])
        response = dev_client.post(
            url,
            {'puntuacion': '5', 'comentario': 'Muy corto'},
            HTTP_HX_REQUEST='true',
        )

        assert response.status_code == 200
        template_names = [t.name for t in response.templates]
        assert 'proyectos/partials/_modal_calificar_empresa.html' in template_names
        html = response.content.decode('utf-8')
        assert 'id="jdmFormCalificar"' in html
        assert 'al menos 20 caracteres' in html
        assert 'HX-Trigger' not in response
        assert not Valoracion.objects.filter(
            proyecto=proyecto_finalizado, desarrollador=desarrollador_user
        ).exists()

        res_sin_punt = dev_client.post(
            url,
            {'puntuacion': '', 'comentario': 'Comentario suficientemente largo para validar.'},
            HTTP_HX_REQUEST='true',
        )
        assert res_sin_punt.status_code == 200
        assert 'Debes seleccionar una puntuación.' in res_sin_punt.content.decode('utf-8')

    def test_htmx_post_exito_retorna_confirmacion_y_hx_trigger(
        self, dev_client, proyecto_finalizado, desarrollador_user, empresa_user
    ):
        import json as _json

        from proyectos.models import Valoracion
        from usuarios.models import PerfilEmpresa

        perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
        url = reverse('calificar_empresa', args=[proyecto_finalizado.id])

        response = dev_client.post(
            url,
            {
                'puntuacion': '5',
                'comentario': 'Excelente comunicación, requisitos claros y pagos puntuales.',
            },
            HTTP_HX_REQUEST='true',
        )

        assert response.status_code == 200
        template_names = [t.name for t in response.templates]
        assert 'proyectos/partials/_modal_calificar_empresa.html' in template_names
        html = response.content.decode('utf-8')
        assert 'id="jdmFormCalificar"' not in html
        assert 'calificación ha sido registrada' in html.lower() or 'ya has calificado' in html.lower()

        assert 'HX-Trigger' in response
        trigger = _json.loads(response['HX-Trigger'])
        assert 'jobdevs:toast' in trigger
        assert trigger['jobdevs:toast']['tipo'] == 'success'
        assert 'jobdevs:calificacion-empresa-guardada' in trigger
        assert trigger['jobdevs:calificacion-empresa-guardada']['proyecto_id'] == proyecto_finalizado.id
        assert trigger['jobdevs:calificacion-empresa-guardada']['puntuacion'] == 5

        assert Valoracion.objects.filter(
            proyecto=proyecto_finalizado,
            desarrollador=desarrollador_user,
            rol_evaluador='desarrollador',
            puntuacion=5,
        ).exists()
        perfil.refresh_from_db()
        assert perfil.calificacion_promedio == 5

        get_after = dev_client.get(url, HTTP_HX_REQUEST='true')
        assert get_after.status_code == 200
        assert 'id="jdmFormCalificar"' not in get_after.content.decode('utf-8')

    def test_preserva_contrato_json_y_html_completo(
        self, dev_client, proyecto_finalizado
    ):
        url = reverse('calificar_empresa', args=[proyecto_finalizado.id])

        # Full-page HTML contract
        html_res = dev_client.get(url)
        assert html_res.status_code == 200
        assert 'proyectos/calificar_empresa.html' in [t.name for t in html_res.templates]

        # JSON contract via XHR + Accept (even if HX-Request is also sent)
        json_headers = {
            'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest',
            'HTTP_ACCEPT': 'application/json',
            'HTTP_HX_REQUEST': 'true',
        }
        get_json = dev_client.get(url, **json_headers)
        assert get_json.status_code == 200
        data = get_json.json()
        assert data['ok'] is True
        assert data['ya_califico'] is False
        assert data['proyecto']['id'] == proyecto_finalizado.id

        post_json = dev_client.post(
            url,
            {
                'puntuacion': '4',
                'comentario': 'Experiencia positiva colaborando con la empresa.',
                'origen': 'dashboard',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        assert post_json.status_code == 200
        post_data = post_json.json()
        assert post_data['ok'] is True
        assert post_data['puntuacion'] == 4


