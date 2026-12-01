from datetime import date

from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import FichaSena, PerfilDesarrollador, PerfilEmpresa, Usuario
from .services_sena import (
    normalizar_numero_ficha,
    programa_formacion_es_valido,
    programas_formacion_coinciden,
    verificar_desarrollador_automatico,
)
from .utils_dian import validar_documento_identidad


class RegistroUsuarioForm(UserCreationForm):
    nombre = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre Completo'}),
        label="Nombre Completo"
    )
    tipo_documento = forms.ChoiceField(
        choices=[
            ('cedula', 'Cédula de Ciudadanía'),
            ('ti', 'Tarjeta de Identidad'),
            ('nit', 'NIT (Número de Identificación Tributaria)'),
        ],
        required=True,
        initial='cedula',
        widget=forms.Select(attrs={'class': 'form-control', 'id': 'id_tipo_documento'})
    )
    identificacion = forms.CharField(
        max_length=20,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Número de documento'}),
        label="Número de Identificación"
    )
    email = forms.EmailField(required=True)
    fecha_nacimiento = forms.DateField(
        required=True,
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        label="Fecha de Nacimiento"
    )
    rol = forms.ChoiceField(
        choices=[
            ('desarrollador', 'Desarrollador'),
            ('empresa', 'Empresa'),
        ],
        required=True
    )
    ficha = forms.CharField(
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Número de Ficha SENA (ej: 2670123)'}),
        label="Ficha SENA"
    )
    programa_formacion = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Programa de formación (ADSO, etc)'}),
        label="Programa de Formación"
    )
    habilidades = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        label="Habilidades técnicas (Opcional)"
    )
    sector = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Sector (ej: Tecnología, Salud)'}),
        label="Sector Empresarial (Opcional)"
    )
    ciudad = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ciudad (ej: Bogotá, Medellín)'}),
        label="Ciudad de Operación (Opcional)"
    )
    username = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.HiddenInput(),
        label="Nombre de Usuario (Opcional)"
    )
    acepta_terminos = forms.BooleanField(
        required=True,
        error_messages={
            'required': (
                'Debes aceptar las Condiciones del servicio, la Política de '
                'privacidad y la Política de cookies para crear tu cuenta.'
            )
        },
        label="Acepto las Condiciones del servicio, la Política de privacidad y la Política de cookies.",
    )
    
    class Meta:
        model = Usuario
        fields = ('nombre', 'identificacion', 'email', 'fecha_nacimiento', 'rol')
    
    def clean(self):
        cleaned_data = super().clean()
        rol = cleaned_data.get('rol')
        tipo_doc = cleaned_data.get('tipo_documento')

        if rol == 'desarrollador' and tipo_doc not in ('cedula', 'ti'):
            self.add_error(
                'tipo_documento',
                "Un desarrollador solo puede registrarse con Cédula o Tarjeta de Identidad.",
            )
        elif rol == 'empresa' and tipo_doc not in ('nit', 'cedula'):
            self.add_error(
                'tipo_documento',
                "Una empresa solo puede registrarse con NIT o Cédula de Ciudadanía.",
            )

        identificacion = cleaned_data.get('identificacion')
        if identificacion and tipo_doc and not self.has_error('tipo_documento'):
            try:
                identificacion_limpia = validar_documento_identidad(identificacion, tipo_doc)
            except ValueError as exc:
                self.add_error('identificacion', str(exc))
            else:
                if Usuario.objects.filter(identificacion=identificacion_limpia).exists():
                    self.add_error(
                        'identificacion',
                        "Este número de identificación/NIT ya se encuentra registrado.",
                    )
                else:
                    cleaned_data['identificacion'] = identificacion_limpia

        email = cleaned_data.get('email')
        username = (cleaned_data.get('username') or '').strip()
        if not username and email:
            cleaned_data['username'] = email.strip().lower()

        # SCRUM-229 (RF 1.2.1): validar coherencia del programa de formación SENA.
        if rol == 'desarrollador':
            programa = (cleaned_data.get('programa_formacion') or '').strip()
            ficha_texto = (cleaned_data.get('ficha') or '').strip()
            if not ficha_texto and not self.has_error('ficha'):
                self.add_error('ficha', 'La ficha SENA es obligatoria para desarrolladores.')
            if not programa and not self.has_error('programa_formacion'):
                self.add_error('programa_formacion', 'El programa de formación es obligatorio para desarrolladores.')
            if programa:
                if ficha_texto:
                    ficha_obj = FichaSena.objects.filter(
                        numero_ficha=normalizar_numero_ficha(ficha_texto),
                        activa=True,
                    ).first()
                    if ficha_obj and not programas_formacion_coinciden(
                        programa, ficha_obj.programa_formacion
                    ):
                        self.add_error(
                            'programa_formacion',
                            'El programa de formación no coincide con el programa oficial '
                            'registrado para esta ficha SENA.',
                        )
                elif not programa_formacion_es_valido(programa):
                    self.add_error(
                        'programa_formacion',
                        'Ingresa un programa de formación SENA válido del área de '
                        'tecnología o software.',
                    )

        return cleaned_data

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if email and Usuario.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Este correo electrónico ya se encuentra registrado.")
        return email

    def clean_identificacion(self):
        identificacion = (self.cleaned_data.get('identificacion') or '').strip()
        if identificacion and Usuario.objects.filter(identificacion=identificacion).exists():
            raise forms.ValidationError("Este número de identificación/NIT ya se encuentra registrado.")
        return identificacion

    def clean_fecha_nacimiento(self):
        fecha = self.cleaned_data.get('fecha_nacimiento')
        if fecha:
            today = date.today()
            edad = today.year - fecha.year - ((today.month, today.day) < (fecha.month, fecha.day))
            if edad < 18:
                raise forms.ValidationError("Debes ser mayor de edad (18 años) para registrarte en la plataforma.")
        return fecha

    def save(self, commit=True):
        user = super().save(commit=False)
        email = (self.cleaned_data.get('email') or '').strip().lower()
        username = (self.cleaned_data.get('username') or '').strip()
        user.email = email
        user.username = username if username else email
        user.nombre = self.cleaned_data['nombre']
        user.identificacion = self.cleaned_data['identificacion']
        user.rol = self.cleaned_data['rol']
        user.fecha_nacimiento = self.cleaned_data['fecha_nacimiento']
        
        if commit:
            user.save()
            
            # Crear perfil según el rol seleccionado
            if user.rol == 'empresa':
                perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=user)
                sector = (self.cleaned_data.get('sector') or '').strip()
                ciudad = (self.cleaned_data.get('ciudad') or '').strip()
                if sector:
                    perfil.sector = sector
                if ciudad:
                    perfil.ciudad = ciudad
                if not perfil.nombre_empresa:
                    perfil.nombre_empresa = user.nombre
                perfil.save()
            elif user.rol == 'desarrollador':
                perfil, _ = PerfilDesarrollador.objects.get_or_create(usuario=user)
                ficha = (self.cleaned_data.get('ficha') or '').strip()
                programa = (self.cleaned_data.get('programa_formacion') or '').strip()
                perfil.habilidades = (self.cleaned_data.get('habilidades') or '').strip()
                perfil.programa_formacion = programa
                if ficha:
                    perfil.ficha = ficha
                perfil.save()
                if ficha:
                    verificar_desarrollador_automatico(
                        perfil=perfil,
                        numero_ficha=ficha,
                        programa_formacion=programa,
                        usuario_solicitante=user,
                    )
        
        return user

class PerfilEmpresaForm(forms.ModelForm):
    class Meta:
        model = PerfilEmpresa
        fields = ['nombre_empresa', 'logo', 'sector', 'telefono', 'ciudad', 'descripcion', 'stack_interes']
        widgets = {
            'nombre_empresa': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre de la empresa'}),
            'logo': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'sector': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Sector (ej: Tecnología)'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Teléfono'}),
            'ciudad': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ciudad'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Breve descripción...'}),
            'stack_interes': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Python, Django, React, PostgreSQL, Docker'}),
        }

class PerfilDesarrolladorForm(forms.ModelForm):
    class Meta:
        model = PerfilDesarrollador
        fields = ['foto_perfil', 'telefono', 'programa_formacion', 'ficha', 'habilidades', 'portafolio_url']
        widgets = {
            'foto_perfil': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Teléfono de contacto (ej: 3001234567)'}),
            'portafolio_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://github.com/tu-usuario'}),
            'programa_formacion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Programa de formación (ADSO, etc)'}),
            'ficha': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Número de Ficha'}),
            'habilidades': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Lista tus habilidades (ej: Python, Java, SQL...)'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # SCRUM-171: Si el desarrollador ya está verificado o en revisión, bloquear ficha y programa de formación
        if self.instance and self.instance.pk and self.instance.estado_verificacion in ('verificado', 'en_revision'):
            self.fields['ficha'].disabled = True
            self.fields['programa_formacion'].disabled = True

    def clean_ficha(self):
        if self.instance and self.instance.pk and self.instance.estado_verificacion in ('verificado', 'en_revision'):
            return self.instance.ficha
        return (self.cleaned_data.get('ficha') or '').strip()

    def clean_programa_formacion(self):
        if self.instance and self.instance.pk and self.instance.estado_verificacion in ('verificado', 'en_revision'):
            return self.instance.programa_formacion
        return (self.cleaned_data.get('programa_formacion') or '').strip()

    def save(self, commit=True):
        # Concurrencia segura: preservar ficha y programa si el registro en DB está protegido
        if self.instance and self.instance.pk:
            from django.db import transaction
            with transaction.atomic():
                actual = PerfilDesarrollador.objects.select_for_update().get(pk=self.instance.pk)
                if actual.estado_verificacion in ('verificado', 'en_revision'):
                    self.instance.ficha = actual.ficha
                    self.instance.programa_formacion = actual.programa_formacion
                    self.instance.estado_verificacion = actual.estado_verificacion
        return super().save(commit=commit)

