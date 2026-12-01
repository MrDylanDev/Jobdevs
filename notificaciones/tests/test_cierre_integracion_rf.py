"""Real network integration; run only through lote-integracion_run.py.

No mocks of Channels, Redis, SSE, Beat or workers. SQLite is isolated on disk.
"""
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone

pytestmark = [pytest.mark.skipif(not os.environ.get('RF_INTEGRATION_SCRATCH'), reason='Requires isolated integration runner'), pytest.mark.django_db(transaction=True)]


def metric(name, value):
    root = Path(os.environ['RF_INTEGRATION_SCRATCH'])
    with (root / 'metrics.jsonl').open('a') as f:
        f.write(json.dumps({'name': name, 'value': value}, default=str) + '\n')


def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def browser_database_call(callback):
    """Playwright runs an event loop in this thread; keep ORM in its own thread."""
    from django.db import connections
    def run():
        try:
            return callback()
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(run).result(timeout=10)


@pytest.fixture(scope='session')
def network(django_db_setup):
    import httpx
    processes = []
    files = []
    ports = [port(), port()]
    try:
        for number, p in enumerate(ports):
            log = open(Path(os.environ['RF_INTEGRATION_SCRATCH']) / f'asgi-{number}.log', 'w')
            files.append(log)
            cmd = [sys.executable, '-m', 'uvicorn', 'docs.evidencias_rf.lote-integracion_asgi:application', '--host', '127.0.0.1', '--port', str(p), '--no-access-log', '--lifespan', 'off']
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
            processes.append(proc)
            for _ in range(100):
                if proc.poll() is not None:
                    pytest.fail(f'ASGI exited; inspect {log.name}')
                try:
                    if httpx.get(f'http://127.0.0.1:{p}/notificaciones/stream/', timeout=1).status_code == 401:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.1)
            else:
                pytest.fail('ASGI readiness timeout')
        metric('asgi', {'pids': [p.pid for p in processes], 'commands': [p.args for p in processes], 'ports': ports, 'channel_layer': settings.CHANNEL_LAYERS, 'testing': settings.TESTING})
        yield ports
    finally:
        for p in processes:
            p.terminate()
        for p in processes:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for f in files:
            f.close()
        metric('asgi_cleanup', [p.returncode for p in processes])


@pytest.fixture
def people():
    from usuarios.models import Usuario
    users = []
    for i, role in enumerate(['empresa', 'desarrollador', 'empresa', 'administrador']):
        u = Usuario.objects.create_user(username=f'integration-{i}', email=f'rf-{i}@example.invalid', nombre=f'RF {i}', rol=role, estado='activo', password='isolated-test-only')
        users.append(u)
    from contrataciones.models import Contratacion
    from proyectos.models import Proyecto
    project = Proyecto.objects.create(empresa=users[0], titulo='Proyecto integración', descripcion='Fixture', tipo_solucion='sitio_web', estado='en_desarrollo', vacantes=2)
    contract = Contratacion.objects.create(proyecto=project, empresa=users[0], desarrollador=users[1], estado='activa')
    cookies = []
    for user in users:
        c = Client()
        c.force_login(user)
        cookies.append(c.cookies['sessionid'].value)
    return users, project, contract, cookies


def test_websocket_directo_cruza_dos_procesos_y_aisla_tercero(network, people):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    from mensajes.models import Mensaje
    users, project, contract, cookies = people
    a, b = network
    headers = lambda i: {'Cookie': 'sessionid=' + cookies[i]}
    with connect(f'ws://127.0.0.1:{a}/ws/chat/{users[1].pk}/', additional_headers=headers(0)) as first, connect(f'ws://127.0.0.1:{b}/ws/chat/{users[0].pk}/', additional_headers=headers(1)) as second:
        times = []
        for i in range(5):
            text = f'cross-process-{i}'
            start = time.perf_counter()
            first.send(json.dumps({'contenido': text}))
            received = json.loads(second.recv(timeout=5))
            times.append((time.perf_counter() - start) * 1000)
            assert received['mensaje']['contenido'] == text
            assert json.loads(first.recv(timeout=5))['mensaje']['id'] == received['mensaje']['id']
        second.send(json.dumps({'contenido': 'reverse-direction'}))
        assert json.loads(first.recv(timeout=5))['mensaje']['contenido'] == 'reverse-direction'
        second.recv(timeout=5)
        with connect(f'ws://127.0.0.1:{b}/ws/chat/{users[1].pk}/', additional_headers=headers(2)) as stranger:
            with pytest.raises(ConnectionClosed) as exc:
                stranger.recv(timeout=3)
            assert exc.value.rcvd.code == 4403
    assert Mensaje.objects.filter(contenido__startswith='cross-process-').count() == 5
    assert not Mensaje.objects.filter(remitente=users[2]).exists()
    metric('direct_ws', {'delivered': 6, 'latency_ms_5_forward_samples': times, 'unauthorized_close': 4403, 'processes': 2})


def test_grupo_y_tripartita_cruzan_redis_y_rechazan_intruso(network, people):
    from websockets.exceptions import ConnectionClosed, InvalidStatus
    from websockets.sync.client import connect

    from disputas.models import Disputa, MensajeDisputa
    from mensajes.models import Mensaje
    users, project, contract, cookies = people
    a, b = network
    for path in [f'/ws/chat/grupal/{project.pk}/', f'/ws/disputas/{Disputa.objects.create(proyecto=project, contratacion=contract, iniciado_por=users[0], mediador=users[3], motivo="Fixture").pk}/']:
        with ExitStack() as stack:
            clients = [stack.enter_context(connect(f'ws://127.0.0.1:{p}{path}', additional_headers={'Cookie': 'sessionid=' + cookies[i]})) for i,p in [(0,a),(1,b),(3,a)]]
            start = time.perf_counter()
            clients[0].send(json.dumps({'contenido': 'group-sentinel'}))
            payloads = [json.loads(c.recv(timeout=5)) for c in clients]
            assert all(p['mensaje']['contenido'] == 'group-sentinel' for p in payloads)
            assert len({p['mensaje']['id'] for p in payloads}) == 1
            delivery_ms = (time.perf_counter()-start)*1000
            try:
                with connect(f'ws://127.0.0.1:{b}{path}', additional_headers={'Cookie': 'sessionid=' + cookies[2]}) as intruder:
                    with pytest.raises(ConnectionClosed) as exc:
                        intruder.recv(timeout=3)
                    assert exc.value.rcvd.code == 4403
            except InvalidStatus as exc:
                assert exc.response.status_code == 403
            metric('group_or_dispute_ws', {'path': path, 'recipients': 3, 'latency_all_receivers_ms': delivery_ms, 'intruder_rejected': True})
    assert MensajeDisputa.objects.filter(contenido='group-sentinel').count() == 1
    assert Mensaje.objects.filter(contenido='group-sentinel', receptor__isnull=True).count() == 1


@pytest.fixture(params=[0, 1], ids=["empresa", "desarrollador"])
def dashboard_observation(network, people, request):
    from playwright.sync_api import sync_playwright
    from websockets.sync.client import connect

    from mensajes.models import Mensaje
    users, project, contract, cookies = people
    recipient = request.param
    sender_index = 1 - recipient
    base = f'http://127.0.0.1:{network[0]}'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context()
        context.add_cookies([{'name': 'sessionid', 'value': cookies[recipient], 'url': base}])
        page = context.new_page()
        errors = []
        browser_sockets = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('websocket', lambda ws: browser_sockets.append(ws.url))
        page.add_init_script("window.__events=[]; window.__streams=[]; const ES=window.EventSource; window.EventSource=class extends ES { constructor(...args){super(...args);window.__streams.push(args[0]);for(const t of ['init','notificacion','sync'])this.addEventListener(t,e=>window.__events.push({type:t,data:JSON.parse(e.data),time:performance.now()}));}};window.__pageIdentity=Math.random();")
        url = base + reverse('dashboard_empresa' if recipient == 0 else 'dashboard_desarrollador')
        response = page.goto(url, wait_until='domcontentloaded')
        assert response.status == 200
        page.wait_for_function("window.__events.some(e=>e.type==='init')", timeout=15000)
        identity = page.evaluate('window.__pageIdentity')
        from notificaciones.models import Notificacion
        browser_database_call(lambda: Notificacion.objects.create(usuario=users[recipient], tipo='alerta', mensaje='Independent notification'))
        page.wait_for_function("window.__events.some(e=>e.type==='notificacion' && e.data.tipo==='alerta')", timeout=10000)
        unrelated = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        # An alert is not an unread message, even though the bell now shows one.
        assert all(x['text'].strip() == '0' and x['display'] == 'none' for x in unrelated)
        before = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        start = time.perf_counter()
        with connect(f'ws://127.0.0.1:{network[1]}/ws/chat/{users[recipient].pk}/', additional_headers={'Cookie': 'sessionid=' + cookies[sender_index]}) as sender:
            sender.send(json.dumps({'contenido': 'Incoming dashboard sentinel'}))
            message = json.loads(sender.recv(timeout=5))['mensaje']
        page.wait_for_function("window.__events.some(e=>e.type==='notificacion' && e.data.tipo==='mensaje')", timeout=10000)
        elapsed = (time.perf_counter()-start)*1000
        page.wait_for_timeout(200)
        notification_badges = page.locator('.notif-badge, [data-notif-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        after = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        toast = page.locator('body').inner_text()
        assert page.evaluate('window.__pageIdentity') == identity
        assert any(int(x['text']) > 0 and x['display'] != 'none' for x in notification_badges)
        assert 'te envió un mensaje' in toast
        assert page.locator('.jobdevs-toast__message').filter(has_text='te envió un mensaje').count() == 1
        assert not errors
        evidence = {'recipient_role': users[recipient].rol, 'unrelated_notification_message_badges': unrelated, 'url': url, 'latency_message_to_sse_ms': elapsed, 'notification_badges': notification_badges, 'message_badges_before': before, 'message_badges_after': after, 'sse_events': page.evaluate('window.__events'), 'sse_connections': page.evaluate('window.__streams'), 'page_errors': errors, 'no_reload': True}
        page.screenshot(path=str(Path(os.environ['RF_INTEGRATION_SCRATCH'])/f'dashboard-{recipient}.png'), full_page=True)
        assert browser_database_call(lambda: Mensaje.objects.filter(pk=message['id'], leido=False).exists())
        evidence['unread_database_count'] = browser_database_call(lambda: Mensaje.objects.filter(receptor=users[recipient], leido=False).count())
        # Clearing the bell must not clear the message badge. Keep CSRF enabled.
        status = page.evaluate("""async () => {
            const {getCsrfToken} = await import('/static/dashboard/script/modules/sse_client.js');
            const response = await fetch('/notificaciones/marcar-todas-leidas/', {
                method: 'POST', headers: {'X-CSRFToken': getCsrfToken(), 'Accept': 'application/json'}
            });
            return response.status;
        }""")
        assert status == 200
        page.wait_for_function("window.__events.some(e=>e.type==='sync' && e.data.unread_count===0 && e.data.mensajes_no_leidos===1)", timeout=10000)
        remaining = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        assert all(x['text'].strip() == '1' and x['display'] != 'none' for x in remaining)
        # M-05: GET only reads history; mutation requires an explicit CSRF POST.
        conversation_url = reverse('api_conversacion', args=[users[sender_index].pk])
        conversation = page.evaluate("""async url => {
            const response = await fetch(url);
            return {status: response.status, data: await response.json()};
        }""", conversation_url)
        assert conversation['status'] == 200
        assert conversation['data']['mensajes_no_leidos_conversacion'] == 1
        assert conversation['data']['mensajes_no_leidos'] == 1
        assert browser_database_call(lambda: Mensaje.objects.filter(pk=message['id'], leido=False).exists())
        after_get = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        assert after_get == remaining
        mark_read_url = reverse('api_marcar_leidos', args=[users[sender_index].pk])
        assert conversation['data']['marcar_leido_url'] == mark_read_url
        rejected_status = page.evaluate("async url => (await fetch(url, {method: 'POST'})).status", mark_read_url)
        assert rejected_status == 403
        assert browser_database_call(lambda: Mensaje.objects.filter(pk=message['id'], leido=False).exists())
        marked = page.evaluate("""async url => {
            const {getCsrfToken} = await import('/static/dashboard/script/modules/sse_client.js');
            const response = await fetch(url, {
                method: 'POST', headers: {'X-CSRFToken': getCsrfToken(), 'Accept': 'application/json'}
            });
            return {status: response.status, data: await response.json()};
        }""", mark_read_url)
        assert marked['status'] == 200
        assert marked['data'] == {'ok': True, 'marcados': 1, 'mensajes_no_leidos': 0}
        assert browser_database_call(lambda: Mensaje.objects.filter(pk=message['id'], leido=True).exists())
        evidence['conversation_get'] = conversation
        evidence['message_badges_after_get'] = after_get
        evidence['mark_read_without_csrf_status'] = rejected_status
        evidence['mark_read_post'] = marked
        page.wait_for_function("window.__events.some(e=>e.type==='sync' && e.data.unread_count===0 && e.data.mensajes_no_leidos===0)", timeout=10000)
        cleared = page.locator('[data-mensajes-badge]').evaluate_all('(els)=>els.map(e=>({text:e.textContent,display:getComputedStyle(e).display}))')
        assert all(x['text'].strip() == '0' and x['display'] == 'none' for x in cleared)
        evidence['message_badges_after_clearing_bell'] = remaining
        evidence['message_badges_after_reading_conversation'] = cleared
        evidence['sse_events'] = page.evaluate('window.__events')
        assert page.evaluate('window.__pageIdentity') == identity
        assert len(page.evaluate('window.__streams')) == 1
        assert not errors
        assert not browser_sockets, 'Dashboard must not open a conversation socket'
        context.close()
        browser.close()
    metric('dashboard_sse', evidence)
    return evidence


def test_dashboard_sse_alerta_y_campanita_sin_recarga(dashboard_observation):
    assert dashboard_observation['no_reload']
    assert dashboard_observation['unread_database_count'] == 1
    assert len(dashboard_observation['sse_connections']) == 1


def test_badge_mensajes_entrantes_sin_abrir_sala(dashboard_observation):
    after = dashboard_observation['message_badges_after']
    # Exact acceptance assertion: notification-only updates must remain red.
    assert len(after) == 1
    assert any(x['text'].strip() == '1' and x['display'] != 'none' for x in after), 'RF-N21: incoming unread message did not update sidebar badge without opening conversation'


def test_worker_y_beat_reales_expiran_y_generan_avisos(people):
    from config.celery import app
    from contrataciones.models import ContratoDigital
    from logs.models import LogAuditoria
    from notificaciones.models import AvisoCumplimiento, Notificacion
    from postulaciones.models import Postulacion
    from proyectos.models import Proyecto
    users, project, contract, cookies = people
    root = Path(os.environ['RF_INTEGRATION_SCRATCH'])
    processes = []
    with ExitStack() as stack:
        try:
            log = stack.enter_context(open(root / 'worker.log', 'w'))
            worker = subprocess.Popen([sys.executable, '-m', 'celery', '-A', 'config', 'worker', '--pool=solo', '--concurrency=1', '--loglevel=INFO', '--hostname=rf-integracion@%h', '--without-gossip', '--without-mingle', '--without-heartbeat'], stdout=log, stderr=subprocess.STDOUT)
            processes.append(worker)
            # A broker-backed task result proves actual worker readiness, not eager execution.
            result = app.send_task('notificaciones.enviar_avisos_cumplimiento')
            assert result.get(timeout=30) == 0
            metric('worker', {'pid': worker.pid, 'command': worker.args, 'eager': app.conf.task_always_eager, 'initial_task_id': result.id, 'initial_task_result': result.result, 'broker': app.conf.broker_url})
            due = Proyecto.objects.create(empresa=users[0], titulo='Beat cumplimiento', descripcion='Fixture', tipo_solucion='sitio_web', estado='publicado', fecha_cumplimiento=timezone.localdate()+timedelta(days=1))
            overdue = Proyecto.objects.create(empresa=users[0], titulo='Beat vencido', descripcion='Fixture', tipo_solucion='sitio_web', estado='publicado', fecha_cumplimiento=timezone.localdate()-timedelta(days=1))
            future = Proyecto.objects.create(empresa=users[0], titulo='Beat fuera de ventana', descripcion='Fixture', tipo_solucion='sitio_web', estado='publicado', fecha_cumplimiento=timezone.localdate()+timedelta(days=5))
            expired_project = Proyecto.objects.create(empresa=users[0], titulo='Beat negociación', descripcion='Fixture', tipo_solucion='sitio_web', estado='publicado', vacantes=1)
            post = Postulacion.objects.create(proyecto=expired_project, desarrollador=users[1], estado='en_negociacion', fecha_limite_negociacion=timezone.now()-timedelta(days=1))
            digital = ContratoDigital.objects.create(postulacion=post, estado='pendiente_firma')
            assert expired_project.vacantes_disponibles == 0
            env = dict(os.environ, RF_BEAT_FAST='1')
            beat_log = stack.enter_context(open(root / 'beat.log', 'w'))
            beat = subprocess.Popen([sys.executable, '-m', 'celery', '-A', 'config', 'beat', '--loglevel=INFO', '--schedule', str(root/'beat-schedule'), '--pidfile', str(root/'beat.pid'), '--max-interval', '1'], stdout=beat_log, stderr=subprocess.STDOUT, env=env)
            processes.append(beat)
            start = time.perf_counter()
            for _ in range(200):
                post.refresh_from_db()
                if post.estado == 'rechazada' and AvisoCumplimiento.objects.filter(proyecto=due).count() >= 2:
                    break
                assert beat.poll() is None and worker.poll() is None
                time.sleep(.1)
            else:
                pytest.fail('Beat/worker effects absent after 20s')
            elapsed_effects_ms = (time.perf_counter()-start)*1000
            digital.refresh_from_db()
            assert digital.estado == 'expirado'
            assert expired_project.vacantes_disponibles == 1
            assert Notificacion.objects.filter(usuario=users[1], proyecto=expired_project, tipo='alerta').exists()
            assert LogAuditoria.objects.filter(tabla_afectada='postulaciones', registro_id=post.pk, accion__contains='Expiró negociación').exists()
            before = AvisoCumplimiento.objects.filter(proyecto=due).count()
            assert before == 3
            assert AvisoCumplimiento.objects.filter(proyecto=overdue, etapa='vencido').count() == 3
            assert not AvisoCumplimiento.objects.filter(proyecto=future).exists()
            assert not AvisoCumplimiento.objects.filter(usuario=users[2]).exists()
            time.sleep(3)
            assert AvisoCumplimiento.objects.filter(proyecto=due).count() == before
            assert AvisoCumplimiento.objects.filter(proyecto=overdue).count() == 3
            metric('beat', {'pid': beat.pid, 'command': beat.args, 'accelerated_probe_schedule_seconds': 2, 'elapsed_to_both_effects_ms': elapsed_effects_ms, 'deadline_notices': before, 'overdue_notices': 3, 'future_notices': 0, 'stranger_notices': 0, 'negotiations_expired': 1, 'digital_contract': digital.estado, 'vacancies': expired_project.vacantes_disponibles, 'deduplicated_second_tick': True, 'original_schedule': {k: str(v['schedule']) for k,v in settings.RF_ORIGINAL_BEAT_SCHEDULE.items()}, 'timezone': settings.CELERY_TIMEZONE})
        finally:
            for proc in reversed(processes):
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            metric('celery_cleanup', [p.returncode for p in processes])

def test_sse_separa_mensajes_de_notificaciones_y_sincroniza_lectura(people):
    from mensajes.models import Mensaje
    from notificaciones.models import Notificacion
    from notificaciones.views import notificaciones_event_generator
    users, project, contract, cookies = people
    own = Mensaje.objects.create(remitente=users[1], receptor=users[0], contenido='privado propio')
    Mensaje.objects.create(remitente=users[0], receptor=users[1], contenido='privado ajeno')
    Mensaje.objects.create(remitente=users[1], proyecto=project, contenido='grupo sin receptor')
    Notificacion.objects.create(usuario=users[0], tipo='alerta', mensaje='Alerta ajena a mensajes')
    Notificacion.objects.create(usuario=users[0], tipo='alerta', mensaje='Segunda alerta')
    stream = notificaciones_event_generator(users[0], interval=0, max_iterations=2)
    initial = json.loads(next(stream).split('data: ', 1)[1])
    assert initial['unread_count'] == 2
    assert initial['mensajes_no_leidos'] == 1
    own.leido = True
    own.save(update_fields=['leido'])
    event = next(stream)
    assert event.startswith('event: sync\n')
    state = json.loads(event.split('data: ', 1)[1])
    assert state['unread_count'] == 2
    assert state['mensajes_no_leidos'] == 0
    Notificacion.objects.filter(usuario=users[0]).update(leida=True)
    state = json.loads(next(stream).split('data: ', 1)[1])
    assert state['unread_count'] == state['mensajes_no_leidos'] == 0
    stream.close()