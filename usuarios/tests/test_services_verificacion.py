"""Unit tests for usuarios.services_verificacion."""

import pytest

from usuarios.models import PerfilEmpresa
from usuarios.services_verificacion import resolver_verificacion_empresa


@pytest.mark.django_db
class TestResolverVerificacionEmpresa:
    def test_rejects_invalid_action_and_missing_notes(self, empresa_user, admin_user):
        perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
        perfil.estado_verificacion = 'en_revision'
        perfil.save()

        ok, tipo, msg = resolver_verificacion_empresa(perfil.id, admin_user, 'invalida')
        assert (ok, tipo) == (False, 'error')
        assert 'no válida' in msg

        ok2, tipo2, msg2 = resolver_verificacion_empresa(perfil.id, admin_user, 'rechazar', notas='')
        assert (ok2, tipo2) == (False, 'error')
        assert 'motivo' in msg2

    def test_approves_company_in_review(self, empresa_user, admin_user):
        perfil, _ = PerfilEmpresa.objects.get_or_create(usuario=empresa_user)
        perfil.estado_verificacion = 'en_revision'
        perfil.razon_social = 'Acme SAS'
        perfil.save()

        ok, tipo, msg = resolver_verificacion_empresa(perfil.id, admin_user, 'aprobar', notas='OK')
        perfil.refresh_from_db()

        assert (ok, tipo) == (True, 'success')
        assert 'verificada' in msg
        assert perfil.estado_verificacion == 'verificada'
        assert perfil.verificado_por_id == admin_user.id
