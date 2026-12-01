"""RF-N31: reconciliación histórica y cálculo transparente por cohorte.

Uso: python manage.py reconciliar_reputaciones
Salida JSON: reputación derivada, R, v, C, m y completados de todo el padrón.
Las cuentas sin perfil se reconcilian creando su perfil vacío correspondiente.
No cambia el significado ni almacena reputación bayesiana en calificacion_promedio.
El comando heredado recalcular_reputaciones permanece compatible e intacto.
"""
import json

from django.core.management.base import BaseCommand
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from proyectos import services
from usuarios.models import PerfilDesarrollador, PerfilEmpresa, Usuario


class Command(BaseCommand):
    help = (
        'Reconcilia promedios simples y proyectos completados; emite JSON con '
        'reputación bayesiana, R, v, C y m de ambas cohortes. '
        'Los puntajes bayesianos y cantidades son derivados, no campos persistidos.'
    )

    def handle(self, *args, **options):
        resultado = {'desarrolladores': [], 'empresas': []}
        with transaction.atomic():
            for usuario_id in Usuario.objects.filter(rol='desarrollador').order_by('pk').values_list('pk', flat=True).iterator():
                perfil, _ = PerfilDesarrollador.objects.get_or_create(usuario_id=usuario_id)
                services.recalcular_reputacion_desarrollador(perfil.usuario_id)
                services.recalcular_proyectos_completados(perfil.usuario_id)
                perfil.refresh_from_db(fields=['num_proyectos_completados'])
                metricas = services.obtener_metricas_reputacion_desarrollador(perfil.usuario_id)
                resultado['desarrolladores'].append({
                    'usuario_id': perfil.usuario_id,
                    **metricas,
                    'proyectos_completados': perfil.num_proyectos_completados,
                })
            for usuario_id in Usuario.objects.filter(rol='empresa').order_by('pk').values_list('pk', flat=True).iterator():
                perfil, _ = PerfilEmpresa.objects.get_or_create(usuario_id=usuario_id)
                services.recalcular_reputacion_empresa(perfil.usuario_id)
                metricas = services.obtener_metricas_reputacion_empresa(perfil.usuario_id)
                resultado['empresas'].append({
                    'usuario_id': perfil.usuario_id,
                    **metricas,
                })
        resultado['totales'] = {
            cohorte: len(filas) for cohorte, filas in resultado.items()
        }
        self.stdout.write(json.dumps(resultado, cls=DjangoJSONEncoder, ensure_ascii=False))
