from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from proyectos.models import Proyecto

User = get_user_model()


class TestAdminSidebar:
    """Tests for the Admin sidebar structure matching Developer sidebar."""

    def test_admin_sidebar_tiene_logo_boton_colapsar_y_sin_cerrar_sesion(self, admin_client):
        response = admin_client.get(reverse('dashboard_admin'))
        assert response.status_code == 200
        html = response.content.decode()

        sidebar_start = html.index('id="adminSidebar"')
        sidebar_end = html.index('</aside>', sidebar_start)
        sidebar_html = html[sidebar_start:sidebar_end]

        assert 'JobDevs_logo_vector_transparente.svg' in sidebar_html
        assert 'class="sidebar-brand-logo"' in sidebar_html
        assert '[ PANEL MAESTRO ]' in sidebar_html
        assert 'id="sidebarCollapseBtn"' in sidebar_html
        assert 'data-call="toggleSidebarCollapse"' in sidebar_html
        assert 'Cerrar Sesión' not in sidebar_html
        assert 'sidebar-sep' not in sidebar_html

        # Cerrar Sesión sigue disponible en el menú desplegable del usuario
        dropdown_start = html.index('id="adminUserDropdownMenu"')
        dropdown_end = html.index('</header>', dropdown_start)
        assert 'Cerrar Sesión' in html[dropdown_start:dropdown_end]


class TestAdminChatAvatars:
    """Avatars/logos in Admin conversation list render <img> with onerror fallback."""

    def test_admin_conversaciones_renderiza_logo_empresa_y_foto_dev(
        self, admin_client, admin_user, empresa_user, desarrollador_user, tmp_path
    ):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from mensajes.models import Mensaje
        from usuarios.models import PerfilDesarrollador, PerfilEmpresa

        gif_bytes = (
            b'GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00'
            b'!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01'
            b'\x00\x00\x02\x02D\x01\x00;'
        )
        sin_perfil_user = User.objects.create_user(
            username='sin_perfil_chat',
            email='sinperfil@test.com',
            password='Password123!',
            rol='empresa',
            estado='activo',
        )

        with override_settings(MEDIA_ROOT=tmp_path):
            perfil_emp, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
            perfil_emp.logo = SimpleUploadedFile('logo_emp.gif', gif_bytes, content_type='image/gif')
            perfil_emp.save()

            perfil_dev, _ = PerfilDesarrollador.objects.get_or_create(usuario=desarrollador_user)
            perfil_dev.foto_perfil = SimpleUploadedFile('foto_dev.gif', gif_bytes, content_type='image/gif')
            perfil_dev.save()

            Mensaje.objects.create(
                remitente=empresa_user, receptor=admin_user, contenido='Hola admin emp'
            )
            Mensaje.objects.create(
                remitente=desarrollador_user, receptor=admin_user, contenido='Hola admin dev'
            )
            Mensaje.objects.create(
                remitente=sin_perfil_user, receptor=admin_user, contenido='Hola sin perfil'
            )

            response = admin_client.get(reverse('dashboard_admin'))
            assert response.status_code == 200
            html = response.content.decode()

            chat_start = html.index('id="chatSection"')
            chat_end = html.index('</section>', chat_start)
            chat_html = html[chat_start:chat_end]

            assert perfil_emp.logo.url in chat_html
            assert perfil_dev.foto_perfil.url in chat_html
            assert '<img ' in chat_html
            assert 'data-fallback-text=' in chat_html
            # Usuario sin perfil hace fallback a la inicial
            import re
            inicial = sin_perfil_user.username[:1].upper()
            assert re.search(rf'<span class="jd-chat-avatar">\s*{re.escape(inicial)}\s*</span>', chat_html)


class TestApiUsuariosYActualizarAdmin:
    """TDD tests for Admin points 1 & 2: date_joined in api_usuarios & identificacion in api_actualizar_usuario."""

    def test_api_usuarios_incluye_date_joined_paginado_y_sin_paginar(self, admin_client, empresa_user):
        """Point 1: api_usuarios incluye date_joined en respuestas paginadas y no paginadas."""
        resp_all = admin_client.get(reverse('api_usuarios'))
        assert resp_all.status_code == 200
        data_all = resp_all.json()
        assert len(data_all) >= 1
        for u in data_all:
            assert 'date_joined' in u
            assert u['date_joined']

        resp_pag = admin_client.get(reverse('api_usuarios') + '?limit=5&page=1')
        assert resp_pag.status_code == 200
        data_pag = resp_pag.json()
        assert len(data_pag['usuarios']) >= 1
        for u in data_pag['usuarios']:
            assert 'date_joined' in u
            assert u['date_joined']

    def test_api_usuarios_filtra_mas_de_25_usuarios_por_fechas_y_q(self, admin_client, db):
        """Point 1: api_usuarios filtra correctamente sobre >25 usuarios por fecha_desde, fecha_hasta y q."""
        ahora = timezone.now()
        usuarios = [
            User(
                username=f'bulk_filter_{i:02d}',
                email=f'bulk_filter_{i:02d}@test.jobdevs',
                nombre=f'Bulk Filter {i:02d}',
                rol='desarrollador',
                date_joined=ahora - timedelta(days=40 if i < 26 else 2),
            )
            for i in range(30)
        ]
        User.objects.bulk_create(usuarios)
        # Ensure bulk_create dates are persisted as intended
        for i in range(30):
            User.objects.filter(username=f'bulk_filter_{i:02d}').update(
                date_joined=ahora - timedelta(days=40 if i < 26 else 2)
            )

        desde = (ahora - timedelta(days=5)).date().isoformat()
        hasta = ahora.date().isoformat()
        resp = admin_client.get(
            reverse('api_usuarios'),
            {'fecha_desde': desde, 'fecha_hasta': hasta, 'q': 'bulk_filter_'},
        )
        assert resp.status_code == 200
        usernames = {u['username'] for u in resp.json()}
        assert usernames == {f'bulk_filter_{i:02d}' for i in range(26, 30)}

        # Also check older user beyond 25 when filtering by q and older fecha_hasta
        hasta_viejo = (ahora - timedelta(days=30)).date().isoformat()
        resp_old = admin_client.get(
            reverse('api_usuarios'),
            {'fecha_hasta': hasta_viejo, 'q': 'bulk_filter_00'},
        )
        assert resp_old.status_code == 200
        old_data = resp_old.json()
        assert len(old_data) == 1
        assert old_data[0]['username'] == 'bulk_filter_00'
        assert 'date_joined' in old_data[0]

    def test_api_actualizar_usuario_actualiza_cc_sanitizada_y_audita(self, admin_client, desarrollador_user):
        """Point 2: api_actualizar_usuario valida y sanitiza CC, actualiza y registra en LogAuditoria."""
        import json as _json

        from logs.models import LogAuditoria

        resp = admin_client.put(
            reverse('api_actualizar_usuario', args=[desarrollador_user.id]),
            data=_json.dumps({'identificacion': '1.020.304.050'}),
            content_type='application/json',
        )
        assert resp.status_code == 200
        assert resp.json()['status'] == 'updated'

        desarrollador_user.refresh_from_db()
        assert desarrollador_user.identificacion == '1020304050'

        log = LogAuditoria.objects.filter(
            tabla_afectada='usuarios', registro_id=desarrollador_user.id
        ).order_by('-id').first()
        assert log is not None
        assert 'identificacion' in log.accion
        # Solo se conserva una referencia parcial del documento (nunca el número completo).
        assert 'identificacion=******4050' in log.valor_nuevo

    def test_api_actualizar_usuario_rechaza_cc_invalida(self, admin_client, desarrollador_user):
        """Point 2: api_actualizar_usuario retorna 400 con CC inválida sin modificar BD."""
        import json as _json

        ident_original = desarrollador_user.identificacion
        resp = admin_client.put(
            reverse('api_actualizar_usuario', args=[desarrollador_user.id]),
            data=_json.dumps({'identificacion': '123'}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'error' in resp.json()

        desarrollador_user.refresh_from_db()
        assert desarrollador_user.identificacion == ident_original

    def test_api_actualizar_usuario_rechaza_identificacion_duplicada(
        self, admin_client, desarrollador_user, empresa_user
    ):
        """Point 2: api_actualizar_usuario retorna 400 si otro usuario ya tiene esa identificación."""
        import json as _json

        empresa_user.identificacion = '1098765432'
        empresa_user.save(update_fields=['identificacion'])
        ident_original = desarrollador_user.identificacion

        resp = admin_client.put(
            reverse('api_actualizar_usuario', args=[desarrollador_user.id]),
            data=_json.dumps({'identificacion': '1.098.765.432'}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert resp.json()['error'] == 'Ya existe otro usuario con esa identificación.'

        desarrollador_user.refresh_from_db()
        assert desarrollador_user.identificacion == ident_original

    def test_api_actualizar_usuario_preserva_comportamiento_sin_identificacion(
        self, admin_client, desarrollador_user
    ):
        """Point 2 (PRESERVE): omitir identificacion mantiene el comportamiento existente."""
        import json as _json

        desarrollador_user.identificacion = '1011223344'
        desarrollador_user.save(update_fields=['identificacion'])

        resp = admin_client.put(
            reverse('api_actualizar_usuario', args=[desarrollador_user.id]),
            data=_json.dumps({'nombre': 'Nuevo Nombre Dev'}),
            content_type='application/json',
        )
        assert resp.status_code == 200
        desarrollador_user.refresh_from_db()
        assert desarrollador_user.nombre == 'Nuevo Nombre Dev'
        assert desarrollador_user.identificacion == '1011223344'


class TestAdminEsModules:
    """Verifica la arquitectura ES Modules del Panel Administrador y sus bindings globales."""

    def test_template_carga_administrador_js_como_modulo(self, admin_client):
        res = admin_client.get(reverse('dashboard_admin'))
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert '<script type="module" src="' in html
        assert 'administrador/script/administrador.js?v=20261126_mod1' in html
        assert 'id="auditLogsForm" data-api-url=' in html
        assert 'id="auditChatsForm" data-api-url=' in html
        assert 'data-url-crear=' in html

    def test_todos_los_handlers_inline_tienen_binding_window(self):
        import re
        from pathlib import Path

        from django.conf import settings

        base = Path(settings.BASE_DIR)
        js_files = [
            base / 'static/administrador/script/administrador.js',
            base / 'static/administrador/script/modules/ui_core.js',
            base / 'static/administrador/script/modules/usuarios_verificaciones.js',
            base / 'static/administrador/script/modules/auditoria_reportes.js',
        ]
        window_bindings = set()
        for js_file in js_files:
            assert js_file.exists(), f'Falta módulo ES: {js_file}'
            text = js_file.read_text(encoding='utf-8')
            for imp in re.findall(r"from\s+['\"](\.[^'\"]+)['\"]", text):
                assert (js_file.parent / imp).resolve().exists(), f'Import roto {imp} en {js_file}'
            for match in re.findall(r'window\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=(?!=)', text):
                window_bindings.add(match)

        admin_tpl_dir = base / 'templates/administrador'
        partials = sorted((admin_tpl_dir / 'partials').glob('*.html'))
        assert partials, 'Se esperaban parciales en templates/administrador/partials/'
        html = '\n'.join(
            p.read_text(encoding='utf-8') for p in [admin_tpl_dir / 'Administrador.html', *partials]
        )
        handlers = re.findall(r'on(?:click|change|submit|input)="([^"]+)"', html)
        called_fns = set()
        for handler in handlers:
            for fn in re.findall(r'\b([A-Za-z_$][A-Za-z0-9_$]*)\s*\(', handler):
                if fn not in ('if', 'preventDefault'):
                    called_fns.add(fn)

        missing = sorted(called_fns - window_bindings)
        assert not missing, f'Handlers inline sin binding window.*: {missing}'


class TestAuditoriaHtmxPartials:
    """S2: Tests HTMX partials para Auditoría de Logs y Auditoría de Chats."""

    def test_api_auditoria_htmx_retorna_partial_html_escapado_y_pager_oob(self, admin_client, admin_user):
        from logs.models import LogAuditoria

        LogAuditoria.objects.create(
            usuario=admin_user,
            accion='Cambio seguro',
            tabla_afectada='usuarios',
            registro_id=10,
            valor_anterior='a',
            valor_nuevo='b',
        )
        LogAuditoria.objects.create(
            usuario=admin_user,
            accion='<script>alert(1)</script>',
            tabla_afectada='perfiles_empresa',
            registro_id=11,
            valor_anterior='old',
            valor_nuevo='<b>xss</b>',
        )

        res = admin_client.get(
            reverse('api_auditoria'),
            {'limit': 1, 'page': 1},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        assert 'text/html' in res['Content-Type']
        html = res.content.decode('utf-8')
        assert '<tr' in html
        assert 'data-log-id=' in html
        assert 'data-log-accion=' in html
        assert 'id="auditLogsPager"' in html
        assert 'hx-swap-oob="innerHTML"' in html
        assert 'id="auditTablasList"' in html
        assert 'Siguiente' in html
        assert '<script>alert(1)</script>' not in html
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html

    def test_api_auditoria_htmx_con_format_json_preserva_json(self, admin_client):
        res = admin_client.get(
            reverse('api_auditoria'),
            {'format': 'json'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        assert res['Content-Type'].startswith('application/json')
        assert 'logs' in res.json()

    def test_admin_auditar_mensajes_htmx_retorna_partial_html_escapado_y_pager_oob(
        self, admin_client, empresa_user, desarrollador_user
    ):
        from mensajes.models import Mensaje

        for i in range(25):
            Mensaje.objects.create(
                remitente=empresa_user,
                receptor=desarrollador_user,
                contenido=f'Mensaje de auditoria {i}',
            )
        Mensaje.objects.create(
            remitente=empresa_user,
            receptor=desarrollador_user,
            titulo='XSS',
            contenido='<img src=x onerror=alert(1)>',
        )

        res = admin_client.get(
            reverse('admin_auditar_mensajes'),
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        assert 'text/html' in res['Content-Type']
        html = res.content.decode('utf-8')
        assert '<tr' in html
        assert 'data-chat-contenido=' in html
        assert 'id="auditChatsPager"' in html
        assert 'hx-swap-oob="innerHTML"' in html
        assert 'Siguiente' in html
        assert '<img src=x onerror=alert(1)>' not in html
        assert '&lt;img src=x onerror=alert(1)&gt;' in html

    def test_admin_auditar_mensajes_htmx_con_format_json_preserva_json(self, admin_client):
        res = admin_client.get(
            reverse('admin_auditar_mensajes'),
            {'format': 'json'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        assert res['Content-Type'].startswith('application/json')
        assert 'mensajes' in res.json()

    def test_dashboard_admin_wiring_htmx_en_formularios_auditoria(self, admin_client):
        res = admin_client.get(reverse('dashboard_admin'))
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'hx-target="#auditLogsBody"' in html
        assert 'hx-target="#auditChatsBody"' in html
        assert 'hx-sync="this:replace"' in html


class TestUsuariosHtmxPartial:
    """S3: Tests HTMX partial para el Directorio de Usuarios en Panel Administrador."""

    def test_api_usuarios_htmx_retorna_partial_html_fechas_oob_y_filtros(
        self, admin_client, admin_user, desarrollador_user, empresa_user
    ):
        from django.template.defaultfilters import date as django_date

        suspendido = User.objects.create_user(
            username='dev_suspendido_htmx',
            email='susp_htmx@test.jobdevs',
            nombre='Dev Suspendido',
            rol='desarrollador',
            estado='suspendido',
            is_active=False,
            password='TestPass123!',
        )

        res = admin_client.get(reverse('api_usuarios'), HTTP_HX_REQUEST='true')
        assert res.status_code == 200
        assert 'text/html' in res['Content-Type']
        html = res.content.decode('utf-8')
        assert '<tr ' in html
        assert f'@{desarrollador_user.username}' in html
        assert f'@{empresa_user.username}' in html
        assert 'hx-swap-oob="innerHTML"' in html
        assert 'id="usersResultCount"' in html
        assert 'Mostrando ' in html
        assert 'Tu cuenta' in html
        fecha_esperada = django_date(timezone.localtime(desarrollador_user.date_joined), 'd M Y')
        assert fecha_esperada in html
        assert f'data-fecha-registro="{timezone.localtime(desarrollador_user.date_joined).strftime("%Y-%m-%d")}"' in html

        # Filtro por rol
        res_rol = admin_client.get(
            reverse('api_usuarios'), {'rol': 'empresa'}, HTTP_HX_REQUEST='true'
        )
        assert res_rol.status_code == 200
        html_rol = res_rol.content.decode('utf-8')
        assert f'@{empresa_user.username}' in html_rol
        assert f'@{desarrollador_user.username}' not in html_rol
        assert 'Mostrando 1 usuarios' in html_rol

        # Filtro por búsqueda q
        res_q = admin_client.get(
            reverse('api_usuarios'), {'q': 'dev_suspendido_htmx'}, HTTP_HX_REQUEST='true'
        )
        assert res_q.status_code == 200
        html_q = res_q.content.decode('utf-8')
        assert '@dev_suspendido_htmx' in html_q
        assert 'Suspendido' in html_q
        assert 'Mostrando 1 usuarios' in html_q

        # Filtro por estado=inactive / estado=active
        res_inact = admin_client.get(
            reverse('api_usuarios'), {'estado': 'inactive'}, HTTP_HX_REQUEST='true'
        )
        assert res_inact.status_code == 200
        html_inact = res_inact.content.decode('utf-8')
        assert f'@{suspendido.username}' in html_inact
        assert f'@{empresa_user.username}' not in html_inact

        res_act = admin_client.get(
            reverse('api_usuarios'), {'estado': 'active'}, HTTP_HX_REQUEST='true'
        )
        assert res_act.status_code == 200
        html_act = res_act.content.decode('utf-8')
        assert f'@{empresa_user.username}' in html_act
        assert f'@{suspendido.username}' not in html_act

        # Estado vacío
        res_empty = admin_client.get(
            reverse('api_usuarios'), {'q': 'usuario_inexistente_xyz_999'}, HTTP_HX_REQUEST='true'
        )
        assert res_empty.status_code == 200
        html_empty = res_empty.content.decode('utf-8')
        assert 'No se encontraron usuarios con esos filtros.' in html_empty
        assert 'Mostrando 0 usuarios' in html_empty

    def test_api_usuarios_htmx_escapa_xss(self, admin_client, db):
        User.objects.create_user(
            username='xss_user_htmx',
            email='xss_htmx@test.jobdevs',
            nombre='<script>alert(1)</script>',
            rol='desarrollador',
            password='TestPass123!',
        )

        res = admin_client.get(
            reverse('api_usuarios'), {'q': 'xss_user_htmx'}, HTTP_HX_REQUEST='true'
        )
        assert res.status_code == 200
        assert 'text/html' in res['Content-Type']
        html = res.content.decode('utf-8')
        assert '<script>alert(1)</script>' not in html
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html

    def test_api_usuarios_sin_htmx_y_con_format_json_preserva_json(self, admin_client, empresa_user):
        res_json = admin_client.get(reverse('api_usuarios'))
        assert res_json.status_code == 200
        assert res_json['Content-Type'].startswith('application/json')
        assert isinstance(res_json.json(), list)

        res_fmt = admin_client.get(
            reverse('api_usuarios'), {'format': 'json'}, HTTP_HX_REQUEST='true'
        )
        assert res_fmt.status_code == 200
        assert res_fmt['Content-Type'].startswith('application/json')
        assert isinstance(res_fmt.json(), list)

    def test_dashboard_admin_wiring_htmx_en_directorio_usuarios(self, admin_client):
        res = admin_client.get(reverse('dashboard_admin'))
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="usersTableBody"' in html
        assert 'hx-target="#usersTableBody"' in html
        assert 'hx-swap="innerHTML"' in html
        assert 'hx-sync=' in html
        assert 'data-input-call="debouncedFilterUsers"' in html


class TestAdminHtmxPhase4S1:
    """S1: Admin Verificaciones, Fichas SENA, Proyectos & Chat Config HTMX."""

    def test_admin_resolver_verificacion_empresa_htmx(self, admin_client, empresa_user):
        import json as _json

        from usuarios.models import PerfilEmpresa

        perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
        perfil.estado_verificacion = 'en_revision'
        perfil.razon_social = 'Empresa HTMX SAS'
        perfil.tipo_documento = 'NIT'
        perfil.numero_documento = '900123456'
        perfil.save()

        # Error case (invalid accion) returns partial + error toast
        res_err = admin_client.post(
            reverse('admin_resolver_verificacion_empresa', args=[perfil.id]),
            {'accion': 'invalida'},
            HTTP_HX_REQUEST='true',
        )
        assert res_err.status_code == 200
        assert 'id="verificacionEmpresasSection"' in res_err.content.decode('utf-8')
        trigger_err = _json.loads(res_err['HX-Trigger'])
        assert trigger_err['jobdevs:toast']['tipo'] == 'error'

        # Success case (aprobar) returns updated partial + success toast
        res = admin_client.post(
            reverse('admin_resolver_verificacion_empresa', args=[perfil.id]),
            {'accion': 'aprobar'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="verificacionEmpresasSection"' in html
        assert 'Empresa HTMX SAS' not in html
        trigger = _json.loads(res['HX-Trigger'])
        assert trigger['jobdevs:toast']['tipo'] == 'success'
        assert 'verificada correctamente' in trigger['jobdevs:toast']['mensaje']
        perfil.refresh_from_db()
        assert perfil.estado_verificacion == 'verificada'

    def test_admin_resolver_verificacion_desarrollador_htmx(self, admin_client, desarrollador_user):
        import json as _json

        perfil = desarrollador_user.perfil_desarrollador
        perfil.estado_verificacion = 'en_revision'
        perfil.ficha = '2999888'
        perfil.programa_formacion = 'ADSO'
        perfil.save()

        res = admin_client.post(
            reverse('admin_resolver_verificacion_desarrollador', args=[perfil.id]),
            {'accion': 'aprobar'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="verificacionDevsSection"' in html
        assert '2999888' not in html
        trigger = _json.loads(res['HX-Trigger'])
        assert trigger['jobdevs:toast']['tipo'] == 'success'
        perfil.refresh_from_db()
        assert perfil.estado_verificacion == 'verificado'

    def test_admin_crear_y_toggle_ficha_sena_htmx(self, admin_client):
        import json as _json

        from usuarios.models import FichaSena

        # Crear ficha via HTMX
        res_create = admin_client.post(
            reverse('admin_crear_ficha_sena'),
            {
                'numero_ficha': '2888777',
                'programa_formacion': 'ADSO HTMX',
                'regional': 'Distrito Capital',
            },
            HTTP_HX_REQUEST='true',
        )
        assert res_create.status_code == 200
        html_create = res_create.content.decode('utf-8')
        assert 'id="fichasSenaSection"' in html_create
        assert '2888777' in html_create
        assert 'ADSO HTMX' in html_create
        trigger_create = _json.loads(res_create['HX-Trigger'])
        assert trigger_create['jobdevs:toast']['tipo'] == 'success'
        assert '2888777' in trigger_create['jobdevs:toast']['mensaje']

        ficha = FichaSena.objects.get(numero_ficha='2888777')
        assert ficha.activa is True

        # Duplicada -> error toast + 200 partial
        res_dup = admin_client.post(
            reverse('admin_crear_ficha_sena'),
            {'numero_ficha': '2888777', 'programa_formacion': 'ADSO HTMX'},
            HTTP_HX_REQUEST='true',
        )
        assert res_dup.status_code == 200
        assert _json.loads(res_dup['HX-Trigger'])['jobdevs:toast']['tipo'] == 'error'

        # Toggle ficha via HTMX
        res_toggle = admin_client.post(
            reverse('admin_toggle_ficha_sena', args=[ficha.id]),
            HTTP_HX_REQUEST='true',
        )
        assert res_toggle.status_code == 200
        html_toggle = res_toggle.content.decode('utf-8')
        assert 'id="fichasSenaSection"' in html_toggle
        assert 'Inactiva' in html_toggle
        trigger_toggle = _json.loads(res_toggle['HX-Trigger'])
        assert trigger_toggle['jobdevs:toast']['tipo'] == 'success'
        ficha.refresh_from_db()
        assert ficha.activa is False

    def test_admin_crear_y_revocar_excepcion_ficha_sena_htmx(
        self, admin_client, desarrollador_user
    ):
        import json as _json

        from usuarios.models import ExcepcionFichaSena

        perfil = desarrollador_user.perfil_desarrollador
        res_create = admin_client.post(
            reverse('admin_crear_excepcion_ficha_sena'),
            {
                'desarrollador_id': perfil.id,
                'numero_ficha': '3111222',
                'justificacion': 'Avalada por coordinación académica HTMX.',
                'dias_vigencia': '15',
            },
            HTTP_HX_REQUEST='true',
        )
        assert res_create.status_code == 200
        html_create = res_create.content.decode('utf-8')
        assert 'id="fichasSenaSection"' in html_create
        assert '3111222' in html_create
        trigger_create = _json.loads(res_create['HX-Trigger'])
        assert trigger_create['jobdevs:toast']['tipo'] == 'success'

        excepcion = ExcepcionFichaSena.objects.get(numero_ficha='3111222')
        assert excepcion.activa is True

        res_rev = admin_client.post(
            reverse('admin_revocar_excepcion_ficha_sena', args=[excepcion.id]),
            HTTP_HX_REQUEST='true',
        )
        assert res_rev.status_code == 200
        html_rev = res_rev.content.decode('utf-8')
        assert 'id="fichasSenaSection"' in html_rev
        assert 'Revocada' in html_rev
        trigger_rev = _json.loads(res_rev['HX-Trigger'])
        assert trigger_rev['jobdevs:toast']['tipo'] == 'success'
        excepcion.refresh_from_db()
        assert excepcion.activa is False

    def test_admin_actualizar_configuracion_negociacion_htmx(self, admin_client):
        import json as _json

        res = admin_client.post(
            reverse('admin_actualizar_configuracion_negociacion'),
            {'plazo_dias': '12'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="configSection"' in html
        assert 'value="12"' in html
        trigger = _json.loads(res['HX-Trigger'])
        assert trigger['jobdevs:toast']['tipo'] == 'success'

        # Invalid value returns error toast
        res_err = admin_client.post(
            reverse('admin_actualizar_configuracion_negociacion'),
            {'plazo_dias': '99'},
            HTTP_HX_REQUEST='true',
        )
        assert res_err.status_code == 200
        assert _json.loads(res_err['HX-Trigger'])['jobdevs:toast']['tipo'] == 'error'

    def test_admin_depurar_notificaciones_htmx(self, admin_client, desarrollador_user):
        import json as _json

        from notificaciones.models import Notificacion

        vieja = Notificacion.objects.create(
            usuario=desarrollador_user, tipo='alerta', mensaje='Vieja HTMX', leida=True
        )
        Notificacion.objects.filter(id=vieja.id).update(
            fecha=timezone.now() - timedelta(days=120)
        )

        res = admin_client.post(
            reverse('admin_depurar_notificaciones'),
            {'dias': '90'},
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="configSection"' in html
        trigger = _json.loads(res['HX-Trigger'])
        assert trigger['jobdevs:toast']['tipo'] == 'success'
        assert '1 notificaciones antiguas' in trigger['jobdevs:toast']['mensaje']
        assert not Notificacion.objects.filter(id=vieja.id).exists()

    def test_admin_regularizar_cierre_proyecto_htmx(self, admin_client, empresa_user):
        import json as _json

        from proyectos.models import RegularizacionCierreProyecto

        proyecto = Proyecto.objects.create(
            empresa=empresa_user,
            titulo='Proyecto Cierre HTMX',
            descripcion='Desc',
            tipo_solucion='sitio_web',
            estado='finalizado',
        )
        Proyecto.objects.filter(pk=proyecto.pk).update(
            fecha_publicacion=timezone.now() - timedelta(days=10)
        )
        fecha_cierre = (timezone.now() - timedelta(days=2)).strftime('%Y-%m-%dT%H:%M')

        # Error case (motivo too short) returns partial + error toast
        res_err = admin_client.post(
            reverse('admin_regularizar_cierre_proyecto', args=[proyecto.id]),
            {
                'fecha_cierre': fecha_cierre,
                'motivo': 'corto',
            },
            HTTP_HX_REQUEST='true',
        )
        assert res_err.status_code == 200
        assert 'id="projectsSection"' in res_err.content.decode('utf-8')
        assert _json.loads(res_err['HX-Trigger'])['jobdevs:toast']['tipo'] == 'error'

        res = admin_client.post(
            reverse('admin_regularizar_cierre_proyecto', args=[proyecto.id]),
            {
                'fecha_cierre': fecha_cierre,
                'motivo': 'Evidencia documental verificada en acta de entrega firmada.',
                'referencia_evidencia': 'ACTA-2026-01',
            },
            HTTP_HX_REQUEST='true',
        )
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert 'id="projectsSection"' in html
        trigger = _json.loads(res['HX-Trigger'])
        assert trigger['jobdevs:toast']['tipo'] == 'success'
        assert RegularizacionCierreProyecto.objects.filter(proyecto=proyecto).exists()

    def test_admin_htmx_wiring_en_partials(self, admin_client):
        res = admin_client.get(reverse('dashboard_admin'))
        assert res.status_code == 200
        html = res.content.decode('utf-8')
        assert f'hx-post="{reverse("admin_crear_ficha_sena")}"' in html
        assert f'hx-post="{reverse("admin_crear_excepcion_ficha_sena")}"' in html
        assert f'hx-post="{reverse("admin_actualizar_configuracion_negociacion")}"' in html
        assert f'hx-post="{reverse("admin_depurar_notificaciones")}"' in html
        assert 'hx-target="#fichasSenaSection"' in html
        assert 'hx-target="#configSection"' in html
        assert 'hx-swap="outerHTML"' in html
        assert 'hx-disabled-elt="find button[type=\'submit\']"' in html







