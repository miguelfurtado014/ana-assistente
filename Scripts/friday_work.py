"""Escrita validada de demandas e preparação da rotina no cofre."""

import json
import os
import re
import stat
import tempfile
from datetime import date, timedelta

from friday_vault import iso_week, properties, read_note

OPERATIONAL = "Secretaria em Bases"
FRONT = re.compile(r"\A---\r?\n(?P<fields>.*?)\r?\n---(?=\r?\n|\Z)", re.S)
WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


class WorkConflict(ValueError):
    pass


class StartDateRequired(WorkConflict):
    pass


def safe_path(vault, path):
    root = vault.resolve(strict=True)
    path = path.absolute()
    try:
        parts = path.relative_to(root).parts
    except ValueError as error:
        raise WorkConflict("A nota está fora do cofre autorizado.") from error
    current = root
    for part in parts:
        if part.startswith("."):
            raise WorkConflict("O caminho da nota é inválido.")
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if current.is_symlink() or (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                                    and getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT):
            raise WorkConflict("A nota ou a pasta aponta para outro local.")
    if not path.resolve().is_relative_to(root):
        raise WorkConflict("A nota está fora do cofre autorizado.")
    return path


def replace_checked(path, original, updated):
    """Serializa gravadores da F.R.I.D.A.Y e verifica mudanças externas antes de gravar."""
    lock = path.with_name(f".{path.name}.friday-lock")
    try:
        handle = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise WorkConflict("A nota está sendo atualizada. Tente novamente em instantes.") from error
    temporary = None
    try:
        os.close(handle)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".friday-", delete=False) as staged:
            temporary = staged.name
            staged.write(updated)
            staged.flush()
            os.fsync(staged.fileno())
        if path.read_bytes() != original:
            raise WorkConflict("A nota mudou enquanto eu consultava. Tente novamente para eu reler.")
        os.replace(temporary, path)
        temporary = None
        if path.read_bytes() != updated:
            raise WorkConflict("Não consegui confirmar a gravação.")
    finally:
        if temporary is not None:
            os.unlink(temporary)
        lock.unlink(missing_ok=True)


def set_property(fields, key, value):
    entry = re.compile(rf"^{re.escape(key)}:[^\r\n]*", re.M)
    value_text = value if key in {"inicio", "conclusao"} else json.dumps(value, ensure_ascii=False)
    updated, count = entry.subn(lambda _: f"{key}: {value_text}", fields)
    if count != 1:
        raise WorkConflict(f"Propriedade inválida na demanda: {key}.")
    return updated


def one_line(value, limit=2000):
    if not isinstance(value, str) or len(value) > limit:
        raise WorkConflict("O detalhe da atualização tem formato inválido.")
    return " ".join(value.split())


def is_meeting(note):
    kind = str(note.get("tipo_atividade") or "").casefold()
    title = str(note.get("atividade") or "")
    return kind == "reunião" or bool(re.match(r"^(?:daily|reuni[ãa]o)\b", title, re.I))


def demand_snapshot(vault):
    folder = safe_path(vault, vault / OPERATIONAL / "Demandas")
    cutover = safe_path(vault, vault / OPERATIONAL / "Virada.json")
    if not cutover.is_file():
        raise WorkConflict("As Bases operacionais não estão disponíveis.")
    notes = []
    for path in sorted(folder.glob("*.md")):
        path = safe_path(vault, path)
        before = path.read_bytes()
        props = properties(path, text=before.decode("utf-8-sig").replace("\r\n", "\n"))
        if props.get("tipo_registro") == "demanda-operacional":
            notes.append((path, before, props))
    return notes


def update_demand(vault, snapshot, operation, today, *, staged=None):
    path, original, note = snapshot
    path = safe_path(vault, path)
    if path.parent != vault.resolve() / OPERATIONAL / "Demandas" or note.get("tipo_registro") != "demanda-operacional":
        raise WorkConflict("A nota não é uma demanda operacional.")
    action = operation.get("acao")
    if action not in {"iniciar", "concluir", "aguardar", "retomar", "cancelar"}:
        raise WorkConflict("Não identifiquei uma atualização válida.")
    when = date.fromisoformat(operation.get("data") or today.isoformat())
    if when > today:
        raise WorkConflict("A mudança indica uma data futura. Confirme a data real, chefe.")
    outcome = one_line(operation.get("resultado") or "")
    evidence = one_line(operation.get("evidencia") or "")
    old_start = note.get("inicio")
    start = old_start if isinstance(old_start, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", old_start) else None
    status = str(note.get("situacao") or "").casefold()
    updates = {}
    day = when.isoformat()
    if action == "iniciar":
        if start:
            return "O início já está registrado, chefe."
        updates = {"inicio": day, "situacao": "Em andamento"}
        event = f"Iniciada em {day}."
    elif action == "concluir":
        if is_meeting(note):
            outcome = outcome or "Reunião realizada."
            if not start and note.get("data") == day:
                updates["inicio"] = day
                start = day
        if not outcome:
            return "Como a demanda foi concluída, chefe? Se houver comprovante ou link, pode me passar também."
        if not start:
            supplied = operation.get("inicio")
            if not supplied:
                question = "Qual foi a data real de início, chefe?"
                if staged is not None:
                    raise StartDateRequired(question)
                return question
            start = date.fromisoformat(supplied).isoformat()
            updates["inicio"] = start
        if start > day:
            raise WorkConflict("A conclusão ficou antes do início. Confirme as datas, chefe.")
        updates.update(situacao="Concluída", conclusao=day)
        event = f"Concluída em {day}. Resultado: {outcome}"
    else:
        label, verb = {
            "aguardar": ("Aguardando terceiros", "Aguardando terceiros desde"),
            "retomar": ("Em andamento", "Retomada em"),
            "cancelar": ("Cancelada", "Cancelada em"),
        }[action]
        if action == "retomar" and not start:
            supplied = operation.get("inicio")
            if not supplied:
                question = "Qual foi a data real de início, chefe?"
                if staged is not None:
                    raise StartDateRequired(question)
                return question
            start = date.fromisoformat(supplied).isoformat()
            updates["inicio"] = start
        if start and start > day:
            raise WorkConflict("A mudança ficou antes do início. Confirme as datas, chefe.")
        updates["situacao"] = label
        event = f"{verb} {day}."
        if outcome:
            event += f" {outcome}"
    if evidence:
        updates["evidencia"] = evidence
        event += f" Comprovante: {evidence}"

    raw = original.decode("utf-8-sig")
    if f"- {event}" in raw.splitlines():
        return "Essa atualização já está registrada, chefe."
    if note.get("conclusao") or status in {"concluída", "cancelada"}:
        raise WorkConflict("A demanda já está encerrada. Chefe, confirme qual registro precisa de correção.")
    fields = FRONT.match(raw)
    if not fields:
        raise WorkConflict("A nota não tem propriedades válidas.")
    periods = note.get("periodos")
    if not isinstance(periods, list) or any(not isinstance(value, str) for value in periods):
        raise WorkConflict("A lista de períodos da demanda é inválida.")
    updates["periodos"] = list(dict.fromkeys([*periods, day, iso_week(when)]))
    new_fields = fields["fields"]
    for key, value in updates.items():
        new_fields = set_property(new_fields, key, value)
    updated = raw[:fields.start("fields")] + new_fields + raw[fields.end("fields"):]
    history = re.search(r"(?m)^## Histórico[ \t]*(?:\r?\n|$)(?P<body>[\s\S]*?)(?=^## |\Z)", updated)
    if not history:
        raise WorkConflict("A seção de histórico da demanda está ausente.")
    newline = "\r\n" if "\r\n" in raw else "\n"
    insertion = history.end("body")
    while insertion > history.start("body") and updated[insertion - 1] in "\r\n":
        insertion -= 1
    if updated[history.start("body"):insertion].strip():
        updated = updated[:insertion] + newline + f"- {event}" + updated[insertion:]
    else:
        prefix = updated[:history.start("body")]
        if not prefix.endswith("\n"):
            prefix += newline
        tail = updated[history.end("body"):]
        updated = prefix + newline + f"- {event}" + newline + (newline if tail else "") + tail
    encoded = updated.encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8")
    if staged is None:
        replace_checked(path, original, encoded)
    else:
        staged.append((path, original, encoded))
    return "Pronto, chefe. Atualização registrada."


def commit_demands(staged):
    for path, original, _ in staged:
        if path.read_bytes() != original:
            raise WorkConflict("Uma demanda mudou enquanto eu consultava. Tente novamente, chefe.")
    applied = []
    try:
        for path, original, updated in staged:
            replace_checked(path, original, updated)
            applied.append((path, original, updated))
    except (OSError, WorkConflict):
        rollback_failed = False
        for path, original, updated in reversed(applied):
            try:
                replace_checked(path, updated, original)
            except (OSError, WorkConflict):
                rollback_failed = True
        if rollback_failed:
            raise WorkConflict("Houve uma falha parcial, chefe. Vou precisar conferir o estado das demandas antes de repetir.") from None
        raise


def create_note(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except FileExistsError:
        return
    if read_note(path) != text:
        raise WorkConflict("Não consegui confirmar a nota criada.")


def period_note(day, weekly):
    week = iso_week(day)
    name = "Semanal" if weekly else "Diário"
    if weekly:
        monday = day - timedelta(days=day.weekday())
        sunday = monday + timedelta(days=6)
        front = f"tipo: semana\nsemana_iso: {week}\nstatus: planejada"
        title = f"Semana {week} — {monday:%d/%m} a {sunday:%d/%m}"
        tasks = "## Foco da semana\n\n## Lista de afazeres da semana"
        ending = "## Registro diário\n\n## Fechamento da semana"
    else:
        front = f"tipo: dia\ndata: {day.isoformat()}\nsemana: {week}\nstatus: planejado"
        title = f"{day:%d/%m/%Y} — {WEEKDAYS[day.weekday()]}"
        tasks = "## Afazeres"
        ending = "## Resumo do dia\n\n## Aprendizados e pontos de atenção"
    return (
        f"---\n{front}\n---\n# {title}\n\n[[{OPERATIONAL}/Painéis/Painel {name}|Painel {name}]]\n\n"
        f"{tasks}\n\n## Atividades\n\n![[{OPERATIONAL}/Atividades.base]]\n\n## Aguardando terceiros\n\n{ending}\n"
    )


def add_tasks(path, original, heading, lines):
    if not lines:
        return
    raw = original.decode("utf-8-sig")
    match = re.search(rf"^{re.escape(heading)}[ \t]*(?=\r?$)", raw, re.M)
    if not match:
        raise WorkConflict("A seção de afazeres está ausente.")
    newline = "\r\n" if "\r\n" in raw else "\n"
    at = match.end()
    updated = raw[:at] + newline * 2 + newline.join(lines) + raw[at:]
    replace_checked(path, original, updated.encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"))


def prepare_periods(vault, today):
    if not safe_path(vault, vault / OPERATIONAL / "Virada.json").is_file():
        raise WorkConflict("As Bases operacionais não estão disponíveis.")
    issues = []
    for offset in range(8):
        day = today + timedelta(days=offset)
        stamp = day.isoformat()
        try:
            daily = safe_path(vault, vault / OPERATIONAL / "Diário" / f"{stamp}.md")
            weekly = safe_path(vault, vault / OPERATIONAL / "Semanas" / f"{iso_week(day)}.md")
            create_note(daily, period_note(day, weekly=False))
            create_note(weekly, period_note(day, weekly=True))
            if day.weekday() >= 5:
                continue
            daily_bytes, weekly_bytes = daily.read_bytes(), weekly.read_bytes()
            daily_text = daily_bytes.decode("utf-8-sig")
            if re.search(r"^\s*[-*]?\s*(?:\*\*)?(feriado|sem expediente)\b", daily_text, re.I | re.M):
                continue
            weekly_lines = [line for line in weekly_bytes.decode("utf-8-sig").splitlines() if stamp in line]
            events = [(r"\bDaily\b.*\bCS\b|\bCS\b.*\bDaily\b", "Daily do time de CS", "09:30")]
            if day.weekday() == 4:
                events.append((r"reunião.*(?:SICAR|Porfírio)", "Reunião do time SICAR com [[Porfírio]]", "14:30"))
            daily_add, weekly_add = [], []
            for pattern, title, time in events:
                daily_matching = [line for line in daily_text.splitlines() if re.search(pattern, line, re.I)]
                weekly_matching = [line for line in weekly_lines if re.search(pattern, line, re.I)]
                if any(re.search(r"cancelad|remarcad|adiad|suspens", line, re.I) for line in daily_matching + weekly_matching):
                    continue
                for line in daily_matching + weekly_matching:
                    if existing := re.search(r"\b\d{2}:\d{2}\b", line):
                        time = existing[0]
                        break
                if not daily_matching:
                    daily_add.append(f"- [ ] **{time}** — {title} 📅 {stamp}")
                if not weekly_matching:
                    weekly_add.append(f"- [ ] **{WEEKDAYS[day.weekday()]}, {day:%d/%m} · {time}** — {title} 📅 {stamp}")
            add_tasks(daily, daily_bytes, "## Afazeres", daily_add)
            add_tasks(weekly, weekly_bytes, "## Lista de afazeres da semana", weekly_add)
        except (OSError, ValueError):
            issues.append(stamp)
    return issues


def claim_morning(folder, now):
    if (now.hour, now.minute) != (8, 15):
        return False
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with (folder / f"{now.date().isoformat()}.run").open("x", encoding="ascii"):
            pass
    except FileExistsError:
        return False
    return True


def claim_windows_morning(ledger, day):
    """Usa o mesmo controle diário da versão anterior e abre o arquivo sem compartilhamento."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    ledger.parent.mkdir(parents=True, exist_ok=True)
    open_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    handle = open_file(str(ledger), 0xC0000000, 0, None, 4, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+b") as stream:
        stamp = day.isoformat().encode("ascii")
        if stream.read(len(stamp)) == stamp:
            return False
        stream.seek(0)
        stream.write(stamp)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())
    return True
