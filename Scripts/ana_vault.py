"""Consultas de leitura ao cofre de trabalho."""

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

VAULT = Path(os.environ.get("ANA_VAULT") or os.environ.get("FRIDAY_VAULT") or "G:/Meu Drive/Obsidian/Trabalho")
SECTIONS = re.compile(
    r"^## (?:Afazeres|Lista de afazeres da semana|Aguardando terceiros|"
    r"Resumo do dia|Registro diário|Fechamento da semana)[ \t]*\n.*?(?=^## |\Z)", re.M | re.S
)
STOP_WORDS = set(
    "ao aos as da das de do dos em na nas no nos um uma eu me se ele ela que quem "
    "qual quais como onde quando por isso sobre para pode poderia diga fale tem há são "
    "era foi ser meu meus minha minhas friday frifri obsidian trabalho pesquise busque "
    "procure informações detalhes anotações status ficha obrigado obrigada situação atual"
    .split()
)


def read_note(path):
    return path.read_text(encoding="utf-8-sig")


def properties(path, *, text=None):
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", read_note(path) if text is None else text, re.S)
    if not match:
        return {}
    try:
        result = YAML(typ="safe", pure=True).load(match[1])
    except YAMLError as error:
        raise ValueError("Propriedades YAML inválidas.") from error
    if result is None:
        return {}
    if not isinstance(result, dict) or any(not isinstance(key, str) for key in result):
        raise ValueError("As propriedades da nota precisam ser um mapa.")
    return {
        key: value.isoformat() if isinstance(value, (date, datetime)) else value
        for key, value in result.items()
    }


def iso_week(day):
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02}"


DATE_TOKEN = r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{4})?)\b"
DAY_TOKEN = rf"(?:{DATE_TOKEN}|\b(?:hoje|amanh[ãa]|ontem)\b)"
FICHA = re.compile(r"\bficha\s*(?:n[º°o]\s*)?(\d+/\d{4})\b", re.I)
PERIOD_TOKEN = (
    rf"\b\d{{4}}-W\d{{2}}\b|{DATE_TOKEN}|"
    r"\b(?:semana passada|semana anterior|semana que vem|próxima semana|"
    r"esta semana|nessa semana|semana atual|hoje|amanh[ãa]|ontem|semana)\b"
)


def parse_day(value, today):
    shifted = {"hoje": 0, "amanhã": 1, "amanha": 1, "ontem": -1}
    if value in shifted:
        return today + timedelta(days=shifted[value])
    if "-" in value:
        return date.fromisoformat(value)
    day, month, *year = map(int, value.split("/"))
    return date(year[0] if year else today.year, month, day)


def find_periods(message, today):
    query = FICHA.sub("", message.casefold())
    tokens = re.finditer(rf"({DAY_TOKEN})\s*(?:até|a|[-–—])\s*({DAY_TOKEN})|({PERIOD_TOKEN})", query)
    periods = []
    for first, last, value in (match.groups() for match in tokens):
        if first:
            start, end = parse_day(first, today), parse_day(last, today)
            if end < start:
                raise ValueError("O fim do intervalo ficou antes do início.")
            periods.extend((day.isoformat(), day) for day in (
                start + timedelta(days=offset) for offset in range((end - start).days + 1)
            ))
            continue
        if re.fullmatch(r"\d{4}-w\d{2}", value):
            year, week = map(int, value.split("-w"))
            day = date.fromisocalendar(year, week, 1)
            periods.append((iso_week(day), day))
        elif "semana" in value:
            offset = -7 if value in {"semana passada", "semana anterior"} else 7 if value in {
                "semana que vem", "próxima semana"
            } else 0
            day = today + timedelta(days=offset)
            periods.append((iso_week(day), day))
        else:
            day = parse_day(value, today)
            periods.append((day.isoformat(), day))
    if not periods:
        period = iso_week(today) if re.search(r"\b(em aberto|pendências)\b", query) else today.isoformat()
        periods.append((period, today))
    return list(dict.fromkeys(periods))


def find_period(message, today):
    return find_periods(message, today)[0]


def query_periods(message, today, vault=VAULT):
    return [query_bases(message, today, vault, period_spec=period) for period in find_periods(message, today)]


def is_closed(note):
    return bool(note.get("conclusao") or re.match(
        r"^\W*(?:concluíd|cancelad|encerrad|resolvid|finalizad)", str(note.get("situacao") or ""), re.I
    ))


def local_agenda(message, today, vault=VAULT):
    query = message.strip().casefold().rstrip("?.!")
    prefix = re.match(
        r"^(?:o que tenho(?:\s+(?:em aberto|pendente))?|mostre(?:\s+me)?(?:\s+todas)?"
        r"(?:\s+as)?(?:\s+(?:atividades|pendências|compromissos))?|"
        r"quais (?:são )?(?:as |os )?(?:atividades|pendências|compromissos)|pendências|agenda)"
        r"(?P<periodos>.*)$", query,
    )
    if not prefix:
        return None
    suffix = re.sub(PERIOD_TOKEN, " ", prefix["periodos"])
    suffix = re.sub(r"\b(?:para|de|da|do|em|até|a|e|na|no|aberto|pendentes?)\b|[,;–—-]", "", suffix).strip()
    if suffix or not (prefix["periodos"].strip() or re.search(r"\b(?:aberto|pendên|pendente)", query)):
        return None
    pending_only = bool(re.search(r"\b(pendências|pendente|em aberto)\b", query))
    groups = []
    for result in query_periods(query, today, vault):
        period = result["periodo"]
        group = f"- Semana {period}" if "-W" in period else (
            f"- {'Hoje' if period == today.isoformat() else 'Dia'} — {date.fromisoformat(period):%d/%m}"
        )
        rows = result["atividades"]
        if "-W" not in period:
            rows = [row for row in rows if period in (row.get("periodos") or []) or
                    row.get("data") == period or row.get("periodo") == period]
        if pending_only:
            rows = [row for row in rows if not is_closed(row)]
        lines = [group]
        for row in sorted(rows, key=lambda row: (str(row.get("data") or ""), row.get("hora") or "99:99", row.get("atividade") or "")):
            if row.get("atividade"):
                day_prefix = f"{date.fromisoformat(row['data']):%d/%m} · " if "-W" in period and re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}", str(row.get("data") or "")
                ) else ""
                time = f"{row['hora']} — " if row.get("hora") else ""
                status = f" · {row['situacao']}" if row.get("situacao") else ""
                deadline = row.get("prazo_texto") or row.get("prazo")
                due = f" · Prazo {deadline}" if deadline and deadline != "Sem prazo" else ""
                lines.append(f"  - {day_prefix}{time}{row['atividade']}{status}{due}")
        if len(lines) == 1:
            lines.append(f"  - {result.get('erro') or 'Nenhum registro.'}")
        groups.append("\n".join(lines))
    return "\n".join(groups)


def local_status(message, today, vault=VAULT):
    request = re.fullmatch(r"\s*(?:qual (?:é )?o status d[aeo]|como est[áa]|status d[aeo])\s+(.+?)\s*[?.!]?\s*", message, re.I)
    if not request:
        return None
    name = re.sub(r"^(?:a |o |atividade )+", "", request[1], flags=re.I).casefold()
    if FICHA.fullmatch(name):
        result = query_bases(name, today, vault)
        historical = result.get("demanda_historica")
        matches = result["atividades"] or ([historical] if historical else [])
    else:
        matches = [
            row for row in query_bases(today.isoformat(), today, vault, all_pending=True)["atividades"]
            if str(row.get("atividade") or "").casefold() == name
        ]
    if len(matches) != 1 or not matches[0].get("atividade"):
        return None
    row = matches[0]
    lines = [f"{row['atividade']} — {row.get('situacao') or 'Situação sem registro'}."]
    for key, label in (("inicio", "Início"), ("prazo", "Prazo"), ("conclusao", "Conclusão"), ("observacoes", "Observações")):
        if row.get(key):
            lines.append(f"{label}: {row[key]}")
    return "\n".join(lines)


def query_bases(message, today, vault=VAULT, *, all_pending=False, period_spec=None):
    historical = vault / "Histórico em Bases"
    current = vault / "Secretaria em Bases"
    period, day = period_spec or find_period(message, today)
    ficha = FICHA.search(message)
    identifier = f"ficha:{ficha[1]}" if ficha else None
    cutover = json.loads(read_note(current / "Virada.json"))
    weekly = "-W" in period
    is_current = period >= str(cutover["semana" if weekly else "data"])
    result = {"periodo": period, "atividades": [], "contexto": []}

    if identifier:
        for path in (historical / "Demandas").glob("*.md"):
            note = properties(path)
            if note.get("identificador") == identifier:
                result["demanda_historica"] = note
                result["historico"] = [
                    properties(vault / (match[1] + ".md"))
                    for link in note.get("registros", [])
                    if (match := re.fullmatch(r"\[\[(Histórico em Bases/Registros/[^/\\|\]]+)\]\]", link))
                ]
                break

    use_current = is_current if not identifier else not re.search(
        r"\b(histórico|passada|anterior|ontem)\b", message, re.I
    ) and (not re.search(r"\b\d{4}-W\d{2}\b", message, re.I) or is_current)
    if use_current or all_pending:
        for path in sorted((current / "Demandas").iterdir()):
            if path.suffix.lower() != ".md" or not path.is_file():
                continue
            note = properties(path)
            if note.get("tipo_registro") != "demanda-operacional":
                continue
            periods = note.get("periodos") or []
            if identifier:
                matches = note.get("identificador") == identifier
            else:
                matches = all_pending or period in periods or (
                    iso_week(day) in periods and not is_closed(note)
                )
            if matches:
                result["atividades"].append({**note, "nota": str(path)})
        period_note = current / ("Semanas" if weekly else "Diário") / f"{period}.md"
        if not all_pending and period_note.is_file() and not identifier:
            result["contexto"] = [section.strip() for section in SECTIONS.findall(read_note(period_note))]
        return result

    if identifier and not re.search(r"\b(semana|hoje|ontem|\d{4}-W\d{2})\b", message, re.I):
        return result
    notes = list((historical / "Comparação").rglob(f"{period} — Base.md"))
    if len(notes) != 1:
        return {**result, "erro": "Período ausente ou ambíguo no histórico das Bases."}
    result["nota"] = str(notes[0])
    result["contexto"] = [section.strip() for section in SECTIONS.findall(read_note(notes[0]))]
    for path in sorted((historical / "Registros").glob(f"{period}-*.md")):
        note = properties(path)
        if not identifier or note.get("ficha") == ficha[1] or note in result.get("historico", []):
            result["atividades"].append(note)
    return result


def morning_pending(day, vault=VAULT, *, include_events=True):
    date_key = day.isoformat()
    snapshot = query_bases(date_key, day, vault, all_pending=True)
    groups = {"eventos": [], "hoje": [], "outras_pendencias": [], "aguardando_terceiros": []}
    for note in snapshot["atividades"]:
        status = str(note.get("situacao") or "")
        title = str(note.get("atividade") or "")
        if not title:
            continue
        event = str(note.get("tipo_atividade") or "").casefold() in {"evento", "compromisso", "reunião"}
        event = event or bool(re.search(r"\b(daily|reuniões?|reunião|evento|compromisso)\b", title, re.I))
        timing = " ".join(str(note.get(key) or "") for key in ("hora", "prazo", "prazo_texto", "atividade"))
        time = re.search(r"\b(\d{1,2})(?::(\d{2})|h(\d{0,2}))\b", timing, re.I)
        today = note.get("data") == date_key or date_key in (note.get("periodos") or [])
        line = f"{title} — {status}" if status else title
        if event and today and include_events:
            if time:
                hour = f"{int(time[1]):02d}:{time[2] or time[3] or '00'}"
                line = f"{hour} — {line}"
            groups["eventos"].append(line)
            continue
        if is_closed(note) or (event and time):
            continue
        if "aguardando" in status.casefold():
            group = "aguardando_terceiros"
        else:
            group = "hoje" if note.get("data") == day.isoformat() else "outras_pendencias"
        if deadline := (note.get("prazo_texto") or note.get("prazo")):
            line += f" · Prazo {deadline}"
        groups[group].append(line)
    groups["eventos"].sort(key=lambda line: (not line[0].isdigit(), line))
    return groups


def search_vault(message, vault=VAULT):
    if profile := find_profile(message, vault):
        text = read_note(profile)
        return [{"nota": str(profile), "linha": 1, "trecho": text[:1200]}]
    terms = list(dict.fromkeys(
        word for word in re.findall(r"\d+/\d{4}|[^\W_]{2,}", message.casefold())
        if word not in STOP_WORDS
    ))[:10]
    if not terms:
        return []
    patterns = [re.compile(r"\b" + re.escape(term) + r"\b", re.I) for term in terms]
    candidate = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.I)
    phrase = " ".join(terms)
    ranked = {}
    for path in vault.walk(on_error=lambda error: None):
        directory, folders, names = path
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in names:
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            note = directory / name
            try:
                if note.resolve() != note.absolute() or note.stat().st_size > 2_000_000:
                    continue
                lines = read_note(note).splitlines()
            except (OSError, UnicodeError):
                continue
            title = note.stem.casefold()
            profile = "04 - Pessoas" in note.parts and any(
                len(term) >= 4 and pattern.search(title) for term, pattern in zip(terms, patterns)
            )
            matches = 0
            for index, line in enumerate(lines):
                if not candidate.search(line):
                    continue
                matches += 1
                coverage = sum(bool(pattern.search(f"{title} {line}")) for pattern in patterns)
                if coverage >= min(2, len(terms)):
                    score = 2 * coverage + 12 * profile + 2 * (phrase in line.casefold()) + 4 * (phrase in title)
                    key = line.strip().casefold()
                    if key not in ranked or score > ranked[key][0]:
                        snippet = "\n".join(lines[max(0, index - 2):index + 3])
                        if profile:
                            role = next((i for i, text in enumerate(lines) if re.fullmatch(r"#{1,6}\s+Atuação\s*", text)), None)
                            if role is not None:
                                snippet = "\n".join(lines[role:role + 5]) + "\n\n" + snippet
                        ranked[key] = (score, {"nota": str(note), "linha": index + 1, "trecho": snippet[:1200]})
                if matches == 12:
                    break
    return [item for _, item in sorted(ranked.values(), key=lambda item: -item[0])[:8]]


def find_profile(message, vault=VAULT):
    request = re.fullmatch(r"\s*(?:quem [ée]|(?:mostre o )?perfil d[aeo])\s+(.+?)\s*[?.!]?\s*", message, re.I)
    if not request:
        return None
    name = " ".join(request[1].casefold().split())
    people = list((vault / "04 - Pessoas").rglob("*.md"))
    exact = [path for path in people if path.stem.casefold() == name]
    matches = exact or [path for path in people if path.stem.casefold().startswith(name + " ")]
    return matches[0] if len(matches) == 1 else None
