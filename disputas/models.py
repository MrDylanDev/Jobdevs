from django.db import models

from contrataciones.models import Contratacion
from proyectos.models import Proyecto
from usuarios.models import Usuario

from .validators import validar_evidencia_archivo


class Disputa(models.Model):
    class Estado(models.TextChoices):
        ABIERTA = 'abierta', 'Abierta'
        EN_MEDIACION = 'en_mediacion', 'En Mediación'
        RESUELTA = 'resuelta', 'Resuelta'
        CANCELADA = 'cancelada', 'Cancelada'

    ESTADO = Estado.choices
    RESOLUCION = [
        ('reanudar_proyecto', 'Reanudar Proyecto'),
        ('cancelar_contrato', 'Cancelar Contrato'),
        ('sancionar_empresa', 'Sancionar Empresa'),
        ('sancionar_desarrollador', 'Sancionar Desarrollador'),
    ]
    FAMILIA_POR_RESOLUCION = {
        'reanudar_proyecto': 'continuidad',
        'cancelar_contrato': 'terminacion',
        'sancionar_empresa': 'sancion',
        'sancionar_desarrollador': 'sancion',
    }
    CATEGORIA_FUERZA_MAYOR = ('fuerza_mayor', 'Fuerza mayor: solicitud de revisión sin atribuir incumplimiento')
    CATEGORIAS_EMPRESA = [
        CATEGORIA_FUERZA_MAYOR,
        ('inactividad', 'Inactividad prolongada de la contraparte'),
        ('incumplimiento_contractual', 'Incumplimiento de plazos, abandono o falta de entregas'),
        ('entrega_defectuosa', 'Entregables defectuosos, no funcionales o fuera de especificaciones'),
        ('falta_etica_confidencialidad', 'Violación a confidencialidad, propiedad intelectual o filtración'),
        ('falta_comunicacion_grave', 'Desaparición o pérdida prolongada de comunicación'),
        ('desviacion_alcance', 'Desviación no acordada del alcance técnico'),
    ]

    CATEGORIAS_DESARROLLADOR = [
        CATEGORIA_FUERZA_MAYOR,
        ('inactividad', 'Inactividad prolongada de la contraparte'),
        ('retencion_fondos', 'Retención injustificada de pagos o negativa en liberación de hitos'),
        ('desviacion_alcance', 'Exigencia abusiva de requerimientos fuera de contrato (Scope Creep)'),
        ('bloqueo_insumos', 'Falta prolongada de accesos, credenciales, servidores o respuesta'),
        ('incumplimiento_contractual', 'Incumplimiento de acuerdos o términos contractuales'),
        ('falta_etica_confidencialidad', 'Conducta hostil, agresión o falta de ética profesional'),
    ]

    CATEGORIAS = [
        CATEGORIA_FUERZA_MAYOR,
        ('inactividad', 'Inactividad prolongada de la contraparte'),
        ('incumplimiento_contractual', 'Incumplimiento contractual o abandono de actividades'),
        ('entrega_defectuosa', 'Entregables defectuosos, no funcionales o fuera de especificaciones'),
        ('retencion_fondos', 'Retención indebida de fondos o conflicto en liberación de hitos'),
        ('desviacion_alcance', 'Desviación crítica de alcance (Scope Creep abusivo)'),
        ('falta_etica_confidencialidad', 'Violación a confidencialidad, propiedad intelectual o agresión'),
        ('falta_comunicacion_grave', 'Desaparición o pérdida prolongada de comunicación'),
        ('bloqueo_insumos', 'Falta prolongada de accesos, credenciales, servidores o respuesta'),
    ]

    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='disputas')
    contratacion = models.ForeignKey(
        Contratacion, on_delete=models.SET_NULL, null=True, blank=True, related_name='disputas'
    )
    iniciado_por = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='disputas_iniciadas')
    mediador = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='disputas_mediadas'
    )
    categoria = models.CharField(
        max_length=40,
        choices=CATEGORIAS,
        default='incumplimiento_contractual',
    )
    motivo = models.TextField()
    evidencia_url = models.URLField(max_length=500, blank=True, default='')
    evidencia_archivo = models.FileField(
        upload_to='evidencias_disputas/', blank=True,
        validators=[validar_evidencia_archivo],
    )
    declara_evidencia_no_disponible = models.BooleanField(default=False)
    estado = models.CharField(max_length=20, choices=ESTADO, default='abierta')
    resolucion = models.CharField(max_length=30, choices=RESOLUCION, null=True, blank=True)
    notas_resolucion = models.TextField(blank=True, default='')
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'disputas'
        ordering = ['-fecha_creacion']
        indexes = [
            models.Index(fields=['estado', '-fecha_creacion'], name='disputas_est_fecha_idx'),
            models.Index(fields=['proyecto', 'estado'], name='disputas_proy_est_idx'),
            models.Index(fields=['iniciado_por', '-fecha_creacion'], name='disputas_ini_fecha_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['contratacion'],
                condition=models.Q(estado__in=['abierta', 'en_mediacion']),
                name='uq_disputa_activa_por_contratacion',
            ),
        ]

    def __str__(self):
        return f"Disputa #{self.pk} - {self.proyecto_id} ({self.get_estado_display()})"

    @property
    def familia_resolucion(self):
        return self.FAMILIA_POR_RESOLUCION.get(self.resolucion)


class MensajeDisputa(models.Model):
    disputa = models.ForeignKey(Disputa, on_delete=models.CASCADE, related_name='mensajes')
    emisor = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='mensajes_disputa')
    contenido = models.TextField()
    fecha_envio = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'mensajes_disputa'
        ordering = ['fecha_envio']

    def __str__(self):
        return f"Mensaje de {self.emisor_id} en disputa {self.disputa_id}"
