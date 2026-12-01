"""Contrato documental V5: evidencia automática no cambia la ejecución manual."""
import importlib.util
import json
from pathlib import Path
import unittest

# Dependencia documental opcional: no instalar openpyxl en el entorno app.
if importlib.util.find_spec('openpyxl') is None:
    raise unittest.SkipTest('openpyxl opcional: ejecutar contrato documental con DOC_PY')

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cases_generator', ROOT / 'scripts/generate_test_cases_xlsx.py')
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


class TestAuditedCases(unittest.TestCase):
    def test_build_audited_book_preserves_manual_state_and_official_ids(self):
        source = {'sheets': {
            'Casos RF': [['Caso', 'Requisito', 'Estado'], ['CP-RF-1.1.1', 'RF 1.1.1', 'Pasó (Local)']],
            'Casos RNF': [['Caso', 'Requisito RNF', 'Estado'], ['CP-RNF-28', 'RNF-28', 'Pasó (Local)']],
        }, 'legacy': [], 'equivalences': []}
        ledger = {'rf_status': {'RF 1.1.1': 'parcial'}, 'criteria': [], 'runs': [], 'counts': {}}
        rnf = {'RNF-28': {'status': 'PARCIAL (Despliegue)', 'residual': 'Beat real pendiente'}}
        book = generator.build_audited_workbook(source, ledger, rnf)
        rows = list(book['Casos RF'].values)
        headers, row = rows[0], rows[1]
        self.assertEqual(row[headers.index('Dictamen vigente')], 'parcial')
        self.assertEqual(row[headers.index('Estado manual')], 'No ejecutado')
        self.assertEqual(row[headers.index('Estado importado V5')], 'Pasó (Local)')
        self.assertEqual(book['Casos RNF'].cell(2, list(book['Casos RNF'].values)[0].index('Dictamen vigente') + 1).value, 'PARCIAL (Despliegue)')
    def test_current_criteria_are_not_inherited_from_historical_v5(self):
        source = {'sheets': {'Casos RF': [
            ['Caso', 'Requisito', 'Criterios de aceptación', 'Estado'],
            ['CP-RF-1.1.1', 'RF 1.1.1', 'texto anterior', 'Pasó (Local)']]}}
        ledger = {'rf_status': {'RF 1.1.1': 'verificado_local'}, 'runs': [], 'criteria': [{
            'source_id': 'RF 1.1.1', 'criterion_id': 'RF 1.1.1:D', 'criterion_text': 'texto vigente',
            'observed': 'observado', 'residual_action': '', 'tests': []}]}
        book = generator.build_audited_workbook(source, ledger, {})
        headers, row = list(book['Casos RF'].values)
        self.assertIn('Criterios importados V5', headers)
        self.assertEqual(row[headers.index('Criterios vigentes')], 'RF 1.1.1:D: texto vigente')
        self.assertEqual(row[headers.index('Criterios importados V5')], 'texto anterior')

    def test_reference_correction_keeps_ledger_untouched(self):
        source = {'sheets': {'Casos RF': [['Caso', 'Requisito'], ['CP-RF-1.1.1', 'RF 1.1.1']]},
                  'reference_corrections': {'old.py::Wrong::test_x': 'old.py::Actual::test_x'}}
        ledger = {'rf_status': {'RF 1.1.1': 'verificado_local'}, 'runs': [], 'criteria': [{
            'source_id': 'RF 1.1.1', 'criterion_id': 'D', 'criterion_text': 'x', 'observed': '',
            'residual_action': '', 'tests': [{'definition': 'old.py::Wrong::test_x'}]}]}
        book = generator.build_audited_workbook(source, ledger, {})
        headers, row = list(book['Casos RF'].values)
        self.assertEqual(row[headers.index('Nodos ledger')], 'old.py::Actual::test_x')
        self.assertEqual(ledger['criteria'][0]['tests'][0]['definition'], 'old.py::Wrong::test_x')

    def test_current_failure_is_visible_without_promoting_manual_status(self):
        source = {'sheets': {'Casos RF': [['Caso', 'Requisito'], ['CP-RF-3.1.2', 'RF 3.1.2']]},
                  'closure_incidents': {'RF 3.1.2': 'R29-E2E: fallo actual de redirección'}}
        ledger = {'rf_status': {'RF 3.1.2': 'verificado_local'}, 'runs': [], 'criteria': []}
        book = generator.build_audited_workbook(source, ledger, {})
        headers, row = list(book['Casos RF'].values)
        self.assertIn('R29-E2E', row[headers.index('Incidencia de cierre actual')])
        self.assertEqual(row[headers.index('Estado manual')], 'No ejecutado')

    def test_duplicate_requirement_is_rejected(self):
        source = {'sheets': {'Casos RF': [['Caso', 'Requisito'], ['CP-A', 'RF 1.1.1'], ['CP-B', 'RF 1.1.1']],
                             'Casos RNF': [['Caso', 'Requisito RNF']], 'Negativos': [['Caso']], 'Flujo E2E': [['Caso']]}, 'rnf': {}}
        with self.assertRaises(ValueError):
            generator.validate_source(source, {'rf_status': {'RF 1.1.1': 'parcial'}})

    def test_regeneration_preserves_manual_evidence_by_exact_id(self):
        from openpyxl import Workbook
        previous = Workbook()
        assert previous.active is not None
        previous.active.title = 'Casos RF'
        headers = ['Caso'] + generator.MANUAL
        previous.active.append(headers)
        previous.active.append(['CP-RF-1.1.1', 'Falló', 'fallo manual', 'evidence.png', 'BUG-1', 'QA', '2026-11-29', 'local', 'abc'])
        current = Workbook()
        assert current.active is not None
        current.active.title = 'Casos RF'
        current.active.append(headers)
        current.active.append(['CP-RF-1.1.1', 'No ejecutado'] + [''] * 7)
        generator.preserve_manual(current, previous)
        self.assertEqual(list(current.active.values), list(previous.active.values))

    def test_real_source_ids_match_ledger_and_rnf(self):
        source = json.loads((ROOT / 'docs/fuentes/casos_prueba_v5_auditoria.json').read_text())
        ledger = json.loads((ROOT / 'docs/AUDITORIA_RF_CRITERIOS.json').read_text())
        generator.validate_source(source, ledger)
        self.assertEqual(len(ledger['rf_status']), 97)
        self.assertEqual(len(source['rnf']), 49)
        self.assertEqual(len(source['legacy']), len({r['qualified_id'] for r in source['legacy']}))


if __name__ == '__main__':
    unittest.main()
