import logging

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from usuarios.models import Usuario

logger = logging.getLogger(__name__)


def _cache_delete_safe(key):
    try:
        cache.delete(key)
    except Exception:
        logger.warning('No se pudo invalidar la clave de caché %s.', key, exc_info=True)


def _cache_set_safe(key, value, ttl):
    try:
        cache.set(key, value, ttl)
    except Exception:
        logger.warning('No se pudo guardar la clave de caché %s.', key, exc_info=True)


class CategoriaSolucion(models.Model):
    nombre = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=50, unique=True)
    descripcion = models.TextField(blank=True, default='')
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'categorias_solucion'
        verbose_name = 'Categoría de Solución'
        verbose_name_plural = 'Categorías de Solución'
        ordering = ['nombre']

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _cache_delete_safe(f'categoria_nombre:{self.slug}')

    def delete(self, *args, **kwargs):
        slug = self.slug
        result = super().delete(*args, **kwargs)
        _cache_delete_safe(f'categoria_nombre:{slug}')
        return result


class Proyecto(models.Model):
    TIPO_SOLUCION = [
        ('sitio_web', 'Sitio Web'),
        ('aplicacion_movil', 'Aplicación Móvil'),
        ('automatizacion', 'Automatización'),
        ('sistema_escritorio', 'Sistema de Escritorio'),
        ('otro', 'Otro'),
    ]
    PRIORIDAD = [
        ('alta', 'Alta'),
        ('media', 'Media'),
        ('baja', 'Baja'),
    ]
    MODALIDAD = [
        ('remoto', 'Remoto'),
        ('presencial', 'Presencial'),
        ('hibrido', 'Híbrido'),
    ]
    class Estado(models.TextChoices):
        PUBLICADO = 'publicado', 'Publicado'
        EN_DESARROLLO = 'en_desarrollo', 'En Desarrollo'
        EN_REVISION = 'en_revision', 'En Revisión'
        FINALIZADO = 'finalizado', 'Finalizado'
        RECHAZADO = 'rechazado', 'Rechazado'
        INACTIVO = 'inactivo', 'Inactivo'
        EN_DISPUTA = 'en_disputa', 'En Disputa'

    ESTADO = Estado.choices

    empresa = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='proyectos_empresa')
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField()
    tipo_solucion = models.CharField(max_length=30, choices=TIPO_SOLUCION)
    categoria = models.ForeignKey(
        CategoriaSolucion, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='proyectos',
    )
    prioridad = models.CharField(max_length=10, choices=PRIORIDAD, default='media')
    modalidad = models.CharField(max_length=20, choices=MODALIDAD, default='remoto')
    ciudad = models.CharField(max_length=100, blank=True, default='')
    vacantes = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    estado = models.CharField(max_length=25, choices=ESTADO, default='publicado')
    fecha_publicacion = models.DateTimeField(auto_now_add=True)
    fecha_limite = models.DateField(null=True, blank=True)
    fecha_cumplimiento = models.DateField(null=True, blank=True)
    proyecto_origen = models.ForeignKey(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        related_name='proyectos_sucesores', db_column='proyecto_origen_id',
    )

    def __str__(self):
        return f"{self.titulo} ({self.get_estado_display()})"

    def clean(self):
        super().clean()
        if self.modalidad == 'remoto':
            self.ciudad = ''
        elif self.modalidad in ('presencial', 'hibrido') and not (self.ciudad or '').strip():
            raise ValidationError({
                'ciudad': 'La ciudad es obligatoria para proyectos en modalidad presencial o híbrida.'
            })

    def save(self, *args, **kwargs):
        """Mantiene sincronizados `categoria` y `tipo_solucion` y normaliza ciudad."""
        if self.modalidad == 'remoto':
            self.ciudad = ''
        if self.categoria_id and not self.tipo_solucion:
            self.tipo_solucion = self.categoria.slug
        elif self.tipo_solucion and not self.categoria_id:
            categoria = CategoriaSolucion.objects.filter(slug=self.tipo_solucion).first()
            if categoria:
                self.categoria = categoria
        super().save(*args, **kwargs)

    @property
    def vacantes_disponibles(self):
        """Cupos libres reales (RF 2.1.2 / 3.1.1).

        Descuenta contratos activos y negociaciones en curso, que también
        comprometen la vacante. Si la vista anotó el valor, se reutiliza para
        evitar N+1 en los listados.
        """
        anotadas = getattr(self, 'disponibles_anotadas', None)
        if anotadas is not None:
            return max(anotadas, 0)
        from logs.db_objects import metricas_proyecto

        metricas = metricas_proyecto(self.pk, self.vacantes, using=self._state.db or 'default')
        if metricas is not None:
            return metricas['disponibles']
        ocupadas = self.contrataciones.filter(estado__in=['activa', 'en_disputa']).count()
        negociando = self.postulaciones.filter(estado='en_negociacion').count()
        return max(self.vacantes - ocupadas - negociando, 0)

    @property
    def acepta_postulaciones(self):
        """Publicado o en desarrollo con cupo libre y plazo de postulación vigente."""
        if self.fecha_limite and self.fecha_limite < timezone.now().date():
            return False
        return (
            self.estado in ('publicado', 'en_desarrollo')
            and self.vacantes_disponibles > 0
        )

    def get_tipo_solucion_display(self):
        if self.categoria_id:
            try:
                return self.categoria.nombre
            except CategoriaSolucion.DoesNotExist:
                logger.warning('Proyecto %s apunta a categoria_id=%s inexistente.', self.pk, self.categoria_id)
        slug = self.tipo_solucion
        key = f'categoria_nombre:{slug}'
        cached = cache.get(key)
        if cached is not None:
            return cached
        categoria = CategoriaSolucion.objects.filter(slug=slug).first()
        if categoria:
            nombre = categoria.nombre
            _cache_set_safe(key, nombre, 300)
            return nombre
        nombre = dict(self.TIPO_SOLUCION).get(slug, slug)
        _cache_set_safe(key, nombre, 300)
        return nombre

    @property
    def ubicacion_display(self):
        """Retorna la representación legible de la ubicación/modalidad del proyecto."""
        if self.modalidad == 'remoto':
            return 'Remoto (Nivel Nacional)'
        mod_label = dict(self.MODALIDAD).get(self.modalidad, self.modalidad.capitalize())
        if self.ciudad:
            return f"{self.ciudad} · {mod_label}"
        return mod_label

    _SIN_ESTADO_ANTERIOR = object()

    def registrar_cambio_estado(self, nuevo_estado, usuario, estado_anterior=_SIN_ESTADO_ANTERIOR):
        """Registra una entrada en el historial de estados."""
        anterior = self.estado if estado_anterior is self._SIN_ESTADO_ANTERIOR else estado_anterior
        HistorialEstadoProyecto.objects.create(
            proyecto=self,
            estado_anterior=anterior,
            estado_nuevo=nuevo_estado,
            cambiado_por=usuario
        )
        from logs.services import registrar_auditoria

        etiqueta_anterior = anterior if anterior is not None else 'inicio'
        registrar_auditoria(
            usuario=usuario,
            accion=f"Cambió estado del proyecto '{self.titulo}' de {etiqueta_anterior} a {nuevo_estado}",
            tabla_afectada='proyectos',
            registro_id=self.pk,
            valor_anterior=anterior,
            valor_nuevo=nuevo_estado,
        )

    class Meta:
        db_table = 'proyectos'
        indexes = [
            models.Index(fields=['estado'], name='idx_estado'),
            models.Index(fields=['tipo_solucion'], name='idx_proy_tipo'),
            models.Index(fields=['prioridad'], name='idx_proy_prio'),
            models.Index(fields=['fecha_publicacion'], name='idx_fecha_publicacion'),
            # RNF-10: consultas de dashboards (empresa + estado) y listados
            # (estado + orden por fecha_publicacion) eficientes con >10.000 filas
            models.Index(fields=['empresa', 'estado'], name='idx_proy_empresa_estado'),
            models.Index(fields=['estado', 'fecha_publicacion'], name='idx_proy_estado_fecha'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(vacantes__gte=1),
                name='ck_proyecto_vacantes_positivas',
            ),
        ]

class Valoracion(models.Model):
    ROL_EVALUADOR = [
        ('empresa', 'Empresa'),
        ('desarrollador', 'Desarrollador'),
    ]
    proyecto = models.ForeignKey(Proyecto, on_delete=models.PROTECT, related_name='valoraciones', db_column='proyecto_id')
    empresa = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='valoraciones_como_empresa', db_column='empresa_id')
    desarrollador = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='valoraciones_como_dev', db_column='desarrollador_id')
    rol_evaluador = models.CharField(max_length=20, choices=ROL_EVALUADOR, default='empresa')
    puntuacion = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comentario = models.TextField(blank=True, null=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'valoraciones'
        unique_together = ('proyecto', 'desarrollador', 'rol_evaluador')
        verbose_name_plural = "Valoraciones"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(puntuacion__gte=1, puntuacion__lte=5),
                name='ck_valoracion_puntuacion_1_5',
            ),
        ]

    def save(self, *args, **kwargs):
        """RF 5.3.3: una valoración publicada es inmutable."""
        if not self._state.adding:
            raise ValidationError('Una valoración registrada no puede modificarse.')
        return super().save(*args, **kwargs)

class HistorialEstadoProyectoQuerySet(models.QuerySet):
    """Las entradas se agregan, nunca se reescriben por las APIs ORM públicas."""

    def update(self, **kwargs):
        raise ValidationError('El historial de estados no puede modificarse.')

    def delete(self):
        raise ValidationError('El historial de estados no puede eliminarse.')

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError('El historial de estados no puede modificarse.')

    def bulk_create(self, objs, batch_size=None, ignore_conflicts=False,
                    update_conflicts=False, update_fields=None, unique_fields=None):
        if update_conflicts:
            raise ValidationError('El historial de estados no puede modificarse.')
        return super().bulk_create(
            objs, batch_size=batch_size, ignore_conflicts=ignore_conflicts,
            update_conflicts=update_conflicts, update_fields=update_fields,
            unique_fields=unique_fields,
        )


class HistorialEstadoProyecto(models.Model):
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='historial_estados', db_column='proyecto_id')
    estado_anterior = models.CharField(max_length=50, null=True, blank=True)
    estado_nuevo = models.CharField(max_length=50)
    cambiado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, db_column='cambiado_por')
    fecha = models.DateTimeField(auto_now_add=True)

    objects = models.Manager.from_queryset(HistorialEstadoProyectoQuerySet)()

    class Meta:
        db_table = 'historial_estado_proyecto'
        verbose_name_plural = "Historiales de Estados"

    def save(self, *args, **kwargs):
        using = kwargs.get('using') or self._state.db
        if not self._state.adding or (
            self.pk is not None and type(self).objects.using(using).filter(pk=self.pk).exists()
        ):
            raise ValidationError('El historial de estados no puede modificarse.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('El historial de estados no puede eliminarse.')


class RegularizacionCierreProyecto(models.Model):
    """Fecha real de cierre declarada para un proyecto legado sin historial fiable."""

    proyecto = models.OneToOneField(
        Proyecto,
        on_delete=models.PROTECT,
        related_name='regularizacion_cierre',
        db_column='proyecto_id',
    )
    fecha_cierre = models.DateTimeField()
    motivo = models.TextField()
    referencia_evidencia = models.CharField(max_length=300, blank=True, default='')
    registrado_por = models.ForeignKey(
        Usuario,
        on_delete=models.PROTECT,
        related_name='regularizaciones_cierre_registradas',
        db_column='registrado_por_id',
    )
    registrado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'regularizaciones_cierre_proyecto'
        verbose_name = 'Regularización de cierre de proyecto'
        verbose_name_plural = 'Regularizaciones de cierre de proyectos'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('La regularización de cierre no puede modificarse.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('La regularización de cierre no puede eliminarse.')


class ConfiguracionReputacion(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    minimo_confianza = models.PositiveSmallIntegerField(
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'configuracion_reputacion'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1),
                name='configuracion_reputacion_singleton',
            ),
            models.CheckConstraint(
                condition=models.Q(
                    minimo_confianza__gte=1,
                    minimo_confianza__lte=100,
                ),
                name='configuracion_reputacion_minimo_1_100',
            ),
        ]


class Entregable(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente'
        EN_REVISION = 'en_revision', 'En Revisión'
        COMPLETADO = 'completado', 'Completado'

    ESTADO_CHOICES = Estado.choices
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='entregables', db_column='proyecto_id')
    equipo = models.ForeignKey('Equipo', on_delete=models.SET_NULL, null=True, blank=True, related_name='hitos', db_column='equipo_id')
    # SCRUM-309 (HU-E13): asignación individual del hito a un desarrollador concreto
    desarrollador = models.ForeignKey(
        'usuarios.Usuario',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='entregables_asignados',
        db_column='desarrollador_id',
    )
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True, null=True)
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.PENDIENTE)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'entregables'
        indexes = [
            models.Index(fields=['estado'], name='idx_entregables_estado'),
            models.Index(fields=['fecha_creacion'], name='idx_entregables_fecha'),
            # RNF-10: progreso de hitos por proyecto (Count con filtro por estado)
            models.Index(fields=['proyecto', 'estado'], name='idx_entregables_proy_estado'),
        ]

    def __str__(self):
        return f"{self.titulo} - {self.proyecto.titulo}"

    def save(self, *args, **kwargs):
        usuario = kwargs.pop('cambiado_por', None)

        with transaction.atomic():
            super().save(*args, **kwargs)

            if self.estado == 'pendiente' and self.proyecto.estado == 'en_revision':
                proyecto = self.proyecto
                estado_anterior = proyecto.estado
                proyecto.estado = 'en_desarrollo'
                proyecto.save()
                # Registrar el cambio de estado para la auditoría
                proyecto.registrar_cambio_estado('en_desarrollo', usuario, estado_anterior=estado_anterior)

class Equipo(models.Model):
    nombre = models.CharField(max_length=100)
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='equipos', db_column='proyecto_id')
    miembros = models.ManyToManyField(Usuario, related_name='mis_equipos')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'equipos'

    def __str__(self):
        return f"{self.nombre} (Proyecto: {self.proyecto.titulo})"

    def save(self, *args, **kwargs):
        if self.nombre and len(self.nombre) > 100:
            self.nombre = self.nombre[:100]
        super().save(*args, **kwargs)

