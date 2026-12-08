"""Consulta em JSON às Bases operacionais e históricas da Secretaria."""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from friday_vault import VAULT, iso_week, query_bases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-Data", "--data", required=True, type=date.fromisoformat, dest="data")
    parser.add_argument("-Cofre", "--cofre", type=Path, default=VAULT, dest="cofre")
    parser.add_argument("-Atividade", "--atividade", dest="atividade")
    parser.add_argument("-Historico", "--historico", action="store_true", dest="historico")
    args = parser.parse_args()

    week = iso_week(args.data)
    try:
        base = query_bases(week, args.data, args.cofre)
    except (OSError, ValueError, KeyError):
        parser.exit(1, "Não consegui consultar as Bases do Obsidian.\n")
    records = base["atividades"]
    result = {
        "data": args.data.isoformat(), "semana": week,
        "fontes": list(dict.fromkeys(filter(None, [base.get("nota"), *(note.get("nota") for note in records)]))),
        "pendências": [
            {
                "situação": item.get("situacao"), "atividade": item.get("atividade"),
                "data": item.get("data"), "hora": item.get("hora"), "início": item.get("inicio"),
                "prazo": item.get("prazo_texto") or item.get("prazo"),
            }
            for item in records
            if not str(item.get("situacao") or "").casefold().startswith(("concluíd", "cancelad", "encerrad", "resolvid"))
        ],
        "conferir": [{"motivo": base["erro"]}] if base.get("erro") else [],
    }
    if args.historico:
        result["registros_do_período"] = records
    if args.atividade:
        term = args.atividade.casefold()
        result["detalhes"] = [
            item for item in records if (title := str(item.get("atividade") or "").casefold())
            and (term in title or title in term)
        ]
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
