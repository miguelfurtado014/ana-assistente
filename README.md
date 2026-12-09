<p align="center">
  <img src="Assets/Ana.png" width="144" alt="Retrato da A.N.A., uma androide em tons de cinza">
</p>

# A.N.A. — Assistente de Notas e Agenda

A A.N.A. é uma assistente de trabalho para Windows. Pela janela de chat, você pode perguntar o que tem para hoje, recuperar o histórico de uma demanda ou registrar uma atualização no Obsidian. O aplicativo usa o Obsidian Bases para organizar os registros e a autenticação existente do Codex CLI para conversar com o modelo.

## O que você pode fazer

| Função | Exemplo no chat |
| --- | --- |
| Consultar a agenda e as pendências | “Quais são meus compromissos e atividades em aberto para hoje?” |
| Recuperar o histórico de trabalho | “O que foi feito na semana passada para eu apresentar na reunião?” |
| Buscar pessoas e demandas | “Quem é a pessoa responsável por essa atividade?” ou “Qual é a situação da ficha 1234?” |
| Criar uma atividade | “Inclua nas atividades de hoje uma revisão dos equipamentos do SICAR.” |
| Registrar o início de uma atividade | “Comecei hoje a revisão dos equipamentos do SICAR.” |
| Concluir uma atividade com o resultado | “Concluí a revisão dos equipamentos do SICAR. Validei os registros e enviei o relatório.” |
| Ver o consumo do aplicativo no dia | `/tokens` |

A situação atual de uma demanda vem da nota operacional. Ao consultar uma semana antiga, a A.N.A. usa os registros daquele período. Assim, uma atividade concluída hoje pode continuar aparecendo como em andamento na semana em que ainda estava aberta.

Ao atualizar uma demanda, a A.N.A. pede os dados necessários que faltarem. Por exemplo, pode perguntar pelo resultado de um teste ou pelo responsável por uma nova atividade. O aplicativo preserva o histórico e confirma a alteração depois de verificar a gravação no Obsidian.

## Boletim das 8h15

O boletim começa com uma saudação e a previsão do tempo para Itajubá (MG) e Jundiaí (SP). Em seguida, mostra as atividades do dia, as pendências de outros dias ou sem data e o que está aguardando terceiros. Use “Execute o resumo das 8h15” para dispará-lo pelo chat.

Na versão publicada, os compromissos com horário marcado aparecem na consulta da agenda e ficam fora do boletim. A inclusão desses eventos no boletim e o ajuste pelo chat ainda estão em desenvolvimento. O pedido previsto é “Ajuste para as próximas vezes mostrar os eventos do dia sem exceção”.

A abertura automática depende do Agendador de Tarefas do Windows na sua máquina. Os horários do boletim seguem o horário de Brasília.

## Como funciona

1. A janela em Python e Tkinter recebe o pedido. O aplicativo pode consultar as notas Markdown que alimentam as Bases do Obsidian e resolver operações locais.
2. Quando a tarefa precisa do modelo, a A.N.A. usa o Codex CLI com a autenticação existente. A previsão do tempo depende de consulta online.
3. Se houver uma atualização, o aplicativo valida a operação, grava na nota da demanda e verifica o resultado antes de confirmar no chat.

As preferências ficam salvas localmente em `Scripts/Friday.Preferencias.json`. Os indicadores no canto superior direito mostram a cota restante do Codex em **5 horas** e na **semana**. Abrir a janela ou consultar os indicadores dispensa uma chamada ao modelo. Quando o boletim é disparado, a consulta da previsão pode usar o Codex.

## Instalação no Windows

Instale o Python 3.13 com Tkinter e autentique o Codex CLI. Na pasta do projeto, execute no PowerShell:

```powershell
python -m pip install -r requirements.txt
$env:FRIDAY_VAULT = 'C:\Caminho\Do\Cofre'
pythonw -B Scripts/Ana.pyw
```

Aponte `FRIDAY_VAULT` para um cofre já preparado com `Secretaria em Bases/Virada.json`, `Secretaria em Bases/Demandas` e as pastas `Diário` e `Semanas` dentro de `Secretaria em Bases`. As consultas a períodos anteriores à transição usam `Histórico em Bases`.

## Testes e ferramentas

- Para experimentar com dados de teste, use `pythonw -B Scripts/Ana.pyw --cofre-de-teste "C:\Caminho\Do\CofreDeTeste"` em uma cópia independente do cofre.
- Para consultar as pendências em JSON pelo terminal, use `python -B Scripts/Consultar-Pendencias.py --data AAAA-MM-DD`.
- As orientações de conversa ficam em [Scripts/Ana.Instrucoes.md](Scripts/Ana.Instrucoes.md).

```powershell
python -B -m unittest discover -s tests
python -B Scripts/Ana.pyw --verificar-janela
```

Os testes automatizados usam notas temporárias, com chamadas ao modelo simuladas.
