from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.validators import URLValidator
from django.db import models

from proyectos.models import Proyecto
from usuarios.models import Usuario


class PrivateMediaStorage(FileSystemStorage):
    """Almacenamiento privado fuera de MEDIA_ROOT sin exposición por URL directa (H-01)."""

    def url(self, name):
        raise ValueError(
            "Los archivos de avances son privados y deben descargarse por la vista autorizada."
        )


def obtener_storage_privado_avances():
    """Almacenamiento privado fuera de MEDIA_ROOT para evidencias de avances (H-01)."""
    return PrivateMediaStorage(location=settings.PRIVATE_MEDIA_ROOT)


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
    archivo_adjunto = models.FileField(
        upload_to='avances/archivos/',
        storage=obtener_storage_privado_avances,
        blank=True,
        null=True,
    )
    # Clave del objeto en Cloudflare R2. Se persiste la clave (no una URL prefirmada,
    # que expira) y la URL de descarga se resuelve bajo demanda en ``evidencia_url``.
    archivo_r2_key = models.CharField(max_length=255, blank=True, default='')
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
            models.UniqueConstraint(
                fields=['entregable'],
                condition=models.Q(estado__in=['pendiente', 'aceptado']),
                name='uniq_avance_activo_por_entregable',
            ),
        ]

    @property
    def evidencia_url(self):
        """URL vigente de la evidencia: firma una descarga R2 nueva o usa el enlace externo."""
        if self.archivo_r2_key:
            from usuarios.services_storage import generar_url_descarga_prefirmada

            url = generar_url_descarga_prefirmada(self.archivo_r2_key)
            if url:
                return url
        return self.archivo_url or ''

    def __str__(self):
        return f"Avance: {self.entregable.titulo} - {self.proyecto.titulo}"
