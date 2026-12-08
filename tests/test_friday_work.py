import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Scripts"))

from friday_engine import BRAZIL, FridayEngine, get_usage, record_turn_usage, start_date_reply
from friday_vault import properties, read_note
from friday_work import OPERATIONAL, WorkConflict, claim_morning, claim_windows_morning, demand_snapshot, prepare_periods, update_demand

DAY = date(2026, 12, 8)


def example_vault(vault):
    active = vault / OPERATIONAL
    demands = active / "Demandas"
    demands.mkdir(parents=True)
    (active / "Virada.json").write_text('{"data":"2026-12-07","semana":"2026-W50"}', encoding="utf-8")
    note = demands / "Demanda de teste F.R.I.D.A.Y.md"
    note.write_bytes(
        (
            '---\r\ntipo_registro: demanda-operacional\r\nidentificador: "teste:friday"\r\n'
            'atividade: "Demanda de teste F.R.I.D.A.Y"\r\nsituacao: "Planejada"\r\ninicio:\r\n'
            'data: 2026-12-08\r\nhora:\r\nprazo:\r\nresponsaveis: ["[[Miguel]]"]\r\n'
            'evidencia:\r\nconclusao:\r\nobservacoes: "Preservar [[Projeto]]"\r\n'
            'periodos: ["2026-W50","2026-12-08"]\r\n---\r\n\r\n# Demanda de teste\r\n\r\n'
            '## Histórico\r\n\r\n- Registro anterior preservado.\r\n\r\n## Referências\r\n\r\n[[Projeto]]\r\n'
        ).encode("utf-8-sig")
    )
    history = vault / "Histórico em Bases" / "Comparação"
    history.mkdir(parents=True)
    (history / "2026-W49 — Base.md").write_text("# Histórico preservado\n", encoding="utf-8")
    return note


class WorkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name).resolve()
        self.note = example_vault(self.vault)

    def update(self, **operation):
        return update_demand(self.vault, demand_snapshot(self.vault)[0], operation, DAY)

    def test_start_completion_and_repetition(self):
        historical = self.vault / "Histórico em Bases" / "Comparação" / "2026-W49 — Base.md"
        past = historical.read_bytes()
        self.assertIn("Atualização registrada", self.update(acao="iniciar"))
        before = self.note.read_bytes()
        self.assertIn("Como a demanda", self.update(acao="concluir"))
        self.assertEqual(self.note.read_bytes(), before)
        operation = {"acao": "concluir", "resultado": "Arquivo enviado", "evidencia": "[[Comprovante]]"}
        self.assertIn("Atualização registrada", self.update(**operation))
        self.assertIn("já está registrada", self.update(**operation))
        raw = self.note.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(historical.read_bytes(), past)
        self.assertEqual(read_note(self.note).count("Resultado: Arquivo enviado"), 1)
        self.assertIn("- Registro anterior preservado.", read_note(self.note))
        self.assertIn("## Referências\n\n[[Projeto]]", read_note(self.note))
        self.assertEqual(properties(self.note)["inicio"], "2026-12-08")
        self.assertEqual(properties(self.note)["situacao"], "Concluída")

    def test_stale_snapshot_refuses_to_overwrite(self):
        snapshot = demand_snapshot(self.vault)[0]
        with self.note.open("ab") as stream:
            stream.write(b"\r\nComentario externo\r\n")
        newer = self.note.read_bytes()
        with self.assertRaises(WorkConflict):
            update_demand(self.vault, snapshot, {"acao": "iniciar"}, DAY)
        self.assertEqual(self.note.read_bytes(), newer)

    def test_follow_up_is_used_to_finish_pending_completion(self):
        self.update(acao="iniciar")
        engine = FridayEngine(vault=self.vault, preference_file=self.vault / "preferencias.json", work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("friday_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.side_effect = [
                json.dumps({"acao": "perguntar", "pergunta": "Qual foi o resultado, chefe?"}),
                json.dumps({"acao": "concluir", "id": 0, "resultado": ""}),
                json.dumps({"acao": "concluir", "id": 0, "resultado": "Arquivo enviado"}),
            ]
            self.assertIn("resultado", engine.reply("Concluí a demanda de teste."))
            self.assertIn("Como a demanda", engine.reply("Foi concluída."))
            self.assertIn("Atualização registrada", engine.reply("Enviei o arquivo."))
            self.assertIn("Concluí a demanda de teste.", model.call_args.args[0])
            self.assertIsNone(engine.pending_work)

    def test_batch_waits_for_details_then_updates_both_demands(self):
        second = self.note.with_name("Segunda demanda.md")
        second.write_bytes(self.note.read_bytes().replace(b"teste:friday", b"teste:segunda")
                           .replace(b'Demanda de teste F.R.I.D.A.Y"', b'Segunda demanda"'))
        engine = FridayEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        operation = {"acao": "atualizar", "operacoes": [
            {"acao": "iniciar", "id": 0},
            {"acao": "concluir", "id": 1},
        ]}
        before = self.note.read_bytes(), second.read_bytes()
        with patch("friday_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = json.dumps(operation)
            self.assertIn("Sobre Segunda demanda", engine.reply("Iniciei a primeira demanda e concluí a segunda."))
            self.assertEqual((self.note.read_bytes(), second.read_bytes()), before)
            operation["operacoes"][1].update(inicio=DAY.isoformat(), resultado="Teste executado com resultado negativo")
            model.return_value = json.dumps(operation["operacoes"])
            self.assertIn("Atualizações registradas", engine.reply("O teste foi negativo e começou hoje."))
            self.assertIn("já estão registradas", engine.reply("Iniciei a primeira e concluí a segunda."))
        self.assertEqual(properties(self.note)["situacao"], "Em andamento")
        self.assertEqual(properties(second)["situacao"], "Concluída")
        self.assertEqual(read_note(second).count("resultado negativo"), 1)

    def test_batch_rolls_back_prior_write_on_conflict(self):
        from friday_work import commit_demands, replace_checked

        second = self.note.with_name("Segunda demanda.md")
        second.write_bytes(b"anterior")
        original = self.note.read_bytes()

        def replace(path, before, after):
            if path == second:
                raise WorkConflict("Alteração concorrente.")
            replace_checked(path, before, after)

        with patch("friday_work.replace_checked", side_effect=replace):
            with self.assertRaises(WorkConflict):
                commit_demands([(self.note, original, b"nova"), (second, b"anterior", b"nova")])
        self.assertEqual(self.note.read_bytes(), original)
        self.assertEqual(second.read_bytes(), b"anterior")

    def test_answer_to_start_date_resumes_original_batch_without_model(self):
        second = self.note.with_name("FUP.md")
        second.write_bytes(self.note.read_bytes().replace(b"teste:friday", b"teste:fup")
                           .replace(b'Demanda de teste F.R.I.D.A.Y"', b'FUP"'))
        engine = FridayEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        planned = {"acao": "atualizar", "operacoes": [
            {"acao": "concluir", "id": 0, "resultado": "Daily realizada"},
            {"acao": "iniciar", "id": 1},
        ]}
        with patch("friday_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = json.dumps(planned)
            self.assertIn("data real de início", engine.reply("A daily foi concluída e o FUP foi iniciado."))
            self.assertEqual(properties(second)["situacao"], "Planejada")
            model.side_effect = AssertionError("A data já foi informada e deve ser interpretada localmente.")
            self.assertIn("Atualizações registradas", engine.reply("Hoje mesmo"))
        self.assertEqual(properties(self.note)["inicio"], DAY.isoformat())
        self.assertEqual(properties(self.note)["situacao"], "Concluída")
        self.assertEqual(properties(second)["situacao"], "Em andamento")
        self.assertEqual(start_date_reply("hoje, dia 08/12/2026", DAY), DAY)
        self.assertEqual(start_date_reply("Foi ontem mesmo", DAY), DAY - timedelta(days=1))

    def test_daily_and_fup_use_correct_occurrences_without_model(self):
        original = self.note.read_bytes()
        self.note.write_bytes(original.replace(b'Demanda de teste F.R.I.D.A.Y"', b'Daily do time de CS"'))
        future_daily = self.note.with_name("Daily amanha.md")
        future_daily.write_bytes(self.note.read_bytes().replace(b"2026-12-08", b"2026-12-09"))
        fup = self.note.with_name("FUP primeira etapa.md")
        fup.write_bytes(original.replace(b'Demanda de teste F.R.I.D.A.Y"', b'FUP semanal etapa 1"'))
        future_fup = self.note.with_name("FUP segunda etapa.md")
        future_fup.write_bytes(fup.read_bytes().replace(b"2026-12-08", b"2026-12-09"))
        engine = FridayEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("friday_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.side_effect = AssertionError("Esse pedido deve ser resolvido localmente.")
            message = "daily do time de CS concluída, e o FUP foi iniciado"
            self.assertIn("Atualizações registradas", engine.reply(message))
            self.assertIn("já estão registradas", engine.reply(message))
        self.assertEqual(properties(self.note)["situacao"], "Concluída")
        self.assertEqual(properties(self.note)["inicio"], DAY.isoformat())
        self.assertEqual(properties(fup)["situacao"], "Em andamento")
        self.assertEqual(properties(future_daily)["situacao"], "Planejada")
        self.assertEqual(properties(future_fup)["situacao"], "Planejada")

    def test_prepares_eight_dates_without_duplicates_and_keeps_cancellation(self):
        folder = self.vault / OPERATIONAL / "Diário"
        folder.mkdir()
        cancelled = folder / "2026-12-08.md"
        original = "## Afazeres\n\n- Daily do time de CS cancelada\n"
        cancelled.write_text(original, encoding="utf-8")
        self.assertEqual(prepare_periods(self.vault, DAY), [])
        self.assertEqual(prepare_periods(self.vault, DAY), [])
        self.assertEqual(len(list(folder.glob("*.md"))), 8)
        self.assertEqual(read_note(cancelled), original)
        self.assertEqual(read_note(folder / "2026-12-11.md").count("Daily do time de CS"), 1)
        self.assertEqual(read_note(folder / "2026-12-11.md").count("Porfírio"), 1)
        self.assertNotIn("Daily", read_note(folder / "2026-12-12.md"))

    def test_automatic_claim_once_across_instances(self):
        state = self.vault / ".friday-rotina"
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        self.assertFalse(claim_morning(state, now - timedelta(minutes=1)))
        with ThreadPoolExecutor(max_workers=4) as workers:
            claims = list(workers.map(lambda _: claim_morning(state, now), range(8)))
        self.assertEqual(claims.count(True), 1)
        self.assertTrue(claim_morning(state, now + timedelta(days=1)))

    @unittest.skipUnless(sys.platform == "win32", "Arquivo compartilhado com o agendador do Windows")
    def test_production_claim_reads_legacy_ledger(self):
        ledger = self.vault / "UltimaRotina.txt"
        ledger.write_bytes(b"2026-12-07")
        self.assertFalse(claim_windows_morning(ledger, DAY - timedelta(days=1)))
        self.assertTrue(claim_windows_morning(ledger, DAY))
        self.assertFalse(claim_windows_morning(ledger, DAY))
        self.assertEqual(ledger.read_text(), "2026-12-08")

    def test_manual_briefing_prepares_test_vault_and_keeps_weather_first(self):
        engine = FridayEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("friday_engine.datetime") as clock, patch.object(
            FridayEngine, "ask_codex", return_value="Itajubá e Jundiaí"
        ):
            clock.now.return_value = now
            reply = engine.reply("Execute a programação das 8h15")
        self.assertTrue(reply.startswith("Bom dia"))
        self.assertLess(reply.index("Itajubá e Jundiaí"), reply.index("Hoje"))
        self.assertIn("Demanda de teste", reply)
        self.assertNotIn("Daily do time de CS", reply)
        self.assertTrue((self.vault / OPERATIONAL / "Diário" / "2026-12-15.md").is_file())

    def test_python_turn_totals_follow_brasilia_day(self):
        database = self.vault / "uso.sqlite3"
        now = datetime(2026, 12, 8, 23, 59, tzinfo=BRAZIL)
        usage = {"input_tokens": 11, "cached_input_tokens": 6, "output_tokens": 3}
        record_turn_usage(usage, database=database, now=now)
        with patch("friday_engine.usage_database", return_value=database):
            today = get_usage(home=self.vault, now=now)
            tomorrow = get_usage(home=self.vault, now=now + timedelta(minutes=1))
        self.assertEqual((today.total, today.cached, today.records), (14, 6, 1))
        self.assertEqual(tomorrow.records, 0)


if __name__ == "__main__":
    unittest.main()
