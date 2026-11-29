import hashlib
import json
from decimal import Decimal

from django.db import models

from proyectos.models import Proyecto
from usuarios.models import Usuario


class ContratacionManager(models.Manager):
    def desarrolladores_activos(self, proyecto):
        """Retorna queryset de Usuarios con contratación activa en el proyecto."""
        return Usuario.objects.filter(
            id__in=self.filter(proyecto=proyecto, estado=Contratacion.Estado.ACTIVA).values_list(
                'desarrollador_id', flat=True
            )
        )


class Contratacion(models.Model):
    class Estado(models.TextChoices):
        ACTIVA = 'activa', 'Activa'
        FINALIZADA = 'finalizada', 'Finalizada'
        CANCELADA = 'cancelada', 'Cancelada'
        EN_DISPUTA = 'en_disputa', 'En Disputa'

    ESTADO = Estado.choices
    proyecto = models.ForeignKey(Proyecto, on_delete=models.PROTECT, related_name='contrataciones')
    desarrollador = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='contrataciones_dev')
    empresa = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='contrataciones_emp')
    fecha_inicio = models.DateField(auto_now_add=True)
    estado = models.CharField(max_length=25, choices=Estado.choices, default=Estado.ACTIVA)
    motivo_cancelacion = models.TextField(blank=True, null=True)

    objects = ContratacionManager()

    class Meta:
        db_table = 'contrataciones'
        unique_together = ('proyecto', 'desarrollador')
        indexes = [
            models.Index(fields=['proyecto', 'desarrollador', 'estado'], name='idx_proy_dev_est'),
            models.Index(fields=['empresa'], name='idx_empresa_contratos'),
            # RNF-10: dashboards por empresa filtrando contratos activos
            models.Index(fields=['empresa', 'estado'], name='idx_contratos_empresa_estado'),
        ]

    def __str__(self):
        return f"Contrato: {self.proyecto.titulo}"



class SolicitudCancelacion(models.Model):
    class Causal(models.TextChoices):
        ACUERDO_MUTUO = 'acuerdo_mutuo', 'Acuerdo mutuo'
        INCUMPLIMIENTO = 'incumplimiento', 'Incumplimiento de obligaciones'
        INACTIVIDAD = 'inactividad', 'Inactividad demostrable'
        FUERZA_MAYOR = 'fuerza_mayor', 'Fuerza mayor'

    class Estado(models.TextChoices):
        PENDIENTE_ACUERDO = 'pendiente_acuerdo', 'Pendiente de confirmación de la contraparte'
        PENDIENTE_REVISION = 'pendiente_revision', 'Pendiente de revisión administrativa'
        APROBADA = 'aprobada', 'Aprobada'
        RECHAZADA = 'rechazada', 'Rechazada'

    CAUSALES = Causal.choices
    ESTADOS = Estado.choices

    contratacion = models.ForeignKey(
        Contratacion, on_delete=models.PROTECT, related_name='solicitudes_cancelacion',
    )
    solicitante = models.ForeignKey(Usuario, on_delete=models.PROTECT, related_name='+')
    causal = models.CharField(max_length=25, choices=Causal.choices)
    motivo = models.TextField()
    evidencia = models.TextField(blank=True)
    estado = models.CharField(max_length=25, choices=Estado.choices)
    resuelto_por = models.ForeignKey(
        Usuario, on_delete=models.PROTECT, null=True, blank=True, related_name='+',
    )
    dictamen = models.TextField(blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'solicitudes_cancelacion'
        constraints = [
            models.UniqueConstraint(
                fields=['contratacion'],
                condition=models.Q(estado__in=['pendiente_acuerdo', 'pendiente_revision']),
                name='uq_cancelacion_pendiente_contrato',
            ),
        ]


class ContratoDigital(models.Model):
    class Estado(models.TextChoices):
        BORRADOR = 'borrador', 'Borrador'
        PENDIENTE_FIRMA = 'pendiente_firma', 'Pendiente de Firma'
        FIRMADO = 'firmado', 'Firmado'
        RECHAZADO = 'rechazado', 'Rechazado'
        EXPIRADO = 'expirado', 'Expirado'

    ESTADO_CONTRATO = Estado.choices
    MONEDAS = [('COP', 'COP'), ('USD', 'USD')]
    FORMAS_PAGO = [
        ('unico_finalizar', 'Pago único al finalizar'),
        ('por_hito', 'Pago por hito completado'),
        ('mensual', 'Pago mensual'),
    ]
    MEDIOS_PAGO = [
        ('transferencia', 'Transferencia bancaria'),
        ('efectivo', 'Efectivo'),
        ('consignacion', 'Consignación / Depósito'),
        ('acuerdo_mutuo', 'Acuerdo mutuo'),
    ]

    postulacion = models.OneToOneField(
        'postulaciones.Postulacion', on_delete=models.CASCADE, related_name='contrato_digital')
    contratacion = models.OneToOneField(
        'contrataciones.Contratacion', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='contrato_digital')

    # Términos y condiciones
    monto = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    moneda = models.CharField(max_length=5, choices=MONEDAS, default='COP')
    forma_pago = models.CharField(max_length=30, choices=FORMAS_PAGO, default='por_hito')
    medio_pago = models.CharField(
        max_length=30, choices=MEDIOS_PAGO, default='transferencia', blank=True, null=True,
        help_text="Canal o medio de pago acordado (Transferencia, Efectivo, etc.)"
    )
    clausulas = models.TextField(default=(
        "1. OBJETO: El desarrollador se compromete a realizar las actividades acordadas para el proyecto. "
        "2. ENTREGABLES: Los avances deberán registrarse con evidencias verificables. "
        "3. PAGO: La empresa se compromete a liquidar el monto acordado según la forma de pago establecida. "
        "4. CONFIDENCIALIDAD: La información compartida es de carácter privado."
    ))
    comentarios_adicionales = models.TextField(blank=True, default='')
    disclaimer = models.TextField(default=(
        "Este contrato digital es un acuerdo de voluntades. "
        "La plataforma no procesa pagos ni reemplaza un contrato laboral formal."
    ))

    estado = models.CharField(max_length=30, choices=Estado.choices, default=Estado.BORRADOR)

    # Firmas digitales y hash
    firmado_empresa = models.BooleanField(default=False)
    fecha_firma_empresa = models.DateTimeField(null=True, blank=True)
    firmado_desarrollador = models.BooleanField(default=False)
    fecha_firma_desarrollador = models.DateTimeField(null=True, blank=True)
    hash_contrato = models.CharField(max_length=64, blank=True, null=True, unique=True)
    hash_documento = models.CharField(
        max_length=64,
        blank=True,
        null=True,
        help_text="SHA-256 del contenido contractual inmutable congelado en la primera firma.",
    )
    perfil_profesional = models.JSONField(
        null=True, blank=True,
        help_text="Evidencia del perfil y mensaje de postulación fijada en la primera firma.",
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'contratos_digitales'

    def __str__(self):
        return f"Contrato digital #{self.pk} - postulación {self.postulacion_id} ({self.estado})"

    def obtener_perfil_profesional(self):
        """Vista previa actual o evidencia fijada desde la primera firma."""
        if self.perfil_profesional is not None:
            return self.perfil_profesional
        if self.firmado_empresa or self.firmado_desarrollador:
            return None  # Contrato legado: no inventar una evidencia anterior.
        postulacion = self.postulacion
        desarrollador = postulacion.desarrollador  # type: ignore[attr-defined]
        perfil = getattr(desarrollador, 'perfil_desarrollador', None)
        return {
            'version': 1,
            'nombre': desarrollador.nombre or desarrollador.username,
            'condicion_sena': perfil.condicion_sena if perfil else '',
            'estado_verificacion': perfil.estado_verificacion if perfil else 'sin_verificar',
            'programa_formacion': (perfil.programa_formacion or '') if perfil else '',
            'ficha': (perfil.ficha or '') if perfil else '',
            'habilidades': (perfil.habilidades or '') if perfil else '',
            'portafolio_url': (perfil.portafolio_url or '') if perfil else '',
            'postulacion_id': postulacion.pk,  # type: ignore[attr-defined]
            'mensaje_postulacion': postulacion.mensaje or '',  # type: ignore[attr-defined]
        }

    def calcular_hash(self) -> str:
        """SHA-256 determinista de los datos clave del contrato."""
        postulacion = self.postulacion
        partes = [
            str(postulacion.pk),
            str(postulacion.proyecto_id),
            str(postulacion.proyecto.empresa_id),
            str(postulacion.desarrollador_id),
            f"{Decimal(str(self.monto)):.2f}" if self.monto is not None else '',
            self.moneda,
            self.forma_pago,
            self.medio_pago or '',
            self.clausulas,
            self.fecha_firma_empresa.isoformat() if self.fecha_firma_empresa else '',
            self.fecha_firma_desarrollador.isoformat() if self.fecha_firma_desarrollador else '',
        ]
        if self.perfil_profesional is not None:
            partes.append(json.dumps(
                self.perfil_profesional, ensure_ascii=False, sort_keys=True,
                separators=(',', ':'),
            ))
        return hashlib.sha256('|'.join(partes).encode('utf-8')).hexdigest()

    def calcular_hash_documento(self) -> str:
        """Hash determinista del contenido contractual, sin timestamps de firma."""
        postulacion = self.postulacion
        partes = [
            str(postulacion.pk),
            str(postulacion.proyecto_id),
            str(postulacion.proyecto.empresa_id),
            str(postulacion.desarrollador_id),
            f"{Decimal(str(self.monto)):.2f}" if self.monto is not None else '',
            self.moneda or '',
            self.forma_pago or '',
            self.medio_pago or '',
            self.clausulas or '',
        ]
        if self.perfil_profesional is not None:
            partes.append(json.dumps(
                self.perfil_profesional, ensure_ascii=False, sort_keys=True,
                separators=(',', ':'),
            ))
        return hashlib.sha256('|'.join(partes).encode('utf-8')).hexdigest()

    @property
    def esta_firmado(self) -> bool:
        return self.firmado_empresa and self.firmado_desarrollador

    @property
    def monto_formateado(self) -> str:
        """Formatea el monto según la moneda seleccionada (COP o USD) respetando las convenciones financieras (SCRUM-202)."""
        if self.monto is None:
            return "$ 0 COP" if self.moneda == 'COP' else "$ 0.00 USD"
        m = Decimal(str(self.monto))
        if self.moneda == 'COP':
            if m % 1 == 0:
                entero = int(m)
                return f"$ {entero:,} COP".replace(",", ".")
            else:
                partes = f"{m:,.2f}".split(".")
                entero = partes[0].replace(",", ".")
                decimal = partes[1]
                return f"$ {entero},{decimal} COP"
        elif self.moneda == 'USD':
            return f"$ {m:,.2f} USD"
        return f"$ {m:,.2f} {self.moneda}"
