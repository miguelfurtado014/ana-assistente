# A.N.A. — Assistente de Notas e Agenda

Assistente de trabalho para Windows com interface Tkinter, integração com o Codex CLI e consultas ao Obsidian Bases. O aplicativo registra o andamento das demandas, monta o resumo das 8h15 e mostra as cotas do Codex.

## Executar

Instale o Python 3.13 com Tkinter e autentique-se no Codex para Windows. A partir da pasta do projeto, instale as dependências do Python e indique o caminho do cofre.

```powershell
python -m pip install -r requirements.txt
$env:FRIDAY_VAULT = 'C:\Caminho\Do\Cofre'
pythonw -B Scripts/Ana.pyw
```

O cofre operacional usa `Secretaria em Bases/Virada.json`, `Secretaria em Bases/Demandas` e as pastas de diários e semanas. As consultas de períodos anteriores usam `Histórico em Bases`. As preferências são gravadas localmente em `Scripts/Friday.Preferencias.json`.

Para abrir com um cofre de teste, indique uma cópia independente com `--cofre-de-teste CAMINHO`. Para consultar pendências em JSON, use `python -B Scripts/Consultar-Pendencias.py --data AAAA-MM-DD`.

## Testes

```powershell
python -B -m unittest discover -s tests
python -B Scripts/Ana.pyw --verificar-janela
```

Os testes usam notas temporárias e um modelo simulado. Os atalhos e o Agendador do Windows são configurações locais.

As instruções usadas pela janela ficam em [Scripts/Ana.Instrucoes.md](Scripts/Ana.Instrucoes.md). Elas acompanham o código do aplicativo. A janela usa a autenticação existente do Codex para conversar com o modelo.
