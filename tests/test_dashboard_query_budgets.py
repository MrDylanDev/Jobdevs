"""Query-budget regression tests for the 3 role dashboards to catch N+1 regressions early."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from contrataciones.models import Contratacion
from postulaciones.models import Postulacion
from proyectos.models import Entregable, Proyecto


@pytest.mark.django_db
class TestDashboardQueryBudgets:
    def _seed_projects(self, empresa_user, desarrollador_user, count=5):
        for i in range(count):
            proy = Proyecto.objects.create(
                empresa=empresa_user,
                titulo=f'Proyecto Budget {i}',
                estado=Proyecto.Estado.EN_DESARROLLO if i < 2 else Proyecto.Estado.PUBLICADO,
                vacantes=2,
            )
            Entregable.objects.create(proyecto=proy, titulo=f'Hito {i}')
            if i < 2:
                Contratacion.objects.create(
                    proyecto=proy,
                    empresa=empresa_user,
                    desarrollador=desarrollador_user,
                    estado=Contratacion.Estado.ACTIVA,
                )
            else:
                Postulacion.objects.create(
                    proyecto=proy,
                    desarrollador=desarrollador_user,
                    estado=Postulacion.Estado.PENDIENTE,
                )

    def test_dashboard_desarrollador_query_budget(
        self, dev_client, empresa_user, desarrollador_user, django_assert_max_num_queries
    ):
        cache.clear()
        self._seed_projects(empresa_user, desarrollador_user, count=5)
        # +1 respecto al presupuesto anterior: la reputación bayesiana (RF 5.3) se lee en
        # bloque para empresas y desarrollador en vez de promediar por fila.
        with django_assert_max_num_queries(51):
            resp = dev_client.get(reverse('dashboard_desarrollador'))
        assert resp.status_code == 200

    def test_dashboard_empresa_query_budget(
        self, auth_client, empresa_user, desarrollador_user, django_assert_max_num_queries
    ):
        cache.clear()
        self._seed_projects(empresa_user, desarrollador_user, count=5)
        with django_assert_max_num_queries(55):
            resp = auth_client.get(reverse('dashboard_empresa'))
        assert resp.status_code == 200

    def test_dashboard_admin_query_budget(
        self, admin_client, empresa_user, desarrollador_user, django_assert_max_num_queries
    ):
        cache.clear()
        self._seed_projects(empresa_user, desarrollador_user, count=5)
        with django_assert_max_num_queries(65):
            resp = admin_client.get(reverse('dashboard_admin'))
        assert resp.status_code == 200
