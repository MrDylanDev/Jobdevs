from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

User = get_user_model()


class TestAdminMetricasUsuariosSCRUM226:
    """SCRUM-226 (RF 1.3.1): métricas de usuarios inactivos y suspendidos."""

    def test_dashboard_admin_expone_metricas_inactivos_y_suspendidos(self, admin_client, db):
        """El contexto incluye los conteos de usuarios inactivos y suspendidos."""
        User.objects.create_user(
            username='inactivo_metric', email='inactivo@test.jobdevs',
            nombre='Inactivo Metric', rol='desarrollador',
            estado='inactivo', password='TestPass123!',
        )
        User.objects.create_user(
            username='suspendido_metric', email='suspendido@test.jobdevs',
            nombre='Suspendido Metric', rol='empresa',
            estado='suspendido', password='TestPass123!',
        )

        response = admin_client.get(reverse('dashboard_admin'))

        assert response.status_code == 200
        assert response.context['usuarios_inactivos'] == 1
        assert response.context['usuarios_suspendidos'] == 1

    def test_dashboard_admin_total_usuarios_preservado_con_metricas(self, admin_client, empresa_user, desarrollador_user):
        """Las nuevas métricas no alteran el cálculo de total_usuarios (empresas + devs activos)."""
        inactivo = User.objects.create_user(
            username='inactivo_preserva', email='inactivop@test.jobdevs',
            nombre='Inactivo Preserva', rol='desarrollador',
            estado='inactivo', password='TestPass123!',
        )
        inactivo.is_active = False
        inactivo.save()

        response = admin_client.get(reverse('dashboard_admin'))

        assert response.context['total_usuarios'] == 2
        assert response.context['usuarios_inactivos'] == 1

    def test_template_muestra_metricas_de_usuarios(self, admin_client, db):
        """El grid de métricas incluye tarjetas identificables de inactivos y suspendidos."""
        content = admin_client.get(reverse('dashboard_admin')).content.decode()

        assert 'data-testid="metric-usuarios-inactivos"' in content
        assert 'data-testid="metric-usuarios-suspendidos"' in content


class TestAdminFiltroFechaRegistroSCRUM226:
    """SCRUM-226 (RF 1.3.3): filtro por rango de fecha de registro."""

    def _crear_usuario_con_registro(self, username, fecha):
        user = User.objects.create_user(
            username=username, email=f'{username}@test.jobdevs',
            nombre=username.replace('_', ' ').title(), rol='desarrollador',
            password='TestPass123!',
        )
        User.objects.filter(id=user.id).update(date_joined=fecha)
        return user

    def test_dashboard_admin_filtra_por_fecha_desde(self, admin_client, db):
        """fecha_desde excluye usuarios registrados antes del rango."""
        self._crear_usuario_con_registro('viejo_desde', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('nuevo_desde', timezone.now() - timedelta(days=1))

        desde = (timezone.now() - timedelta(days=10)).date().isoformat()
        response = admin_client.get(reverse('dashboard_admin') + f'?fecha_desde={desde}')

        assert response.status_code == 200
        usernames = [u.username for u in response.context['usuarios_todos']]
        assert 'nuevo_desde' in usernames
        assert 'viejo_desde' not in usernames
        assert response.context['fecha_desde'] == desde

    def test_dashboard_admin_filtra_por_fecha_hasta(self, admin_client, db):
        """fecha_hasta excluye usuarios registrados después del rango."""
        self._crear_usuario_con_registro('viejo_hasta', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('nuevo_hasta', timezone.now() - timedelta(days=1))

        hasta = (timezone.now() - timedelta(days=10)).date().isoformat()
        response = admin_client.get(reverse('dashboard_admin') + f'?fecha_hasta={hasta}')

        assert response.status_code == 200
        usernames = [u.username for u in response.context['usuarios_todos']]
        assert 'viejo_hasta' in usernames
        assert 'nuevo_hasta' not in usernames
        assert response.context['fecha_hasta'] == hasta

    def test_dashboard_admin_rango_de_fechas_combinado(self, admin_client, db):
        """fecha_desde y fecha_hasta delimitan un rango inclusivo de registros."""
        self._crear_usuario_con_registro('fuera_rango', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('dentro_rango', timezone.now() - timedelta(days=10))

        desde = (timezone.now() - timedelta(days=20)).date().isoformat()
        hasta = (timezone.now() - timedelta(days=5)).date().isoformat()
        response = admin_client.get(
            reverse('dashboard_admin') + f'?fecha_desde={desde}&fecha_hasta={hasta}'
        )

        usernames = [u.username for u in response.context['usuarios_todos']]
        assert 'dentro_rango' in usernames
        assert 'fuera_rango' not in usernames

    def test_template_incluye_controles_de_fecha_de_registro(self, admin_client, db):
        """Los filtros de fecha exponen sus inputs y las filas llevan data-fecha-registro."""
        content = admin_client.get(reverse('dashboard_admin')).content.decode()

        assert 'data-testid="filtro-fecha-desde"' in content
        assert 'data-testid="filtro-fecha-hasta"' in content
        assert 'name="fecha_desde"' in content
        assert 'name="fecha_hasta"' in content
        assert 'data-fecha-registro=' in content

    def test_boton_aplicar_filtro_fecha_no_recarga_pagina(self, admin_client, db):
        """El botón Aplicar del filtro Registro no debe enviar el formulario ni recargar la página."""
        content = admin_client.get(reverse('dashboard_admin')).content.decode()

        assert 'data-testid="btn-aplicar-fecha-registro"' in content
        assert 'type="button" class="btn btn-secondary btn-sm" data-testid="btn-aplicar-fecha-registro" data-call="filterUsers"' in content
        assert 'data-submit-call="filterUsers" data-prevent="true"' in content

    def test_api_usuarios_filtra_por_fecha_desde(self, admin_client, db):
        """api_usuarios respeta el parámetro fecha_desde."""
        self._crear_usuario_con_registro('api_viejo_desde', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('api_nuevo_desde', timezone.now() - timedelta(days=1))

        desde = (timezone.now() - timedelta(days=10)).date().isoformat()
        response = admin_client.get(reverse('api_usuarios') + f'?fecha_desde={desde}')

        assert response.status_code == 200
        usernames = {u['username'] for u in response.json()}
        assert 'api_nuevo_desde' in usernames
        assert 'api_viejo_desde' not in usernames

    def test_api_usuarios_filtra_por_fecha_hasta(self, admin_client, db):
        """api_usuarios respeta el parámetro fecha_hasta."""
        self._crear_usuario_con_registro('api_viejo_hasta', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('api_nuevo_hasta', timezone.now() - timedelta(days=1))

        hasta = (timezone.now() - timedelta(days=10)).date().isoformat()
        response = admin_client.get(reverse('api_usuarios') + f'?fecha_hasta={hasta}')

        assert response.status_code == 200
        usernames = {u['username'] for u in response.json()}
        assert 'api_viejo_hasta' in usernames
        assert 'api_nuevo_hasta' not in usernames

    def test_api_usuarios_rango_de_fechas_combinado(self, admin_client, db):
        """api_usuarios combina fecha_desde y fecha_hasta."""
        self._crear_usuario_con_registro('api_fuera_rango', timezone.now() - timedelta(days=60))
        self._crear_usuario_con_registro('api_dentro_rango', timezone.now() - timedelta(days=10))

        desde = (timezone.now() - timedelta(days=20)).date().isoformat()
        hasta = (timezone.now() - timedelta(days=5)).date().isoformat()
        response = admin_client.get(
            reverse('api_usuarios') + f'?fecha_desde={desde}&fecha_hasta={hasta}'
        )

        usernames = {u['username'] for u in response.json()}
        assert 'api_dentro_rango' in usernames
        assert 'api_fuera_rango' not in usernames


class TestAdminModoVerificacionSenaSCRUM311:
    """SCRUM-311: el panel expone el mecanismo oficial de verificación SENA."""

    def test_dashboard_admin_expone_modo_padron_oficial(self, admin_client, db):
        """Sin SENA_API_URL el mecanismo activo es el padrón institucional local."""
        response = admin_client.get(reverse('dashboard_admin'))

        assert response.status_code == 200
        assert response.context['sena_modo_verificacion'] == 'padron_oficial'
        assert not response.context['sena_api_url']

    @override_settings(SENA_API_URL='https://sofia.sena.edu.co/api')
    def test_dashboard_admin_expone_modo_pasarela_externa(self, admin_client, db):
        """Con SENA_API_URL configurada el mecanismo activo es la pasarela externa."""
        response = admin_client.get(reverse('dashboard_admin'))

        assert response.context['sena_modo_verificacion'] == 'pasarela_externa'
        assert response.context['sena_api_url'] == 'https://sofia.sena.edu.co/api'

    def test_template_oculta_banner_modo_verificacion_sena(self, admin_client, db):
        """La sección de fichas SENA no muestra el banner redundante de modo de verificación."""
        content = admin_client.get(reverse('dashboard_admin')).content.decode()

        assert 'data-testid="badge-modo-verificacion-sena"' not in content
        assert 'fichasSenaSection' in content


class TestAdminExcepcionesFichaSenaSCRUM225:
    """SCRUM-225 (RF 9.1.2): gestión de excepciones individuales a la lista blanca SENA."""

    def _crear_excepcion(self, admin_user, perfil, numero_ficha='3000123',
                         activa=True, fecha_expiracion=None):
        from usuarios.models import ExcepcionFichaSena
        return ExcepcionFichaSena.objects.create(
            desarrollador=perfil,
            numero_ficha=numero_ficha,
            justificacion='Caso especial aprobado por coordinación académica.',
            autorizado_por=admin_user,
            activa=activa,
            fecha_expiracion=fecha_expiracion,
        )

    def test_admin_crea_excepcion(self, admin_client, admin_user, desarrollador_user):
        """El administrador registra una excepción con vigencia y queda auditada."""
        from logs.models import LogAuditoria
        from usuarios.models import ExcepcionFichaSena

        perfil = desarrollador_user.perfil_desarrollador
        response = admin_client.post(reverse('admin_crear_excepcion_ficha_sena'), {
            'desarrollador_id': perfil.id,
            'numero_ficha': ' 3000-123 ',
            'justificacion': 'Ficha pendiente de cargue en SOFIA Plus.',
            'dias_vigencia': '30',
        })

        assert response.status_code == 302
        assert response.url == reverse('dashboard_admin') + '?section=fichasSenaSection'
        excepcion = ExcepcionFichaSena.objects.get(desarrollador=perfil)
        assert excepcion.numero_ficha == '3000123'
        assert excepcion.activa is True
        assert excepcion.autorizado_por == admin_user
        assert excepcion.fecha_expiracion is not None
        assert excepcion.fecha_expiracion > timezone.now()
        assert LogAuditoria.objects.filter(
            tabla_afectada='excepciones_ficha_sena', registro_id=excepcion.id
        ).exists()

    def test_admin_crea_excepcion_sin_vigencia(self, admin_client, desarrollador_user):
        """Sin dias_vigencia la excepción queda sin fecha de expiración."""
        from usuarios.models import ExcepcionFichaSena

        perfil = desarrollador_user.perfil_desarrollador
        response = admin_client.post(reverse('admin_crear_excepcion_ficha_sena'), {
            'desarrollador_id': perfil.id,
            'numero_ficha': '3000456',
            'justificacion': 'Excepción permanente aprobada por el comité.',
        })

        assert response.status_code == 302
        excepcion = ExcepcionFichaSena.objects.get(numero_ficha='3000456')
        assert excepcion.fecha_expiracion is None

    def test_admin_no_crea_excepcion_sin_desarrollador_valido(self, admin_client, db):
        """Un desarrollador inexistente no genera excepción."""
        from usuarios.models import ExcepcionFichaSena

        response = admin_client.post(reverse('admin_crear_excepcion_ficha_sena'), {
            'desarrollador_id': '999999',
            'numero_ficha': '3000789',
            'justificacion': 'Justificación válida.',
        })

        assert response.status_code == 302
        assert not ExcepcionFichaSena.objects.exists()

    def test_no_admin_no_puede_crear_excepcion(self, auth_client, desarrollador_user):
        """Un usuario no administrador recibe 403 y no se crea la excepción."""
        from usuarios.models import ExcepcionFichaSena

        perfil = desarrollador_user.perfil_desarrollador
        response = auth_client.post(reverse('admin_crear_excepcion_ficha_sena'), {
            'desarrollador_id': perfil.id,
            'numero_ficha': '3000123',
            'justificacion': 'Intento no autorizado.',
        })

        assert response.status_code == 403
        assert not ExcepcionFichaSena.objects.exists()

    def test_admin_revoca_excepcion(self, admin_client, admin_user, desarrollador_user):
        """Revocar desactiva la excepción y registra auditoría."""
        from logs.models import LogAuditoria

        excepcion = self._crear_excepcion(admin_user, desarrollador_user.perfil_desarrollador)
        response = admin_client.post(
            reverse('admin_revocar_excepcion_ficha_sena', args=[excepcion.id])
        )

        assert response.status_code == 302
        assert response.url == reverse('dashboard_admin') + '?section=fichasSenaSection'
        excepcion.refresh_from_db()
        assert excepcion.activa is False
        assert LogAuditoria.objects.filter(
            tabla_afectada='excepciones_ficha_sena', registro_id=excepcion.id
        ).exists()

    def test_no_admin_no_puede_revocar_excepcion(self, admin_client, auth_client,
                                                 admin_user, desarrollador_user):
        """Un usuario no administrador no puede revocar excepciones."""
        excepcion = self._crear_excepcion(admin_user, desarrollador_user.perfil_desarrollador)

        response = auth_client.post(
            reverse('admin_revocar_excepcion_ficha_sena', args=[excepcion.id])
        )

        assert response.status_code == 403
        excepcion.refresh_from_db()
        assert excepcion.activa is True

    def test_dashboard_expone_excepciones_en_contexto(self, admin_client, admin_user,
                                                      desarrollador_user):
        """El dashboard expone las excepciones y su total en el contexto."""
        excepcion = self._crear_excepcion(admin_user, desarrollador_user.perfil_desarrollador)

        response = admin_client.get(reverse('dashboard_admin'))

        assert response.status_code == 200
        assert response.context['total_excepciones_fichas_sena'] == 1
        assert list(response.context['excepciones_fichas_sena']) == [excepcion]

    def test_template_renderiza_tabla_de_excepciones(self, admin_client, admin_user,
                                                     desarrollador_user):
        """La sección de fichas SENA incluye la tabla de excepciones."""
        excepcion = self._crear_excepcion(admin_user, desarrollador_user.perfil_desarrollador)

        content = admin_client.get(reverse('dashboard_admin')).content.decode()

        assert 'data-testid="tabla-excepciones-sena"' in content
        assert excepcion.numero_ficha in content
        assert reverse('admin_crear_excepcion_ficha_sena') in content


class TestVisorLogsTecnicosTemplate:
    """El panel admin ya no expone el visor de logs técnicos del servidor."""

    def test_dashboard_oculta_visor_logs_tecnicos(self, admin_client):
        response = admin_client.get(reverse('dashboard_admin'))
        assert response.status_code == 200
        contenido = response.content.decode('utf-8')
        assert 'logsTecnicosSection' not in contenido
        assert 'data-testid="visor-logs-tecnicos"' not in contenido


@pytest.mark.django_db
class TestProteccionPermisosAdmin:
    """Un admin no puede auto-suspenderse ni gestionar otros admins salvo que sea superuser."""

    def test_admin_no_puede_suspenderse_a_si_mismo(self, admin_client, admin_user):
        response = admin_client.post(reverse('admin_toggle_usuario', args=[admin_user.id]))
        assert response.status_code == 302
        admin_user.refresh_from_db()
        assert admin_user.is_active is True
        assert admin_user.estado == 'activo'

    def test_admin_comun_no_puede_suspender_otro_admin(self, client):
        admin_comun = User.objects.create_user(
            username='admin_comun_1', email='ac1@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        otro_admin = User.objects.create_user(
            username='admin_comun_2', email='ac2@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        client.force_login(admin_comun)
        response = client.post(reverse('admin_toggle_usuario', args=[otro_admin.id]))
        assert response.status_code == 302
        otro_admin.refresh_from_db()
        assert otro_admin.is_active is True

    def test_admin_si_puede_suspender_desarrollador(self, client):
        admin_comun = User.objects.create_user(
            username='admin_ok_1', email='aok1@test.jobdevs',
            password='Password123!', rol='administrador',
        )
        dev_target = User.objects.create_user(
            username='dev_target_1', email='dt1@test.jobdevs',
            password='Password123!', rol='desarrollador',
        )
        client.force_login(admin_comun)
        response = client.post(reverse('admin_toggle_usuario', args=[dev_target.id]))
        assert response.status_code == 302
        dev_target.refresh_from_db()
        assert dev_target.is_active is False

    def test_admin_comun_no_puede_eliminar_otro_admin(self, client):
        admin_comun = User.objects.create_user(
            username='admin_del_1', email='ad1@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        otro_admin = User.objects.create_user(
            username='admin_del_2', email='ad2@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        client.force_login(admin_comun)
        response = client.delete(reverse('api_eliminar_usuario', args=[otro_admin.id]))
        assert response.status_code == 403
        assert User.objects.filter(id=otro_admin.id).exists()

    def test_admin_comun_no_puede_editar_otro_admin(self, client):
        import json as _json
        admin_comun = User.objects.create_user(
            username='admin_upd_1', email='au1@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        otro_admin = User.objects.create_user(
            username='admin_upd_2', email='au2@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        client.force_login(admin_comun)
        response = client.put(
            reverse('api_actualizar_usuario', args=[otro_admin.id]),
            data=_json.dumps({'nombre': 'Hackeado'}),
            content_type='application/json',
        )
        assert response.status_code == 403
        otro_admin.refresh_from_db()
        assert otro_admin.nombre != 'Hackeado'

    def test_bulk_toggle_no_suspende_propio_ni_otros_admins(self, client):
        import json as _json
        admin_comun = User.objects.create_user(
            username='admin_blk_1', email='ab1@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        otro_admin = User.objects.create_user(
            username='admin_blk_2', email='ab2@test.jobdevs',
            password='Password123!', rol='administrador', is_superuser=False,
        )
        client.force_login(admin_comun)
        response = client.post(
            reverse('api_bulk_toggle'),
            data=_json.dumps({'ids': [admin_comun.id, otro_admin.id], 'action': 'suspend'}),
            content_type='application/json',
        )
        assert response.status_code == 200
        admin_comun.refresh_from_db()
        otro_admin.refresh_from_db()
        assert admin_comun.is_active is True
        assert otro_admin.is_active is True

    def test_crear_empresa_valida_nit_con_algoritmo_dian(self, admin_client):
        import json as _json
        res_bad = admin_client.post(
            reverse('api_crear_usuario'),
            data=_json.dumps({
                'nombre': 'Empresa NIT Malo',
                'username': 'emp_nit_malo',
                'email': 'nitmalo@test.jobdevs',
                'identificacion': '899.999.034-9',
                'password': 'Password123!',
                'rol': 'empresa',
            }),
            content_type='application/json',
        )
        assert res_bad.status_code == 400
        assert not User.objects.filter(username='emp_nit_malo').exists()

        res_ok = admin_client.post(
            reverse('api_crear_usuario'),
            data=_json.dumps({
                'nombre': 'Empresa NIT Bueno',
                'username': 'emp_nit_bueno',
                'email': 'nitbueno@test.jobdevs',
                'identificacion': '899.999.034-1',
                'password': 'Password123!',
                'rol': 'empresa',
            }),
            content_type='application/json',
        )
        assert res_ok.status_code == 201
        assert User.objects.filter(username='emp_nit_bueno').exists()

    def test_crear_usuario_valida_y_sanitiza_cc_y_ti(self, admin_client):
        import json as _json
        res_bad_cc = admin_client.post(
            reverse('api_crear_usuario'),
            data=_json.dumps({
                'nombre': 'Dev CC Mala',
                'username': 'dev_cc_mala',
                'email': 'devccmala@test.jobdevs',
                'identificacion': '123',
                'password': 'Password123!',
                'rol': 'desarrollador',
            }),
            content_type='application/json',
        )
        assert res_bad_cc.status_code == 400
        assert 'error' in res_bad_cc.json()

        res_ok_cc = admin_client.post(
            reverse('api_crear_usuario'),
            data=_json.dumps({
                'nombre': 'Dev CC Buena',
                'username': 'dev_cc_buena',
                'email': 'devccbuena@test.jobdevs',
                'identificacion': '1.020.304.050',
                'password': 'Password123!',
                'rol': 'desarrollador',
            }),
            content_type='application/json',
        )
        assert res_ok_cc.status_code == 201
        assert User.objects.get(username='dev_cc_buena').identificacion == '1020304050'

        res_ok_ti = admin_client.post(
            reverse('api_crear_usuario'),
            data=_json.dumps({
                'nombre': 'Dev TI Buena',
                'username': 'dev_ti_buena',
                'email': 'devtibuena@test.jobdevs',
                'tipo_documento': 'ti',
                'identificacion': '1000234567',
                'password': 'Password123!',
                'rol': 'desarrollador',
            }),
            content_type='application/json',
        )
        assert res_ok_ti.status_code == 201
        assert User.objects.get(username='dev_ti_buena').identificacion == '1000234567'


class TestApiAuditoria:
    """Tests for admin audit log API, filters, pagination, CSV export, and UI controls."""

    def test_solo_administradores_acceden_a_api_auditoria(self, auth_client, dev_client, client):
        url = reverse('api_auditoria')
        assert client.get(url).status_code == 403
        assert auth_client.get(url).status_code == 403
        assert dev_client.get(url).status_code == 403

    def test_api_auditoria_filtra_pagina_y_expone_campos_detalle(self, admin_client, admin_user):
        from logs.models import LogAuditoria

        LogAuditoria.objects.create(
            usuario=admin_user,
            accion='Aprobó empresa Acme',
            tabla_afectada='perfiles_empresa',
            registro_id=42,
            valor_anterior='pendiente',
            valor_nuevo='verificada',
        )
        LogAuditoria.objects.create(
            usuario=None,
            accion='Depuración automática de notificaciones',
            tabla_afectada='notificaciones',
            registro_id=None,
            valor_anterior='',
            valor_nuevo='15 eliminadas',
        )

        # Listado paginado
        res = admin_client.get(reverse('api_auditoria'), {'limit': 1, 'page': 1})
        assert res.status_code == 200
        data = res.json()
        assert data['total'] >= 2
        assert data['total_pages'] >= 2
        assert data['page'] == 1
        assert len(data['logs']) == 1
        assert 'perfiles_empresa' in data['tablas']

        # Filtro por tabla y texto
        res_filt = admin_client.get(reverse('api_auditoria'), {'tabla': 'perfiles_empresa', 'q': 'Acme'})
        assert res_filt.status_code == 200
        logs = res_filt.json()['logs']
        assert len(logs) == 1
        assert logs[0]['registro_id'] == 42
        assert logs[0]['valor_anterior'] == 'pendiente'
        assert logs[0]['valor_nuevo'] == 'verificada'
        assert logs[0]['usuario'] == admin_user.username

        # Usuario null aparece como Sistema y se puede filtrar por "Sistema"
        res_sys = admin_client.get(reverse('api_auditoria'), {'usuario': 'Sistema'})
        assert res_sys.status_code == 200
        sys_logs = res_sys.json()['logs']
        assert any(l['usuario'] == 'Sistema' and l['tabla_afectada'] == 'notificaciones' for l in sys_logs)

        # Paginación inválida -> 400
        assert admin_client.get(reverse('api_auditoria'), {'page': '0'}).status_code == 400
        assert admin_client.get(reverse('api_auditoria'), {'limit': 'abc'}).status_code == 400

    def test_api_auditoria_exporta_csv_y_neutraliza_formulas(self, admin_client, admin_user):
        from logs.models import LogAuditoria

        LogAuditoria.objects.create(
            usuario=admin_user,
            accion='=CMD("calc")',
            tabla_afectada='usuarios',
            registro_id=7,
            valor_anterior='activo',
            valor_nuevo='inactivo',
        )

        res = admin_client.get(reverse('api_auditoria'), {'export': 'csv', 'tabla': 'usuarios'})
        assert res.status_code == 200
        assert 'text/csv' in res['Content-Type']
        assert 'attachment; filename="auditoria.csv"' in res['Content-Disposition']
        body = res.content.decode('utf-8-sig')
        assert 'ID,Usuario,Acción,Tabla,Registro ID,Valor Anterior,Valor Nuevo,Fecha y Hora' in body
        assert "'=CMD(" in body

    def test_dashboard_admin_renderiza_controles_auditoria_y_fechas_chats(self, admin_client):
        res = admin_client.get(reverse('dashboard_admin'))
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="auditLogsForm"' in html
        assert 'id="auditLogDetailModal"' in html
        assert 'id="auditExportCsvBtn"' not in html
        assert 'id="auditChatsNoticeModal"' in html
        assert 'name="fecha_desde"' in html
        assert 'name="fecha_hasta"' in html

    def test_api_auditoria_filtra_por_rango_fechas_y_filtros_combinados(self, admin_client, admin_user, empresa_user):
        from logs.models import LogAuditoria

        hoy = timezone.now()
        hace_10_dias = hoy - timedelta(days=10)

        log_viejo = LogAuditoria.objects.create(
            usuario=admin_user,
            accion='Suspendió cuenta antigua',
            tabla_afectada='usuarios',
            registro_id=101,
            valor_anterior='activo',
            valor_nuevo='suspendido',
        )
        LogAuditoria.objects.filter(pk=log_viejo.pk).update(fecha_hora=hace_10_dias)

        log_reciente = LogAuditoria.objects.create(
            usuario=empresa_user,
            accion='Actualizó perfil comercial',
            tabla_afectada='perfiles_empresa',
            registro_id=202,
            valor_anterior='borrador',
            valor_nuevo='publicado',
        )

        # Rango de fechas: últimos 2 días solo trae log_reciente
        desde = (hoy - timedelta(days=2)).date().isoformat()
        hasta = hoy.date().isoformat()
        res_rango = admin_client.get(reverse('api_auditoria'), {
            'fecha_desde': desde,
            'fecha_hasta': hasta,
            'tabla': 'perfiles_empresa',
            'usuario': empresa_user.username,
            'q': 'publicado',
        })
        assert res_rango.status_code == 200
        ids = [item['id'] for item in res_rango.json()['logs']]
        assert ids == [log_reciente.id]

        # Rango antiguo solo trae log_viejo
        desde_viejo = (hace_10_dias - timedelta(days=1)).date().isoformat()
        hasta_viejo = (hace_10_dias + timedelta(days=1)).date().isoformat()
        res_viejo = admin_client.get(reverse('api_auditoria'), {
            'fecha_desde': desde_viejo,
            'fecha_hasta': hasta_viejo,
            'tabla': 'usuarios',
        })
        assert res_viejo.status_code == 200
        ids_viejo = [item['id'] for item in res_viejo.json()['logs']]
        assert ids_viejo == [log_viejo.id]

        # CSV respeta el mismo filtro de fechas
        res_csv = admin_client.get(reverse('api_auditoria'), {
            'export': 'csv',
            'fecha_desde': desde_viejo,
            'fecha_hasta': hasta_viejo,
            'tabla': 'usuarios',
        })
        assert res_csv.status_code == 200
        csv_text = res_csv.content.decode('utf-8-sig')
        assert 'Suspendió cuenta antigua' in csv_text
        assert 'Actualizó perfil comercial' not in csv_text


