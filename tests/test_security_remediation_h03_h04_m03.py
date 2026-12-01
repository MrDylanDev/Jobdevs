"""Pruebas TDD de remediación H-03 (contrato), H-04 (hitos/disputa) y M-03 (avances)."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from avances.models import Avance
from contrataciones.models import Contratacion, ContratoDigital
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto

pytestmark = pytest.mark.django_db


class TestH03EdicionContratoVsFirmaConcurrente:
    def test_edicion_obsoleta_no_sobrescribe_firma_concurrente(
        self, auth_client, empresa_user, desarrollador_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto H03',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='publicado',
            vacantes=1,
        )
        postulacion = Postulacion.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            estado='en_negociacion',
        )
        contrato = ContratoDigital.objects.create(
            postulacion=postulacion,
            monto=Decimal('1000.00'),
            moneda='COP',
            forma_pago='por_hito',
            medio_pago='transferencia',
            estado='borrador',
        )

        original_atomic = transaction.atomic
        firmo_en_carrera = {'done': False}

        def atomic_con_firma_concurrente(*args, **kwargs):
            if not firmo_en_carrera['done']:
                firmo_en_carrera['done'] = True
                # Simula firma concurrente del desarrollador comprometida antes del lock de edición
                c_db = ContratoDigital.objects.get(pk=contrato.pk)
                c_db.firmado_desarrollador = True
                c_db.fecha_firma_desarrollador = timezone.now()
                c_db.estado = 'pendiente_firma'
                c_db.hash_documento = c_db.calcular_hash_documento()
                c_db.hash_contrato = c_db.calcular_hash()
                c_db.save()
            return original_atomic(*args, **kwargs)

        url = reverse('ver_contrato_digital', args=[contrato.id])
        with patch('contrataciones.views.contrato_digital_views.transaction.atomic', side_effect=atomic_con_firma_concurrente):
            resp = auth_client.post(
                url,
                {
                    'monto': '9999.00',
                    'moneda': 'USD',
                    'forma_pago': 'mensual',
                    'medio_pago': 'efectivo',
                    'comentarios_adicionales': 'Alteración obsoleta',
                },
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )

        assert resp.status_code in (400, 409)
        contrato.refresh_from_db()
        assert contrato.firmado_desarrollador is True
        assert contrato.estado == 'pendiente_firma'
        assert contrato.hash_documento
        assert contrato.hash_contrato
        assert contrato.monto == Decimal('1000.00')
        assert contrato.moneda == 'COP'


class TestH04MutacionHitosVsDisputaConcurrente:
    def test_crear_hito_revalida_estado_proyecto_bajo_lock(
        self, auth_client, empresa_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto H04 Crear',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )

        orig_get_object = __import__('proyectos.views.hitos_equipos_views', fromlist=['get_object_or_404']).get_object_or_404

        def get_y_disputar(klass, *args, **kwargs):
            obj = orig_get_object(klass, *args, **kwargs)
            if isinstance(obj, Proyecto):
                # Simula apertura concurrente de disputa tras la lectura inicial
                Proyecto.objects.filter(pk=obj.pk).update(estado='en_disputa')
            return obj

        with patch('proyectos.views.hitos_equipos_views.get_object_or_404', side_effect=get_y_disputar):
            auth_client.post(
                reverse('gestionar_hitos', args=[proyecto.id]),
                {'titulo': 'Hito en carrera', 'descripcion': 'No debe crearse'},
            )

        assert not Entregable.objects.filter(proyecto=proyecto, titulo='Hito en carrera').exists()

    def test_eliminar_hito_revalida_estado_proyecto_bajo_lock(
        self, auth_client, empresa_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto H04 Eliminar',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        hito = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Protegido',
            descripcion='No debe borrarse en disputa',
            estado='pendiente',
        )

        orig_get_object = __import__('proyectos.views.hitos_equipos_views', fromlist=['get_object_or_404']).get_object_or_404

        def get_y_disputar(klass, *args, **kwargs):
            obj = orig_get_object(klass, *args, **kwargs)
            if isinstance(obj, Entregable):
                Proyecto.objects.filter(pk=obj.proyecto_id).update(estado='en_disputa')
            return obj

        with (
            patch('proyectos.views.hitos_equipos_views.get_object_or_404', side_effect=get_y_disputar),
            patch.object(
                Proyecto.objects, 'select_for_update', wraps=Proyecto.objects.select_for_update
            ) as spy_lock,
        ):
            auth_client.post(reverse('eliminar_hito', args=[hito.id]))

        assert spy_lock.called
        assert Entregable.objects.filter(pk=hito.pk).exists()


class TestM03DobleAvanceConcurrenteYConstraint:
    def test_registrar_avance_revalida_entregable_bajo_lock(
        self, dev_client, empresa_user, desarrollador_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto M03',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        hito = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito M03',
            descripcion='D',
            estado='pendiente',
        )
        Contratacion.objects.create(
            empresa=empresa_user,
            desarrollador=desarrollador_user,
            proyecto=proyecto,
            estado='activa',
        )

        from avances import views as avances_views

        original_servicio = avances_views.registrar_avance_proyecto
        carrera = {'done': False}

        def servicio_con_avance_concurrente(*args, **kwargs):
            if not carrera['done']:
                carrera['done'] = True
                # Simula otro avance concurrente ya registrado sobre el mismo hito
                Avance.objects.create(
                    proyecto=proyecto,
                    desarrollador=desarrollador_user,
                    entregable=hito,
                    descripcion='Avance previo ganador',
                    estado='pendiente',
                )
                Entregable.objects.filter(pk=hito.pk).update(estado='en_revision')
            return original_servicio(*args, **kwargs)

        with patch(
            'avances.views.registrar_avance_proyecto', side_effect=servicio_con_avance_concurrente
        ):
            resp = dev_client.post(
                reverse('registrar_avance', args=[proyecto.id]),
                {
                    'entregable_id': str(hito.id),
                    'descripcion': 'Segundo avance concurrente',
                },
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )

        assert resp.status_code == 400
        assert Avance.objects.filter(entregable=hito, estado='pendiente').count() == 1

    def test_constraint_unico_activo_permite_reentrega_tras_rechazo(
        self, empresa_user, desarrollador_user
    ):
        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto M03 Constraint',
            descripcion='D',
            tipo_solucion='sitio_web',
            estado='en_desarrollo',
        )
        hito = Entregable.objects.create(
            proyecto=proyecto,
            titulo='Hito Unico',
            descripcion='D',
            estado='pendiente',
        )
        primero = Avance.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            entregable=hito,
            descripcion='Entrega 1',
            estado='pendiente',
        )
        # Segundo pendiente en el mismo hito debe fallar por constraint de BD
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Avance.objects.create(
                    proyecto=proyecto,
                    desarrollador=desarrollador_user,
                    entregable=hito,
                    descripcion='Entrega duplicada',
                    estado='pendiente',
                )

        # Tras rechazar el primero, la reentrega debe ser permitida
        primero.estado = 'rechazado'
        primero.save(update_fields=['estado'])
        reentrega = Avance.objects.create(
            proyecto=proyecto,
            desarrollador=desarrollador_user,
            entregable=hito,
            descripcion='Reentrega tras rechazo',
            estado='pendiente',
        )
        assert reentrega.pk is not None
