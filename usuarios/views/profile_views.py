from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse

from logs.services import registrar_auditoria

from ..forms import PerfilDesarrolladorForm, PerfilEmpresaForm
from ..models import PerfilDesarrollador, PerfilEmpresa


@login_required
@transaction.atomic
def editar_perfil(request):
    if request.user.rol == 'empresa':
        perfil = (PerfilEmpresa.objects.select_for_update().filter(usuario=request.user).first()
                  or PerfilEmpresa(usuario=request.user))
        form = PerfilEmpresaForm(request.POST or None, request.FILES or None, instance=perfil)
        redirect_to = f"{reverse('dashboard_empresa')}#perfil"
    elif request.user.rol == 'desarrollador':
        perfil = (PerfilDesarrollador.objects.select_for_update().filter(usuario=request.user).first()
                  or PerfilDesarrollador(usuario=request.user))
        form = PerfilDesarrolladorForm(request.POST or None, request.FILES or None, instance=perfil)
        redirect_to = 'dashboard_desarrollador'
    else: return redirect('inicio')

    # ModelForm.is_valid() muta la instancia: capturar antes de validar.
    campos_auditables = (
        ('nombre_empresa', 'telefono', 'ciudad')
        if request.user.rol == 'empresa'
        else ('telefono', 'programa_formacion', 'ficha')
    )
    anterior = {campo: getattr(perfil, campo) or '' for campo in campos_auditables}
    if request.method == 'POST' and form.is_valid():
        form.save()
        cambios = [campo for campo in campos_auditables
                   if anterior[campo] != (getattr(perfil, campo) or '')]
        registrar_auditoria(
            usuario=request.user,
            accion=f"Actualizó su perfil de {request.user.rol}",
            tabla_afectada=f"perfil_{request.user.rol}",
            registro_id=request.user.id,
            valor_anterior='; '.join(f'{campo}={anterior[campo]}' for campo in cambios) or None,
            valor_nuevo='; '.join(f'{campo}={getattr(perfil, campo) or ""}' for campo in cambios) or None,
        )
        messages.success(request, "Perfil actualizado")
        return redirect(redirect_to)
    return render(request, 'usuarios/editar_perfil.html', {'form': form})
