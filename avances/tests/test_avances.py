import io
import zipfile
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from avances.models import Avance
from contrataciones.models import Contratacion
from notificaciones.models import Notificacion
from proyectos.models import Entregable, Proyecto

User = get_user_model()


def _crear_zip_valido():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('evidencia.txt', 'codigo fuente verificado')
    return buf.getvalue()


def _crear_png_valido():
    buf = io.BytesIO()
    img = Image.new('RGB', (10, 10), color='blue')
    img.save(buf, format='PNG')
    return buf.getvalue()



class TestAvanceModel:
    """Tests for Avance model."""

    def test_crear_avance(self, db):
        """Avance links to proyecto and entregable."""
        empresa = User.objects.create_user(
            username='ae', email='ae@test.jobdevs',
            nombre='AE', rol='empresa', estado='activo',
            password='TestPass123!',
        )
        dev = User.objects.create_user(
            username='ad', email='ad@test.jobdevs',
            nombre='AD', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa, titulo='AP',
            descripcion='D', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito 1',
            descripcion='H1',
        )
        avance = Avance.objects.create(
            proyecto=proyecto, entregable=entregable,
            desarrollador=dev, descripcion='Avance test',
        )
        assert avance.id is not None

    def test_avance_str(self, db):
        """__str__ includes proyecto and entregable."""
        empresa = User.objects.create_user(
            username='ae2', email='ae2@test.jobdevs',
            nombre='AE2', rol='empresa', estado='activo',
            password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa, titulo='AP2',
            descripcion='D', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto, titulo='H2', descripcion='H2',
        )
        dev = User.objects.create_user(
            username='ad2', email='ad2@test.jobdevs',
            nombre='AD2', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        avance = Avance.objects.create(
            proyecto=proyecto, entregable=entregable,
            desarrollador=dev, descripcion='Test',
        )
        assert 'AP2' in str(avance)


class TestVerAvances:
    """Tests for ver_avances view."""

    def test_ver_avances_accessible(self, auth_client, empresa_user):
        """Authenticated user can view avances for a project."""
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='VA',
            descripcion='D', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        response = auth_client.get(
            reverse('ver_avances', args=[proyecto.id])
        )
        assert response.status_code == 200

    def test_ver_avances_muestra_boton_descargar_archivo(self, auth_client, empresa_user, desarrollador_user):
        """RF 4.2.1 (SCRUM-64): Ver avances muestra enlace para descargar archivo adjunto."""
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='VA Evidencias',
            descripcion='D', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito Evidencia', descripcion='H',
        )
        archivo = SimpleUploadedFile("evidencia_doc.pdf", b"%PDF-1.4 contenido", content_type="application/pdf")
        Avance.objects.create(
            proyecto=proyecto, entregable=entregable,
            desarrollador=desarrollador_user, descripcion='Avance con archivo',
            archivo_adjunto=archivo,
        )
        response = auth_client.get(reverse('ver_avances', args=[proyecto.id]))
        assert response.status_code == 200
        content = response.content.decode('utf-8')
        assert 'Descargar Archivo' in content or 'evidencia_doc' in content


class TestRegistrarAvance:
    """Tests for registrar_avance view."""

    @pytest.fixture
    def escenario_avance(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Avances',
            descripcion='D', tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito Test',
            descripcion='Desc', estado='pendiente',
        )
        contratacion = Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user,
            empresa=empresa_user, estado='activa',
        )
        return proyecto, entregable, contratacion

    def test_registrar_avance_con_archivo_adjunto_sin_url(self, dev_client, desarrollador_user, escenario_avance):
        """RF 4.2.1 (SCRUM-64): Desarrollador puede subir archivo real de evidencia sin URL."""
        proyecto, entregable, _ = escenario_avance
        archivo = SimpleUploadedFile("codigo.zip", _crear_zip_valido(), content_type="application/zip")

        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Subida de código fuente en ZIP',
            'archivo_url': '',
            'archivo_adjunto': archivo,
        }, follow=True)
        assert response.status_code == 200
        assert Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()
        avance = Avance.objects.get(proyecto=proyecto, entregable=entregable)
        assert bool(avance.archivo_adjunto) is True

    def test_desarrollador_no_contratado_no_puede_mutar_estado_proyecto_en_revision(self, client, empresa_user, escenario_avance):
        """SCRUM-459 (AUD-001): Un desarrollador no contratado jamás debe mutar el estado de un proyecto en revisión."""
        proyecto, _, _ = escenario_avance
        proyecto.estado = 'en_revision'
        proyecto.save(update_fields=['estado'])

        User.objects.create_user(
            username='otro_dev_ajeno', email='otro@dev.jobdevs', password='Password123!', rol='desarrollador'
        )
        client.login(username='otro_dev_ajeno', password='Password123!')

        response = client.get(reverse('registrar_avance', args=[proyecto.id]))
        assert response.status_code == 302
        assert any("No tienes un contrato activo" in m.message for m in list(response.wsgi_request._messages))

        proyecto.refresh_from_db()
        assert proyecto.estado == 'en_revision', "El proyecto no debe mutar a en_desarrollo por petición de usuario no autorizado"

    def test_get_en_proyecto_en_revision_no_muta_estado_en_base_de_datos(self, dev_client, escenario_avance):
        """SCRUM-459 (AUD-001): Una petición GET para ver el formulario no debe mutar el estado en DB a en_desarrollo."""
        proyecto, _, _ = escenario_avance
        proyecto.estado = 'en_revision'
        proyecto.save(update_fields=['estado'])

        response = dev_client.get(reverse('registrar_avance', args=[proyecto.id]))
        assert response.status_code == 200

        proyecto.refresh_from_db()
        assert proyecto.estado == 'en_revision', "Una petición GET no debe persistir cambios de estado en la base de datos"

    def test_registrar_avance_con_url_sin_archivo(self, dev_client, desarrollador_user, escenario_avance):
        """Desarrollador puede registrar avance solo con URL de repositorio."""
        proyecto, entregable, _ = escenario_avance
        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Enlace al repo',
            'archivo_url': 'https://github.com/mrdylan/jobdevs',
        }, follow=True)
        assert response.status_code == 200
        assert Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()
        avance = Avance.objects.get(proyecto=proyecto, entregable=entregable)
        assert avance.archivo_url == 'https://github.com/mrdylan/jobdevs'

    def test_registrar_avance_acepta_descripcion_como_evidencia(self, dev_client, desarrollador_user, escenario_avance):
        """RF 4.2.1 oficial: la descripción puede ser la evidencia del hito."""
        proyecto, entregable, _ = escenario_avance
        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Se completó la integración y se describen aquí las pruebas realizadas.',
            'archivo_url': '',
        }, follow=True)
        assert response.status_code == 200
        avance = Avance.objects.get(proyecto=proyecto, entregable=entregable)
        assert avance.archivo_url is None
        assert not avance.archivo_adjunto
        assert avance.fecha_hora is not None
        proyecto.refresh_from_db()
        assert proyecto.estado == 'en_revision'

    def test_registrar_avance_rechaza_extension_no_permitida(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-168: Se rechazan archivos con extensiones no permitidas (.html, .sh, .exe)."""
        proyecto, entregable, _ = escenario_avance
        archivo = SimpleUploadedFile("script.html", b"<script>alert(1)</script>", content_type="text/html")
        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Intento de XSS',
            'archivo_adjunto': archivo,
        }, follow=True)
        assert response.status_code == 200
        assert not Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()
        content = response.content.decode('utf-8')
        assert 'Tipo de archivo no permitido' in content

    def test_registrar_avance_rechaza_magic_bytes_inconsistentes(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-168: Se rechaza un archivo con extensión .pdf cuyos magic bytes no coincidan."""
        proyecto, entregable, _ = escenario_avance
        archivo = SimpleUploadedFile("falso.pdf", b"MZ fake executable header", content_type="application/pdf")
        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'PDF corrupto o ejecutable disfrazado',
            'archivo_adjunto': archivo,
        }, follow=True)
        assert response.status_code == 200
        assert not Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()
        content = response.content.decode('utf-8')
        assert 'El archivo no es un documento PDF válido' in content

    def test_registrar_avance_acepta_png_con_magic_bytes_validos(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-168: Se aceptan imágenes PNG válidas con su cabecera mágica y estructura verificada."""
        proyecto, entregable, _ = escenario_avance
        archivo = SimpleUploadedFile("captura.png", _crear_png_valido(), content_type="image/png")
        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Captura de pantalla como evidencia',
            'archivo_adjunto': archivo,
        }, follow=True)
        assert response.status_code == 200
        assert Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()

    def test_registrar_avance_bloquea_si_proyecto_no_tiene_hitos(self, dev_client, empresa_user, desarrollador_user):
        """SCRUM-205: Si un proyecto no tiene hitos definidos, registrar_avance redirige con advertencia."""
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Sin Hitos',
            descripcion='D', tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user, empresa=empresa_user, estado='activa',
        )
        response = dev_client.get(reverse('registrar_avance', args=[proyecto.id]))
        assert response.status_code == 302
        assert reverse('dashboard_desarrollador') in response.url
        res_follow = dev_client.get(reverse('registrar_avance', args=[proyecto.id]), follow=True)
        content = res_follow.content.decode('utf-8')
        assert 'aún no tiene hitos definidos' in content

    def test_registrar_avance_bloquea_si_todos_los_hitos_entregados_o_en_revision(self, dev_client, empresa_user, desarrollador_user):
        """SCRUM-205: Si todos los hitos ya fueron entregados, registrar_avance redirige con aviso."""
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Hitos Completos',
            descripcion='D', tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        Entregable.objects.create(
            proyecto=proyecto, titulo='Hito 1', descripcion='D', estado='en_revision'
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user, empresa=empresa_user, estado='activa',
        )
        response = dev_client.get(reverse('registrar_avance', args=[proyecto.id]))
        assert response.status_code == 302
        res_follow = dev_client.get(reverse('registrar_avance', args=[proyecto.id]), follow=True)
        content = res_follow.content.decode('utf-8')
        assert 'ya han sido entregados o están en revisión' in content

    def test_registrar_avance_post_rechaza_hito_no_pendiente(self, dev_client, empresa_user, desarrollador_user, escenario_avance):
        """SCRUM-205: POST rechazado si el hito seleccionado no se encuentra en estado pendiente."""
        proyecto, entregable, _ = escenario_avance
        entregable.estado = 'completado'
        entregable.save()

        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': entregable.id,
            'descripcion': 'Intento de avance sobre hito completado',
            'archivo_url': 'https://github.com/mrdylan/jobdevs',
        }, follow=True)
        assert response.status_code == 200
        assert not Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()
        content = response.content.decode('utf-8')
        assert 'no admite nuevos avances' in content or 'ya han sido entregados' in content

    def test_registrar_avance_preserva_datos_en_error_sin_redireccion(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-206: una URL inválida preserva la descripción y el hito."""
        proyecto, entregable, _ = escenario_avance
        texto_largo = "Implementé toda la capa de autenticación JWT y pruebas de integración completas."

        response = dev_client.post(reverse('registrar_avance', args=[proyecto.id]), {
            'entregable_id': str(entregable.id),
            'descripcion': texto_largo,
            'archivo_url': 'repositorio-sin-esquema',
        })
        assert response.status_code == 200  # Render directo, NO redirect 302
        content = response.content.decode('utf-8')
        assert texto_largo in content
        assert 'La URL de evidencia debe ser una dirección web válida' in content
        assert response.context['form_data']['descripcion'] == texto_largo
        assert response.context['form_data']['entregable_id'] == str(entregable.id)

    def test_registrar_avance_ajax_retorna_json_error_sin_recarga(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-206: petición AJAX con URL inválida retorna JSON 400."""
        proyecto, entregable, _ = escenario_avance
        response = dev_client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': entregable.id,
                'descripcion': 'Avance por Fetch',
                'archivo_url': 'repositorio-sin-esquema',
            },
            headers={'Accept': 'application/json'}
        )
        assert response.status_code == 400
        assert response.headers['Content-Type'] == 'application/json'
        data = response.json()
        assert data['status'] == 'error'
        assert 'La URL de evidencia debe ser una dirección web válida' in data['error']

    def test_registrar_avance_ajax_exitoso_retorna_json_redirect(self, dev_client, desarrollador_user, escenario_avance):
        """SCRUM-206: Petición AJAX/Fetch válida crea el avance y retorna JSON 200 con redirect_url."""
        proyecto, entregable, _ = escenario_avance
        response = dev_client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': entregable.id,
                'descripcion': 'Avance exitoso vía Fetch',
                'archivo_url': 'https://github.com/mrdylan/jobdevs/pull/1',
            },
            headers={'Accept': 'application/json'}
        )
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'ok'
        assert 'redirect_url' in data
        assert Avance.objects.filter(proyecto=proyecto, entregable=entregable).exists()


class TestRevisarAvance:
    """Tests for revisar_avance view (SCRUM-308)."""

    @pytest.fixture
    def escenario_revision(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Revisión',
            descripcion='Desc',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Entrega',
            descripcion='Desc',
            estado='en_revision',
        )
        avance = Avance.objects.create(
            proyecto=proyecto,
            entregable=entregable,
            desarrollador=desarrollador_user,
            descripcion='Avance para revisar',
            archivo_url='https://github.com/mrdylan/jobdevs',
            estado='pendiente',
        )
        return proyecto, entregable, avance

    def test_empresa_acepta_avance_pendiente_exitosamente(self, auth_client, escenario_revision):
        """Empresa puede aceptar un avance en estado pendiente."""
        proyecto, entregable, avance = escenario_revision
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Excelente trabajo'},
            follow=True,
        )
        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        proyecto.refresh_from_db()
        assert avance.estado == 'aceptado'
        assert avance.comentario_revision == 'Excelente trabajo'
        assert entregable.estado == 'completado'
        assert proyecto.estado == 'finalizado'

    def test_empresa_rechaza_avance_pendiente_con_comentario(self, auth_client, escenario_revision):
        """Empresa puede rechazar un avance pendiente proporcionando justificación."""
        proyecto, entregable, avance = escenario_revision
        proyecto.estado = 'en_revision'
        proyecto.save(update_fields=['estado'])
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'rechazar', 'comentario': 'Falta documentación de la API'},
            follow=True,
        )
        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        assert avance.estado == 'rechazado'
        assert avance.comentario_revision == 'Falta documentación de la API'
        assert entregable.estado == 'pendiente'
        proyecto.refresh_from_db()
        assert proyecto.estado == 'en_desarrollo'
        assert Notificacion.objects.filter(
            usuario=avance.desarrollador,
            proyecto=proyecto,
            tipo='alerta',
            mensaje__contains='RECHAZADO',
        ).exists()

    def test_revisar_avance_bloquea_si_avance_ya_fue_aceptado(self, auth_client, escenario_revision):
        """SCRUM-308: Un avance ya aceptado no puede ser modificado ni rechazado posteriormente."""
        proyecto, entregable, avance = escenario_revision
        avance.estado = 'aceptado'
        avance.comentario_revision = 'Aprobado originalmente'
        avance.save()
        entregable.estado = 'completado'
        entregable.save()

        notificaciones_previas = Notificacion.objects.count()

        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'rechazar', 'comentario': 'Intento de revertir aprobación previa'},
            follow=True,
        )
        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        # El estado no debe haber mutado
        assert avance.estado == 'aceptado'
        assert avance.comentario_revision == 'Aprobado originalmente'
        assert entregable.estado == 'completado'
        # No deben generarse notificaciones espurias
        assert Notificacion.objects.count() == notificaciones_previas
        content = response.content.decode('utf-8')
        assert 'ya fue' in content.lower() or 'ya se encuentra' in content.lower() or 'no puede' in content.lower()

    def test_revisar_avance_bloquea_si_avance_ya_fue_rechazado(self, auth_client, escenario_revision):
        """SCRUM-308: Un avance ya rechazado no puede ser aceptado nuevamente de forma extemporánea."""
        proyecto, entregable, avance = escenario_revision
        avance.estado = 'rechazado'
        avance.comentario_revision = 'Rechazado originalmente'
        avance.save()
        entregable.estado = 'pendiente'
        entregable.save()

        notificaciones_previas = Notificacion.objects.count()

        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Intento de aceptar avance previamente rechazado'},
            follow=True,
        )
        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        assert avance.estado == 'rechazado'
        assert entregable.estado == 'pendiente'
        assert Notificacion.objects.count() == notificaciones_previas
        content = response.content.decode('utf-8')
        assert 'ya fue' in content.lower() or 'ya se encuentra' in content.lower() or 'no puede' in content.lower()

    def test_desarrollador_no_puede_revisar_avance(self, dev_client, escenario_revision):
        """Solo las empresas pueden revisar avances; desarrollador es redirigido con error."""
        _, _, avance = escenario_revision
        response = dev_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar'},
            follow=True,
        )
        assert response.status_code == 200
        content = response.content.decode('utf-8')
        assert 'Solo las empresas pueden revisar avances' in content

    def test_otra_empresa_no_puede_revisar_avance_ajeno(self, client, escenario_revision):
        """Una empresa no puede revisar avances de proyectos que no le pertenecen (404)."""
        _, _, avance = escenario_revision
        User.objects.create_user(
            username='otra_empresa',
            email='otra@test.jobdevs',
            nombre='Otra Empresa',
            rol='empresa',
            estado='activo',
            password='TestPass123!',
        )
        client.login(username='otra_empresa', password='TestPass123!')
        response = client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar'},
        )
        assert response.status_code == 404

    @pytest.mark.parametrize('estado_proyecto', ['finalizado', 'inactivo', 'rechazado', 'publicado'])
    def test_revisar_avance_bloquea_proyecto_en_estado_no_revisable(
        self, auth_client, escenario_revision, estado_proyecto
    ):
        """SCRUM-220: solo se revisan avances en proyectos 'en_desarrollo' o 'en_revision'."""
        proyecto, entregable, avance = escenario_revision
        proyecto.estado = estado_proyecto
        proyecto.save()
        estado_proyecto_previo = proyecto.estado
        notificaciones_previas = Notificacion.objects.count()

        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Intento de revisión fuera de estado'},
            follow=True,
        )

        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        proyecto.refresh_from_db()
        # El avance, el hito y el proyecto no deben mutar
        assert avance.estado == 'pendiente'
        assert avance.comentario_revision in (None, '')
        assert entregable.estado == 'en_revision'
        assert proyecto.estado == estado_proyecto_previo
        assert Notificacion.objects.count() == notificaciones_previas
        content = response.content.decode('utf-8')
        assert 'No se pueden revisar avances' in content

    def test_revisar_avance_bloquea_rechazo_en_proyecto_finalizado(self, auth_client, escenario_revision):
        """SCRUM-220: el bloqueo aplica también a la acción de rechazar."""
        proyecto, entregable, avance = escenario_revision
        proyecto.estado = 'finalizado'
        proyecto.save()

        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'rechazar', 'comentario': 'No corresponde, proyecto cerrado'},
            follow=True,
        )

        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        proyecto.refresh_from_db()
        assert avance.estado == 'pendiente'
        assert entregable.estado == 'en_revision'
        assert proyecto.estado == 'finalizado'
        content = response.content.decode('utf-8')
        assert 'No se pueden revisar avances' in content

    def test_empresa_revisa_avance_en_proyecto_en_revision(self, auth_client, escenario_revision):
        """SCRUM-220: los proyectos 'en_revision' sí admiten revisión de avances."""
        proyecto, entregable, avance = escenario_revision
        proyecto.estado = 'en_revision'
        proyecto.save()

        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Aprobado en revisión'},
            follow=True,
        )

        assert response.status_code == 200
        avance.refresh_from_db()
        entregable.refresh_from_db()
        assert avance.estado == 'aceptado'
        assert entregable.estado == 'completado'
        content = response.content.decode('utf-8')
        assert 'No se pueden revisar avances' not in content






class TestGuardasHitosIndividuales:
    """SCRUM-309 (HU-E13): guardas de avance para hitos individuales y de equipo."""

    @pytest.fixture
    def escenario_individual(self, empresa_user, desarrollador_user):
        otro_dev = User.objects.create_user(
            username='dev_otro', email='dev_otro@test.jobdevs',
            nombre='Dev Otro', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Hito Individual',
            descripcion='D', tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user,
            empresa=empresa_user, estado='activa',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=otro_dev,
            empresa=empresa_user, estado='activa',
        )
        hito_asignado = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito individual',
            descripcion='Solo asignado', estado='pendiente',
            desarrollador=desarrollador_user,
        )
        hito_general = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito general',
            descripcion='General', estado='pendiente',
        )
        return proyecto, hito_asignado, hito_general, otro_dev

    def test_dev_asignado_registra_avance_en_su_hito(
        self, dev_client, escenario_individual
    ):
        """El desarrollador asignado puede registrar el avance de su hito individual."""
        proyecto, hito_asignado, _, _ = escenario_individual

        response = dev_client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': hito_asignado.id,
                'descripcion': 'Avance del hito individual',
                'archivo_url': 'https://github.com/mrdylan/jobdevs/pull/9',
            },
            follow=True,
        )

        assert response.status_code == 200
        assert Avance.objects.filter(
            proyecto=proyecto, entregable=hito_asignado
        ).exists()

    def test_otro_dev_contratado_no_puede_avanzar_hito_asignado(
        self, empresa_user, escenario_individual
    ):
        """Un dev contratado distinto del asignado es rechazado al enviar avance."""
        from django.test import Client
        proyecto, hito_asignado, _, otro_dev = escenario_individual
        client = Client()
        client.login(username='dev_otro', password='TestPass123!')

        response = client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': hito_asignado.id,
                'descripcion': 'Intento de avance ajeno',
                'archivo_url': 'https://github.com/mrdylan/jobdevs/pull/10',
            },
            follow=True,
        )

        assert response.status_code == 200
        assert not Avance.objects.filter(
            proyecto=proyecto, entregable=hito_asignado
        ).exists()
        assert 'asignado a otro desarrollador' in response.content.decode('utf-8')

    def test_otro_dev_no_ve_hito_individual_ajeno_en_listado(
        self, empresa_user
    ):
        """El listado de hitos pendientes no expone hitos individuales de otro dev."""
        from django.test import Client
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto Listado Individual',
            descripcion='D', tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        dev_duenio = User.objects.create_user(
            username='dev_duenio', email='dev_duenio@test.jobdevs',
            nombre='Dev Duenio', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        dev_ajeno = User.objects.create_user(
            username='dev_ajeno', email='dev_ajeno@test.jobdevs',
            nombre='Dev Ajeno', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        for dev in (dev_duenio, dev_ajeno):
            Contratacion.objects.create(
                proyecto=proyecto, desarrollador=dev,
                empresa=empresa_user, estado='activa',
            )
        Entregable.objects.create(
            proyecto=proyecto, titulo='Hito privado de duenio',
            descripcion='D', estado='pendiente', desarrollador=dev_duenio,
        )
        client = Client()
        client.login(username='dev_ajeno', password='TestPass123!')

        response = client.get(reverse('registrar_avance', args=[proyecto.id]), follow=True)

        assert response.status_code == 200
        assert 'Hito privado de duenio' not in response.content.decode('utf-8')

    def test_hito_general_sigue_disponible_para_dev_no_asignado(
        self, empresa_user, escenario_individual
    ):
        """Los hitos generales (sin dev ni equipo) siguen abiertos a todo contratado."""
        from django.test import Client
        proyecto, _, hito_general, _ = escenario_individual
        client = Client()
        client.login(username='dev_otro', password='TestPass123!')

        response = client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': hito_general.id,
                'descripcion': 'Avance sobre hito general',
                'archivo_url': 'https://github.com/mrdylan/jobdevs/pull/11',
            },
            follow=True,
        )

        assert response.status_code == 200
        assert Avance.objects.filter(
            proyecto=proyecto, entregable=hito_general
        ).exists()

    def test_dev_no_miembro_no_puede_avanzar_hito_de_equipo(
        self, empresa_user, escenario_individual
    ):
        """Un dev que no pertenece al equipo del hito es rechazado al enviar avance."""
        from django.test import Client

        from proyectos.models import Equipo
        proyecto, _, hito_general, otro_dev = escenario_individual
        dev_miembro = User.objects.create_user(
            username='dev_miembro', email='dev_miembro@test.jobdevs',
            nombre='Dev Miembro', rol='desarrollador', estado='activo',
            password='TestPass123!',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=dev_miembro,
            empresa=empresa_user, estado='activa',
        )
        equipo = Equipo.objects.create(nombre='Equipo X', proyecto=proyecto)
        equipo.miembros.set([dev_miembro])
        hito_equipo = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito de equipo',
            descripcion='Equipo X', estado='pendiente', equipo=equipo,
        )
        client = Client()
        client.login(username='dev_otro', password='TestPass123!')

        response = client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': hito_equipo.id,
                'descripcion': 'Intento fuera del equipo',
                'archivo_url': 'https://github.com/mrdylan/jobdevs/pull/12',
            },
            follow=True,
        )

        assert response.status_code == 200
        assert not Avance.objects.filter(
            proyecto=proyecto, entregable=hito_equipo
        ).exists()
        assert 'No eres miembro del equipo' in response.content.decode('utf-8')


class TestAvancesAjaxJsonErrors:
    """Regresión: endpoints AJAX de avances deben devolver JSON y no redirects HTML."""

    def test_ver_avances_ajax_sin_permiso_devuelve_json(
        self, db, empresa_user, dev_client
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Ajeno',
            descripcion='Desc',
            estado='en_desarrollo',
        )

        response = dev_client.get(
            reverse('ver_avances', args=[proyecto.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        assert response.status_code == 403
        data = response.json()
        assert data['ok'] is False
        assert data.get('error')

    def test_ver_avances_ajax_proyecto_inexistente_devuelve_json(
        self, db, dev_client
    ):
        response = dev_client.get(
            reverse('ver_avances', args=[999999]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        assert response.status_code == 404
        data = response.json()
        assert data['ok'] is False
        assert data.get('error')

    def test_registrar_avance_ajax_sin_hitos_pendientes_devuelve_json(
        self, db, empresa_user, desarrollador_user, dev_client
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Sin Hitos Pendientes',
            descripcion='Desc',
            estado='en_desarrollo',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='activa',
        )
        Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Completado',
            descripcion='Done',
            estado='completado',
            desarrollador=desarrollador_user,
        )

        response = dev_client.get(
            reverse('registrar_avance', args=[proyecto.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        assert response.status_code == 400
        data = response.json()
        assert data['ok'] is False
        assert data.get('error')


class TestAvancesHtmxPartials:
    """S6: Partials HTMX para ver_avances y registrar_avance en #jdmModal."""

    @pytest.fixture
    def escenario_htmx(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto <script>alert("xss")</script>',
            descripcion='Desc',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        hito = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito <b>Uno</b>',
            descripcion='Desc hito',
            estado='pendiente',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='activa',
        )
        avance = Avance.objects.create(
            proyecto=proyecto,
            entregable=hito,
            desarrollador=desarrollador_user,
            descripcion='Avance <img src=x onerror=alert(1)>',
            archivo_url='https://github.com/org/repo',
            estado='pendiente',
        )
        return proyecto, hito, avance

    def test_ver_avances_htmx_retorna_partial_con_progreso_y_xss_escapado(
        self, dev_client, escenario_htmx
    ):
        proyecto, _, _ = escenario_htmx
        response = dev_client.get(
            reverse('ver_avances', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'jdm-progress-header' in html
        assert 'jdm-advance-card' in html
        assert 'data-modal-title=' in html
        assert 'data-puede-registrar="true"' in html
        assert '<script>alert("xss")</script>' not in html
        assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;' in html
        assert '<img src=x onerror=alert(1)>' not in html
        assert '&lt;img src=x onerror=alert(1)&gt;' in html

    def test_ver_avances_htmx_sin_permiso_retorna_403_html(
        self, db, empresa_user, dev_client
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Privado HTMX',
            descripcion='Desc',
            estado='en_desarrollo',
        )
        response = dev_client.get(
            reverse('ver_avances', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 403
        html = response.content.decode('utf-8')
        assert 'jdm-error' in html
        assert 'No tienes permisos' in html

    def test_ver_avances_htmx_con_accept_json_preserva_json(
        self, dev_client, escenario_htmx
    ):
        proyecto, _, _ = escenario_htmx
        response = dev_client.get(
            reverse('ver_avances', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
            HTTP_ACCEPT='application/json',
        )
        assert response.status_code == 200
        assert response['Content-Type'].startswith('application/json')
        data = response.json()
        assert data['ok'] is True
        assert data['proyecto']['id'] == proyecto.id

    def test_registrar_avance_htmx_get_retorna_partial_formulario(
        self, dev_client, escenario_htmx
    ):
        proyecto, hito, _ = escenario_htmx
        response = dev_client.get(
            reverse('registrar_avance', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="jdmFormAvance"' in html
        assert 'hx-post=' in html
        assert 'hx-target="#jdmBody"' in html
        assert f'value="{hito.id}"' in html
        assert '&lt;b&gt;Uno&lt;/b&gt;' in html

    def test_registrar_avance_htmx_post_error_rerenderiza_partial(
        self, dev_client, escenario_htmx
    ):
        proyecto, hito, _ = escenario_htmx
        avances_antes = Avance.objects.filter(proyecto=proyecto).count()
        response = dev_client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': str(hito.id),
                'descripcion': '',
                'archivo_url': '',
            },
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="jdmFormAvance"' in html
        assert 'Debes ingresar una descripción detallada' in html
        assert Avance.objects.filter(proyecto=proyecto).count() == avances_antes

    def test_registrar_avance_htmx_post_exito_emite_hx_trigger(
        self, dev_client, escenario_htmx
    ):
        import json
        proyecto, hito, avance_previo = escenario_htmx
        # M-03: un hito no admite dos avances activos simultáneos; marcar el previo como rechazado para reentrega
        avance_previo.estado = 'rechazado'
        avance_previo.save(update_fields=['estado'])
        response = dev_client.post(
            reverse('registrar_avance', args=[proyecto.id]),
            {
                'entregable_id': str(hito.id),
                'descripcion': 'Implementación completa vía HTMX',
                'archivo_url': 'https://github.com/org/repo/pull/42',
            },
            HTTP_HX_REQUEST='true',
        )
        assert response.status_code == 200
        assert 'HX-Trigger' in response
        triggers = json.loads(response['HX-Trigger'])
        assert triggers['jobdevs:toast']['tipo'] == 'success'
        assert 'jobdevs:avance-registrado' in triggers
        assert Avance.objects.filter(
            proyecto=proyecto, descripcion='Implementación completa vía HTMX'
        ).exists()

    def test_registrar_avance_htmx_con_accept_json_preserva_json(
        self, dev_client, escenario_htmx
    ):
        proyecto, _, _ = escenario_htmx
        response = dev_client.get(
            reverse('registrar_avance', args=[proyecto.id]),
            HTTP_HX_REQUEST='true',
            HTTP_ACCEPT='application/json',
        )
        assert response.status_code == 200
        assert response['Content-Type'].startswith('application/json')
        data = response.json()
        assert data['ok'] is True
        assert 'hitos_pendientes' in data


class TestRevisarAvanceHTMX:
    """S3: Revisión de avances vía HTMX (lista y tarjeta inline) preservando redirects."""

    @pytest.fixture
    def escenario_revisar_htmx(self, db, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Revisión HTMX',
            descripcion='Desc',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        Contratacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            empresa=empresa_user,
            estado='activa',
        )
        hito1 = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Revisión 1',
            descripcion='Primero',
            estado='en_revision',
        )
        Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Revisión 2',
            descripcion='Segundo',
            estado='pendiente',
        )
        avance = Avance.objects.create(
            proyecto=proyecto,
            entregable=hito1,
            desarrollador=desarrollador_user,
            descripcion='Entrega lista para revisión HTMX',
            estado='pendiente',
        )
        return proyecto, hito1, avance

    def test_revisar_avance_htmx_aceptar_lista_retorna_partial_y_toast(
        self, auth_client, escenario_revisar_htmx
    ):
        import json

        proyecto, hito1, avance = escenario_revisar_htmx
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Excelente trabajo'},
            HTTP_HX_REQUEST='true',
            HTTP_HX_TARGET='avancesRevisionWrap',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="avancesRevisionWrap"' in html
        assert 'Excelente trabajo' in html
        assert 'HX-Trigger' in response
        triggers = json.loads(response['HX-Trigger'])
        assert triggers['jobdevs:toast']['tipo'] == 'success'
        avance.refresh_from_db()
        hito1.refresh_from_db()
        assert avance.estado == 'aceptado'
        assert hito1.estado == 'completado'

    def test_revisar_avance_htmx_rechazar_sin_comentario_retorna_toast_error(
        self, auth_client, escenario_revisar_htmx
    ):
        import json

        _, _, avance = escenario_revisar_htmx
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'rechazar', 'comentario': ''},
            HTTP_HX_REQUEST='true',
            HTTP_HX_TARGET='avancesRevisionWrap',
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert 'id="avancesRevisionWrap"' in html
        assert 'HX-Trigger' in response
        triggers = json.loads(response['HX-Trigger'])
        assert triggers['jobdevs:toast']['tipo'] == 'error'
        avance.refresh_from_db()
        assert avance.estado == 'pendiente'

    def test_revisar_avance_htmx_inline_aceptar_retorna_tarjeta_estado_y_toast(
        self, auth_client, escenario_revisar_htmx
    ):
        import json

        _, hito1, avance = escenario_revisar_htmx
        target_id = f'avance-inline-inicio-{avance.id}'
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'Aprobado inline'},
            HTTP_HX_REQUEST='true',
            HTTP_HX_TARGET=target_id,
        )
        assert response.status_code == 200
        html = response.content.decode('utf-8')
        assert '<!DOCTYPE html>' not in html
        assert f'id="{target_id}"' in html
        assert '<form' not in html
        assert hito1.titulo in html
        assert 'HX-Trigger' in response
        triggers = json.loads(response['HX-Trigger'])
        assert triggers['jobdevs:toast']['tipo'] == 'success'
        avance.refresh_from_db()
        assert avance.estado == 'aceptado'

    def test_revisar_avance_htmx_inline_rechazar_sin_comentario_no_reemplaza_tarjeta(
        self, auth_client, escenario_revisar_htmx
    ):
        import json

        _, _, avance = escenario_revisar_htmx
        target_id = f'avance-inline-desarrollo-{avance.id}'
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'rechazar', 'comentario': '   '},
            HTTP_HX_REQUEST='true',
            HTTP_HX_TARGET=target_id,
        )
        assert response.status_code == 200
        assert response.get('HX-Reswap') == 'none'
        assert 'HX-Trigger' in response
        triggers = json.loads(response['HX-Trigger'])
        assert triggers['jobdevs:toast']['tipo'] == 'error'
        avance.refresh_from_db()
        assert avance.estado == 'pendiente'

    def test_revisar_avance_sin_htmx_preserva_redirect(
        self, auth_client, escenario_revisar_htmx
    ):
        _, _, avance = escenario_revisar_htmx
        response = auth_client.post(
            reverse('revisar_avance', args=[avance.id]),
            {'accion': 'aceptar', 'comentario': 'OK sin HTMX'},
        )
        assert response.status_code == 302
        avance.refresh_from_db()
        assert avance.estado == 'aceptado'





@pytest.mark.django_db
class TestEvidenciaR2:
    """La evidencia en R2 se persiste por clave; la URL se firma bajo demanda."""

    @pytest.fixture
    def escenario(self, empresa_user, desarrollador_user):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user, titulo='Proyecto R2', descripcion='D',
            tipo_solucion='sitio_web', estado='en_desarrollo',
        )
        entregable = Entregable.objects.create(
            proyecto=proyecto, titulo='Hito R2', descripcion='Desc', estado='pendiente',
        )
        Contratacion.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user,
            empresa=empresa_user, estado='activa',
        )
        return proyecto, entregable

    def _post(self, dev_client, proyecto, entregable, **extra):
        data = {
            'entregable_id': str(entregable.id),
            'descripcion': 'Avance con evidencia en R2',
        }
        data.update(extra)
        return dev_client.post(reverse('registrar_avance', args=[proyecto.id]), data)

    def test_persiste_la_clave_y_no_la_url_prefirmada(self, dev_client, desarrollador_user, escenario):
        proyecto, entregable = escenario
        clave = f'avances/evidencias/{desarrollador_user.id}/abc123_entrega.pdf'

        with mock.patch(
            'usuarios.services_storage.generar_url_descarga_prefirmada',
            return_value='https://r2.test/firmada?sig=1',
        ) as firmar:
            response = self._post(dev_client, proyecto, entregable, r2_file_key=clave)
            avance = Avance.objects.get(entregable=entregable)

            assert response.status_code == 302
            assert avance.archivo_r2_key == clave
            assert not avance.archivo_url
            firmar.assert_not_called()

            # La URL se resuelve en cada consulta, con una firma nueva.
            assert avance.evidencia_url == 'https://r2.test/firmada?sig=1'
            assert firmar.call_count == 1

    def test_evidencia_url_usa_enlace_externo_sin_clave_r2(self, desarrollador_user, escenario):
        proyecto, entregable = escenario
        avance = Avance.objects.create(
            proyecto=proyecto, desarrollador=desarrollador_user, entregable=entregable,
            descripcion='x', archivo_url='https://github.com/org/repo',
        )
        assert avance.evidencia_url == 'https://github.com/org/repo'

    def test_ignora_el_binario_multipart_cuando_viene_clave_r2(self, dev_client, desarrollador_user, escenario, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        proyecto, entregable = escenario
        clave = f'avances/evidencias/{desarrollador_user.id}/abc123_entrega.pdf'
        binario = SimpleUploadedFile('entrega.pdf', b'%PDF-1.4 contenido', content_type='application/pdf')

        response = self._post(
            dev_client, proyecto, entregable, r2_file_key=clave, archivo_adjunto=binario,
        )
        avance = Avance.objects.get(entregable=entregable)

        assert response.status_code == 302
        assert not avance.archivo_adjunto
        assert list(tmp_path.rglob('*.pdf')) == []

    @pytest.mark.parametrize('clave', [
        'soportes/dev/abc_documento.pdf',
        'avances/evidencias/999999/abc_ajeno.pdf',
        'avances/evidencias/{uid}/../../soportes/x.pdf',
        'avances/evidencias/{uid}/',
    ])
    def test_rechaza_claves_fuera_del_espacio_del_usuario(self, dev_client, desarrollador_user, escenario, clave):
        proyecto, entregable = escenario
        clave = clave.format(uid=desarrollador_user.id)

        response = self._post(dev_client, proyecto, entregable, r2_file_key=clave)

        assert response.status_code == 200
        assert 'La clave del archivo subido a almacenamiento no es válida.' in response.content.decode('utf-8')
        assert not Avance.objects.filter(entregable=entregable).exists()
