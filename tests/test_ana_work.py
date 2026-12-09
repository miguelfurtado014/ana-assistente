import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Scripts"))

from ana_engine import BRAZIL, AnaEngine, get_usage, record_turn_usage, start_date_reply
from ana_state import StateStore
from ana_vault import find_periods, properties, query_bases, read_note
from ana_work import OPERATIONAL, WorkConflict, demand_snapshot, prepare_periods, update_demand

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
        engine = AnaEngine(vault=self.vault, preference_file=self.vault / "preferencias.json", work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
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
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        operation = {"acao": "atualizar", "operacoes": [
            {"acao": "iniciar", "id": 0},
            {"acao": "concluir", "id": 1},
        ]}
        before = self.note.read_bytes(), second.read_bytes()
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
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
        from ana_work import commit_demands, replace_checked

        second = self.note.with_name("Segunda demanda.md")
        second.write_bytes(b"anterior")
        original = self.note.read_bytes()

        def replace(path, before, after):
            if path == second:
                raise WorkConflict("Alteração concorrente.")
            replace_checked(path, before, after)

        with patch("ana_work.replace_checked", side_effect=replace):
            with self.assertRaises(WorkConflict):
                commit_demands([(self.note, original, b"nova"), (second, b"anterior", b"nova")])
        self.assertEqual(self.note.read_bytes(), original)
        self.assertEqual(second.read_bytes(), b"anterior")

    def test_answer_to_start_date_resumes_original_batch_without_model(self):
        second = self.note.with_name("FUP.md")
        second.write_bytes(self.note.read_bytes().replace(b"teste:friday", b"teste:fup")
                           .replace(b'Demanda de teste F.R.I.D.A.Y"', b'FUP"'))
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        planned = {"acao": "atualizar", "operacoes": [
            {"acao": "concluir", "id": 0, "resultado": "Daily realizada"},
            {"acao": "iniciar", "id": 1},
        ]}
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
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
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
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
        department = self.vault / "10 - Suporte SICAR" / "01 - Departamentos" / "CS.md"
        department.parent.mkdir(parents=True)
        department.write_text("# CS\n", encoding="utf-8")
        profile = self.vault / "04 - Pessoas" / "CS" / "Porfírio.md"
        profile.parent.mkdir(parents=True)
        profile.write_text("# Porfírio\n", encoding="utf-8")
        folder = self.vault / OPERATIONAL / "Diário"
        folder.mkdir()
        cancelled = folder / "2026-12-08.md"
        original = "## Afazeres\n\n- Daily do time de CS cancelada\n"
        cancelled.write_text(original, encoding="utf-8")
        self.assertEqual(prepare_periods(self.vault, DAY), [])
        self.assertEqual(prepare_periods(self.vault, DAY), [])
        self.assertEqual(len(list(folder.glob("*.md"))), 8)
        self.assertEqual(read_note(cancelled), original)
        friday = [row for row in query_bases("2026-12-11", DAY, self.vault)["atividades"]
                  if row.get("data") == "2026-12-11"]
        self.assertEqual(sum(row["atividade"] == "Daily do time de CS" for row in friday), 1)
        self.assertEqual(sum("Porfírio" in row["atividade"] for row in friday), 1)
        self.assertNotIn("## Afazeres", read_note(folder / "2026-12-11.md"))
        self.assertFalse(any(row.get("data") == "2026-12-12"
                             for row in query_bases("2026-12-12", DAY, self.vault)["atividades"]))

    def test_automatic_claim_once_across_instances(self):
        state = StateStore(self.vault / "estado.sqlite3")
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        self.assertIsNone(state.claim_morning(now - timedelta(minutes=1)))
        with ThreadPoolExecutor(max_workers=4) as workers:
            claims = list(workers.map(lambda _: state.claim_morning(now, due=True), range(8)))
        self.assertEqual(claims.count(1), 1)
        self.assertEqual(state.claim_morning(now + timedelta(days=1), due=True), 1)

    def test_scheduled_run_retries_when_vault_is_unavailable(self):
        state = StateStore(self.vault / "estado.sqlite3")
        engine = AnaEngine(vault=self.vault, state=state)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        self.assertIsNone(state.claim_morning(now, due=True, legacy_done=True))
        self.assertEqual(state.claim_morning(now, due=True), 1)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "morning_briefing") as routine:
            clock.now.return_value = now
            routine.side_effect = [OSError(), "Bom dia, chefe."]
            self.assertIn("tentar novamente", engine.run_scheduled_morning(now, 1))
            self.assertIsNone(state.claim_morning(now + timedelta(minutes=4)))
            later = now + timedelta(minutes=5)
            self.assertEqual(state.claim_morning(later), 2)
            clock.now.return_value = later
            self.assertEqual(engine.run_scheduled_morning(later, 2), "Bom dia, chefe.")
        self.assertIsNone(state.claim_morning(now + timedelta(hours=1)))

    def test_yaml_block_properties_are_read_and_replaced_without_fragments(self):
        original = self.note.read_bytes()
        source = original.replace(b'responsaveis: ["[[Miguel]]"]\r\n',
            b"responsaveis:\r\n  - '[[Miguel]]'\r\n# preservar comentario\r\n")
        source = source.replace(b'observacoes: "Preservar [[Projeto]]"\r\n',
            b"observacoes: |\r\n  linha antiga\r\n  outra linha\r\n")
        self.note.write_bytes(source)
        self.assertEqual(properties(self.note)["responsaveis"], ["[[Miguel]]"])
        self.update(acao="editar", campos={"observacoes": "Registro atualizado"})
        updated = self.note.read_bytes()
        self.assertIn(b"# preservar comentario\r\n", updated)
        self.assertNotIn(b"linha antiga", updated)
        self.assertEqual(properties(self.note)["observacoes"], "Registro atualizado")
        self.assertEqual(properties(self.note)["periodos"], ["2026-W50", "2026-12-08"])

    def test_multi_period_agenda_is_local(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            result = engine.reply("O que tenho hoje e semana passada?")
            self.assertIn("Hoje — 08/12", result)
            self.assertIn("Semana 2026-W49", result)
            model.assert_not_called()
        self.assertEqual([p for p,_ in find_periods("16/11 e 17/11/2026", DAY)], ["2026-11-16", "2026-11-17"])
        self.assertEqual(len(find_periods("de 16/11 a 18/11", DAY)), 3)

    def test_pending_start_resumes_after_reopening(self):
        state = StateStore(self.vault / "estado.sqlite3")
        engine = AnaEngine(vault=self.vault, state=state, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = '{"acao":"concluir","id":0,"resultado":"Arquivo entregue"}'
            self.assertIn("data real de início", engine.reply("Concluí a demanda."))
            reopened = AnaEngine(vault=self.vault, state=state, work_enabled=True)
            with patch.object(reopened, "ask_codex") as reopened_model:
                self.assertIn("Atualização registrada", reopened.reply("Hoje mesmo."))
                reopened_model.assert_not_called()
        self.assertIsNone(state.pending())
        self.assertEqual(properties(self.note)["situacao"], "Concluída")

    def test_confirmed_new_profile_is_linked_to_pending_demand(self):
        self.update(acao="iniciar")
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        update = {"acao": "aguardar", "id": 0, "envolvidos": ["Vinícius Exemplo"]}
        create = {"acao": "criar_pessoa", "nome": "Vinícius Exemplo", "funcao": "Técnico"}
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.side_effect = [json.dumps(update), json.dumps({"acao":"atualizar","operacoes":[update,create]})]
            self.assertIn("Posso cadastrá-lo", engine.reply("Estou aguardando o técnico Vinícius Exemplo."))
            self.assertEqual(properties(self.note)["situacao"], "Em andamento")
            self.assertIn("Atualizações registradas", engine.reply("Sim, pode."))
        profile = self.vault / "04 - Pessoas" / "A confirmar" / "Vinícius Exemplo.md"
        self.assertEqual(properties(profile)["funcao"], "Técnico")
        self.assertEqual(properties(self.note)["situacao"], "Aguardando terceiros")
        self.assertIn("[[04 - Pessoas/A confirmar/Vinícius Exemplo|Vinícius Exemplo]]", properties(self.note)["responsaveis"])

    def test_reported_name_alone_does_not_create_a_profile(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        with patch.object(engine, "ask_codex", return_value='{"acao":"criar_pessoa","nome":"Pessoa Exemplo"}'):
            self.assertIn("Posso cadastrá-lo", engine.reply("O nome dele é Pessoa Exemplo."))
        self.assertFalse((self.vault / "04 - Pessoas").exists())

    def test_ana_and_legacy_name_greet_without_model(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        with patch.object(engine, "ask_codex", side_effect=AssertionError("A saudação é local.")):
            for name in ("Ana?", "A.N.A.", "Friday?", "F.R.I.D.A.Y"):
                self.assertIn("chefe", engine.reply(name))
            self.assertIn("Assistente de Notas e Agenda", engine.reply("O que significa A.N.A.?"))

    def test_manual_briefing_prepares_test_vault_and_keeps_weather_first(self):
        department = self.vault / "10 - Suporte SICAR" / "01 - Departamentos" / "CS.md"
        department.parent.mkdir(parents=True)
        department.write_text("# CS\n", encoding="utf-8")
        profile = self.vault / "04 - Pessoas" / "CS" / "Porfírio.md"
        profile.parent.mkdir(parents=True)
        profile.write_text("# Porfírio\n", encoding="utf-8")
        preference_file = self.vault / "preferencias.json"
        engine = AnaEngine(vault=self.vault, preference_file=preference_file, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(
            AnaEngine, "ask_codex", return_value="Itajubá e Jundiaí"
        ):
            clock.now.return_value = now
            reply = engine.reply("Execute a programação das 8h15")
            self.assertIn("09:30 — Daily do time de CS", reply)
            self.assertNotIn("Reunião do time SICAR com Porfírio", reply)
            self.assertIn("Pronto", engine.reply("Omita os eventos com horário marcado do resumo das 8h15"))
            reopened = AnaEngine(vault=self.vault, preference_file=preference_file, work_enabled=True)
            self.assertNotIn("Daily do time de CS", reopened.reply("Execute a programação das 8h15"))
            self.assertIn("Pronto", reopened.reply("ajuste para as próximas vezes ele mostrar os eventos do dia sem exceção"))
            reply = engine.reply("Execute a programação das 8h15")
        self.assertTrue(reply.startswith("Bom dia"))
        self.assertLess(reply.index("Itajubá e Jundiaí"), reply.index("Hoje"))
        self.assertIn("Demanda de teste", reply)
        self.assertIn("09:30 — Daily do time de CS", reply)
        self.assertTrue((self.vault / OPERATIONAL / "Diário" / "2026-12-15.md").is_file())

    def test_python_turn_totals_follow_brasilia_day(self):
        database = self.vault / "uso.sqlite3"
        now = datetime(2026, 12, 8, 23, 59, tzinfo=BRAZIL)
        usage = {"input_tokens": 11, "cached_input_tokens": 6, "output_tokens": 3}
        record_turn_usage(usage, database=database, now=now)
        with patch("ana_engine.usage_database", return_value=database):
            today = get_usage(home=self.vault, now=now)
            tomorrow = get_usage(home=self.vault, now=now + timedelta(minutes=1))
        self.assertEqual((today.total, today.cached, today.records), (14, 6, 1))
        self.assertEqual(tomorrow.records, 0)

    def test_create_activity_appears_in_both_periods_and_is_idempotent(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        profiles = self.vault / "04 - Pessoas" / "Equipe"
        profiles.mkdir(parents=True)
        (profiles / "Pessoa Exemplo.md").write_text("# Pessoa Exemplo\n", encoding="utf-8")
        operation = {"acao": "atualizar", "operacoes": [
            {"acao": "criar", "atividade": "Coleta de oscilografias para o time de teste", "data": DAY.isoformat()},
        ]}
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = json.dumps(operation)
            self.assertIn("pode confirmar", engine.reply("Insira uma coleta nas atividades de hoje."))
            self.assertFalse(list((self.vault / OPERATIONAL / "Demandas").glob("Atividade-*.md")))
            operation["operacoes"][0].update(
                projeto_area="Teste", responsaveis=["Pessoa inexistente"], prazo="A definir",
                evidencia="Sem evidência", observacoes="Sem observações",
            )
            model.return_value = json.dumps(operation)
            self.assertIn("não encontrei um perfil", engine.reply("Os detalhes estão completos."))
            self.assertFalse(list((self.vault / OPERATIONAL / "Demandas").glob("Atividade-*.md")))
            operation["operacoes"][0]["responsaveis"] = ["Pessoa"]
            model.return_value = json.dumps(operation)
            self.assertIn("Atividade registrada", engine.reply("Insira uma coleta nas atividades de hoje."))
            self.assertIn("já está registrada", engine.reply("Pois inclua a coleta nas atividades de hoje."))
        folder = self.vault / OPERATIONAL / "Demandas"
        created, = folder.glob("Atividade-*.md")
        note = properties(created)
        self.assertEqual(note["situacao"], "Planejada")
        self.assertEqual(note["periodos"], ["2026-12-08", "2026-W50"])
        self.assertFalse(note["inicio"] or note["hora"])
        self.assertEqual(note["prazo"], "A definir")
        self.assertEqual(note["responsaveis"], ["[[04 - Pessoas/Equipe/Pessoa Exemplo|Pessoa Exemplo]]"])
        for period in ("hoje", "2026-W50"):
            self.assertIn(note["identificador"], {row["identificador"] for row in query_bases(period, DAY, self.vault)["atividades"]})
        self.assertIn("Atividades.base", read_note(self.vault / OPERATIONAL / "Diário" / "2026-12-08.md"))

    def test_declarative_status_enters_write_route(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 8, 15, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = '{"acao":"atualizar","operacoes":[{"acao":"iniciar","id":0}]}'
            self.assertIn("Atualização registrada", engine.reply("Demanda de teste iniciada"))
            self.assertIn("Catálogo de demandas", model.call_args.args[0])
        self.assertEqual(properties(self.note)["situacao"], "Em andamento")

    def test_edits_schedule_and_details_without_changing_status(self):
        changes = {"data": "2026-12-09", "hora": "14:30", "prazo": "2026-12-10", "observacoes": "Confirmada"}
        self.assertIn("Atualização registrada", self.update(acao="editar", campos=changes))
        self.assertIn("já está registrada", self.update(acao="editar", campos=changes))
        note = properties(self.note)
        for key, value in changes.items():
            self.assertEqual(note[key], value)
        self.assertEqual(note["situacao"], "Planejada")
        self.assertNotIn("2026-12-08", note["periodos"])
        self.assertIn("2026-12-09", note["periodos"])

    def test_undated_weekly_meeting_closes_today_without_model(self):
        meeting = "Reunião semanal do time de CS".encode()
        raw = self.note.read_bytes().replace(b"Demanda de teste F.R.I.D.A.Y", meeting)
        self.note.write_bytes(raw)
        other = self.note.with_name("Reuniao posterior.md")
        other.write_bytes(raw.replace(b"2026-12-08", b"2026-12-09"))
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 15, 0, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(
            engine, "ask_codex", side_effect=AssertionError("Reunião inequívoca deve ser encerrada localmente.")
        ):
            clock.now.return_value = now
            self.assertIn("Atualização registrada", engine.reply("Reuniao semanal encerrada"))
            self.assertIn("já está registrada", engine.reply("Reunião semanal encerrada"))
        self.assertEqual(properties(self.note)["situacao"], "Concluída")
        self.assertEqual(properties(other)["situacao"], "Planejada")

    def test_understands_update_without_command_words(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        now = datetime(2026, 12, 8, 15, 0, tzinfo=BRAZIL)
        with patch("ana_engine.datetime") as clock, patch.object(engine, "ask_codex") as model:
            clock.now.return_value = now
            model.return_value = '{"acao":"atualizar","operacoes":[{"acao":"iniciar","id":0}]}'
            self.assertIn("Atualização registrada", engine.reply("Já estou mexendo na demanda de teste."))
            self.assertEqual(model.call_count, 1)
        self.assertEqual(properties(self.note)["situacao"], "Em andamento")

    def test_consultation_and_uncertainty_do_not_write(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        before = self.note.read_bytes()
        with patch.object(engine, "ask_codex") as model:
            model.side_effect = [
                '{"acao":"consultar"}',
                "A demanda está planejada.",
                '{"acao":"perguntar","pergunta":"Qual demanda, chefe?"}',
            ]
            self.assertEqual(engine.reply("Como está a demanda de teste?"), "A demanda está planejada.")
            self.assertEqual(engine.reply("Já comecei aquela outra."), "Qual demanda, chefe?")
            self.assertEqual(model.call_count, 3)
        self.assertEqual(self.note.read_bytes(), before)

    def test_image_only_does_not_authorize_a_change(self):
        engine = AnaEngine(vault=self.vault, work_enabled=True)
        before = self.note.read_bytes()
        with patch.object(engine, "ask_codex", return_value='{"acao":"iniciar","id":0}'):
            self.assertIn("O que você quer", engine.reply("", self.vault / "captura.png"))
        self.assertEqual(self.note.read_bytes(), before)

    def test_window_uses_bundled_instructions_even_with_invalid_global_agent(self):
        home = self.vault / "codex"
        (home / "agents").mkdir(parents=True)
        (home / "agents" / "friday.toml").write_text("CONFIGURACAO GLOBAL INVALIDA", encoding="utf-8")
        engine = AnaEngine(home=home, work_enabled=True)
        events = "\n".join(json.dumps(event) for event in (
            {"type": "thread.started", "thread_id": "teste"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Tudo certo, chefe."}},
            {"type": "turn.completed"},
        ))
        with patch("ana_engine.codex_path", return_value="codex.exe"), patch("ana_engine.subprocess.run") as run:
            run.return_value.stdout = events
            run.return_value.returncode = 0
            self.assertEqual(engine.ask_codex("Olá", None), "Tudo certo, chefe.")
        command = run.call_args.args[0]
        config = next(argument for argument in command if argument.startswith("developer_instructions="))
        prompt = json.loads(config.removeprefix("developer_instructions="))
        self.assertIn("A.N.A. na interface Python", prompt)
        self.assertIn("agents.enabled=false", command)
        self.assertNotIn("CONFIGURACAO GLOBAL INVALIDA", prompt)


if __name__ == "__main__":
    unittest.main()
