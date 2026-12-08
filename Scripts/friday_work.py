"""Escrita validada de demandas e preparação da rotina no cofre."""

import json
import hashlib
import os
import re
import stat
import tempfile
import unicodedata
from datetime import date, timedelta

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, SequenceNode

from friday_vault import iso_week, properties, read_note

OPERATIONAL = "Secretaria em Bases"
FRONT = re.compile(r"\A---\r?\n(?P<fields>.*?)\r?\n---(?=\r?\n|\Z)", re.S)
WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


class WorkConflict(ValueError):
    pass


class StartDateRequired(WorkConflict):
    pass


class DetailsRequired(WorkConflict):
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
    if original is None:
        path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f".{path.name}.friday-lock")
    try:
        handle = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise WorkConflict("A nota está sendo atualizada. Tente novamente em instantes.") from error
    temporary = None
    try:
        os.close(handle)
        if updated is not None:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".friday-", delete=False) as staged:
                temporary = staged.name
                staged.write(updated)
                staged.flush()
                os.fsync(staged.fileno())
        if read_existing(path) != original:
            raise WorkConflict("A nota mudou enquanto eu consultava. Tente novamente para eu reler.")
        if updated is None:
            path.unlink()
        elif original is None:
            if os.name == "nt":
                os.rename(temporary, path)
                temporary = None
            else:
                os.link(temporary, path)
        else:
            os.replace(temporary, path)
            temporary = None
        if read_existing(path) != updated:
            raise WorkConflict("Não consegui confirmar a gravação.")
    finally:
        if temporary is not None:
            os.unlink(temporary)
        lock.unlink(missing_ok=True)


def set_property(fields, key, value):
    try:
        root = YAML(typ="safe", pure=True).compose(fields)
    except YAMLError as error:
        raise WorkConflict("Não consegui ler as propriedades da nota.") from error
    matches = [(name, node) for name, node in root.value if name.value == key] if isinstance(root, MappingNode) else []
    if len(matches) != 1:
        raise WorkConflict(f"Propriedade inválida na demanda: {key}.")
    name, node = matches[0]

    def value_end(item):
        if isinstance(item, (SequenceNode, MappingNode)) and item.flow_style is False and item.value:
            last = item.value[-1]
            return value_end(last[-1] if isinstance(item, MappingNode) else last)
        return item.end_mark.index

    start = name.end_mark.index
    colon = fields.index(":", start)
    end = max(colon + 1, value_end(node))
    while end > colon + 1 and fields[end - 1] in "\r\n":
        end -= 1
    return fields[:colon + 1] + " " + encode_property(key, value) + fields[end:]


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
    if action not in {"iniciar", "concluir", "aguardar", "retomar", "cancelar", "editar"}:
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
    if action == "editar":
        fields = operation.get("campos")
        if isinstance(fields, dict) and "responsaveis" in fields:
            fields = {**fields, "responsaveis": people_links(vault, fields["responsaveis"], staged=staged)}
        updates = edit_fields(fields, note)
        if not updates:
            return "Essa atualização já está registrada, chefe."
        summary = "; ".join(f"{key}: {value or 'em branco'}" for key, value in updates.items())
        event = f"Dados atualizados em {day}. {summary}."
    elif action == "iniciar":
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
    if mentioned := operation.get("envolvidos"):
        additions = people_links(vault, mentioned, staged=staged)
        existing = note.get("responsaveis") or []
        if isinstance(existing, str):
            existing = re.split(r"\s+e\s+(?=\[\[)|\s*;\s*", existing)
        labels = {activity_key(link.removesuffix("]]").split("|")[-1].lstrip("[").split("/")[-1]) for link in additions}
        kept = [
            item for item in existing if activity_key(item.removesuffix("]]").split("|")[-1].lstrip("[").split("/")[-1]) not in labels
        ]
        updates["responsaveis"] = list(dict.fromkeys([*kept, *additions]))

    raw = original.decode("utf-8-sig")
    if f"- {event}" in raw.splitlines():
        if "responsaveis" not in updates or updates["responsaveis"] == note.get("responsaveis"):
            return "Essa atualização já está registrada, chefe."
        event = f"Envolvidos atualizados em {day}. " + ", ".join(updates["responsaveis"])
    if action != "editar" and (note.get("conclusao") or status in {"concluída", "cancelada"}):
        raise WorkConflict("A demanda já está encerrada. Chefe, confirme qual registro precisa de correção.")
    fields = FRONT.match(raw)
    if not fields:
        raise WorkConflict("A nota não tem propriedades válidas.")
    periods = note.get("periodos")
    if not isinstance(periods, list) or any(not isinstance(value, str) for value in periods):
        raise WorkConflict("A lista de períodos da demanda é inválida.")
    if action != "editar":
        updates["periodos"] = list(dict.fromkeys([*periods, day, iso_week(when)]))
    elif "data" in updates:
        previous = note.get("data")
        previous_week = iso_week(date.fromisoformat(previous)) if previous else None
        periods = [period for period in periods if period not in {previous, previous_week}]
        new_day = date.fromisoformat(updates["data"]) if updates["data"] else None
        actual = [date.fromisoformat(note[key]) for key in ("inicio", "conclusao")
                  if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(note.get(key) or ""))]
        if new_day:
            actual.append(new_day)
        for period_day in actual:
            periods.extend([period_day.isoformat(), iso_week(period_day)])
        updates["periodos"] = list(dict.fromkeys(periods or [iso_week(when)]))
    new_fields = fields["fields"]
    if action == "editar" and "data" in updates and is_meeting(note) and note.get("data") and not note.get("data_original"):
        entry = "data_original: " + encode_property("data", note["data"])
        newline = "\r\n" if "\r\n" in raw else "\n"
        if "data_original" in note:
            new_fields = set_property(new_fields, "data_original", note["data"])
        else:
            new_fields += newline + entry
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


def edit_fields(fields, note):
    labels = {"atividade", "data", "hora", "prazo", "responsaveis", "projeto_area", "observacoes", "evidencia"}
    if not isinstance(fields, dict) or not fields or fields.keys() - labels:
        raise WorkConflict("Não consegui validar quais dados devem mudar, chefe.")
    changes = {}
    for key, value in fields.items():
        if key == "responsaveis":
            if not isinstance(value, list) or len(value) > 10:
                raise WorkConflict("Não consegui validar os responsáveis, chefe.")
            value = [one_line(person, 160) for person in value]
        elif key in {"data", "prazo"}:
            value = normalize_deadline(value) if key == "prazo" else date.fromisoformat(value).isoformat() if value else None
        elif key == "hora":
            if value and (not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)):
                raise WorkConflict("Qual é o horário correto, chefe?")
            value = value or None
        else:
            value = one_line(value or "", 160 if key in {"atividade", "projeto_area"} else 2000) or None
            if key == "atividade" and not value:
                raise WorkConflict("Qual é o novo nome da atividade, chefe?")
        if value != (note.get(key) or ([] if key == "responsaveis" else None)):
            changes[key] = value
    return changes


def commit_demands(staged):
    for path, original, _ in staged:
        if read_existing(path) != original:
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


def read_existing(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def activity_key(text):
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in decomposed if not unicodedata.combining(c))))


def encode_property(key, value):
    if value is None:
        return ""
    if key in {"inicio", "conclusao", "data", "prazo"} and isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    return json.dumps(value, ensure_ascii=False)


def people_links(vault, names, *, staged=None):
    if not isinstance(names, list) or len(names) > 10:
        raise WorkConflict("Pode confirmar os responsáveis e envolvidos, chefe?")
    profiles = None
    links = []
    for value in names:
        name = one_line(value, 160)
        key = activity_key(name)
        if key in {"ninguém", "ninguem", "sem responsavel", "sem envolvidos", "não se aplica", "nao se aplica"}:
            links.append("Não se aplica")
            continue
        if key in {"time cs", "time de cs", "equipe de cs"}:
            team = "10 - Suporte SICAR/01 - Departamentos/CS"
            if (vault / (team + ".md")).is_file():
                links.append(f"[[{team}|Time CS]]")
                continue
        if profiles is None:
            profiles = list((vault / "04 - Pessoas").rglob("*.md"))
            profiles.extend(path for path, original, updated in staged or []
                            if original is None and updated is not None and path.is_relative_to(vault / "04 - Pessoas"))
        if (wiki := re.fullmatch(r"\[\[([^|\]]+)(?:\|[^\]]+)?\]\]", name)) and "/" in wiki[1]:
            matches = [path for path in profiles if path.relative_to(vault).with_suffix("").as_posix() == wiki[1]]
        else:
            if wiki:
                key = activity_key(wiki[1])
            exact = [path for path in profiles if activity_key(path.stem) == key]
            matches = exact or [path for path in profiles if key and activity_key(path.stem).startswith(key + " ")]
        if len(matches) != 1:
            reason = "encontrei mais de um perfil para" if matches else "não encontrei um perfil para"
            if not matches and re.fullmatch(r"[^\W\d_][^\W\d_\s.'’-]*(?:[ .'’-]+[^\W\d_]+)+", name) and not re.match(
                r"(?:responsável|responsavel|técnico|tecnico|equipe|time|cliente|pessoa)\b", name, re.I
            ):
                raise DetailsRequired(f"Chefe, não encontrei um perfil para {name}. Posso cadastrá-lo com os dados que você informou?")
            raise DetailsRequired(f"Chefe, {reason} {name}. Qual é o nome completo ou o link da pessoa?")
        profile = matches[0]
        links.append(f"[[{profile.relative_to(vault).with_suffix('').as_posix()}|{profile.stem}]]")
    return list(dict.fromkeys(links))


def stage_person(vault, operation, staged):
    name = one_line(operation.get("nome") or "", 120)
    if not re.fullmatch(r"[^\W\d_][^\W\d_\s.'’-]*(?:[ .'’-]+[^\W\d_]+)+", name):
        raise DetailsRequired("Qual é o nome completo da pessoa, chefe?")
    root = safe_path(vault, vault / "04 - Pessoas")
    existing = [path for path in root.rglob("*.md") if activity_key(path.stem) == activity_key(name)]
    if len(existing) > 1:
        raise DetailsRequired(f"Encontrei mais de um perfil de {name}, chefe. Qual é o link correto?")
    if existing:
        return "Essa pessoa já tem um perfil, chefe."
    area = one_line(operation.get("departamento") or "", 120)
    choices = [folder for folder in root.glob("*") if folder.is_dir() and activity_key(folder.name) == activity_key(area)]
    folder = choices[0] if len(choices) == 1 else root / "A confirmar"
    path = safe_path(vault, folder / f"{name}.md")
    if any(item[0] == path for item in staged):
        return "Essa pessoa já está no cadastro deste pedido, chefe."
    role = one_line(operation.get("funcao") or "", 160)
    place = one_line(operation.get("localizacao_trabalho") or "", 160)
    company = one_line(operation.get("empresa") or "", 120)
    fields = {
        "tipo": "pessoa", "nome": name, "departamento": area or None, "funcao": role or None,
        "empresa": company or None, "localizacao_trabalho": place or None, "email": None, "telefone": None,
        "status": "ativo", "tags": ["pessoa"],
    }
    front = "\n".join(f"{key}: {encode_property(key, value)}" for key, value in fields.items())
    details = "\n".join(f"- **{label}:** {value}" for label, value in (
        ("Departamento", area), ("Função", role), ("Empresa", company), ("Localização de trabalho", place),
    ) if value)
    text = f"---\n{front}\n---\n\n# {name}\n"
    if details:
        text += f"\n## Informações\n\n{details}\n"
    text += "\n## Histórico de atividades\n\nAs atividades vinculadas aparecem nos Backlinks do Obsidian.\n"
    staged.append((path, None, text.encode("utf-8")))
    return "Pronto, chefe. Perfil cadastrado."


def creation_question(operation):
    labels = {
        "projeto_area": "o projeto ou a área",
        "prazo": "o prazo (ou se está a definir)",
        "responsaveis": "os responsáveis e envolvidos",
        "evidencia": "a evidência, se houver",
        "observacoes": "as observações, se houver",
    }
    missing = [label for key, label in labels.items() if not operation.get(key)]
    return f"Para registrar essa atividade, pode confirmar {', '.join(missing)}, chefe?" if missing else None


def normalize_deadline(value):
    if not value:
        return None
    labels = {"a definir": "A definir", "sem prazo": "Sem prazo", "nao se aplica": "Não se aplica"}
    return labels.get(activity_key(value)) or date.fromisoformat(value).isoformat()


def stage_new_demand(vault, snapshots, operation, today, staged):
    title = one_line(operation.get("atividade"), 160)
    key = activity_key(title)
    if not key:
        raise WorkConflict("Qual atividade você quer incluir, chefe?")
    supplied_date = operation.get("data", today.isoformat())
    day = date.fromisoformat(supplied_date) if supplied_date is not None else None
    stamp = day.isoformat() if day else None
    for _, _, note in snapshots:
        if note.get("data") in ({stamp} if stamp else {None, ""}) and activity_key(str(note.get("atividade") or "")) == key:
            return "Essa atividade já está registrada, chefe."
    if question := creation_question(operation):
        raise DetailsRequired(question)
    origin = day or today
    week = iso_week(origin)
    digest = hashlib.sha256(f"{key}|{stamp or 'sem data'}".encode()).hexdigest()[:20]
    folder = safe_path(vault, vault / OPERATIONAL / "Demandas")
    path = safe_path(vault, folder / f"Atividade-{digest}.md")
    if any(item[0] == path for item in staged):
        return "Essa atividade já está registrada, chefe."
    if path.exists():
        raise WorkConflict("Uma atividade com essa identificação acabou de ser incluída. Tente novamente, chefe.")
    kind = operation.get("tipo_atividade") or "Atividade"
    if kind not in {"Atividade", "Reunião", "Compromisso", "Evento"}:
        raise WorkConflict("O tipo da atividade não ficou claro, chefe.")
    hour = operation.get("hora") or None
    if hour is not None and (not isinstance(hour, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hour)):
        raise WorkConflict("Qual é o horário correto, chefe?")
    deadline = normalize_deadline(operation.get("prazo"))
    people = operation.get("responsaveis") or []
    area = one_line(operation.get("projeto_area") or "", 160)
    if activity_key(area) == "cs" or re.search(r"\btime (?:de )?CS\b", title, re.I):
        if isinstance(people, list):
            people = [*people, "Time CS"]
    fields = {
        "tipo_registro": "demanda-operacional", "identificador": f"atividade:{digest}",
        "atividade": title, "tipo_atividade": kind, "situacao": "Planejada",
        "inicio": None, "data": stamp, "hora": hour,
        "projeto_area": area or None,
        "prazo": deadline, "responsaveis": people_links(vault, people, staged=staged),
        "evidencia": one_line(operation.get("evidencia") or "") or None,
        "conclusao": None, "observacoes": one_line(operation.get("observacoes") or "") or None,
        "periodos": [stamp, week] if stamp else [week],
    }
    metadata = "\n".join(
        f"{name}: {encode_property(name, value)}"
        for name, value in fields.items()
    )
    content = f"---\n{metadata}\n---\n\n# {title}\n\n## Histórico\n\n- Planejada em {today.isoformat()}.\n"
    for weekly in ([False, True] if day else [True]):
        period = week if weekly else stamp
        period_path = safe_path(vault, vault / OPERATIONAL / ("Semanas" if weekly else "Diário") / f"{period}.md")
        if not period_path.exists() and not any(item[0] == period_path for item in staged):
            staged.append((period_path, None, period_note(origin, weekly).encode("utf-8")))
    staged.append((path, None, content.encode("utf-8")))
    return "Pronto, chefe. Atividade registrada."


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
        tasks = "## Foco da semana\n\n"
        ending = "## Registro diário\n\n## Fechamento da semana"
    else:
        front = f"tipo: dia\ndata: {day.isoformat()}\nsemana: {week}\nstatus: planejado"
        title = f"{day:%d/%m/%Y} — {WEEKDAYS[day.weekday()]}"
        tasks = ""
        ending = "## Resumo do dia"
    return (
        f"---\n{front}\n---\n# {title}\n\n[[{OPERATIONAL}/Painéis/Painel {name}|Painel {name}]]\n\n"
        f"{tasks}## Atividades\n\n![[{OPERATIONAL}/Atividades.base]]\n\n## Aguardando terceiros\n\n{ending}\n"
    )


def prepare_periods(vault, today):
    snapshots = demand_snapshot(vault)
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
            daily_text = read_note(daily)
            if re.search(r"^\s*[-*]?\s*(?:\*\*)?(feriado|sem expediente)\b", daily_text, re.I | re.M):
                continue
            weekly_lines = [line for line in read_note(weekly).splitlines() if stamp in line]
            events = [(r"^Daily.*\bCS\b", "Daily do time de CS", "09:30", "CS", ["Time CS"])]
            if day.weekday() == 4:
                events.append((r"^reunião.*(?:SICAR|Porfírio)", "Reunião do time SICAR com [[Porfírio]]",
                               "14:30", "SICAR", ["Porfírio"]))
            staged = []
            for pattern, title, time, area, people in events:
                if any(
                    stamp in (note.get("data"), note.get("data_original"))
                    and re.search(pattern, str(note.get("atividade") or ""), re.I)
                    for _, _, note in snapshots
                ):
                    continue
                pattern = pattern.removeprefix("^")
                daily_matching = [line for line in daily_text.splitlines() if re.search(pattern, line, re.I)]
                weekly_matching = [line for line in weekly_lines if re.search(pattern, line, re.I)]
                if any(re.search(r"cancelad|remarcad|adiad|suspens", line, re.I) for line in daily_matching + weekly_matching):
                    continue
                for line in daily_matching + weekly_matching:
                    if existing := re.search(r"\b\d{2}:\d{2}\b", line):
                        time = existing[0]
                        break
                stage_new_demand(vault, snapshots, {
                    "atividade": title, "data": stamp, "hora": time, "tipo_atividade": "Reunião",
                    "projeto_area": area, "responsaveis": people, "prazo": "Sem prazo",
                    "evidencia": "Sem evidência", "observacoes": "Compromisso recorrente.",
                }, today, staged)
            commit_demands(staged)
        except (OSError, ValueError):
            issues.append(stamp)
    return issues
