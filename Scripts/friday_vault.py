"""Consultas de leitura ao cofre de trabalho."""

import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

VAULT = Path(os.environ.get("FRIDAY_VAULT") or "G:/Meu Drive/Obsidian/Trabalho")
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
    match = re.match(r"\A---\n(.*?)\n---(?:\n|\Z)", read_note(path) if text is None else text, re.S)
    result = {}
    if match:
        for key, value in re.findall(r"^([a-z_]+):[ \t]*(.*)$", match[1], re.M):
            try:
                result[key] = json.loads(value)
            except ValueError:
                result[key] = value
    return result


def iso_week(day):
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02}"


def find_period(message, today):
    explicit_week = re.search(r"\b(\d{4})-W(\d{2})\b", message, re.I)
    without_ficha = re.sub(r"\b\d+/\d{4}\b", "", message)
    explicit = re.search(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{4})?)\b", without_ficha)
    day = today
    if explicit_week:
        day = date.fromisocalendar(int(explicit_week[1]), int(explicit_week[2]), 1)
        return iso_week(day), day
    if explicit:
        value = explicit[0]
        if "-" in value:
            day = date.fromisoformat(value)
        else:
            parts = [int(part) for part in value.split("/")]
            day = date(parts[2] if len(parts) == 3 else today.year, parts[1], parts[0])
    elif re.search(r"\bsemana (passada|anterior)\b", message, re.I):
        day -= timedelta(days=7)
    elif re.search(r"\b(próxima semana|semana que vem)\b", message, re.I):
        day += timedelta(days=7)
    elif re.search(r"\bamanh[ãa]\b", message, re.I):
        day += timedelta(days=1)
    elif re.search(r"\bontem\b", message, re.I):
        day -= timedelta(days=1)
    wants_week = re.search(r"\b(semana|em aberto|pendências)\b", message, re.I)
    relative_day = re.search(r"\b(hoje|amanhã|ontem)\b", message, re.I)
    return (iso_week(day) if wants_week and not (explicit or relative_day) else day.isoformat()), day


def query_bases(message, today, vault=VAULT, *, all_pending=False):
    historical = vault / "Histórico em Bases"
    current = vault / "Secretaria em Bases"
    period, day = find_period(message, today)
    ficha = re.search(r"\bficha\s*(?:n[º°o]\s*)?(\d+/\d{4})\b", message, re.I)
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
                    iso_week(day) in periods and note.get("situacao", "").casefold()
                    not in {"concluída", "cancelada"}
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


def morning_pending(day, vault=VAULT):
    snapshot = query_bases(day.isoformat(), day, vault, all_pending=True)
    groups = {"hoje": [], "outras_pendencias": [], "aguardando_terceiros": []}
    for note in snapshot["atividades"]:
        status = str(note.get("situacao") or "")
        if note.get("conclusao") or re.match(
            r"^\W*(concluíd[ao]|cancelad[ao]|encerrad[ao]|resolvid[ao]|finalizad[ao])\b", status, re.I
        ):
            continue
        title = str(note.get("atividade") or "")
        event = str(note.get("tipo_atividade") or "").casefold() in {"evento", "compromisso", "reunião"}
        event = event or bool(re.search(r"\b(daily|reuniões?|reunião|evento|compromisso)\b", title, re.I))
        timing = " ".join(str(note.get(key) or "") for key in ("hora", "prazo", "prazo_texto", "atividade"))
        if event and re.search(r"\b\d{1,2}(?::\d{2}|h\d{0,2})\b", timing, re.I):
            continue
        if not title:
            continue
        if "aguardando" in status.casefold():
            group = "aguardando_terceiros"
        else:
            group = "hoje" if note.get("data") == day.isoformat() else "outras_pendencias"
        line = f"{title} — {status}" if status else title
        if deadline := (note.get("prazo_texto") or note.get("prazo")):
            line += f" · Prazo {deadline}"
        groups[group].append(line)
    return groups


def search_vault(message, vault=VAULT):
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
