from django.core.validators import URLValidator
from django.db import models

from proyectos.models import Proyecto
from usuarios.models import Usuario


class Avance(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente de Revisión'
        ACEPTADO = 'aceptado', 'Aceptado'
        RECHAZADO = 'rechazado', 'Rechazado'

    ESTADOS = Estado.choices
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='avances')
    desarrollador = models.ForeignKey(Usuario, on_delete=models.CASCADE, limit_choices_to={'rol': 'desarrollador'}, related_name='avances_realizados')
    entregable = models.ForeignKey('proyectos.Entregable', on_delete=models.CASCADE, db_column='entregable_id')
    descripcion = models.TextField()
    archivo_url = models.URLField(max_length=500, blank=True, null=True, validators=[URLValidator(schemes=['http', 'https'])])
    archivo_adjunto = models.FileField(upload_to='avances/archivos/', blank=True, null=True)
    fecha_hora = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(max_length=20, choices=ESTADOS, default='pendiente')
    comentario_revision = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'avances'
        indexes = [
            models.Index(fields=['proyecto', 'estado'], name='avances_proy_estado_idx'),
            models.Index(fields=['desarrollador', '-fecha_hora'], name='avances_dev_fecha_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['entregable'],
                condition=models.Q(estado='pendiente', entregable__isnull=False),
                name='uq_avance_pendiente_por_entregable',
            ),
        ]

    def __str__(self):
        return f"Avance: {self.entregable.titulo} - {self.proyecto.titulo}"
