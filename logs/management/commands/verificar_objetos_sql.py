"""Inspección de los objetos propios; no modifica datos ni el esquema."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import connections


EXPECTED = {
    'views': {'jobdevs_v_proyectos', 'jobdevs_v_hitos', 'jobdevs_v_valoraciones'},
    'functions': {'jobdevs_metricas_proyecto', 'jobdevs_proteger_registro'},
    'procedures': {
        'jobdevs_depurar_notificaciones', 'jobdevs_eliminar_sesiones',
        'jobdevs_revocar_excepcion', 'jobdevs_marcar_notificaciones_leidas',
    },
    'triggers': {
        'jobdevs_historial_inmutable', 'jobdevs_logs_inmutables',
        'jobdevs_regularizacion_inmutable',
    },
}


class Command(BaseCommand):
    help = 'Verifica los 12 objetos nativos y triggers habilitados en PostgreSQL; salida JSON de solo lectura.'

    def add_arguments(self, parser):
        parser.add_argument('--database', default='default', choices=tuple(connections))

    def handle(self, *args, **options):
        connection = connections[options['database']]
        if connection.vendor != 'postgresql':
            raise CommandError('Los objetos SQL nativos requieren PostgreSQL; SQLite usa alternativas ORM.')
        with connection.cursor() as cursor:
            cursor.execute("SELECT viewname FROM pg_catalog.pg_views WHERE schemaname='public' AND viewname LIKE 'jobdevs_%' ORDER BY viewname")
            views = [row[0] for row in cursor.fetchall()]
            cursor.execute(
                "SELECT p.proname, p.prokind, p.prosecdef, pg_catalog.pg_get_function_identity_arguments(p.oid) "
                "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='public' AND p.proname LIKE 'jobdevs_%' ORDER BY p.proname"
            )
            routines = cursor.fetchall()
            cursor.execute(
                "SELECT t.tgname, c.relname, t.tgenabled, t.tgdeferrable, t.tginitdeferred "
                "FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND NOT t.tgisinternal AND t.tgname LIKE 'jobdevs_%' ORDER BY t.tgname"
            )
            triggers = cursor.fetchall()
            cursor.execute('SELECT current_user, rolsuper FROM pg_catalog.pg_roles WHERE rolname=current_user')
            role, superuser = cursor.fetchone()
        actual = {
            'views': views,
            'functions': [row[0] for row in routines if row[1] == 'f'],
            'procedures': [row[0] for row in routines if row[1] == 'p'],
            'triggers': [row[0] for row in triggers],
        }
        issues = []
        for category, names in EXPECTED.items():
            if set(actual[category]) != names or len(actual[category]) != len(names):
                issues.append(f'{category}: esperado {sorted(names)}, observado {actual[category]}')
        for name, _, enabled, deferrable, initially_deferred in triggers:
            if enabled not in ('O', 'A'):
                issues.append(f'Trigger no activo para tráfico normal: {name} ({enabled})')
            should_defer = name in {'jobdevs_historial_inmutable', 'jobdevs_logs_inmutables'}
            if (deferrable, initially_deferred) != (should_defer, should_defer):
                issues.append(f'Modo de validación incorrecto: {name}')
        if any(row[2] for row in routines):
            issues.append('Una rutina usa SECURITY DEFINER en lugar de SECURITY INVOKER')
        report = {
            'ok': not issues, 'database_alias': options['database'],
            'counts': {key: len(value) for key, value in actual.items()},
            'objects': actual,
            'routines': [{'name': r[0], 'kind': r[1], 'security_definer': r[2], 'arguments': r[3]} for r in routines],
            'triggers': [{'name': t[0], 'table': t[1], 'enabled': t[2], 'deferrable': t[3], 'initially_deferred': t[4]} for t in triggers],
            'role': role, 'role_is_superuser': superuser,
            'limits': ['No verifica equivalencia de definiciones SQL ni permisos de todos los roles.',
                       'No protege contra TRUNCATE ni bypass del propietario/superusuario.',
                       'Los DELETE SQL de historial/logs no están interceptados para conservar cascadas.'],
            'issues': issues,
        }
        self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
        if issues:
            raise CommandError('La instalación de objetos SQL está incompleta o alterada.')
